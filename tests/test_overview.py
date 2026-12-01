import tempfile
import threading
import tkinter as tk
import unittest
from contextlib import ExitStack
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

from app.config import Config
from app.gui import App
from app.logger import Logger
from app.overview import OverviewReading, official_task_page
from app.profiles import AccountChoice, AccountIdentity
from app.rewards_api import RewardsTask, TaskListing, TodayProgress
from app.state import TaskRecord


def activity(key, title, complete=False):
    return RewardsTask(key, title, "activity", complete, source="earn")


def progress(points, tasks=(), error="", stamp=None):
    stamp = datetime.now().timestamp() if stamp is None else stamp
    return TodayProgress(points, stamp, TaskListing([], "", stamp), TaskListing(list(tasks), error, stamp))


class TestOverviewReading(unittest.TestCase):
    def test_partial_refresh_keeps_last_known_cards_until_source_recovers(self):
        reading = OverviewReading()
        reading.update(progress(0, [activity("a", "先前读取的卡片")]))
        reading.update(progress(None, [activity("b", "新卡")], "加载超时"))
        self.assertIn("上次完整读取", reading.description())
        self.assertIn("积分余额　未读到", reading.description())
        self.assertEqual({row.key: row.status for row in reading.rows([])},
                         {"a": "待刷新", "b": "官网列出"})
        reading.update(progress(0))
        self.assertEqual(reading.rows([]), [])
        self.assertIn("更多活动　已读取 0 项", reading.description())

    def test_previous_day_cards_are_never_reported_as_today(self):
        reading = OverviewReading()
        yesterday = (datetime.now() - timedelta(days=1)).timestamp()
        reading.update(progress(50, [activity("y", "昨天的活动")], stamp=yesterday))
        self.assertEqual(reading.rows([]), [])
        self.assertIn("更多活动　今日尚未刷新", reading.description())
        reading.update(progress(50, error="超时"))
        self.assertEqual(reading.rows([]), [])

    def test_task_source_links_are_fixed_official_pages(self):
        self.assertEqual(official_task_page("quest"), "https://rewards.bing.com/earn")
        self.assertEqual(official_task_page("https://example.test/untrusted"),
                         "https://rewards.bing.com/dashboard")


