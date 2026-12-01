import json
import os
import tempfile
import time
import unittest
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from app.config import Config
from app.engine import AutomationEngine, plan_cycle
from app.logger import prune_logs
from app.profiles import AccountIdentity, ProfileNames, profile_key
from app.rewards_api import RewardsAPI, RewardsSnapshot, RewardsTask, TaskListing
from app.state import DailyState, next_quota_reset, quota_day
from app.task_runner import TaskRunner


class TestQuotaDay(unittest.TestCase):
    def test_beijing_quota_boundary_is_utc_midnight(self):
        self.assertEqual(quota_day(datetime(2026, 11, 30, 15, 0, tzinfo=timezone.utc)),
                         "2026-11-30")
        # 00:00 Beijing is still the same UTC day.
        self.assertEqual(quota_day(datetime(2026, 11, 30, 16, 0, tzinfo=timezone.utc)),
                         "2026-11-30")
        # 08:00 Beijing is the next UTC day.
        self.assertEqual(quota_day(datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)),
                         "2026-12-01")

    def test_next_reset_is_the_following_utc_midnight(self):
        moment = datetime(2026, 11, 30, 15, 0, tzinfo=timezone.utc)
        self.assertEqual(next_quota_reset(moment),
                         datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc))


class TestPlanCycle(unittest.TestCase):
    def test_no_searches_left_keeps_the_interval(self):
        self.assertEqual(plan_cycle(0, 600, 30, 3), (0, 30.0))

    def test_ample_time_keeps_the_base_budget(self):
        per, interval = plan_cycle(12, 600, 30, 3)
        self.assertEqual(per, 3)
        self.assertEqual(interval, 30.0)

    def test_tight_window_increases_the_budget(self):
        per, interval = plan_cycle(20, 60, 30, 3)
        self.assertGreaterEqual(per, 10)
        self.assertLessEqual(per, 10)
        self.assertLessEqual(interval, 30.0)

    def test_late_start_is_capped_and_shortens_the_wait(self):
        per, interval = plan_cycle(50, 20, 30, 3)
        self.assertEqual(per, 10)
        self.assertLessEqual(interval, 10.0)


class TestTaskAttempts(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "state.json"
        self.state = DailyState(path=self.path)

    def test_attempt_counts_persist_and_reset_with_the_day(self):
        self.state.record_attempt("offer")
        self.state.record_attempt("offer")
        self.assertEqual(self.state.task_attempts("offer"), 2)
        reopened = DailyState(path=self.path)
        self.assertEqual(reopened.task_attempts("offer"), 2)
        self.assertTrue(reopened.reset())
        self.assertEqual(DailyState(path=self.path).task_attempts("offer"), 0)

    def test_runner_skips_a_task_after_the_daily_cap(self):
        task = RewardsTask("offer", "活动", "urlreward", False, source="earn")
        api = Mock(spec=RewardsAPI)
        api.get_snapshot.return_value = RewardsSnapshot(100, "", [task], {})
        api.read_earn_listing.return_value = TaskListing([])
        ctrl = Mock()
        runner = TaskRunner(Mock(), Config(enable_dapi_claims=False), ctrl, api,
                            attempts=lambda key: 2)
        self.assertEqual(runner.run(Mock()), [])
        ctrl.click_task.assert_not_called()

    def test_runner_reconciles_the_official_snapshot_before_acting(self):
        task = RewardsTask("offer", "活动", "urlreward", False, source="earn")
        api = Mock(spec=RewardsAPI)
        api.get_snapshot.return_value = RewardsSnapshot(100, "", [task], {})
        api.read_earn_listing.return_value = TaskListing([])
        seen = []

        def reconcile(tasks, checked_at):
            seen.append((list(tasks), checked_at))
            return 1

        ctrl = Mock()
        ctrl.click_task.return_value = None
        runner = TaskRunner(Mock(), Config(enable_dapi_claims=False, task_timeout_seconds=10),
                            ctrl, api, on_snapshot=reconcile)
        runner.run(Mock())
        self.assertEqual(len(seen), 1)
        self.assertEqual([item.key for item in seen[0][0]], ["offer"])


class TestProfileNames(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "profile-names.json"
        self.names = ProfileNames(self.path)

    def test_names_are_display_only_and_persist(self):
        directory = self.root / "browser-profile"
        self.assertTrue(self.names.set(directory, "俊雄 张"))
        self.assertFalse(self.names.set(directory, "俊雄 张"))
        self.assertEqual(ProfileNames(self.path).get(directory), "俊雄 张")
        self.assertEqual(list(json.loads(self.path.read_text(encoding="utf-8"))),
                         [profile_key(directory)])

    def test_legacy_seed_never_overwrites_a_newer_name(self):
        directory = self.root / "browser-profile"
        key = profile_key(directory)
        self.names.set(directory, "新名字")
        self.names.seed({key: "旧名字", "not-a-key": "忽略"})
        self.assertEqual(ProfileNames(self.path).get(directory), "新名字")


class TestEngineDisplayName(unittest.TestCase):
    def test_verified_identity_is_persisted_for_display(self):
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            root = Path(tmp)
            stack.enter_context(patch("app.engine.DATA_DIR", root))
            stack.enter_context(patch("app.profiles.DATA_DIR", root))
            config = Config(profile_dir=str(root / "browser-profile"))
            engine = AutomationEngine(config, Mock())
            profile = root / "browser-profile"
            engine.verify_account(profile, AccountIdentity("俊雄 张"), lambda *_: "记录")
            self.assertEqual(engine.display_name(profile), "俊雄 张")
            saved = json.loads((root / "profile-names.json").read_text(encoding="utf-8"))
            self.assertEqual(saved[profile_key(profile)], "俊雄 张")


class TestSecret(unittest.TestCase):
    def test_tokens_round_trip_without_leaving_plain_text(self):
        from app.secret import PREFIX, protect, unprotect
        value = protect("fixture-token")
        self.assertEqual(unprotect(value), "fixture-token")
        self.assertEqual(unprotect("plain-token"), "plain-token")
        if os.name == "nt":
            self.assertTrue(value.startswith(PREFIX))
            self.assertNotIn("fixture-token", value)


class TestPruneLogs(unittest.TestCase):
    def test_old_logs_and_excess_snapshots_are_removed(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            old = folder / "bing-rewards-20200101.log"
            old.write_text("old", encoding="utf-8")
            os.utime(old, (time.time() - 30 * 86400,) * 2)
            fresh = folder / "bing-rewards-20261130.log"
            fresh.write_text("fresh", encoding="utf-8")
            for index in range(55):
                path = folder / f"snapshot-task-{index:02d}.html"
                path.write_text("x", encoding="utf-8")
                os.utime(path, (time.time() - index * 60,) * 2)
            prune_logs(folder, keep_days=14, snapshot_limit=50)
            self.assertFalse(old.exists())
            self.assertTrue(fresh.exists())
            self.assertEqual(len(list(folder.glob("snapshot-*.html"))), 50)
            self.assertTrue((folder / "snapshot-task-00.html").exists())


if __name__ == "__main__":
    unittest.main()
