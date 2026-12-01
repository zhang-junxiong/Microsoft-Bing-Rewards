import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from app.accounts import Account
from app.browser import BrowserController
from app.config import Config
from app.engine import AutomationEngine
from app.gui import App
from app.logger import Logger
from app.profiles import AccountIdentity
from app.rewards_api import RewardsAPI, RewardsSnapshot, RewardsTask
from app.task_runner import TaskRunner


class TestBrowserCleanup(unittest.TestCase):
    def setUp(self):
        self.app = App.__new__(App)
        self.app.logger = Mock()
        self.app._view_profile = Path("fixture")
        self.app._controller = Mock()
        self.app._submit_browser_job = Mock()
        self.controller = self.app._controller.return_value

    def worker(self, start):
        start()
        return self.app._submit_browser_job.call_args.args[1]

    def test_login_checks_release_their_page_on_success_and_failure(self):
        self.controller.check_login.return_value = True, "fixture"
        identity = AccountIdentity("Test Account")
        self.controller.read_account_identity.return_value = identity
        work = self.worker(self.app._check_login)
        with patch("app.gui.RewardsAPI") as api:
            progress = Mock(points=42)
            api.return_value.read_today.return_value = progress
            self.assertEqual(work(), ("fixture", identity, progress))
            api.return_value.read_today.side_effect = RuntimeError("read failure")
            with self.assertRaisesRegex(RuntimeError, "read failure"):
                work()
        self.assertEqual(self.controller.shutdown.call_count, 2)
        self.controller.detach.assert_not_called()

    def test_manual_login_keeps_the_window_even_when_navigation_fails(self):
        work = self.worker(self.app._open_rewards)
        self.assertEqual(work(), "")
        self.controller.detach.assert_called_once()
        self.controller.shutdown.assert_not_called()
        # A blocked rewards page must not close the only place the user can
        # sign in; the caller shows a warning instead.
        self.controller.open_rewards.side_effect = RuntimeError("navigation failed")
        warning = work()
        self.assertIn("navigation failed", warning)
        self.controller.shutdown.assert_not_called()

    def test_failed_launch_terminates_only_spawned_process(self):
        controller = BrowserController(Mock(), browser_path="fixture.exe")
        process = Mock()
        process.poll.return_value = None

        def launch():
            controller._proc = process
            raise RuntimeError("no endpoint")

        with patch.object(controller, "_saved_session", return_value=""), \
                patch.object(controller, "_choose_debug_port"), \
                patch.object(controller, "_launch", side_effect=launch):
            with self.assertRaisesRegex(RuntimeError, "no endpoint"):
                controller.start()
        process.terminate.assert_called_once()
        process.wait.assert_called_once()

    def test_shutdown_on_reattached_session_only_closes_our_own_tab(self):
        controller = BrowserController(Mock(), browser_path="fixture.exe")
        page, browser, driver = Mock(), Mock(), Mock()
        page.is_closed.return_value = False
        controller._page, controller._browser, controller._pw = page, browser, driver
        with patch.object(controller, "_clear_saved_port") as clear:
            controller.shutdown()
        page.close.assert_called_once()
        driver.stop.assert_called_once()
        browser.close.assert_not_called()
        clear.assert_not_called()

    def test_unrelated_new_tab_is_never_treated_as_an_owned_popup(self):
        controller = BrowserController(Mock(), browser_path="fixture.exe")
        source, unrelated, owned = Mock(), Mock(), Mock()
        unrelated.is_closed.return_value = owned.is_closed.return_value = False
        unrelated.opener.return_value = None
        owned.opener.return_value = source
        source.context.pages = [source, unrelated, owned]
        self.assertIs(controller._wait_new_page(source, {source}), owned)
        source.context.pages = [source, unrelated]
        controller.stop_event.set()
        self.assertIsNone(controller._wait_new_page(source, {source}))
        unrelated.close.assert_not_called()


class TestStopAndExit(unittest.TestCase):
    def test_cancelled_snapshot_makes_no_browser_requests(self):
        stop = threading.Event()
        stop.set()
        page = Mock()
        api = RewardsAPI(Mock(), stop)
        self.assertIsNone(api.get_snapshot(page))
        self.assertIsNone(api.get_points(page))
        self.assertEqual(page.mock_calls, [])

    def test_cancel_during_task_dwell_closes_popup_without_another_check(self):
        stop = threading.Event()
        controller, api, page = Mock(), Mock(), Mock()
        popup = controller.click_task.return_value
        popup.wait_for_timeout.side_effect = lambda millis: stop.set()
        task = RewardsTask("id", "fixture", "urlreward", False)
        runner = TaskRunner(Mock(), Config(task_dwell_seconds=120), controller, api,
                            checkpoint=lambda: not stop.is_set(), stop_event=stop)
        runner.interaction.handle = Mock(return_value="dwell")
        result = runner._click_and_verify(page, task)
        self.assertEqual(result.status, "unconfirmed")
        popup.wait_for_timeout.assert_called_once_with(250)
        popup.close.assert_called_once()
        api.task_complete.assert_not_called()

    def test_stopped_search_skips_final_snapshot_and_webhook(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch("app.engine.DATA_DIR", Path(tmp)), \
                patch("app.engine.BrowserController") as browser, \
                patch("app.engine.RewardsAPI") as api, \
                patch("app.engine.WordProvider") as words, \
                patch("app.engine.send_webhook") as notify:
            profile = str(Path(tmp) / "profile")
            cfg = Config(profile_dir=profile, enable_tasks=False, gentle_mode=False,
                         search_count=1, webhook_enabled=True, webhook_url="fixture")
            engine = AutomationEngine(cfg, Logger(log_dir=Path(tmp)))
            controller = browser.return_value
            controller.check_login.return_value = (True, "fixture")
            controller.read_account_identity.return_value = AccountIdentity("fixture", "fixture@example.test")
            engine.identity_callback = lambda directory, prompt: prompt.suggested
            words.return_value.generate.return_value = ["fixture"]
            api.return_value.get_snapshot.return_value = RewardsSnapshot(10, "", [], {})

            def stop_during_search(*args, **kwargs):
                engine.stop_event.set()
                return False, "stopped"

            controller.search.side_effect = stop_during_search
            engine._run_account(Account("fixture", profile), 9222)
            api.return_value.get_snapshot.assert_called_once()
            notify.assert_not_called()
            controller.shutdown.assert_called_once()

    def test_exit_waits_for_both_browser_job_and_account_worker(self):
        app = App.__new__(App)
        app._quitting = False
        app._browser_cancel = threading.Event()
        for name in ("engine", "_daily_reminder", "root", "logger", "_browser_thread",
                     "run_status", "run_detail", "badge", "_show_panel", "start_btn",
                     "stop_btn", "pause_btn", "open_login_btn", "check_login_btn"):
            setattr(app, name, Mock())
        app.palette = {}
        app.engine.is_running.return_value = True
        app._browser_thread.is_alive.return_value = True
        with patch("app.gui.confirm", return_value=True):
            app._quit_app()
        self.assertTrue(app._browser_cancel.is_set())
        app.engine.stop.assert_called_once()
        app.root.destroy.assert_not_called()
        app.engine.is_running.return_value = False
        app._finish_quit()
        app.root.destroy.assert_not_called()
        app._browser_thread.is_alive.return_value = False
        app._finish_quit()
        app.root.destroy.assert_called_once()
