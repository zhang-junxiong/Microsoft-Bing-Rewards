import json
import tempfile
import tkinter as tk
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock, patch

from app.config import Config, ConfigFieldError
from app.gui import App
from app.logger import Logger
from app.profiles import AccountIdentity


class Field:
    def __init__(self, value):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


class TestSettings(unittest.TestCase):
    def setUp(self):
        self.app = App.__new__(App)
        self.app.config = Config()
        self.app.engine = Mock(config=self.app.config)
        self.app.engine.is_running.return_value = False
        self.app.engine.start.return_value = True
        self.app._browser_busy = False
        self.app._invalid_field = None
        self.app.active_profile = Field("default")
        self.app.appearance_var = Field("dark")
        self.app._vars = {
            key: Field(getattr(self.app.config, key)) for key in (
                "browser_path", "profile_dir", "account_profiles", "accounts_file",
                "debug_port", "search_count", "min_delay", "task_click_delay",
            )
        }
        self.app._show_form_error = Mock()
        self.app._show_panel = Mock()
        self.app._display_profile = Mock()
        self.app._refresh_profiles = Mock()
        self.app._setup_schedule = Mock()
        self.app._apply_profile_token = Mock()
        self.app.save_status = Mock()
        self.app.palette = {"danger": "red", "success": "green"}

    def test_invalid_late_field_never_starts_or_partially_applies(self):
        self.app._vars["debug_port"].set("9100")
        self.app._vars["search_count"].set("BAD")
        self.app._on_start()
        self.app.engine.start.assert_not_called()
        self.assertEqual(self.app._show_form_error.call_args.args[0].field, "search_count")
        self.assertEqual(self.app.config.debug_port, 9222)
        self.assertIs(self.app.engine.config, self.app.config)

    def test_range_and_nonfinite_errors_target_the_field(self):
        for key, value in (("search_count", "0"), ("min_delay", "nan"),
                           ("task_click_delay", "inf")):
            with self.subTest(key=key):
                previous = self.app._vars[key].get()
                self.app._vars[key].set(value)
                with self.assertRaises(ConfigFieldError) as raised:
                    self.app._config_from_form()
                self.assertEqual(raised.exception.field, key)
                self.app._vars[key].set(previous)

    def test_save_failure_preserves_active_config_and_schedule(self):
        self.app._vars["search_count"].set("11")
        with patch.object(Config, "save", side_effect=OSError("disk full")):
            self.assertFalse(self.app._save_config())
        self.assertEqual(self.app.config.search_count, 20)
        self.assertIs(self.app.engine.config, self.app.config)
        self.app._setup_schedule.assert_not_called()

    def test_valid_start_uses_draft_without_persisting_other_settings(self):
        self.app._vars["search_count"].set("11")
        with patch.object(Config, "save") as save:
            self.app._on_start()
        save.assert_not_called()
        self.app.engine.start.assert_called_once()
        self.assertEqual(self.app.engine.config.search_count, 11)
        self.assertEqual(self.app.config.search_count, 20)

    def test_save_while_running_keeps_current_run_config(self):
        active = self.app.engine.config
        self.app.engine.is_running.return_value = True
        self.app._vars["search_count"].set("11")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            with patch("app.gui.CONFIG_PATH", path):
                self.assertTrue(self.app._save_config())
            self.assertEqual(Config.load(path).search_count, 11)
        self.assertIs(self.app.engine.config, active)
        self.assertEqual(active.search_count, 20)
        self.app._setup_schedule.assert_called_once()

    def test_appearance_only_persists_theme_even_with_invalid_draft(self):
        self.app._vars["search_count"].set("invalid draft")
        self.app._rebuild_ui = Mock()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            with patch("app.gui.CONFIG_PATH", path):
                self.app._on_appearance_change()
            saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual((saved["appearance"], saved["search_count"]), ("dark", 20))
        self.assertEqual(self.app._vars["search_count"].get(), "invalid draft")

    def test_failed_file_replace_preserves_previous_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            Config(search_count=15).save(path)
            with patch.object(Path, "replace", side_effect=OSError("locked")):
                with self.assertRaises(OSError):
                    Config(search_count=30).save(path)
            self.assertEqual(Config.load(path).search_count, 15)
            self.assertEqual(list(path.parent.iterdir()), [path])


class TestSettingsWindow(unittest.TestCase):
    def test_form_theme_and_profile_switch_use_separate_drafts(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk display unavailable: {exc}")
        root.withdraw()
        self.addCleanup(root.destroy)
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as patches:
            directory = Path(tmp)
            cfg = Config(profile_dir=str(directory / "primary"), account_profiles="default,second")
            path = directory / "settings.json"
            patches.enter_context(patch.object(Config, "load", return_value=cfg))
            patches.enter_context(patch("app.gui.CONFIG_PATH", path))
            for module in ("app.gui", "app.profiles", "app.engine"):
                patches.enter_context(patch(f"{module}.DATA_DIR", directory))
            patches.enter_context(patch("app.gui.Logger", return_value=Logger(log_dir=directory)))
            window = App(root)
            window.active_profile.set("second")
            second_key = window.engine.verify_account(
                window._selected_profile_dir(), AccountIdentity("Second", "second@example.test"),
                lambda directory, prompt: "second record",
            )
            window._on_profile_selected()
            window._vars["rewards_access_token"].set("local-test-draft")
            window._vars["search_count"].set("oops")
            with patch.object(window.engine, "start") as start:
                window._on_start()
                start.assert_not_called()
            self.assertEqual(window._active_panel, "config")
            self.assertEqual(window._invalid_field, "search_count")
            self.assertEqual(window._field_controls["search_count"][2].cget("text"), "请输入整数")
            window.appearance_var.set("dark")
            window._on_appearance_change()
            self.assertEqual(window._selected_profile_dir(), str(directory / "profiles" / "second"))
            self.assertEqual(window._vars["search_count"].get(), "oops")
            self.assertEqual(window._vars["rewards_access_token"].get(), "local-test-draft")
            self.assertNotIn("local-test-draft", path.read_text(encoding="utf-8"))
            window._vars["search_count"].set("13")
            self.assertTrue(window._save_config())
            self.assertEqual(window.config.profile_tokens[second_key], "local-test-draft")
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["search_count"], 13)
            window.active_profile.set("default")
            window._on_profile_selected()
            self.assertEqual(window._vars["rewards_access_token"].get(), "")
            temporary_profile = directory / "one-run-profile"
            temporary_key = window.engine.verify_account(
                temporary_profile, AccountIdentity("Temporary", "temporary@example.test"),
                lambda directory, prompt: "temporary record",
            )
            window._vars["profile_dir"].set(str(temporary_profile))
            with patch.object(window.engine, "start", return_value=True):
                window._on_start()
            window._vars["rewards_access_token"].set("one-run-draft")
            window.appearance_var.set("light")
            window._on_appearance_change()
            self.assertEqual(window._view_profile, temporary_profile)
            self.assertTrue(window._save_config())
            self.assertEqual(window.config.profile_tokens[temporary_key], "one-run-draft")
            self.assertNotIn(window.engine.account_key(cfg.profile_dir), window.config.profile_tokens)
