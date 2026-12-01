"""Check, download and install updates from a Gitee release.

The app is published as a PyInstaller one-dir build, so an update is a zip of
the whole program folder. Replacing files while the exe is running is not
possible on Windows, therefore the update is staged inside the program folder
and a small batch file waits for this process to exit, copies the new files
over, and starts the new exe again.

Two update sources are supported:

* ``update_manifest_url`` — a small JSON file you control (recommended):
  ``{"version": "0.8.0", "url": "...zip", "sha256": "...", "notes": "..."}``
* ``update_repo`` — ``owner/repo`` on Gitee, read through the public API.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import requests

from . import __version__
from .config import APP_DIR, DATA_DIR
from .logger import Logger

GITEE_API = "https://gitee.com/api/v5/repos/{repo}/releases"
GITHUB_API = "https://api.github.com/repos/{repo}/releases"
USER_AGENT = f"BingRewardsDesktop/{__version__} (Windows)"
UPDATE_DIR = DATA_DIR / "updates"
STAGE_NAME = "_update"
EXE_NAME = "BingRewardsDesktop.exe"
_PROTECTED = ("config.json", "state.json", "accounts.json")


class UpdateError(RuntimeError):
    """A user-facing update failure."""


@dataclass(frozen=True)
class ReleaseInfo:
    version: str
    tag: str = ""
    notes: str = ""
    page_url: str = ""
    asset_url: str = ""
    asset_name: str = ""
    sha256: str = ""
    size: int = 0

    @property
    def is_zip(self) -> bool:
        name = (self.asset_name or self.asset_url).lower()
        return ".zip" in name


@dataclass
class UpdateState:
    checked_at: float = 0.0
    release: ReleaseInfo | None = None
    error: str = ""
    downloaded: Path | None = None
    staged: Path | None = None
    extra: dict = field(default_factory=dict)


def parse_version(text: str) -> tuple[int, ...]:
    """``v0.8.0`` / ``0.8.0-beta1`` -> ``(0, 8, 0)``."""
    numbers = re.findall(r"\d+", str(text or ""))
    if not numbers:
        return ()
    return tuple(int(part) for part in numbers[:4])


def is_newer(latest: str, current: str = __version__) -> bool:
    left, right = parse_version(latest), parse_version(current)
    if not left or not right:
        return False
    width = max(len(left), len(right))
    return left + (0,) * (width - len(left)) > right + (0,) * (width - len(right))


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _notes(text: str, limit: int = 1200) -> str:
    cleaned = (text or "").strip()
    return cleaned[:limit]


class UpdateService:
    def __init__(
        self,
        logger: Logger,
        repo: str = "",
        manifest_url: str = "",
        timeout: int = 20,
        session: requests.Session | None = None,
        app_dir: Path | None = None,
        proxy: str = "",
        provider: str = "gitee",
        mirror: str = "",
    ) -> None:
        self.logger = logger
        self.app_dir = Path(app_dir or APP_DIR)
        self.repo = (repo or "").strip().strip("/")
        self.provider = (provider or "gitee").strip().lower()
        if self.provider not in ("gitee", "github"):
            self.provider = "gitee"
        self.manifest_url = (manifest_url or "").strip()
        self.mirror = (mirror or "").strip()
        self.timeout = timeout
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT, "Accept": "application/json"})
        if proxy and not self.session.proxies:
            self.session.proxies = {"http": proxy, "https": proxy}
        self.state = UpdateState()

    @property
    def configured(self) -> bool:
        return bool(self.manifest_url or self.repo)

    # ------------------------------------------------------------------ check

    def check(self) -> ReleaseInfo | None:
        """Return the newest release when it is newer than this build."""
        if not self.configured:
            raise UpdateError("还没有配置更新源，请先在设置里填写仓库或更新清单地址")
        if self.manifest_url:
            release = self._from_manifest()
        elif self.provider == "github":
            release = self._from_github()
        else:
            release = self._from_gitee()
        self.state.release = release
        if release is None:
            return None
        return release if is_newer(release.version) else None

    def _from_manifest(self) -> ReleaseInfo:
        try:
            response = self.session.get(self.manifest_url, timeout=self.timeout)
            response.raise_for_status()
            data = response.json()
        except (requests.RequestException, ValueError) as exc:
            raise UpdateError(f"读取更新清单失败：{exc}") from exc
        if not isinstance(data, dict) or not data.get("version"):
            raise UpdateError("更新清单缺少 version 字段")
        return ReleaseInfo(
            version=str(data.get("version")),
            tag=str(data.get("tag") or data.get("version")),
            notes=_notes(str(data.get("notes") or data.get("changelog") or "")),
            page_url=str(data.get("page_url") or ""),
            asset_url=str(data.get("url") or data.get("download_url") or ""),
            asset_name=str(data.get("name") or Path(str(data.get("url") or "")).name),
            sha256=str(data.get("sha256") or "").lower(),
            size=int(data.get("size") or 0),
        )

    def _from_gitee(self) -> ReleaseInfo:
        if "/" not in self.repo:
            raise UpdateError("仓库格式应为 用户名/仓库名，例如 yourname/BingRewardsDesktop")
        url = GITEE_API.format(repo=self.repo) + "/latest"
        try:
            response = self.session.get(url, timeout=self.timeout)
            if response.status_code == 404:
                # Gitee only answers /latest when a release is flagged as such;
                # the list endpoint is ascending by default, so ask for newest.
                response = self.session.get(
                    GITEE_API.format(repo=self.repo),
                    params={"per_page": 5, "page": 1,
                            "sort": "created_at", "direction": "desc"},
                    timeout=self.timeout,
                )
            response.raise_for_status()
            data = response.json()
        except requests.HTTPError as exc:
            status = getattr(exc.response, "status_code", 0)
            if status == 404:
                raise UpdateError(f"仓库不存在或未公开：{self.repo}") from exc
            if status in (401, 403):
                raise UpdateError("Gitee 拒绝访问（仓库可能未公开或接口限流），请稍后再试") from exc
            raise UpdateError(f"访问 Gitee 失败：HTTP {status}") from exc
        except requests.RequestException as exc:
            raise UpdateError(f"访问 Gitee 失败：{exc}") from exc
        except ValueError as exc:
            raise UpdateError("Gitee 返回的内容不是 JSON") from exc
        if isinstance(data, list):
            data = self._newest(data)
        if not isinstance(data, dict):
            raise UpdateError("该仓库还没有发布版本（Release）")
        assets = data.get("assets") if isinstance(data.get("assets"), list) else []
        asset = self._pick_asset(assets)
        tag = str(data.get("tag_name") or data.get("name") or "")
        return ReleaseInfo(
            version=tag or str(data.get("name") or ""),
            tag=tag,
            notes=_notes(str(data.get("body") or data.get("description") or "")),
            page_url=str(data.get("html_url") or f"https://gitee.com/{self.repo}/releases"),
            asset_url=str(asset.get("browser_download_url") or ""),
            asset_name=str(asset.get("name") or ""),
            size=int(asset.get("size") or 0),
        )

    def _from_github(self) -> ReleaseInfo:
        if "/" not in self.repo:
            raise UpdateError("仓库格式应为 用户名/仓库名，例如 yourname/BingRewardsDesktop")
        url = GITHUB_API.format(repo=self.repo) + "/latest"
        headers = {"Accept": "application/vnd.github+json",
                   "X-GitHub-Api-Version": "2022-11-28"}
        try:
            response = self.session.get(url, headers=headers, timeout=self.timeout)
            response.raise_for_status()
            data = response.json()
        except requests.HTTPError as exc:
            status = getattr(exc.response, "status_code", 0)
            if status == 404:
                raise UpdateError(
                    f"仓库不存在、未公开，或还没有发布版本：{self.repo}"
                ) from exc
            if status == 403:
                raise UpdateError("GitHub 接口限流或拒绝访问，请稍后再试") from exc
            raise UpdateError(f"访问 GitHub 失败：HTTP {status}") from exc
        except requests.RequestException as exc:
            raise UpdateError(f"访问 GitHub 失败：{exc}") from exc
        except ValueError as exc:
            raise UpdateError("GitHub 返回的内容不是 JSON") from exc
        if not isinstance(data, dict):
            raise UpdateError("该仓库还没有发布版本（Release）")
        assets = data.get("assets") if isinstance(data.get("assets"), list) else []
        asset = self._pick_asset(assets)
        tag = str(data.get("tag_name") or data.get("name") or "")
        return ReleaseInfo(
            version=tag or str(data.get("name") or ""),
            tag=tag,
            notes=_notes(str(data.get("body") or "")),
            page_url=str(data.get("html_url") or f"https://github.com/{self.repo}/releases"),
            asset_url=str(asset.get("browser_download_url") or ""),
            asset_name=str(asset.get("name") or ""),
            size=int(asset.get("size") or 0),
        )

    @staticmethod
    def _newest(releases: list) -> dict | None:
        items = [item for item in releases if isinstance(item, dict)]
        if not items:
            return None
        return max(
            items,
            key=lambda item: (str(item.get("created_at") or ""), int(item.get("id") or 0)),
        )

    @staticmethod
    def _pick_asset(assets: list) -> dict:
        zips = [item for item in assets
                if isinstance(item, dict)
                and str(item.get("name") or item.get("browser_download_url") or "").lower().endswith(".zip")]
        candidates = zips or [item for item in assets if isinstance(item, dict)]
        # Updates never need the bundled Chrome, so the small package wins.
        for item in candidates:
            if "lite" in str(item.get("name") or "").lower():
                return item
        return candidates[0] if candidates else {}

    def asset_url(self, url: str) -> str:
        """Apply an optional download mirror prefix (e.g. https://gh-proxy.com/)."""
        if not self.mirror:
            return url
        return f"{self.mirror.rstrip('/')}/{url.lstrip('/')}"

    # --------------------------------------------------------------- download

    def download(
        self,
        release: ReleaseInfo,
        progress: Callable[[int, int], None] | None = None,
    ) -> Path:
        if not release.asset_url:
            raise UpdateError("该版本没有可下载的安装包（zip 附件）")
        url = self.asset_url(release.asset_url)
        UPDATE_DIR.mkdir(parents=True, exist_ok=True)
        name = release.asset_name or Path(release.asset_url.split("?")[0]).name
        name = re.sub(r"[^\w.\-]+", "_", name) or f"BingRewardsDesktop-{release.version}.zip"
        target = UPDATE_DIR / name
        partial = target.with_suffix(target.suffix + ".part")
        try:
            with self.session.get(url, stream=True, timeout=(30, 120)) as response:
                response.raise_for_status()
                total = int(response.headers.get("Content-Length") or release.size or 0)
                done = 0
                with partial.open("wb") as stream:
                    for chunk in response.iter_content(1 << 18):
                        if not chunk:
                            continue
                        stream.write(chunk)
                        done += len(chunk)
                        if progress:
                            progress(done, total)
            partial.replace(target)
        except requests.RequestException as exc:
            partial.unlink(missing_ok=True)
            raise UpdateError(f"下载更新包失败：{exc}") from exc
        if release.sha256:
            actual = _sha256(target)
            if actual.lower() != release.sha256.lower():
                target.unlink(missing_ok=True)
                raise UpdateError("更新包校验失败（SHA-256 不一致），已删除")
        self.state.downloaded = target
        return target

    # ------------------------------------------------------------------ stage

    def stage(self, archive: Path) -> Path:
        """Extract the zip next to the exe so the swap script uses relative paths."""
        if not self.app_dir.is_dir():
            raise UpdateError(f"找不到程序目录：{self.app_dir}")
        stage = self.app_dir / STAGE_NAME
        try:
            if stage.exists():
                shutil.rmtree(stage, ignore_errors=True)
            stage.mkdir(parents=True)
            with zipfile.ZipFile(archive) as bundle:
                for member in bundle.infolist():
                    name = member.filename
                    if name.startswith("/") or ".." in Path(name).parts:
                        raise UpdateError("更新包内含非法路径，已中止")
                bundle.extractall(stage)
        except (OSError, zipfile.BadZipFile) as exc:
            shutil.rmtree(stage, ignore_errors=True)
            raise UpdateError(f"解压更新包失败：{exc}") from exc
        root = self._package_root(stage)
        if root is None:
            shutil.rmtree(stage, ignore_errors=True)
            raise UpdateError(f"更新包内没有找到 {EXE_NAME}，请确认打包的是完整程序目录")
        if root == stage:
            # A zip with the files at its root: nest them so the swap script
            # never has to copy from the staging folder into its own parent.
            nested = stage / Path(EXE_NAME).stem
            nested.mkdir()
            for item in list(stage.iterdir()):
                if item == nested:
                    continue
                shutil.move(str(item), str(nested / item.name))
            root = nested
        self.state.staged = root
        return root

    @staticmethod
    def _package_root(stage: Path) -> Path | None:
        if (stage / EXE_NAME).is_file():
            return stage
        children = [item for item in stage.iterdir() if item.is_dir()]
        if len(children) == 1 and (children[0] / EXE_NAME).is_file():
            return children[0]
        for item in stage.rglob(EXE_NAME):
            if item.is_file():
                return item.parent
        return None

    # ---------------------------------------------------------------- install

    def install(self, staged: Path) -> Path:
        """Write and launch the swap script; the caller should quit the app."""
        if not getattr(sys, "frozen", False):
            raise UpdateError("当前是源码运行模式，无法自动替换文件；已保留下载好的更新包")
        resolved = staged.resolve()
        if self.app_dir.resolve() not in resolved.parents:
            raise UpdateError("更新包位置异常，已中止安装")
        script = self.app_dir / "apply-update.bat"
        script.write_text(self._script(staged), encoding="utf-8", newline="\r\n")
        try:
            subprocess.Popen(
                ["cmd", "/c", str(script), str(os.getpid())],
                cwd=str(self.app_dir),
                creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                | getattr(subprocess, "DETACHED_PROCESS", 0),
                close_fds=True,
            )
        except OSError as exc:
            raise UpdateError(f"无法启动更新程序：{exc}") from exc
        return script

    def _script(self, staged: Path) -> str:
        try:
            relative = str(Path(staged).resolve().relative_to(self.app_dir.resolve()))
        except ValueError:
            relative = STAGE_NAME
        relative = relative.replace("/", "\\")
        return f"""@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
set "TASKLIST=%SystemRoot%\\System32\\tasklist.exe"
set "FIND=%SystemRoot%\\System32\\find.exe"
set "PING=%SystemRoot%\\System32\\ping.exe"
:wait
"%TASKLIST%" /FI "PID eq %1" /NH 2>nul | "%FIND%" " %1 " >nul
if not errorlevel 1 (
  "%PING%" -n 2 127.0.0.1 >nul
  goto wait
)
if exist ".\\{relative}\\_internal" robocopy ".\\{relative}\\_internal" ".\\_internal" /MIR /NFL /NDL /NJH /NJS /NP >nul
if exist ".\\{relative}\\chrome" robocopy ".\\{relative}\\chrome" ".\\chrome" /MIR /NFL /NDL /NJH /NJS /NP >nul
robocopy ".\\{relative}" "." /E /XF apply-update.bat {" ".join(_PROTECTED)} /XD _update browser-profile logs states profiles /NFL /NDL /NJH /NJS /NP >nul
if exist ".\\{relative}" rmdir /s /q ".\\{relative}"
if exist ".\\{STAGE_NAME}" rmdir /s /q ".\\{STAGE_NAME}"
start "" "{EXE_NAME}"
(goto) 2>nul & del "%~f0"
"""

    # ------------------------------------------------------------------ clean

    def clear_stage(self) -> None:
        stage = self.app_dir / STAGE_NAME
        if stage.exists():
            shutil.rmtree(stage, ignore_errors=True)
        self.state.staged = None
