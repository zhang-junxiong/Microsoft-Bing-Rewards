import json
import tempfile
import tkinter as tk
import unittest
from contextlib import ExitStack
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

from app.accounts import Account
from app.config import Config
from app.engine import AutomationEngine
from app.gui import App
from app.logger import Logger
from app.profiles import AccountIdentity
from app.rewards_api import RewardsSnapshot, TaskListing
from app.state import DailyState


class TestRunSummary(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch("app.engine.DATA_DIR", self.root))
        self.cfg = Config(profile_dir=str(self.root / "A"), enable_tasks=False,
                          search_count=1, gentle_mode=False, word_source="local")
        self.logger = Logger(log_dir=self.root / "logs")
        self.engine = AutomationEngine(self.cfg, self.logger)
        self.account = Account("Fixture A", self.cfg.profile_dir)
        self.controller = stack.enter_context(patch("app.engine.BrowserController")).return_value
        self.controller.check_login.return_value = True, "fixture login"
        self.controller.search.return_value = True, "fixture search"
        self.controller.read_account_identity.return_value = AccountIdentity("Fixture", "fixture@example.test")
        self.engine.identity_callback = lambda directory, prompt: prompt.suggested
        self.api = stack.enter_context(patch("app.engine.RewardsAPI")).return_value
        self.api.get_snapshot.return_value = RewardsSnapshot(120, "cn", [], {})
        self.notify = stack.enter_context(patch("app.engine.send_webhook"))

    def run_account(self, account=None):
        account = account or self.account
        self.engine._run_account(account, self.cfg.debug_port)
        return self.engine.state_for_profile(account.profile_dir).last_run

    def test_finished_balance_and_log_boundaries_survive_restart(self):
        self.logger.info("BEFORE-RUN")
        result = self.run_account()
        self.logger.info("AFTER-RUN")
        self.assertEqual((result.status, result.search_ok, result.final_points),
                         ("已完成", 1, 120))
        self.assertEqual(self.controller.shutdown.call_count, 1)
        with self.logger.file.open("rb") as source:
            source.seek(result.log_start)
            section = source.read(result.log_end - result.log_start).decode("utf-8")
        self.assertIn("Fixture A", section)
        self.assertIn("本次运行结果", section)
        self.assertNotIn("BEFORE-RUN", section)
        self.assertNotIn("AFTER-RUN", section)
        reopened = AutomationEngine(self.cfg, self.logger)
        self.assertEqual(reopened.state_store.last_run, result)

    def test_failed_login_only_updates_the_requested_profile(self):
        first = self.run_account()
        self.controller.check_login.return_value = False, "fixture signed out"
        self.api.reset_mock()
        with patch.object(self.engine.stop_event, "wait", return_value=False):
            second = self.run_account(Account("Fixture B", str(self.root / "B")))
        self.assertEqual(second.status, "失败")
        self.assertIn("登录", second.detail)
        self.assertIsNone(second.final_points)
        self.api.get_snapshot.assert_not_called()
        self.assertEqual(self.engine.state_for_profile(self.account.profile_dir).last_run, first)

    def test_browser_failure_is_recorded_without_claiming_completion(self):
        self.controller.start.side_effect = RuntimeError("fixture failure")
        self.assertEqual(self.run_account().status, "失败")
        self.controller.shutdown.assert_called_once()

    def test_old_visible_setting_does_not_show_gentle_runs_or_wait_for_hidden_login(self):
        self.cfg.gentle_mode = True
        self.cfg.headless = False
        with patch("app.engine.BrowserController") as factory, patch.object(self.engine.stop_event, "wait") as wait:
            factory.return_value.check_login.return_value = False, "fixture signed out"
            result = self.run_account()
        self.assertTrue(factory.call_args.kwargs["headless"])
        wait.assert_not_called()
        self.assertIn("打开奖励页并登录", result.detail)

    def test_background_challenge_releases_browser_for_manual_review(self):
        self.cfg.headless = True

        def require_review(*args, **kwargs):
            self.controller.anomaly_callback("fixture challenge")
            return False, "fixture challenge"

        self.controller.search.side_effect = require_review
        result = self.run_account()
        self.assertEqual(result.status, "失败")
        self.assertIn("官网需要人工处理", result.detail)
        self.controller.shutdown.assert_called_once()
        self.assertFalse(self.engine.pause_event.is_set())

    def test_exception_after_observed_progress_preserves_partial_result(self):
        self.cfg.search_count = 2
        self.controller.search.side_effect = [(True, "ok"), RuntimeError("fixture failure")]
        with patch.object(self.engine.stop_event, "wait", return_value=False):
            result = self.run_account()
        self.assertEqual((result.status, result.search_ok), ("部分完成", 1))

    def test_missing_task_data_is_reported_as_partial(self):
        self.cfg.enable_tasks = True
        self.api.get_snapshot.side_effect = [
            RewardsSnapshot(100, "cn", [], {}), None, RewardsSnapshot(120, "cn", [], {}),
        ]
        result = self.run_account()
        self.assertEqual((result.status, result.search_ok, result.final_points),
                         ("部分完成", 1, 120))
        self.assertIn("任务列表", result.detail)

    def test_earn_timeout_cannot_complete_run_when_daily_search_goal_is_met(self):
        self.cfg.enable_tasks = True
        self.engine.verify_account(self.cfg.profile_dir, self.controller.read_account_identity.return_value,
                                   self.engine.identity_callback)
        self.engine.state_for_profile(self.cfg.profile_dir).record_search(self.cfg.search_count)
        self.api.read_earn_listing.return_value = TaskListing([], "未能打开更多活动页")
        result = self.run_account()
        self.assertEqual(result.status, "部分完成")
        self.assertIn("任务列表", result.detail)
        self.controller.search.assert_not_called()
        self.api.read_earn_listing.return_value = TaskListing([])
        result = self.run_account()
        self.assertEqual((result.status, result.detail), ("已完成", "本次没有待处理项目"))

    def test_stop_preserves_progress_without_final_read_or_completion_notification(self):
        self.cfg.webhook_enabled, self.cfg.webhook_url = True, "https://fixture.invalid"

        def stop_after_search(*args, **kwargs):
            self.engine.stop_event.set()
            return True, "fixture search"

        self.controller.search.side_effect = stop_after_search
        result = self.run_account()
        self.assertEqual((result.status, result.search_ok, result.final_points),
                         ("已停止", 1, None))
        self.assertEqual(self.api.get_snapshot.call_count, 1)
        self.notify.assert_not_called()

    def test_last_run_survives_day_change_and_daily_reset(self):
        result = self.run_account()
        state = self.engine.state_store
        with state.path.open(encoding="utf-8") as stream:
            saved = json.load(stream)
        saved["date"] = str(date.today() - timedelta(days=1))
        state.path.write_text(json.dumps(saved), encoding="utf-8")
        reopened = DailyState(path=state.path)
        self.assertEqual(reopened.searches_done(), 0)
        self.assertEqual(reopened.last_run, result)
        self.assertTrue(reopened.reset())
        self.assertEqual(DailyState(path=state.path).last_run, result)

    def test_malformed_summary_does_not_discard_valid_daily_state(self):
        state = self.engine.state_store
        state.record_search(4)
        data = json.loads(state.path.read_text(encoding="utf-8"))
        data["last_run"] = {"finished_at": "invalid"}
        state.path.write_text(json.dumps(data), encoding="utf-8")
        reopened = DailyState(path=state.path)
        self.assertIsNone(reopened.last_run)
        self.assertEqual(reopened.searches_done(), 4)

    def test_overview_uses_newest_balance_and_links_to_selected_run(self):
        result = self.run_account()
        app = Mock()
        app._view_profile = self.root / "A"
        app.active_profile.get.return_value = "A"
        app._view_store = self.engine.state_store
        app._view_key = self.engine.account_key(app._view_profile)
        app._points_by_profile = {app._view_key: 115}
        app._points_checked_at = {app._view_key: result.finished_at - 1}
        app._last_run_view = None
        App._render_last_run(app)
        app.points_tile.value.set.assert_called_with("120")
        App._open_last_run_log(app)
        app._show_run_log.assert_called_once_with(result.log_file, result.log_start, result.log_end)
        app._points_checked_at[app._view_key] = result.finished_at + 1
        App._render_last_run(app)
        app.points_tile.value.set.assert_called_with("115")
        app._view_profile = self.root / "B"
        app._view_key = self.engine.account_key(app._view_profile)
        app._view_store = self.engine.state_for_profile(app._view_profile)
        app.active_profile.get.return_value = "B"
        App._render_last_run(app)
        app.points_tile.value.set.assert_called_with("—")
        self.assertIsNone(app._displayed_run)
        app.last_run_log.pack_forget.assert_called_once()

    def test_real_window_opens_the_persisted_run_log(self):
        self.logger.info("outside-fixture")
        self.run_account()
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk display unavailable: {exc}")
        root.withdraw()
        self.addCleanup(root.destroy)
        with patch.object(Config, "load", return_value=self.cfg), \
             patch("app.gui.DATA_DIR", self.root), patch("app.gui.Logger", return_value=self.logger):
            app = App(root)
            root.attributes("-alpha", 0)
            root.deiconify()
            root.update()
            self.assertIn("已完成", app.last_run_label.cget("text"))
            self.assertIn("结束余额 120", app.last_run_detail.cget("text"))
            app.last_run_log.invoke()
            self.assertEqual(app._active_panel, "logs")
            text = app.log_text.get("1.0", "end")
            self.assertIn("Fixture A", text)
            self.assertNotIn("outside-fixture", text)
