from __future__ import annotations

import json
import tempfile
import unittest
import zipfile
from datetime import date
from pathlib import Path
from unittest.mock import Mock, patch

from app.browser import BrowserController
from app.config import Config
from app.engine import AutomationEngine
from app.gui import App
from app.rewards_api import DapiResult, RewardsAPI, RewardsSnapshot, RewardsTask, TaskListing
from app.sanitize import write_diagnostics
from app.state import DailyState
from app.task_runner import TaskRunner


class TestDiagnosticExport(unittest.TestCase):
    def test_preview_lists_both_files_and_cancel_does_not_create_a_zip(self):
        app = Mock()
        with patch("app.gui.confirm", return_value=False) as confirm, patch(
            "app.gui.write_diagnostics"
        ) as writer:
            App._export_diagnostics(app)
        preview = confirm.call_args.args[3]
        self.assertIn("config.json", preview)
        self.assertIn("logs.txt", preview)
        writer.assert_not_called()

    def test_archive_is_allowlisted_and_replaces_free_text_with_event_categories(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = root / "config.json"
            config.write_text(json.dumps({
                "search_count": 20, "schedule_enabled": True,
                "last_account_name": "PRIVATE-NAME", "rewards_access_token": "PRIVATE-TOKEN",
                "proxy_server": "http://user:PRIVATE-PASSWORD@localhost",
                "webhook_url": "https://example.invalid/PRIVATE-URL",
                "profile_tokens": {"account": "PRIVATE-TOKEN"},
                "log_level": "PRIVATE-TEXT", "search_retries": "PRIVATE-TEXT",
                "browser_path": "PRIVATE-PATH", "future_field": "PRIVATE-TEXT",
            }), encoding="utf-8")
            logs = root / "logs"
            logs.mkdir()
            (logs / "bing-rewards-20261129.log").write_text(
                "[10:12:34] [WARN] Webhook 通知失败：PRIVATE-URL\n"
                "[10:12:35] [INFO] 当前登录账号：PRIVATE-NAME\n"
                "PRIVATE-MULTILINE\n", encoding="utf-8")
            for file in ("snapshot.html", "private.txt", "bing-rewards-PRIVATE-NAME.log"):
                (logs / file).write_text("PRIVATE-FILE", encoding="utf-8")

            output = root / "report.zip"
            write_diagnostics(output, config, logs)
            with zipfile.ZipFile(output) as archive:
                self.assertEqual(set(archive.namelist()), {"config.json", "logs.txt"})
                settings = json.loads(archive.read("config.json"))
                self.assertEqual(set(settings), {"app_version", "search_count", "schedule_enabled"})
                self.assertEqual(settings["search_count"], 20)
                log = archive.read("logs.txt").decode("utf-8")
                self.assertIn("10:12:34 [WARN] Webhook 通知失败", log)
                self.assertIn("10:12:35 [INFO] 其他事件", log)
                self.assertNotIn("PRIVATE", log)

    def test_unreadable_config_content_is_never_exported_verbatim(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = root / "config.json"
            config.write_bytes(b'{"secret": "PRIVATE-RAW"\xff')
            output = root / "report.zip"
            write_diagnostics(output, config, root / "missing-logs")
            with zipfile.ZipFile(output) as archive:
                self.assertEqual(set(json.loads(archive.read("config.json"))), {"app_version"})
                self.assertEqual(archive.read("logs.txt"), b"")


class TestTaskEvidence(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "state.json"
        self.state = DailyState(path=self.path)
        self.task = RewardsTask("offer-1", "共同标题", "urlreward", False, point_max=10)
        self.page = Mock()
        self.api = Mock(spec=RewardsAPI)
        self.api.read_earn_listing.return_value = TaskListing([])
        self.controller = Mock(spec=BrowserController)
        self.config = Config(enable_dapi_claims=False, task_click_delay=0)

    def runner(self):
        runner = TaskRunner(
            Mock(), self.config, self.controller, self.api,
            is_done=self.state.should_skip_task, on_done=self.state.record_task,
            was_attempted=self.state.is_task_attempted, on_attempt=self.state.record_attempt,
        )
        runner.interaction.handle = Mock(return_value="dwell")
        return runner

    def test_balance_gain_during_or_after_attempt_does_not_confirm_it(self):
        self.api.get_points.side_effect = [100, 110]
        self.api.get_snapshot.side_effect = [
            RewardsSnapshot(balance, "cn", [self.task], {}) for balance in (100, 110)
        ]
        self.api.task_complete.return_value = False
        with patch("app.task_runner.time") as clock:
            clock.time.side_effect = [0, 1, 1000]
            outcomes = self.runner().run(self.page)
        self.assertEqual([outcome.status for outcome in outcomes], ["unconfirmed"])
        self.api.task_complete.assert_called_once_with(self.page, self.task)
        self.assertTrue(self.state.is_task_attempted(self.task.key))
        self.assertFalse(DailyState(path=self.path).is_task_done(self.task.key))

    def test_task_specific_completion_is_persisted(self):
        self.api.get_snapshot.return_value = RewardsSnapshot(100, "cn", [self.task], {})
        self.api.task_complete.return_value = True
        outcomes = self.runner().run(self.page)
        self.assertEqual(outcomes[0].status, "confirmed")
        self.assertTrue(DailyState(path=self.path).is_task_done(self.task.key))

    def test_duplicate_receipt_does_not_count_as_new_credit(self):
        dapi = Mock()
        dapi.claim.return_value = DapiResult(10, 110, True, {})
        for task_type in ("urlreward", "msnreadearn"):
            with self.subTest(task_type=task_type):
                self.task.task_type = task_type
                outcome = self.runner()._claim_with_dapi(dapi, self.task)
                self.assertEqual(outcome.status, "skipped")
                self.assertEqual(outcome.points, 0)

    def test_overview_uses_persisted_evidence_during_task_progress(self):
        self.config.profile_dir = str(self.path.parent / "profile")
        with patch("app.engine.DATA_DIR", self.path.parent):
            engine = AutomationEngine(self.config, Mock())
        app = Mock()
        app.engine = engine
        engine.running_profile = app._view_profile = Path(self.config.profile_dir)
        app.config = self.config
        app._view_store = engine.state_store
        app._active_panel = "home"
        app._presented = {}
        app.logger.drain.return_value = []
        app._browser_busy = False
        engine.state = "running"
        engine.state_store.record_attempt("pending")
        engine._on_task_progress(1, 2, "下一项")
        App._render_status(app, running=True)
        app.task_tile.value.set.assert_called_with("0")
        app.task_tile.note.set.assert_called_with("此前已完成 0 项 · 待核实 1 项")
        app.progress.configure.assert_called_with(maximum=2, value=1)
        engine.state_store.record_attempt("verified")
        engine.state_store.record_task("verified")
        App._render_status(app, running=True)
        app.task_tile.value.set.assert_called_with("1")
        app.task_tile.note.set.assert_called_with("此前已完成 0 项 · 待核实 1 项")

    def test_unconfirmed_quest_stays_attempted_across_restart_and_reset(self):
        self.task.task_type = self.task.source = "quest"
        self.api.get_snapshot.return_value = RewardsSnapshot(100, "cn", [], {})
        self.api.read_earn_listing.return_value = TaskListing([self.task])
        self.controller.click_task.return_value = None
        self.assertEqual(self.runner().run(self.page)[0].status, "unconfirmed")
        self.state = DailyState(path=self.path)
        self.assertTrue(self.state.is_task_attempted(self.task.key))
        self.assertFalse(self.state.is_task_done(self.task.key))
        self.assertEqual(self.runner().run(self.page), [])
        self.controller.click_task.assert_called_once()
        self.state.reset()
        self.assertFalse(self.state.is_task_attempted(self.task.key))

    def test_legacy_mixed_results_keep_skip_behavior_without_marking_confirmed(self):
        self.path.write_text(json.dumps({
            "date": date.today().isoformat(), "searches": 4, "tasks": ["legacy"],
        }), encoding="utf-8")
        state = DailyState(path=self.path)
        self.assertEqual(state.searches_done(), 4)
        self.assertTrue(state.should_skip_task("legacy"))
        self.assertTrue(state.is_task_attempted("legacy"))
        self.assertFalse(state.is_task_done("legacy"))
        state.record_search()
        self.assertTrue(DailyState(path=self.path).should_skip_task("legacy"))

    def test_only_an_explicit_completion_for_the_same_identifier_counts(self):
        api = RewardsAPI(Mock())
        self.task.offer_id = api._offer_id_from_href("/task/one")
        card = {"title": self.task.title, "href": "/task/two", "complete": True}
        with patch.object(api, "get_dom_tasks", return_value=[card]):
            self.assertIsNone(api.task_complete(self.page, self.task))
            card.update(href="/task/one", complete=False, disabled=True)
            self.assertFalse(api.task_complete(self.page, self.task))
            card.update(complete=True)
            self.assertTrue(api.task_complete(self.page, self.task))

    def test_quest_progress_requires_matching_page_and_total(self):
        self.task.task_type = self.task.source = "quest"
        self.task.destination = "/earn/quest/one"
        self.task.attributes = {"progress": 1, "total": 5}
        runner = self.runner()
        for page_path, total, confirmed in (
            ("/earn/quest/two", 5, False), ("/earn/quest/one", 6, False),
            ("/earn/quest/one", 5, True),
        ):
            with self.subTest(page=page_path, total=total):
                self.page.url = "https://rewards.bing.com" + page_path
                self.api.quest_progress.return_value = (2, total)
                with patch("app.task_runner.time") as clock:
                    clock.time.side_effect = [0, 1, 1000]
                    self.assertEqual(runner._poll_complete(self.page, self.task) is True, confirmed)

    def test_legacy_browser_entry_does_not_confirm_a_disappearing_card(self):
        controller = Mock(spec=BrowserController)
        controller.logger = Mock()
        controller._check_anomaly.return_value = False
        href = "https://example.invalid/task"
        controller._task_candidates.return_value = [{"key": "task", "href": href}]
        controller.read_points.side_effect = [100, 110]
        with patch.object(RewardsAPI, "get_dom_tasks", return_value=[]):
            success, message = BrowserController.open_task(controller, self.page, {"key": "task"})
        self.assertFalse(success)
        self.assertIn("待核实", message)
