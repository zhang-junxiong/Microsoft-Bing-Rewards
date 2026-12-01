from __future__ import annotations

import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock

import requests

from app.balance import (
    BalanceReading, describe_auto_redeem, extract_view_model, parse_flyout_payload,
)
from app.balance_history import BalanceHistory, BalanceSample
from app.updater import (
    ReleaseInfo, UpdateError, UpdateService, is_newer, parse_version,
)


class TestFlyoutParsing(unittest.TestCase):
    def test_balance_auto_redeem_and_orders(self) -> None:
        payload = {
            "userInfo": {"balance": 19249, "orders": [{}, {}]},
            "flyoutResult": {
                "userStatus": {"availablePoints": 19249},
                "userAutoRedeemItem": {"title": "盒马礼品卡"},
            },
        }
        reading = parse_flyout_payload(payload)
        self.assertEqual(reading.points, 19249)
        self.assertEqual(reading.auto_redeem, "盒马礼品卡")
        self.assertEqual(reading.orders, 2)
        self.assertTrue(reading.ok)

    def test_user_info_balance_wins_when_flyout_is_partial(self) -> None:
        reading = parse_flyout_payload({"userInfo": {"balance": "12,345"}})
        self.assertEqual(reading.points, 12345)
        self.assertEqual(reading.auto_redeem, "")

    def test_auto_redeem_none_string_is_empty(self) -> None:
        self.assertEqual(describe_auto_redeem("none"), "")
        self.assertEqual(describe_auto_redeem("N/A"), "")
        self.assertEqual(describe_auto_redeem("盒马礼品卡"), "盒马礼品卡")

    def test_auto_redeem_from_attributes(self) -> None:
        payload = {"flyoutResult": {"userStatus": {"availablePoints": 5},
                                    "userAutoRedeemItem": {"attributes": {"title": "京东卡"}}}}
        self.assertEqual(parse_flyout_payload(payload).auto_redeem, "京东卡")

    def test_signed_out_flyout_is_not_a_zero_balance(self) -> None:
        payload = {
            "userInfo": {
                "isRewardsUser": False,
                "balance": 0,
                "profile": {"attributes": {"nonuser": "True"}},
            },
            "isError": False,
        }
        reading = parse_flyout_payload(payload)
        self.assertFalse(reading.ok)
        self.assertIn("未登录", reading.error)

    def test_error_payload_reports_message(self) -> None:
        reading = parse_flyout_payload({"isError": True, "errorMessage": "not signed in"})
        self.assertFalse(reading.ok)
        self.assertIn("not signed in", reading.error)

    def test_view_model_parser_handles_nested_json_and_braces_in_strings(self) -> None:
        html = (
            "<script>window.flyoutViewModel = "
            '{"userInfo": {"balance": 321}, "note": "a } brace"};</script>'
        )
        value = extract_view_model(html)
        self.assertEqual(value["userInfo"]["balance"], 321)
        self.assertEqual(value["note"], "a } brace")

    def test_view_model_parser_rejects_missing_payload(self) -> None:
        with self.assertRaises(ValueError):
            extract_view_model("<html></html>")


