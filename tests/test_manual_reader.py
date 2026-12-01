import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from playwright.sync_api import Error as BrowserError

from app import manual_reader as reader
from app.profiles import AccountIdentity


class OfflinePage:
    def __init__(self):
        self.visits = []
        self.headers = {
            url: {"name": "测试用户", "email": ["a@example.test"], "signedIn": True, "balance": "1,234"}
            for url in (reader.DASHBOARD_URL, reader.EARN_URL)
        }
        self.state = {"daily": "empty", "earn": "empty"}
        self.cards = {}
        self.blocked = set()

    def goto(self, url, **kwargs):
        self.visits.append(url)
        if url not in self.headers:
            raise AssertionError(url)
        if url in self.blocked:
            raise BrowserError("offline")
        self.url = url
        return Mock(ok=True)

    def wait_for_timeout(self, timeout):
        pass

    def evaluate(self, script, arg=None):
        if script == reader.HEADER_JS:
            return self.headers[self.url]
        if script == reader.LISTING_STATE_JS:
            return self.state[arg[0]]
        if script == reader.DOM_CARDS_JS:
            return self.cards.get(self.url, [])
        if script == reader.QUEST_CARDS_JS:
            return []
        raise AssertionError(script)


class TestManualReader(unittest.TestCase):
    def test_refresh_visits_only_lists_and_keeps_incomplete_results(self):
        page = OfflinePage()
        page.state["earn"] = "loading"
        page.cards[reader.EARN_URL] = [
            {"title": "已完成的任务", "href": "https://example.invalid/reward", "disabled": True, "complete": True}
        ]
        user, data = reader._read_page(page)
        self.assertEqual(user, AccountIdentity("测试用户", "a@example.test"))
        self.assertEqual(page.visits, [reader.DASHBOARD_URL, reader.EARN_URL])
        self.assertEqual(data.points, 1234)
        self.assertEqual(data.daily.error, "")
        self.assertIn("加载", data.earn.error)
        self.assertTrue(data.earn.tasks[0].complete)

    def test_unavailable_dashboard_preserves_other_authenticated_source(self):
        page = OfflinePage()
        page.blocked.add(reader.DASHBOARD_URL)
        _, data = reader._read_page(page)
        self.assertTrue(data.daily.error)
        self.assertFalse(data.earn.error)
        self.assertEqual(data.points, 1234)

    def test_duplicate_display_names_do_not_identify_an_account(self):
        page = OfflinePage()
        for header in page.headers.values():
            header.update(name="nickname@example.test", email=[])
        user, _ = reader._read_page(page)
        self.assertEqual(user, AccountIdentity("nickname@example.test", ""))
        page.headers[reader.DASHBOARD_URL]["email"] = ["a@example.test"]
        page.headers[reader.EARN_URL]["email"] = ["b@example.test"]
        with self.assertRaisesRegex(RuntimeError, "账号已改变"):
            reader._read_page(page)

    def test_cancel_or_explicit_logout_does_not_visit_second_source(self):
        page = OfflinePage()
        stop = threading.Event()
        stop.set()
        with self.assertRaises(InterruptedError):
            reader._read_page(page, stop)
        self.assertEqual(page.visits, [])
        page.headers[reader.DASHBOARD_URL] = {"signedOut": True}
        with self.assertRaisesRegex(RuntimeError, "登录"):
            reader._read_page(page)
        self.assertEqual(page.visits, [reader.DASHBOARD_URL])

    def test_only_fixed_manual_pages_can_be_opened(self):
        with patch.object(reader, "_call") as call:
            for url in reader.OFFICIAL_PAGES:
                reader.open_official("profile", url)
            self.assertEqual(call.call_count, 3)
            for url in ("https://www.bing.com/search?q=x", "https://example.test", "file:///C:/fixture"):
                with self.assertRaises(ValueError):
                    reader.open_official("profile", url)
            self.assertEqual(call.call_count, 3)

    def test_temporary_read_releases_only_owned_window_or_tab(self):
        for existing in (True, False):
            with self.subTest(existing=existing):
                windows, context = reader._BrowserWindows(), Mock()
                windows._context = Mock(return_value=(context, existing))
                tab = Mock()
                tab.is_closed.return_value = False
                context.new_page.return_value = tab
                with patch.object(reader, "open_background_page", return_value=tab) as background, \
                        patch.object(reader, "_read_page", side_effect=ValueError("fixture")):
                    with self.assertRaisesRegex(ValueError, "fixture"):
                        windows.read("profile", "browser", None)
                self.assertEqual(background.call_count, int(existing))
                self.assertEqual(context.new_page.call_count, int(not existing))
                tab.close.assert_called_once()
                self.assertEqual(context.close.call_count, int(not existing))

    def test_full_finds_its_browser_and_lite_does_not_search_parent_directories(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            full = root / "full"
            lite = root / "lite"
            installed = root / "installed"
            bundled = full / "chrome/chrome.exe"
            system_edge = installed / "Microsoft/Edge/Application/msedge.exe"
            parent_browser = root / "chrome/chrome.exe"
            for executable in (bundled, parent_browser, system_edge):
                executable.parent.mkdir(parents=True)
                executable.touch()
            with patch.dict(os.environ, {"ProgramFiles": str(installed)}, clear=True), patch.object(reader, "APP_DIR", full):
                self.assertEqual(reader.prefer_browser(str(system_edge)), bundled)
            with patch.dict(os.environ, {"ProgramFiles": str(installed)}, clear=True), patch.object(reader, "APP_DIR", lite):
                self.assertEqual(reader.prefer_browser(), system_edge)
            with patch.dict(os.environ, {}, clear=True), patch.object(reader, "APP_DIR", lite):
                self.assertIsNone(reader.prefer_browser())