class TestOverviewWindow(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        directory = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        cfg = Config(profile_dir=str(directory / "profile"))
        for module in ("gui", "engine", "profiles", "accounts"):
            stack.enter_context(patch(f"app.{module}.DATA_DIR", directory))
        stack.enter_context(patch.object(Config, "load", return_value=cfg))
        stack.enter_context(patch("app.gui.Logger", return_value=Logger(log_dir=directory / "logs")))
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        root.withdraw()
        stack.callback(root.destroy)
        self.app = App(root)
        self.app._submit_browser_job = Mock()
        self.account_a = AccountIdentity("同名", "user-a@example.test")
        self.account_b = AccountIdentity("同名", "user-b@example.test")

    def refresh(self, identity, observation, choice):
        self.app.check_login_btn.invoke()
        done = self.app._submit_browser_job.call_args.args[2]
        self.app._choose_account = Mock(return_value=choice)
        done(("已登录", identity, observation), None)

    def test_refresh_review_and_switch_back_in_the_same_window(self):
        app = self.app
        self.assertEqual(app.search_tile.label_widget.cget("text"), "本机搜索次数")
        self.assertEqual(app.search_tile.value.get(), "—")
        self.refresh(self.account_a, progress(100), "A")
        a_key, store = app._view_key, app._view_store
        now = datetime.now().timestamp()
        store.record_search(4)
        store.record_task_result(TaskRecord("read", "阅读", "pending", "尚无完成凭据", now, "earn"))
        store.record_task_result(TaskRecord("claim", "签到", "already_claimed", "今日已领取", now, "daily"))
        app._vars["rewards_access_token"].set("a-fixture")
        app.details_btn.invoke()
        self.assertEqual(app.task_list.item("read", "values")[1], "待核实")
        self.assertIn("尚无完成凭据", app.task_reason.cget("text"))
        self.assertEqual(app.task_list.item("claim", "values")[1], "此前已领取")
        app.task_list.selection_set("claim")
        app._open_pending_details()
        self.assertEqual(app.task_list.selection(), ("read",))
        self.refresh(self.account_a, progress(None, [activity("read", "阅读", True)], "部分活动加载失败"), None)
        app._choose_account.assert_not_called()
        self.assertEqual(app.task_list.item("read", "values")[1], "官网已完成")
        self.assertIn("待核实 0 项", app.task_tile.note.get())
        self.assertIn("部分活动加载失败", app.source_status.cget("text"))
        self.assertEqual(app.points_tile.value.get(), "100")
        self.assertEqual(app.search_tile.value.get(), "4 / 20")
        self.refresh(self.account_b, progress(8), None)
        self.assertIsNone(app._view_key)
        self.assertEqual(app.task_list.get_children(), ())
        self.assertEqual(app._vars["rewards_access_token"].get(), "")
        self.refresh(self.account_b, progress(8), "B")
        self.assertNotEqual(app._view_key, a_key)
        self.assertEqual(app.points_tile.value.get(), "8")
        self.assertEqual(app.search_tile.value.get(), "0 / 20")
        self.assertEqual(app.task_list.get_children(), ())
        self.refresh(self.account_a, progress(100), "A")
        self.assertEqual(app._view_key, a_key)
        self.assertEqual(app._vars["rewards_access_token"].get(), "a-fixture")
        self.assertEqual(app.search_tile.value.get(), "4 / 20")
        self.assertEqual(app.task_list.item("claim", "values")[1], "此前已领取")

    def test_signed_out_refresh_skips_reward_pages_and_clears_view(self):
        app = self.app
        self.refresh(self.account_a, progress(100), "A")
        app._check_login()
        _, work, done = app._submit_browser_job.call_args.args
        controller = Mock()
        controller.check_login.return_value = False, "请登录"
        with patch.object(app, "_controller", return_value=controller) as select, patch("app.gui.RewardsAPI") as api:
            result = work()
            api.assert_not_called()
        select.assert_called_once_with(app._view_profile, headless=True)
        controller.start.assert_called_once_with(read_only=True)
        controller.shutdown.assert_called_once()
        with patch("app.gui.info"):
            done(result, None)
        self.assertIsNone(app._view_key)
        self.assertEqual(app.points_tile.value.get(), "—")

    def test_changing_login_during_refresh_discards_mixed_observation(self):
        app = self.app
        self.refresh(self.account_a, progress(100), "A")
        app._check_login()
        _, work, done = app._submit_browser_job.call_args.args
        controller = Mock()
        controller.check_login.return_value = True, "已登录"
        controller.read_account_identity.side_effect = [self.account_a, self.account_b]
        with patch.object(app, "_controller", return_value=controller), patch("app.gui.RewardsAPI") as api:
            api.return_value.read_today.return_value = progress(999)
            with self.assertRaisesRegex(ValueError, "账号已改变") as error:
                work()
        controller.shutdown.assert_called_once()
        with patch("app.gui.info"):
            done(None, error.exception)
        self.assertIsNone(app._view_key)
        self.assertNotIn(999, app._points_by_profile.values())

    def test_task_review_button_opens_only_the_source_page_in_selected_profile(self):
        app = self.app
        task = activity("offer", "活动")
        task.destination = "https://example.test/offer"
        self.refresh(self.account_a, progress(50, [task]), "A")
        app.details_btn.invoke()
        app.official_btn.invoke()
        _, work, _ = app._submit_browser_job.call_args.args
        controller = Mock()
        with patch.object(app, "_controller", return_value=controller) as select:
            work()
        select.assert_called_once_with(app._view_profile, headless=False)
        controller.start.return_value.goto.assert_called_once_with(
            "https://rewards.bing.com/earn", wait_until="domcontentloaded", timeout=30000)
        controller.detach.assert_called_once()

    def test_engine_identity_dialog_is_answered_by_the_ui_thread(self):
        app = self.app
        prompt = AccountChoice(self.account_a, "", (), "A", False)
        main_thread = threading.get_ident()

        def choose(directory, received):
            self.assertEqual(threading.get_ident(), main_thread)
            self.assertEqual((directory, received), (app._view_profile, prompt))
            return "A"

        results = []
        queued = threading.Event()
        enqueue = app._identity_requests.put

        def put(request):
            enqueue(request)
            queued.set()

        def ask():
            results.append(app.engine.identity_callback(app._view_profile, prompt))

        with patch.object(app._identity_requests, "put", side_effect=put), patch.object(app, "_choose_account", side_effect=choose):
            worker = threading.Thread(target=ask)
            worker.start()
            try:
                self.assertTrue(queued.wait(1))
                with patch.object(app.root, "focus_displayof", return_value=None):
                    app._drain_identity_requests()
                    app._choose_account.assert_not_called()
                with patch.object(app.root, "focus_displayof", return_value=app.root):
                    app._drain_identity_requests()
                worker.join(2)
            finally:
                app.engine.stop_event.set()
                worker.join(2)
        self.assertEqual(results, ["A"])
