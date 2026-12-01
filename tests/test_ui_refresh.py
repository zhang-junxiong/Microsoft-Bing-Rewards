import unittest
from unittest.mock import Mock

from app.gui import App


class TestRefresh(unittest.TestCase):
    def test_hidden_window_services_jobs_without_painting(self):
        app = Mock()
        app._quitting = False
        app.root.winfo_ismapped.return_value = 0
        app.logger.drain.return_value = ["fixture"]
        App._poll(app)
        app._receive_schedule_reminder.assert_called_once()
        app._drain_jobs.assert_called_once()
        app._append_log_lines.assert_called_once_with(["fixture"])
        app._render_status.assert_not_called()
        app._render_last_run.assert_not_called()
        app._refresh_log_if_needed.assert_not_called()
        app.root.after.assert_called_once_with(1000, app._poll)

    def test_unchanged_home_skips_rewriting_controls(self):
        app = Mock()
        app._active_panel = "home"
        app._presented = {}
        app._browser_busy = app._needs_attention = False
        app._view_store.searches_done.return_value = 5
        app._view_store.task_breakdown.return_value = (1, 0, 1)
        app.engine.state, app.engine.phase = "idle", ""
        app.engine.current, app.engine.total = 0, 0
        app.config.search_count = 20
        App._render_status(app, False)
        App._render_status(app, False)
        app.footer_status.configure.assert_called_once()
        app.search_tile.value.set.assert_called_once_with("5 / 20")
        app.start_btn.set_enabled.assert_called_once_with(True)
        app.progress.configure.assert_called_once()
        app._view_store.searches_done.return_value = 6
        App._render_status(app, False)
        app.search_tile.value.set.assert_called_with("6 / 20")
        app.progress.configure.assert_called_once()

    def test_restore_reschedules_immediately_only_for_the_root(self):
        app, event = Mock(), Mock()
        app._poll_after = "scheduled"
        App._on_window_map(app, event)
        app.root.after_cancel.assert_not_called()
        event.widget = app.root
        App._on_window_map(app, event)
        app.root.after_cancel.assert_called_once_with("scheduled")
        app.root.after_idle.assert_called_once_with(app._poll)