class TestBalanceHistory(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "balance-history.json"
        self.history = BalanceHistory(None, self.path)

    def test_drop_alerts_once_and_survives_reload(self) -> None:
        self.history.record("acct", BalanceReading(20_000, "fixture"))
        events = self.history.record("acct", BalanceReading(1_000, "fixture"),
                                     drop_threshold=500)
        self.assertEqual([event.kind for event in events], ["drop"])
        self.assertEqual(events[0].delta, -19_000)
        # The same drop is not reported again on the next read.
        self.assertEqual(self.history.record("acct", BalanceReading(1_010, "fixture"),
                                             drop_threshold=500), [])
        reloaded = BalanceHistory(None, self.path)
        self.assertEqual(reloaded.last("acct").points, 1_010)
        self.assertTrue(any(sample.alerted for sample in reloaded.samples("acct")))

    def test_small_change_is_not_an_alert(self) -> None:
        self.history.record("acct", BalanceReading(1_000, "fixture"))
        self.assertEqual(self.history.record("acct", BalanceReading(980, "fixture"),
                                             drop_threshold=500), [])

    def test_auto_redeem_reported_when_it_appears(self) -> None:
        self.history.record("acct", BalanceReading(500, "fixture"))
        events = self.history.record(
            "acct", BalanceReading(500, "fixture", auto_redeem="盒马礼品卡"))
        self.assertEqual([event.kind for event in events], ["auto_redeem"])
        self.assertIn("盒马礼品卡", events[0].message)
        self.assertEqual(self.history.record(
            "acct", BalanceReading(500, "fixture", auto_redeem="盒马礼品卡")), [])

    def test_same_reading_within_a_minute_is_not_duplicated(self) -> None:
        first = BalanceReading(700, "fixture", checked_at=1000.0)
        self.history.record("acct", first)
        self.history.record("acct", BalanceReading(700, "fixture", checked_at=1030.0))
        self.assertEqual(len(self.history.samples("acct")), 1)
        self.history.record("acct", BalanceReading(700, "fixture", checked_at=1200.0))
        self.assertEqual(len(self.history.samples("acct")), 2)

    def test_failed_reading_is_ignored(self) -> None:
        self.history.record("acct", BalanceReading(None, error="offline"))
        self.assertEqual(self.history.samples("acct"), [])

    def test_corrupt_file_is_tolerated(self) -> None:
        self.path.write_text("{not json", encoding="utf-8")
        history = BalanceHistory(None, self.path)
        self.assertIsNone(history.last("acct"))
        history.record("acct", BalanceReading(5, "fixture"))
        self.assertEqual(BalanceHistory(None, self.path).last("acct").points, 5)

    def test_samples_are_capped(self) -> None:
        for index in range(260):
            self.history.record("acct", BalanceReading(index + 1, "fixture",
                                                       checked_at=1000 + index * 120))
        self.assertEqual(len(self.history._data["acct"]), 200)

    def test_sample_rejects_bad_records(self) -> None:
        self.assertIsNone(BalanceSample.from_record({"points": "x", "checked_at": 1}))
        self.assertIsNone(BalanceSample.from_record({"points": -1, "checked_at": 1}))


class FakeResponse:
    def __init__(self, payload=None, status: int = 200, content: bytes = b"",
                 headers: dict | None = None) -> None:
        self._payload = payload
        self.status_code = status
        self._content = content
        self.headers = headers or {}

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}", response=self)

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload

    def iter_content(self, size: int):
        for index in range(0, len(self._content), size):
            yield self._content[index:index + size]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeSession:
    def __init__(self, responses) -> None:
        self.responses = list(responses)
        self.headers: dict[str, str] = {}
        self.urls: list[str] = []

    def get(self, url, **kwargs):
        self.urls.append(url)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def make_zip(folder: str, exe: str = "BingRewardsDesktop.exe") -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        bundle.writestr(f"{folder}/{exe}", b"exe")
        bundle.writestr(f"{folder}/_internal/base_library.zip", b"lib")
    return buffer.getvalue()


class TestVersionCompare(unittest.TestCase):
    def test_parse(self) -> None:
        self.assertEqual(parse_version("v0.8.0"), (0, 8, 0))
        self.assertEqual(parse_version("1.2.3.4-beta"), (1, 2, 3, 4))
        self.assertEqual(parse_version(""), ())

    def test_newer(self) -> None:
        self.assertTrue(is_newer("0.8.1", "0.8.0"))
        self.assertTrue(is_newer("v0.9", "0.8.9"))
        self.assertFalse(is_newer("0.8.0", "0.8.0"))
        self.assertFalse(is_newer("0.7.9", "0.8.0"))
        self.assertFalse(is_newer("", "0.8.0"))


