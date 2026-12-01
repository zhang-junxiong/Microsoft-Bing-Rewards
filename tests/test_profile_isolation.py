import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import replace
from datetime import date
from pathlib import Path
from unittest.mock import Mock, patch

from app.browser import BrowserController
from app.config import Config, ConfigFieldError
from app.engine import AutomationEngine
from app.gui import App
from app.profiles import AccountIdentity, LEGACY_LABEL, profile_key, profile_path
from app.state import DailyState
from app.task_runner import TaskRunner


class TestProfileIsolation(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        for module in ("profiles", "engine", "accounts", "gui"):
            stack.enter_context(patch(f"app.{module}.DATA_DIR", self.root))
        self.cfg = Config(profile_dir="browser-profile", account_profiles="default,B")
        self.logger = Mock()
        self.a = self.root / "browser-profile"
        self.b = self.root / "profiles" / "B"

    def test_selected_profile_reset_and_restart(self):
        engine = AutomationEngine(self.cfg, self.logger)
        engine.state_store.record_search(3)
        engine.state_for_profile(self.b).record_search(4)
        engine.verify_account(self.b, AccountIdentity("B"), lambda *_: LEGACY_LABEL)
        app = App.__new__(App)
        app.engine = engine
        app._view_profile = self.b
        app.root, app.palette, app.active_profile = Mock(), {}, Mock()
        app.active_profile.get.return_value = "B"
        with patch("app.gui.confirm", return_value=True) as confirm:
            app._reset_today()
        self.assertIn(str(self.b), confirm.call_args.args[3])
        reopened = AutomationEngine(self.cfg, self.logger)
        self.assertEqual(reopened.state_store.searches_done(), 3)
        self.assertEqual(reopened.state_for_profile(self.b).searches_done(), 0)
        self.assertIs(reopened.state_for_profile("browser-profile"), reopened.state_store)

    def test_upgrade_preserves_default_and_named_state(self):
        legacy = self.root / "states" / "B.json"
        legacy.parent.mkdir()
        for file, count in [(self.root / "state.json", 3), (legacy, 8)]:
            file.write_text(json.dumps({"date": str(date.today()), "searches": count, "tasks": []}))
        engine = AutomationEngine(self.cfg, self.logger)
        self.assertEqual(engine.state_store.searches_done(), 3)
        self.assertEqual(engine.state_for_profile(self.b).searches_done(), 8)
        self.assertNotEqual(engine.state_store.path, engine.state_for_profile(self.b).path)

    def test_same_basename_does_not_import_or_share_ambiguous_state(self):
        self.b.mkdir(parents=True)
        self.cfg.account_profiles = "default"  # Folder B still exists but is unlisted.
        self.cfg.profile_dir = str(self.root / "other" / "B")
        legacy = self.root / "states" / "B.json"
        legacy.parent.mkdir()
        legacy.write_text(json.dumps({"date": str(date.today()), "searches": 17}))
        engine = AutomationEngine(self.cfg, self.logger)
        self.assertTrue(legacy.is_file())
        self.assertEqual(engine.state_store.searches_done(), 0)
        engine.state_store.record_search(3)
        other = engine.state_for_profile(self.b)
        self.assertEqual(other.searches_done(), 0)
        self.assertNotEqual(other.path, engine.state_store.path)
        self.assertTrue(legacy.is_file())

    def test_all_disabled_does_not_run_default(self):
        self.cfg.run_all_accounts = True
        accounts = self.root / "accounts.json"
        accounts.write_text('[{"name":"A","profile_dir":"a","enabled":false}]')
        engine = AutomationEngine(self.cfg, self.logger)
        with patch.object(engine, "_run_account") as run:
            engine._run()
            run.assert_not_called()

    def test_named_gui_profile_uses_account_file_directory(self):
        accounts = self.root / "accounts.json"
        accounts.write_text('[{"name":"B","profile_dir":"custom/account-two"}]')
        app = App.__new__(App)
        app.config, app.logger = self.cfg, self.logger
        app.active_profile = Mock()
        app.active_profile.get.return_value = "B"
        app._account_paths = app._configured_account_paths(self.cfg)
        self.assertEqual(profile_path(app._selected_profile_dir()), self.root / "custom" / "account-two")

    def test_startup_and_batch_use_enabled_file_order_and_collapse_aliases(self):
        entries = [
            {"name": "disabled", "profile_dir": "paused", "enabled": False},
            {"name": "B", "profile_dir": "custom/b"},
            {"name": "alias", "profile_dir": "custom/./b"},
            {"name": "A", "profile_dir": "custom/a"},
        ]
        (self.root / "accounts.json").write_text(json.dumps(entries), encoding="utf-8")
        app = App.__new__(App)
        app.config, app.logger = self.cfg, self.logger
        choices = app._configured_account_paths(self.cfg)
        self.assertEqual(list(choices), ["B", "A", "default", "disabled"])
        self.cfg.run_all_accounts = True
        engine = AutomationEngine(self.cfg, self.logger)
        with patch.object(engine, "_run_account") as run:
            engine._run()
        self.assertEqual([call.args[0].name for call in run.call_args_list], ["B", "A"])

    def test_legacy_or_recycled_port_cannot_reuse_other_session(self):
        controller = BrowserController(self.logger, "unused.exe", str(self.a))
        self.a.mkdir()
        controller._port_file.write_text("9222")
        with patch.object(controller, "_websocket") as probe:
            self.assertFalse(controller._saved_session())
            probe.assert_not_called()
        endpoint = "ws://127.0.0.1:9222/devtools/browser/original"
        controller._save_session(endpoint)
        with patch.object(controller, "_websocket", return_value=endpoint):
            self.assertEqual(controller._saved_session(), endpoint)
        with patch.object(controller, "_websocket", return_value=endpoint + "changed"):
            self.assertFalse(controller._saved_session())

    def test_browser_rejects_wrong_profile_before_opening_tab(self):
        controller = BrowserController(self.logger, "unused.exe", str(self.a))
        browser = Mock()
        context = Mock()
        browser.contexts = [context]
        session = browser.new_browser_cdp_session.return_value
        session.send.return_value = {"arguments": [f"--user-data-dir={self.b}"]}
        with patch.object(controller, "_saved_session", return_value="ws://127.0.0.1/fixture"), \
             patch("app.browser.sync_playwright") as playwright, patch("app.browser.time.sleep"):
            playwright.return_value.start.return_value.chromium.connect_over_cdp.return_value = browser
            with self.assertRaisesRegex(RuntimeError, "档案"):
                controller.start()
        context.new_page.assert_not_called()
        self.assertFalse(controller._port_file.exists())

    def test_token_selects_only_current_profile_and_ignores_legacy(self):
        self.cfg.rewards_access_token = "legacy-fake"
        self.cfg.profile_tokens = {profile_key(self.a): "a-only-fake"}
        api = Mock()
        api.discover_access_token.return_value = ""
        controller = Mock(profile_dir=self.b)
        runner = TaskRunner(self.logger, self.cfg, controller, api)
        with patch("app.task_runner.DapiClient") as client:
            self.assertEqual(runner._resolve_token(Mock(), "us"), "")
            client.assert_not_called()
            controller.profile_dir = self.a
            self.assertEqual(runner._resolve_token(Mock(), "us"), "")
            client.assert_not_called()
            runner = TaskRunner(self.logger, self.cfg, controller, api, account_key=profile_key(self.a))
            client.return_value.validate.return_value = True
            self.assertEqual(runner._resolve_token(Mock(), "us"), "a-only-fake")
        file = self.root / "config.json"
        self.cfg.save(file)
        self.assertNotIn("legacy-fake", file.read_text())
        restored = Config.load(file)
        self.assertEqual(restored.profile_tokens, self.cfg.profile_tokens)

    def test_edited_token_is_bound_to_the_displayed_profile(self):
        app = App.__new__(App)
        app.config = self.cfg
        app.active_profile = Mock()
        app.active_profile.get.return_value = "default"
        app._view_profile = profile_path(self.a)
        app.engine = AutomationEngine(self.cfg, self.logger)
        app._view_key = app.engine.verify_account(self.a, AccountIdentity("A"), lambda *_: "account-a")
        app._vars = {"rewards_access_token": Mock()}
        app._vars["rewards_access_token"].get.return_value = "new-fixture"
        app._loaded_profile_token = ""
        with self.assertRaises(ConfigFieldError):
            app._apply_profile_token(replace(self.cfg, profile_dir=str(self.b)))
        candidate = replace(self.cfg)
        app._apply_profile_token(candidate)
        self.assertEqual(candidate.profile_tokens, {app._view_key: "new-fixture"})
        self.assertFalse(self.cfg.profile_tokens)

    def test_old_login_result_never_updates_new_selection(self):
        app = App.__new__(App)
        app.config, app.logger = self.cfg, self.logger
        app.engine = AutomationEngine(self.cfg, self.logger)
        app._view_profile, app._points_by_profile, app._points_checked_at = self.a, {}, {}
        app.account_label, app.points_tile = Mock(), Mock()
        app._submit_browser_job = Mock()
        app._check_login()
        done = app._submit_browser_job.call_args.args[2]
        app._view_profile = self.b
        done(("ok", AccountIdentity("Fixture A"), Mock()), None)
        self.assertEqual(app._points_by_profile, {})
        self.assertEqual(app.config.profile_account_names, {})
        self.assertIn(self.a, app.engine.identity_pending)
        app.account_label.configure.assert_not_called()
        app.points_tile.value.set.assert_not_called()

    def test_shared_state_concurrent_updates_and_failed_replace(self):
        path = self.root / "state.json"
        state = DailyState(self.logger, path)
        with ThreadPoolExecutor(max_workers=3) as executor:
            list(executor.map(state.record_search, [1] * 12))
        self.assertEqual(DailyState(None, path).searches_done(), 12)
        with patch.object(Path, "replace", side_effect=OSError("unavailable")):
            state.record_search()
        self.assertEqual(DailyState(None, path).searches_done(), 12)
        self.assertEqual(list(self.root.iterdir()), [path])

    def test_failed_reset_keeps_the_displayed_and_saved_counts(self):
        engine = AutomationEngine(self.cfg, self.logger)
        engine.state_for_profile(self.b).record_search(4)
        with patch.object(Path, "replace", side_effect=OSError("locked")):
            self.assertFalse(engine.reset_today(self.b))
        self.assertEqual(engine.state_for_profile(self.b).searches_done(), 4)
        reopened = AutomationEngine(self.cfg, self.logger)
        self.assertEqual(reopened.state_for_profile(self.b).searches_done(), 4)
