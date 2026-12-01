import json
import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from tkinter import ttk
from unittest.mock import patch

from app.manual_gui import ManualApp, WINDOW_TITLE
from app.manual_models import RewardsTask, TaskListing, TodayProgress
from app.profiles import AccountIdentity
from app.state import TaskRecord


def _controls(parent):
    for widget in parent.winfo_children():
        yield widget
        yield from _controls(widget)


class TestManualHome(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(self.root.destroy)
        self.root.withdraw()
        self.app = ManualApp(self.root, data_dir=self.directory)

    def finish_job(self):
        deadline = time.monotonic() + 5
        while self.app.busy and time.monotonic() < deadline:
            self.root.update()
            time.sleep(0.005)
        self.assertFalse(self.app.busy)

    def read(self, email, balance, name=None, tasks=()):
        observation = TodayProgress(balance, time.time(), TaskListing([]), TaskListing(list(tasks)))
        with patch("app.manual_gui.read_today", return_value=(AccountIdentity("同名", email), observation)), \
                patch.object(self.app, "_choose_account", return_value=name):
            self.app.refresh_btn.invoke()
            self.finish_job()

    def test_home_initializes_without_account_or_browser_writes(self):
        self.root.deiconify()
        self.root.update_idletasks()
        self.assertEqual(self.root.title(), WINDOW_TITLE)
        self.assertTrue(self.app.refresh_btn.winfo_ismapped())
        self.assertEqual(self.app.search_tile.label_widget.cget("text"), "本机搜索次数")
        self.assertEqual(self.app.balance_tile.value.get(), "—")
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_refresh_reconciles_explicit_cards_and_account_switch_keeps_history(self):
        self.read("a@example.test", 20, "A")
        self.app.store.record_search(3)
        now = time.time()
        self.app.store.record_task_result(TaskRecord("a1", "原任务", "pending", "待核实", now, "earn"))
        completed = RewardsTask("a1", "原任务", "activity", True, source="earn")
        self.read("a@example.test", 20, tasks=[completed])
        self.assertEqual(self.app.listing.item("a1", "values")[1], "官网已完成")
        self.read("b@example.test", 8, None)
        self.assertIsNone(self.app.view_key)
        self.assertEqual(self.app.balance_tile.value.get(), "—")
        self.read("b@example.test", 8, "B")
        self.assertEqual(self.app.search_tile.value.get(), "0")
        self.assertEqual(self.app.listing.get_children(), ())
        self.read("a@example.test", 20, "A")
        self.assertEqual(self.app.search_tile.value.get(), "3")
        self.assertEqual(self.app.listing.item("a1", "values")[1], "官网已完成")

    def test_task_source_open_ignores_card_destination(self):
        task = RewardsTask("offer", "活动", "activity", False, source="earn",
                           destination="https://example.test/offer")
        self.read("a@example.test", 10, "A", [task])
        with patch("app.manual_gui.open_official") as opened:
            self.app.source_btn.invoke()
            self.finish_job()
            opened.assert_called_once_with(self.app.profile, "https://rewards.bing.com/earn")

    def test_explicit_record_choice_and_saved_token_protection(self):
        self.read("", 10)
        first = self.app.view_key
        self.assertIsNotNone(first)
        (self.directory / "config.json").write_text(
            json.dumps({"profile_tokens": {first: "fixture"}}), encoding="utf-8")
        self.read("", 10, None)
        self.assertIsNone(self.app.view_key)
        observation = TodayProgress(10, time.time(), TaskListing([]), TaskListing([]))
        with patch("app.manual_gui.read_today", return_value=(AccountIdentity("同名"), observation)), \
                patch.object(self.app, "_choose_account", return_value="手动记录") as choose:
            self.app.choose_btn.invoke()
            self.finish_job()
            choose.assert_called_once()
            self.assertNotEqual(self.app.view_key, first)

    def test_reminder_is_local_and_does_not_refresh_or_open_browser(self):
        config = self.directory / "config.json"
        original = b'{"unrelated": "unchanged"}'
        config.write_bytes(original)
        self.app._edit_reminder()
        controls = list(_controls(self.app.reminder_dialog))
        next(w for w in controls if isinstance(w, ttk.Checkbutton)).invoke()
        entry = next(w for w in controls if isinstance(w, ttk.Entry))
        entry.delete(0, "end")
        entry.insert(0, "12:34")
        next(w for w in controls if isinstance(w, ttk.Button)).invoke()
        self.assertIn("下次每日提醒", self.app.reminder_status.get())
        self.assertEqual(config.read_bytes(), original)
        saved = json.loads((self.directory / "manual-settings.json").read_text())
        self.assertEqual((saved["schedule_hour"], saved["schedule_minute"]), (12, 34))
        with patch("app.manual_gui.messagebox.showinfo") as dialog, patch("app.manual_gui.read_today") as read, \
                patch("app.manual_gui.open_official") as opened:
            self.app.show_reminder()
            dialog.assert_called_once()
            read.assert_not_called()
            opened.assert_not_called()
