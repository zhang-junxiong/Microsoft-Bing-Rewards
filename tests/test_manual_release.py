import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import build_manual as manual


class TestManualRelease(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def write(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fixture")

    def test_chrome_runtime_excludes_profiles_and_preferences(self):
        source = self.root / "source"
        version = "123.4.5.6/"
        required = ["chrome.exe", version + "chrome.dll", version + "resources.pak",
                    version + "icudtl.dat", version + "Locales/zh-CN.pak"]
        for name in [*required, "Default/Cookies", "initial_preferences",
                     version + "Sessions/current", version + "Local State"]:
            self.write(source / name)
        full = self.root / "full"
        manual.copy_chrome_runtime(source, full)
        self.assertEqual(sorted(file.relative_to(full).as_posix() for file in full.rglob("*") if file.is_file()),
                         sorted(required))

    def test_archive_verification_rejects_old_automation_and_missing_manual_modules(self):
        manual.verify_modules(manual.EXPECTED)
        for name in ("app.task_runner", "app.rewards_api", "app.browser.child", "main"):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, name):
                manual.verify_modules(manual.EXPECTED | {name})
        with self.assertRaisesRegex(ValueError, "manual_reader"):
            manual.verify_modules({"app.manual_gui"})

    def test_lite_forbids_extra_root_files_and_private_data_in_subfolders(self):
        package = self.root / "lite"
        exe = package / (manual.NAME + ".exe")
        for name in (*manual.ICONS, "_internal/base_library.zip", "_internal/playwright/driver/node.exe",
                     "_internal/playwright/driver/package/cli.js", exe.name):
            self.write(package / name)
        with patch.object(manual, "verify_archive") as archive:
            manual.verify_files(package, lite=True)
            archive.assert_called_once_with(exe)
            cookies = package / "_internal" / "Default" / "Cookies"
            self.write(cookies)
            with self.assertRaisesRegex(ValueError, "用户数据"):
                manual.verify_files(package, lite=True)
            cookies.unlink()
            self.write(package / "chrome" / "chrome.exe")
            with self.assertRaisesRegex(ValueError, "根目录"):
                manual.verify_files(package, lite=True)
