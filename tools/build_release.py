"""Build and verify Windows onedir releases before replacing the installed copy."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime


ROOT = Path(__file__).resolve().parents[1]
NAME = "BingRewardsDesktop"
ASSETS = {
    "selectors.json": "selectors.json",
    "accounts.example.json": "accounts.example.json",
    "assets/app.ico": "app.ico",
    "assets/app.png": "app.png",
    "assets/tray.png": "tray.png",
}


def require_file(path: Path) -> None:
    if not path.is_file() or not path.stat().st_size:
        raise ValueError(f"缺少文件或文件为空：{path}")


def check_chrome(folder: Path) -> None:
    require_file(folder / "chrome.exe")
    for dll in folder.glob("*/chrome.dll"):
        version = dll.parent
        if all((version / name).is_file() and (version / name).stat().st_size
               for name in ("chrome.dll", "resources.pak", "icudtl.dat")) and any(
            path.stat().st_size for path in (version / "Locales").glob("*.pak")
        ):
            return
    raise ValueError(f"Chrome 缺少版本库、区域语言或运行资源：{folder}")


def stage_resources(source: Path, package: Path, *, lite: bool) -> None:
    for relative, name in ASSETS.items():
        path = source / relative
        require_file(path)
        if name.endswith(".json"):
            json.loads(path.read_text(encoding="utf-8"))
        shutil.copy2(path, package / name)
    if not lite:
        check_chrome(source / "chrome")
        shutil.copytree(source / "chrome", package / "chrome")
    verify_files(package, lite=lite)


def verify_files(package: Path, *, lite: bool) -> None:
    for name in (*ASSETS.values(), NAME + ".exe", "_internal/base_library.zip",
                 "_internal/playwright/driver/node.exe", "_internal/playwright/driver/package/cli.js"):
        require_file(package / name)
    if lite:
        if (package / "chrome").exists():
            raise ValueError("轻量版意外包含 Chrome")
    else:
        check_chrome(package / "chrome")


def publish(packages: list[Path], destination: Path, *, name: str = NAME) -> list[Path]:
    """Keep the previous release, restore it if publishing a variant fails."""
    suffix = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    saved = {}
    installed = []
    destination = destination.resolve()
    try:
        for staged in packages:
            target = destination / staged.name
            if (target.resolve().parent != destination or target.is_symlink()
                    or staged.name not in (name, name + "-Lite")):
                raise ValueError(f"无效发布目录：{target}")
            if target.exists():
                backup = destination / f"{target.name}.previous-{suffix}"
                target.rename(backup)
                saved[target] = backup
            staged.rename(target)
            installed.append((target, staged))
    except BaseException:
        for target, staged in reversed(installed):
            target.rename(staged)
        for target, backup in saved.items():
            backup.rename(target)
        raise
    return list(saved.values())


def build(*, full: bool, lite: bool) -> None:
    for relative in ASSETS:
        require_file(ROOT / relative)
    if full:
        check_chrome(ROOT / "chrome")
    destination = ROOT / "dist"
    destination.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".staging-", dir=destination) as tmp:
        staging = Path(tmp)
        work = staging / "build"
        work.mkdir()
        subprocess.run([
            sys.executable, "-m", "PyInstaller", "--onedir", "--windowed", "--name", NAME,
            "--icon", str(ROOT / "assets/app.ico"), "--distpath", str(staging / "frozen"),
            "--workpath", str(work), "--specpath", str(work), "--noconfirm",
            "--exclude-module", "pytest", "--exclude-module", "numpy",
            "--exclude-module", "setuptools", "--exclude-module", "pip", str(ROOT / "main.py"),
        ], cwd=ROOT, check=True)
        frozen = staging / "frozen" / NAME
        packages = []
        if lite:
            package = staging / (NAME + "-Lite")
            if full:
                shutil.copytree(frozen, package)
            else:
                frozen.rename(package)
            stage_resources(ROOT, package, lite=True)
            packages.append(package)
        if full:
            package = staging / NAME
            frozen.rename(package)
            stage_resources(ROOT, package, lite=False)
            packages.append(package)
        for package in packages:
            is_lite = package.name.endswith("-Lite")
            command = [str(package / (NAME + ".exe")), "--selftest", "--check-package"]
            if is_lite:
                command.append("--lite")
            scratch = staging / ("check-" + package.name)
            scratch.mkdir()
            subprocess.run(command, cwd=scratch, check=True, timeout=90,
                           env={**os.environ, "BING_REWARDS_DATA_DIR": str(scratch)})
        for backup in publish(packages, destination):
            print(f"旧版已保留：{backup}")
        for package in packages:
            print(f"已构建并通过自检：{destination / package.name}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--lite", action="store_true", help="仅生成使用系统浏览器的轻量版")
    group.add_argument("--both", action="store_true", help="同时生成完整版和轻量版")
    args = parser.parse_args()
    try:
        build(full=not args.lite, lite=args.lite or args.both)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"构建失败：{error}\n")
