"""Build both manual editions with: python -m tools.build_manual."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from tools.build_release import ROOT, check_chrome, publish, require_file


NAME = "BingRewardsManual"
ICONS = ("app.ico", "app.png", "tray.png")
EXCLUDED = {
    "app.gui", "app.engine", "app.browser", "app.task_runner", "app.rewards_api",
    "app.word_provider", "app.notify", "app.selftest", "tools.live_check", "main",
}
EXPECTED = {"app.manual_gui", "app.manual_reader"}
PERSONAL_FILES = {
    "accounts.json", "config.json", "state.json", "account-bindings.json",
    "browser-profile", "profiles", "sessions", "logs", "states", "user data",
    "cookies", "local state", "login data", "web data", "history",
}


def copy_chrome_runtime(source: Path, destination: Path) -> None:
    """Stage installed Chrome components, never its profiles or local preferences."""
    source = source.resolve()
    check_chrome(source)
    versions = [folder for folder in source.iterdir()
                if folder.is_dir() and re.fullmatch(r"\d+(?:\.\d+){1,3}", folder.name)]
    files = [source / "chrome.exe"]
    for pattern in ("chrome_proxy.exe", "chrome.VisualElementsManifest.xml", "Dictionaries/*.bdic"):
        files.extend(source.glob(pattern))
    for version in versions:
        for pattern in (
            "*.dll", "*.pak", "*.sig", "*.exe", "icudtl.dat", "v8_context_snapshot.bin",
            "vk_swiftshader_icd.json", version.name + ".manifest", "Locales/*.pak",
            "VisualElements/*.png", "MEIPreload/*.pb", "MEIPreload/manifest.json",
            "IwaKeyDistribution/*.pb", "IwaKeyDistribution/manifest.json",
            "WidevineCdm/LICENSE", "WidevineCdm/manifest.json",
            "WidevineCdm/_platform_specific/*/widevinecdm.dll*",
        ):
            files.extend(version.glob(pattern))
    for path in files:
        if not path.is_file() or path.resolve() != path:
            raise ValueError(f"Chrome 组件路径无效：{path}")
        target = destination / path.relative_to(source)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
    check_chrome(destination)


def verify_modules(modules: set[str]) -> None:
    forbidden = sorted(mod for mod in modules
                       if any(mod == name or mod.startswith(name + ".") for name in EXCLUDED))
    if forbidden or not EXPECTED.issubset(modules):
        raise ValueError(f"手动版模块检查失败，意外模块 {forbidden}，缺失模块 {sorted(EXPECTED - modules)}")


def verify_archive(exe: Path) -> None:
    from PyInstaller.archive.readers import CArchiveReader

    archive = CArchiveReader(str(exe))
    if "manual_main" not in archive.toc:
        raise ValueError("未找到手动版启动入口")
    modules = set(archive.toc)
    for entry in archive.toc:
        if entry.lower().endswith(".pyz"):
            modules.update(archive.open_embedded_archive(entry).toc)
    verify_modules(modules)


def verify_files(package: Path, *, lite: bool) -> None:
    top = {NAME + ".exe", "_internal", *ICONS}
    if not lite:
        top.add("chrome")
    if {item.name for item in package.iterdir()} != top:
        raise ValueError(f"手动版根目录资源不匹配：{package}")
    for part in (*ICONS, "_internal/base_library.zip", "_internal/playwright/driver/node.exe",
                 "_internal/playwright/driver/package/cli.js", NAME + ".exe"):
        require_file(package / part)
    if not lite:
        check_chrome(package / "chrome")
    for file in package.rglob("*"):
        if file.name.casefold() in PERSONAL_FILES or file.suffix.casefold() == ".log":
            raise ValueError(f"检测到用户数据：{file.relative_to(package)}")
    verify_archive(package / (NAME + ".exe"))


def build() -> None:
    destination = ROOT / "dist"
    destination.mkdir(exist_ok=True)
    for icon in ICONS:
        require_file(ROOT / "assets" / icon)
    check_chrome(ROOT / "chrome")
    with tempfile.TemporaryDirectory(prefix=".manual-staging-", dir=destination) as tmp:
        staging = Path(tmp)
        work = staging / "build"
        work.mkdir()
        args = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--onedir", "--windowed",
                "--name", NAME, "--icon", str(ROOT / "assets/app.ico"),
                "--distpath", str(staging / "frozen"), "--workpath", str(work), "--specpath", str(work)]
        for module in sorted(EXCLUDED | {"numpy", "setuptools", "pip", "pytest"}):
            args.extend(("--exclude-module", module))
        subprocess.run([*args, str(ROOT / "manual_main.py")], cwd=ROOT, check=True)
        full = staging / NAME
        lite = staging / (NAME + "-Lite")
        (staging / "frozen" / NAME).rename(full)
        for icon in ICONS:
            shutil.copy2(ROOT / "assets" / icon, full / icon)
        shutil.copytree(full, lite)
        copy_chrome_runtime(ROOT / "chrome", full / "chrome")
        for package in (full, lite):
            verify_files(package, lite=package == lite)
            scratch = staging / ("check-" + package.name)
            scratch.mkdir()
            subprocess.run([str(package / (NAME + ".exe")), "--check-package"],
                           cwd=scratch, timeout=90, check=True,
                           env={**os.environ, "BING_REWARDS_DATA_DIR": str(scratch)})
        for backup in publish([full, lite], destination, name=NAME):
            print(f"保留上一版手动版：{backup}")
        for package in (full, lite):
            print(f"已构建并验证：{destination / package.name / (NAME + '.exe')}")


if __name__ == "__main__":
    build()
