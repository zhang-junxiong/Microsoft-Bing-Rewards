import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.browser import preferred_chrome
from tools import build_release as release


class TestRelease(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "source"
        self.package = self.root / "bundle"
        for item in release.ASSETS:
            self.write(self.source / item, "{}")
        for item in (release.NAME + ".exe", "_internal/base_library.zip",
                     "_internal/playwright/driver/node.exe", "_internal/playwright/driver/package/cli.js"):
            self.write(self.package / item)

    @staticmethod
    def write(path, text="fixture"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def test_full_build_fails_if_only_chrome_launcher_exists(self):
        self.write(self.source / "chrome/chrome.exe")
        with self.assertRaisesRegex(ValueError, "Chrome"):
            release.stage_resources(self.source, self.package, lite=False)

    def test_full_build_has_runtime_and_icons(self):
        for file in ("chrome.exe", "123/chrome.dll", "123/resources.pak", "123/icudtl.dat",
                     "123/Locales/zh-CN.pak"):
            self.write(self.source / "chrome" / file)
        release.stage_resources(self.source, self.package, lite=False)
        (self.package / "app.ico").unlink()
        with self.assertRaisesRegex(ValueError, "app.ico"):
            release.verify_files(self.package, lite=False)

    def test_lite_excludes_chrome_and_rejects_an_incomplete_driver(self):
        release.stage_resources(self.source, self.package, lite=True)
        self.assertFalse((self.package / "chrome").exists())
        (self.package / "_internal/playwright/driver/node.exe").write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "node.exe"):
            release.verify_files(self.package, lite=True)

    def test_publish_restores_previous_packages_if_second_install_fails(self):
        dist = self.root / "dist"
        stage = self.root / "stage"
        packages = [stage / release.NAME, stage / (release.NAME + "-Lite")]
        for folder in packages:
            self.write(dist / folder.name / "old")
        self.write(packages[0] / "new")
        with self.assertRaises(OSError):
            release.publish(packages, dist)
        self.assertTrue((packages[0] / "new").is_file())
        self.assertEqual(sorted(p.name for p in dist.iterdir()), sorted(p.name for p in packages))
        for folder in packages:
            self.assertTrue((dist / folder.name / "old").is_file())

    def test_browser_fallback_uses_installed_browsers_then_prefers_bundle(self):
        system = self.root / "system"
        edge = system / "Microsoft/Edge/Application/msedge.exe"
        chrome = system / "Google/Chrome/Application/chrome.exe"
        self.write(edge)
        with patch("app.browser.APP_DIR", self.package), patch.dict(
            os.environ, {"ProgramFiles": str(system), "LOCALAPPDATA": "", "ProgramFiles(x86)": ""},
        ):
            self.assertEqual(preferred_chrome(), str(edge))
            self.write(chrome)
            self.assertEqual(preferred_chrome(), str(chrome))
            bundled = self.package / "chrome/chrome.exe"
            self.write(bundled)
            self.assertEqual(preferred_chrome(), str(bundled))