class TestUpdateService(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.app = self.root / "app"
        self.app.mkdir()
        (self.app / "BingRewardsDesktop.exe").write_bytes(b"old")

    def test_manifest_newer_and_older(self) -> None:
        session = FakeSession([FakeResponse({"version": "0.9.0", "url": "https://x/y.zip",
                                             "sha256": "ABC", "notes": "fix"})])
        service = UpdateService(None, manifest_url="https://x/latest.json",
                                session=session, app_dir=self.app)
        release = service.check()
        self.assertIsNotNone(release)
        self.assertEqual(release.version, "0.9.0")
        self.assertEqual(release.sha256, "abc")
        session.responses = [FakeResponse({"version": "0.1.0", "url": "https://x/y.zip"})]
        self.assertIsNone(service.check())

    def test_manifest_error_is_reported(self) -> None:
        service = UpdateService(None, manifest_url="https://x/latest.json",
                                session=FakeSession([FakeResponse({}, status=404)]),
                                app_dir=self.app)
        with self.assertRaises(UpdateError):
            service.check()

    def test_gitee_release_prefers_lite_zip(self) -> None:
        payload = {
            "tag_name": "v0.9.1",
            "body": "notes",
            "html_url": "https://gitee.com/u/r/releases/tag/v0.9.1",
            "assets": [
                {"name": "BingRewardsDesktop-Lite-0.9.1.zip",
                 "browser_download_url": "https://gitee.com/lite.zip"},
                {"name": "BingRewardsDesktop-0.9.1.zip",
                 "browser_download_url": "https://gitee.com/full.zip", "size": 10},
            ],
        }
        service = UpdateService(None, repo="u/r",
                                session=FakeSession([FakeResponse(payload)]),
                                app_dir=self.app)
        release = service.check()
        self.assertEqual(release.asset_url, "https://gitee.com/lite.zip")
        self.assertEqual(release.version, "v0.9.1")

    def test_gitee_falls_back_to_release_list(self) -> None:
        session = FakeSession([
            FakeResponse({"message": "Not Found"}, status=404),
            FakeResponse([{"tag_name": "v0.9.2", "assets": []}]),
        ])
        service = UpdateService(None, repo="u/r", session=session, app_dir=self.app)
        release = service.check()
        self.assertEqual(release.version, "v0.9.2")
        self.assertTrue(session.urls[1].endswith("/releases"))

    def test_repo_requires_owner_and_name(self) -> None:
        service = UpdateService(None, repo="broken", session=FakeSession([]), app_dir=self.app)
        with self.assertRaises(UpdateError):
            service.check()

    def test_download_verifies_sha256(self) -> None:
        content = b"payload"
        digest = hashlib.sha256(content).hexdigest()
        release = ReleaseInfo(version="0.9.0", asset_url="https://x/a.zip",
                              asset_name="a.zip", sha256=digest)
        session = FakeSession([FakeResponse(content=content)])
        service = UpdateService(None, manifest_url="https://x/m.json", session=session,
                                app_dir=self.app)
        with tempfile.TemporaryDirectory() as tmp:
            from unittest.mock import patch

            with patch("app.updater.UPDATE_DIR", Path(tmp)):
                path = service.download(release)
                self.assertTrue(path.is_file())
                self.assertEqual(path.read_bytes(), content)
                bad = ReleaseInfo(version="0.9.0", asset_url="https://x/b.zip",
                                  asset_name="b.zip", sha256="0" * 64)
                session.responses = [FakeResponse(content=content)]
                with self.assertRaises(UpdateError):
                    service.download(bad)

    def test_stage_normalises_top_level_folder(self) -> None:
        archive = self.root / "update.zip"
        archive.write_bytes(make_zip("BingRewardsDesktop"))
        service = UpdateService(None, manifest_url="https://x/m.json",
                                session=FakeSession([]), app_dir=self.app)
        staged = service.stage(archive)
        self.assertEqual(staged.name, "BingRewardsDesktop")
        self.assertTrue((staged / "BingRewardsDesktop.exe").is_file())
        self.assertTrue((staged / "_internal" / "base_library.zip").is_file())

    def test_github_release_prefers_lite_zip(self) -> None:
        payload = {
            "tag_name": "v0.9.3",
            "body": "github notes",
            "html_url": "https://github.com/u/r/releases/tag/v0.9.3",
            "assets": [
                {"name": "BingRewardsDesktop-Lite-0.9.3.zip",
                 "browser_download_url": "https://github.com/u/r/releases/download/v0.9.3/lite.zip"},
                {"name": "BingRewardsDesktop-0.9.3.zip",
                 "browser_download_url": "https://github.com/u/r/releases/download/v0.9.3/full.zip",
                 "size": 123},
            ],
        }
        session = FakeSession([FakeResponse(payload)])
        service = UpdateService(None, repo="u/r", session=session,
                                app_dir=self.app, provider="github")
        release = service.check()
        self.assertEqual(release.version, "v0.9.3")
        self.assertEqual(release.asset_name, "BingRewardsDesktop-Lite-0.9.3.zip")
        self.assertEqual(release.asset_url, "https://github.com/u/r/releases/download/v0.9.3/lite.zip")
        self.assertTrue(session.urls[0].startswith("https://api.github.com/repos/u/r/releases"))

    def test_github_missing_release_is_reported(self) -> None:
        service = UpdateService(None, repo="u/r",
                                session=FakeSession([FakeResponse({}, status=404)]),
                                app_dir=self.app, provider="github")
        with self.assertRaises(UpdateError) as caught:
            service.check()
        self.assertIn("还没有发布版本", str(caught.exception))

    def test_download_mirror_prefix(self) -> None:
        service = UpdateService(None, repo="u/r", session=FakeSession([]),
                                app_dir=self.app, mirror="https://gh-proxy.com/")
        self.assertEqual(
            service.asset_url("https://github.com/u/r/releases/download/v1/a.zip"),
            "https://gh-proxy.com/https://github.com/u/r/releases/download/v1/a.zip",
        )
        plain = UpdateService(None, repo="u/r", session=FakeSession([]), app_dir=self.app)
        self.assertEqual(plain.asset_url("https://x/y.zip"), "https://x/y.zip")

    def test_unknown_provider_falls_back_to_gitee(self) -> None:
        service = UpdateService(None, repo="u/r", session=FakeSession([]),
                                app_dir=self.app, provider="gitlab")
        self.assertEqual(service.provider, "gitee")

    def test_stage_nests_a_flat_zip(self) -> None:
        archive = self.root / "flat.zip"
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr("BingRewardsDesktop.exe", b"exe")
            bundle.writestr("_internal/base_library.zip", b"lib")
        service = UpdateService(None, manifest_url="https://x/m.json",
                                session=FakeSession([]), app_dir=self.app)
        staged = service.stage(archive)
        self.assertEqual(staged.parent, self.app / "_update")
        self.assertEqual(staged.name, "BingRewardsDesktop")
        self.assertTrue((staged / "BingRewardsDesktop.exe").is_file())
        self.assertIn("_update\\BingRewardsDesktop", service._script(staged))

    def test_stage_rejects_zip_without_exe(self) -> None:
        archive = self.root / "bad.zip"
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr("readme.txt", "no exe")
        service = UpdateService(None, manifest_url="https://x/m.json",
                                session=FakeSession([]), app_dir=self.app)
        with self.assertRaises(UpdateError):
            service.stage(archive)
        self.assertFalse((self.app / "_update").exists())

    def test_stage_rejects_path_traversal(self) -> None:
        archive = self.root / "evil.zip"
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr("../outside.txt", "x")
        service = UpdateService(None, manifest_url="https://x/m.json",
                                session=FakeSession([]), app_dir=self.app)
        with self.assertRaises(UpdateError):
            service.stage(archive)

    def test_script_replaces_files_and_restarts(self) -> None:
        service = UpdateService(None, manifest_url="https://x/m.json",
                                session=FakeSession([]), app_dir=self.app)
        staged = self.app / "_update" / "BingRewardsDesktop"
        staged.mkdir(parents=True)
        script = service._script(staged)
        self.assertIn("robocopy", script.lower())
        self.assertIn("_internal", script)
        self.assertIn("config.json", script)
        self.assertIn("start \"\" \"BingRewardsDesktop.exe\"", script)
        self.assertIn("tasklist", script)


if __name__ == "__main__":
    unittest.main()
