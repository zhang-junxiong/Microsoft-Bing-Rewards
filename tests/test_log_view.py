import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch

from app.log_view import LogBuffer, LogText
from app.logger import DISPLAY_LINE_LIMIT, Logger


class TestLogData(unittest.TestCase):
    def test_physical_line_bound_and_multiline_level_filter(self):
        buffer = LogBuffer(limit=3)
        buffer.extend(["[12:00:00] [INFO] drop", "[12:01:00] [ERROR] Failure\nDETAIL",
                       "[12:02:00] [INFO] done"])
        self.assertEqual((buffer.start, buffer.end), (1, 4))
        self.assertEqual(list(buffer.matching(0, "ERROR", "detail")), [(2, "DETAIL")])
        self.assertFalse(list(buffer.matching(0, "INFO", "drop")))

    def test_gui_queue_is_bounded_while_disk_retains_all_records(self):
        with tempfile.TemporaryDirectory() as tmp:
            logger = Logger(log_dir=Path(tmp))
            for index in range(DISPLAY_LINE_LIMIT + 3):
                logger.info(f"entry-{index}")
            live = logger.drain()
            self.assertEqual(len(live), DISPLAY_LINE_LIMIT)
            self.assertTrue(live[0].endswith("entry-3"))
            self.assertEqual(len(logger.file.read_text(encoding="utf-8").splitlines()),
                             DISPLAY_LINE_LIMIT + 3)
            self.assertEqual(logger.drain(), [])

    def test_saved_log_range_uses_byte_offsets_and_rejects_invalid_or_truncated_ranges(self):
        with tempfile.TemporaryDirectory() as tmp:
            logger = Logger(log_dir=Path(tmp))
            logger.info("之前")
            start = logger.position()
            logger.warn("选中档案\n补充信息")
            end = logger.position()
            logger.info("之后")
            lines = logger.read_range(logger.file.name, start, end)
            self.assertEqual(len(lines), 2)
            self.assertTrue(lines[0].endswith("[WARN] 选中档案"))
            self.assertEqual(lines[1], "补充信息")
            with self.assertRaises(ValueError):
                logger.read_range("../config.json", 0, 1)
            logger.file.write_bytes(b"")
            with self.assertRaises(ValueError):
                logger.read_range(logger.file.name, start, end)


class TestLogReading(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk display unavailable: {exc}")
        self.addCleanup(self.root.destroy)
        self.root.geometry("600x320+30000+30000")
        self.root.update_idletasks()

    def viewer(self):
        widget = LogText(self.root, wrap="none", height=8)
        widget.pack(fill="both", expand=True)
        self.root.update_idletasks()
        return widget

    def test_follow_at_bottom_and_keep_top_record_on_append_and_trim(self):
        widget = self.viewer()
        buffer = LogBuffer(limit=100)
        buffer.extend([f"[12:00:00] [INFO] {i}" for i in range(100)])
        widget.render(buffer, "全部", "")
        self.root.update_idletasks()
        self.assertIsNone(widget.reading_position())
        widget.yview("40.0")
        anchor = widget.reading_position()
        self.assertIsNotNone(anchor)
        buffer.extend(["[12:01:00] [WARN] next", "[12:02:00] [ERROR] e"])
        widget.render(buffer, "全部", "")
        self.root.update_idletasks()
        self.assertEqual(widget.reading_position(), anchor)
        self.assertEqual(len(widget.get("1.0", "end-1c").splitlines()), 100)
        widget.yview_moveto(1.0)
        buffer.extend(["[12:03:00] [INFO] last"])
        widget.render(buffer, "全部", "")
        self.assertIsNone(widget.reading_position())
        self.assertTrue(widget.get("end-1c linestart", "end-1c").endswith("last"))

    def test_filters_combine_and_empty_message_recovers(self):
        widget = self.viewer()
        buffer = LogBuffer()
        widget.render(buffer, "ERROR", "detail")
        buffer.extend(["[12:00:00] [INFO] detail"])
        widget.render(buffer, "ERROR", "detail")
        self.assertIn("筛选", widget.get("1.0", "end-1c"))
        buffer.extend(["[12:00:01] [ERROR] Short\nDeTaIl"])
        widget.render(buffer, "ERROR", "detail")
        self.assertEqual(widget.get("1.0", "end-1c"), "DeTaIl")
        widget.render(buffer, "全部", "")
        self.assertEqual(len(widget.get("1.0", "end-1c").splitlines()), 3)

    def test_theme_rebuild_and_run_log_keep_live_reading_independent(self):
        from app.config import Config
        from app.gui import App

        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            cfg = Config(profile_dir=str(directory / "profile"))
            logger = Logger(log_dir=directory)
            with patch.object(Config, "load", return_value=cfg), patch("app.gui.Logger", return_value=logger), \
                    patch("app.engine.DATA_DIR", directory), patch("app.gui.DATA_DIR", directory), \
                    patch("app.profiles.DATA_DIR", directory):
                app = App(self.root)
                self.root.update_idletasks()
                app._show_panel("logs")
                app._append_log_lines([f"[12:00:00] [INFO] Entry {i}" for i in range(150)])
                app._log_search.set("entry")
                self.root.update_idletasks()
                app.log_text.yview("45.0")
                position = app.log_text.reading_position()
                self.assertIsNotNone(position)
                app._show_panel("about")
                app._append_log_lines(["[12:01:00] [INFO] Entry behind settings"])
                app.config.appearance = "dark"
                app._rebuild_ui()
                self.root.update_idletasks()
                app._show_panel("logs")
                self.assertEqual(app._log_search.get(), "entry")
                self.assertEqual(app.log_text.reading_position(), position)
                start = logger.position()
                logger.warn("entry selected-run")
                end = logger.position()
                app._show_run_log(logger.file.name, start, end)
                app._append_log_lines(["[12:01:00] [INFO] entry live-only"])
                app._refresh_log_if_needed()
                self.assertNotIn("live-only", app.log_text.get("1.0", "end-1c"))
                self.assertIn("selected-run", app.log_text.get("1.0", "end-1c"))
                app._show_live_log()
                self.assertIn("live-only", app.log_text.get("1.0", "end-1c"))
                app._clear_log()
                self.assertTrue(logger.file.exists())
