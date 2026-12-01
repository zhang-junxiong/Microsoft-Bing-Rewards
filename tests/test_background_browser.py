import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

from playwright.sync_api import TimeoutError as BrowserTimeout

from app.browser_session import open_background_page, profile_in_use
from app.browser import BrowserController


class TestBackgroundBrowser(unittest.TestCase):
    def setUp(self):
        fixture = tempfile.TemporaryDirectory()
        self.addCleanup(fixture.cleanup)
        self.controller = BrowserController(
            Mock(), browser_path="fixture.exe", profile_dir=fixture.name, headless=True,
        )
        self.context = MagicMock()
        self.context.pages = [Mock()]
        self.browser = self.context.browser
        self.browser.contexts = [self.context]
        self.session = self.browser.new_browser_cdp_session.return_value
        self.arguments = [f"--user-data-dir={Path(fixture.name).resolve()}"]
        self.session.send.return_value = {"arguments": self.arguments}
        driver = Mock()
        driver.start.return_value.chromium.connect_over_cdp.return_value = self.browser
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch("app.browser.sync_playwright", return_value=driver))
        stack.enter_context(patch.object(self.controller, "_saved_session", return_value="ws://fixture"))

    def test_automatic_run_never_opens_tab_or_closes_user_window(self):
        with self.assertRaisesRegex(RuntimeError, "关闭该档案"):
            self.controller.start()
        self.context.new_page.assert_not_called()
        self.context.close.assert_not_called()
        self.browser.close.assert_not_called()

    def test_chromium_live_lock_and_stale_lock_are_distinct(self):
        profile = self.controller.profile_dir
        (profile / "lockfile").touch()
        with patch("app.browser_session.sys.platform", "win32"):
            self.assertFalse(profile_in_use(profile))
            with patch.object(Path, "open", side_effect=PermissionError):
                self.assertTrue(profile_in_use(profile))

    def test_explicit_visible_action_does_not_reuse_hidden_browser(self):
        self.arguments.append("--headless=new")
        self.controller.headless = False
        with self.assertRaisesRegex(RuntimeError, "后台使用"):
            self.controller.start()
        self.context.new_page.assert_not_called()
        self.browser.close.assert_not_called()

    def test_read_on_existing_visible_window_only_uses_inactive_tab(self):
        tab = Mock()
        tab.is_closed.return_value = False
        with patch("app.browser.open_background_page", return_value=tab) as background:
            self.assertIs(self.controller.start(read_only=True), tab)
        background.assert_called_once_with(self.context)
        self.context.new_page.assert_not_called()
        self.controller.shutdown()
        tab.close.assert_called_once()
        self.browser.close.assert_not_called()

    def test_background_tab_ignores_unrelated_pages_and_cleans_up_on_timeout(self):
        observed = {}

        def send(method, params):
            if method == "Target.createTarget":
                self.assertTrue(params["background"])
                observed["url"] = params["url"]
                return {"targetId": "owned"}

        self.session.send.side_effect = send
        self.context.expect_page.return_value.__exit__.side_effect = BrowserTimeout("fixture")
        with self.assertRaisesRegex(ValueError, "后台标签"):
            open_background_page(self.context)
        match = self.context.expect_page.call_args.args[0]
        self.assertTrue(match(Mock(url=observed["url"])))
        self.assertFalse(match(Mock(url="about:blank")))
        self.session.send.assert_called_with("Target.closeTarget", {"targetId": "owned"})
        self.session.detach.assert_called_once()
