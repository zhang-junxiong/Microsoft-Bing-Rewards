from __future__ import annotations

import io
import sys
import unittest
import uuid
from contextlib import redirect_stdout
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch

import main
from app.config import Config
from app.scheduling import DailyReminder
from tools import install_schedule


class FakeTimer:
    def __init__(self, now: datetime) -> None:
        self.now = now
        self.queued = {}
        self.sequence = 0

    def after(self, delay_ms, callback):
        self.sequence += 1
        key = f"after-{self.sequence}"
        self.queued[key] = self.now + timedelta(milliseconds=delay_ms), callback
        return key

    def after_cancel(self, key):
        del self.queued[key]

    def fire_next(self):
        (key,) = self.queued
        self.now, callback = self.queued.pop(key)
        callback()


class TestDailyReminder(unittest.TestCase):
    def setUp(self):
        self.root = FakeTimer(datetime(2026, 11, 29, 8))
        self.due = Mock()
        self.changes = []
        self.reminder = DailyReminder(
            self.root, self.due, self.changes.append,
            clock=lambda: self.root.now, randint=lambda low, high: low,
        )

    def test_recurs_each_calendar_day(self):
        self.reminder.configure(True, 9, 15, 0)
        self.assertEqual(self.changes[-1], datetime(2026, 11, 29, 9, 15))
        self.root.fire_next()
        self.assertEqual(self.changes[-1], datetime(2026, 11, 30, 9, 15))
        self.root.fire_next()
        self.assertEqual(self.changes[-1], datetime(2026, 12, 1, 9, 15))
        self.assertEqual(self.due.call_count, 2)

    def test_save_replaces_changed_timer_and_disable_cancels(self):
        self.reminder.configure(True, 9, 0, 30)
        old_timer = dict(self.root.queued)
        self.reminder.configure(True, 9, 0, 30)
        self.assertEqual(self.root.queued, old_timer)
        self.reminder.configure(True, 10, 45, 0)
        self.assertTrue(old_timer.keys().isdisjoint(self.root.queued))
        self.assertEqual(len(self.root.queued), 1)
        self.assertEqual(self.changes[-1], datetime(2026, 11, 29, 10, 45))
        self.reminder.configure(False, 10, 45, 0)
        self.assertFalse(self.root.queued)
        self.assertIsNone(self.changes[-1])
        self.due.assert_not_called()
        self.reminder.configure(True, 10, 45, 0)
        self.assertEqual(len(self.root.queued), 1)

    def test_negative_jitter_crossing_midnight_does_not_repeat_a_nominal_day(self):
        self.root.now = datetime(2026, 11, 29, 22)
        self.reminder.configure(True, 0, 10, 30)
        self.assertEqual(self.changes[-1], datetime(2026, 11, 29, 23, 40))
        self.root.fire_next()
        self.assertEqual(self.changes[-1], datetime(2026, 11, 30, 23, 40))


class TestWindowsReminder(unittest.TestCase):
    def test_registration_reads_gui_config_and_creates_a_reminder_command(self):
        cfg = Config(schedule_hour=17, schedule_minute=42)
        with patch.object(Config, "load", return_value=cfg) as load, \
                patch.object(install_schedule.subprocess, "run") as run, \
                patch.object(sys, "argv", ["install_schedule.py"]), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(install_schedule.main(), 0)
        load.assert_called_once_with()
        args = run.call_args.args[0]
        self.assertIn("/IT", args)
        self.assertEqual(args[args.index("/ST") + 1], "17:42")
        command = args[args.index("/TR") + 1]
        self.assertIn(str(install_schedule.ROOT / "main.py"), command)
        self.assertTrue(command.endswith(" --remind"))

    def test_reminder_and_legacy_auto_open_gui_in_reminder_mode(self):
        for flag in ("--remind", "--auto"):
            with self.subTest(flag=flag):
                app = Mock()
                with patch.object(main, "_ReminderSignal") as signal, \
                        patch("app.config.migrate_legacy_data"), \
                        patch.object(main, "_acquire_single_instance", return_value=False), \
                        patch.dict(sys.modules, {"app.gui": SimpleNamespace(App=app)}), \
                        patch.object(sys, "argv", ["main.py", flag]):
                    main.main()
                app.assert_called_once_with(remind=True, reminder_pending=signal.return_value.consume)
                app.return_value.run.assert_called_once_with()

    def test_running_instance_gets_a_reminder_without_starting_a_second_engine(self):
        for flag in ("--remind", "--auto"):
            with self.subTest(flag=flag):
                app = Mock()
                with patch.object(main, "_ReminderSignal") as signal, \
                        patch("app.config.migrate_legacy_data") as migrate, \
                        patch.object(main, "_acquire_single_instance", return_value=True), \
                        patch.dict(sys.modules, {"app.gui": SimpleNamespace(App=app)}), \
                        patch.object(sys, "argv", ["main.py", flag]), \
                        patch("tkinter.Tk"), patch("tkinter.messagebox.showinfo") as show:
                    main.main()
                signal.return_value.send_to_owner.assert_called_once_with()
                signal.return_value.close.assert_called_once_with()
                show.assert_not_called()
                migrate.assert_not_called()
                app.assert_not_called()

    @unittest.skipUnless(sys.platform == "win32", "Windows named events")
    def test_signal_survives_startup_and_coalesces_until_owner_receives(self):
        name = rf"Local\BingRewardsDesktop_Test_{uuid.uuid4().hex}"
        owner = main._ReminderSignal(name)
        caller = main._ReminderSignal(name)
        self.addCleanup(owner.close)
        self.addCleanup(caller.close)
        self.assertTrue(caller.send_to_owner())
        self.assertTrue(caller.send_to_owner())
        self.assertTrue(owner.consume())
        self.assertFalse(owner.consume())
        owner.close()
        self.assertFalse(caller.send_to_owner())

    def test_existing_window_handles_duplicates_by_opening_overview_once(self):
        from app.gui import App

        app = App.__new__(App)
        app.root = Mock()
        app.palette = {}
        app._reminder_pending = Mock(return_value=True)
        app._reminder_queued = app._reminder_open = False
        app._show_panel = Mock()
        app._on_start = Mock()
        app.engine = Mock()
        app._receive_schedule_reminder()
        app._receive_schedule_reminder()
        app.root.after_idle.assert_called_once()
        show = app.root.after_idle.call_args.args[0]
        with patch("app.gui.info", side_effect=lambda *args: app._receive_schedule_reminder()) as notice:
            show()
        app.root.after_idle.assert_called_once()
        app.root.deiconify.assert_called_once_with()
        app._show_panel.assert_called_once_with("home")
        notice.assert_called_once()
        app._on_start.assert_not_called()
        app.engine.start.assert_not_called()
