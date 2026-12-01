import json
import tempfile
import time
import unittest
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from app.accounts import Account
from app.config import Config
from app.engine import AutomationEngine
from app.logger import Logger
from app.profiles import AccountIdentity
from app.rewards_api import DapiResult, RewardsAPI, RewardsSnapshot, RewardsTask, TaskListing
from app.state import DailyState, RunSummary, TaskRecord
from app.task_runner import TaskRunner


class TestTaskRecords(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.path = self.folder / "state.json"
        self.state = DailyState(path=self.path)
        self.task = RewardsTask("offer", "每日活动", "urlreward", False, source="earn")
        self.config = Config(
            profile_dir=str(self.folder / "profile"), search_count=1,
            enable_dapi_claims=False, task_click_delay=0, gentle_mode=False,
        )

    def test_stop_after_attempt_records_title_and_reason_before_any_receipt(self):
        api = Mock(spec=RewardsAPI)
        api.get_snapshot.return_value = RewardsSnapshot(100, "", [self.task], {})
        api.read_earn_listing.return_value = TaskListing([])
        ctrl = Mock()

        def interrupt_task(current, total, label):
            if label == self.task.title:
                raise RuntimeError("fixture interruption")

        runner = TaskRunner(Mock(), self.config, ctrl, api, on_record=self.state.record_task_result,
                            on_progress=interrupt_task)
        with self.assertRaisesRegex(RuntimeError, "interruption"):
            runner.run(Mock())
        row, = DailyState(path=self.path).task_records()
        self.assertEqual((row.title, row.source, row.status), ("每日活动", "earn", "pending"))
        self.assertIn("尚未收到", row.reason)
        self.assertGreater(row.checked_at, 0)
        ctrl.click_task.assert_not_called()

    def test_final_pending_reason_survives_restart_then_confirmation_replaces_it(self):
        api = Mock(spec=RewardsAPI)
        api.get_snapshot.return_value = RewardsSnapshot(100, "", [self.task], {})
        api.read_earn_listing.return_value = TaskListing([])
        ctrl = Mock()
        ctrl.click_task.return_value = None
        runner = TaskRunner(Mock(), self.config, ctrl, api, on_record=self.state.record_task_result)
        runner.run(Mock())
        row, = DailyState(path=self.path).task_records()
        self.assertIn("未捕获", row.reason)
        self.state.record_task_result(replace(row, status="confirmed", reason="该任务已显示完成"))
        self.state.record_task_result(row)
        self.assertEqual(DailyState(path=self.path).task_breakdown(), (1, 0, 0))

    def test_reconcile_only_current_explicit_matching_cards_and_survives_restart(self):
        now = time.time()
        row = TaskRecord(self.task.key, self.task.title, "pending", "未见完成标记", now, "earn")
        self.state.record_task_result(row)
        done = replace(self.task, complete=True)
        self.assertEqual(self.state.reconcile_completed([done], now - 86400), 0)
        self.assertEqual(self.state.reconcile_completed([done], now - 1), 0)
        self.assertEqual(self.state.reconcile_completed([], now), 0)
        self.assertEqual(self.state.reconcile_completed([
            self.task, replace(done, offer_id="different"), replace(done, offer_id="")
        ], now), 0)
        self.assertEqual(self.state.reconcile_completed([done, done], now), 1)
        self.assertEqual(self.state.reconcile_completed([done], now), 0)
        reopened = DailyState(path=self.path)
        self.assertEqual(reopened.task_breakdown(), (0, 1, 0))
        item, = reopened.task_records()
        self.assertEqual((item.status, item.source, item.checked_at), ("official_complete", "earn", now))
        self.assertIn("未提供到账", item.reason)
        self.assertIsNone(reopened.last_run)

    def test_legacy_pending_keeps_unknown_time_until_confirmed_on_official_card(self):
        self.path.write_text(json.dumps({"date": date.today().isoformat(), "tasks": ["offer"]}),
                             encoding="utf-8")
        state = DailyState(path=self.path)
        row, = state.task_records()
        self.assertEqual((row.key, row.status, row.checked_at), ("offer", "pending", None))
        self.assertEqual(state.reconcile_completed([replace(self.task, complete=True)], time.time()), 1)
        reopened = DailyState(path=self.path)
        self.assertEqual(reopened.task_records()[0].title, self.task.title)
        self.assertEqual(reopened.task_breakdown(), (0, 1, 0))
        self.assertTrue(reopened.reset())
        self.assertEqual(DailyState(path=self.path).task_records(), [])

    def test_idle_counts_reuse_cache_and_midnight_expires_records_and_revision(self):
        self.state.record_task_result(TaskRecord("yesterday", "昨天的任务", "confirmed", "完成", time.time()))
        previous = self.state.revision()
        with patch.object(self.state, "task_counts", wraps=self.state.task_counts) as count:
            self.assertEqual(self.state.task_breakdown(), (1, 0, 0))
            self.assertEqual(self.state.task_breakdown(), (1, 0, 0))
            count.assert_called_once()
        tomorrow = datetime.now(timezone.utc) + timedelta(days=1)
        with patch("app.state._utc_now", return_value=tomorrow):
            self.assertGreater(self.state.revision(), previous)
            self.assertEqual(self.state.task_breakdown(), (0, 0, 0))
            self.assertEqual(DailyState(path=self.path).task_records(), [])

    def test_claim_receipt_is_resolved_while_zero_points_still_needs_evidence(self):
        runner = TaskRunner(Mock(), self.config, Mock(), Mock(), on_record=self.state.record_task_result)
        client = Mock()
        for task_type in ("urlreward", "msnreadearn"):
            task = replace(self.task, offer_id=task_type, task_type=task_type)
            client.claim.return_value = DapiResult(0, 100, True, {})
            runner._report(runner._claim_with_dapi(client, task))
        unknown = replace(self.task, offer_id="no-receipt", task_type="msnreadearn")
        client.claim.return_value = DapiResult(0, 100, False, {})
        runner._report(runner._claim_with_dapi(client, unknown))
        reopened = DailyState(path=self.path)
        self.assertEqual(reopened.task_breakdown(), (0, 2, 1))
        by_key = {item.key: item for item in reopened.task_records()}
        self.assertEqual(by_key["urlreward"].reason, "今日已领取")
        self.assertTrue(reopened.should_skip_task("urlreward"))
        self.assertFalse(reopened.should_skip_task("no-receipt"))

    def test_duplicate_only_run_is_complete_without_new_credit(self):
        self.config.enable_dapi_claims = True
        with (patch("app.engine.DATA_DIR", self.folder), patch("app.engine.BrowserController") as browser,
              patch("app.engine.RewardsAPI") as api, patch("app.task_runner.DapiClient") as client,
              patch.object(TaskRunner, "_resolve_token", return_value="fixture")):
            engine = AutomationEngine(self.config, Logger(log_dir=self.folder / "logs"))
            identity = AccountIdentity("测试", "fixture@example.invalid")
            engine.identity_callback = lambda profile, choice: "测试记录"
            engine.verify_account(self.config.profile_dir, identity, engine.identity_callback)
            engine.state_for_profile(self.config.profile_dir).record_search()
            browser.return_value.check_login.return_value = (True, "fixture")
            browser.return_value.read_account_identity.return_value = identity
            api.return_value.get_snapshot.return_value = RewardsSnapshot(100, "", [self.task], {})
            api.return_value.read_earn_listing.return_value = TaskListing([])
            client.return_value.app_check_in.return_value = None
            client.return_value.claim.return_value = DapiResult(0, 100, True, {})
            engine._run_account(Account("fixture", self.config.profile_dir), self.config.debug_port)
            state = DailyState(path=engine.state_store.path)
        summary = state.last_run
        self.assertEqual((summary.status, summary.task_confirmed, summary.task_attempted,
                          summary.task_already_claimed), ("已完成", 0, 1, 1))
        self.assertEqual(state.task_breakdown(), (0, 1, 0))
        self.assertEqual(state.task_records()[0].status, "already_claimed")
        legacy = json.loads(state.path.read_text(encoding="utf-8"))["last_run"]
        legacy.pop("task_already_claimed")
        self.assertEqual(RunSummary.from_record(legacy).task_already_claimed, 0)
