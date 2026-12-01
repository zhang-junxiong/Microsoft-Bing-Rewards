from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .secret import protect, unprotect


def app_dir() -> Path:
    """Return the code directory (used for chrome / assets)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def data_dir() -> Path:
    """Return a stable user data directory that survives exe updates."""
    custom = os.environ.get("BING_REWARDS_DATA_DIR")
    if custom:
        return Path(custom)
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return Path(local) / "BingRewardsDesktop"
    return Path.home() / ".bing-rewards-desktop"


APP_DIR = app_dir()
DATA_DIR = data_dir()
CONFIG_PATH = DATA_DIR / "config.json"
LOG_DIR = DATA_DIR / "logs"
DEFAULT_PROFILE_DIR = DATA_DIR / "browser-profile"

_LEGACY_FILES = ("config.json", "state.json", "accounts.json")
_LEGACY_DIRS = ("logs", "states", "profiles")
_LEGACY_SKIP = (
    "SingletonLock",
    "SingletonSocket",
    "SingletonCookie",
    ".cdp-port",
    "lockfile",
    "Cookies-journal",
    "*.tmp",
)
MIGRATION_REPORT: list[str] = []


class ConfigFieldError(ValueError):
    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field


def asset_path(name: str) -> Path | None:
    """Find a bundled asset next to the exe, in assets/, or at the project root."""
    for base in (APP_DIR, APP_DIR.parent, APP_DIR.parent.parent):
        for candidate in (base / name, base / "assets" / name):
            if candidate.is_file():
                return candidate
    return None


def _legacy_roots() -> list[Path]:
    roots: list[Path] = []
    for candidate in (APP_DIR, APP_DIR.parent, APP_DIR.parent.parent):
        try:
            resolved = candidate.resolve()
        except Exception:
            continue
        if not resolved.is_dir() or resolved in roots:
            continue
        if resolved == DATA_DIR.resolve():
            continue
        roots.append(resolved)
    return roots


def migrate_legacy_data() -> list[str]:
    """Copy data written by older versions into the stable DATA_DIR, once.

    Older builds stored config.json / browser-profile next to the exe. Each
    rebuild wiped them, which is why the login was lost every time. This is a
    copy (not a move), so nothing is destroyed if something goes wrong.
    """
    import shutil

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    roots = _legacy_roots()
    migrated: list[str] = []

    for name in _LEGACY_FILES:
        dst = DATA_DIR / name
        if dst.exists():
            continue
        for root in roots:
            src = root / name
            if not src.is_file():
                continue
            try:
                shutil.copy2(src, dst)
                migrated.append(f"{name} ← {root}")
            except Exception:
                pass
            break

    def copy_dir(src: Path, dst: Path) -> bool:
        tmp = DATA_DIR / f".migrate-{dst.name}"
        try:
            if tmp.exists():
                shutil.rmtree(tmp, ignore_errors=True)
            shutil.copytree(src, tmp, ignore=shutil.ignore_patterns(*_LEGACY_SKIP))
            tmp.rename(dst)
            return True
        except Exception:
            shutil.rmtree(tmp, ignore_errors=True)
            return False

    for name in _LEGACY_DIRS:
        dst = DATA_DIR / name
        if dst.exists():
            continue
        for root in roots:
            src = root / name
            if src.is_dir() and copy_dir(src, dst):
                migrated.append(f"{name}/ ← {root}")
                break

    # Pick the most recently used browser profile: it holds the live session.
    profile_dst = DATA_DIR / "browser-profile"
    if not profile_dst.exists():
        candidates = [
            root / "browser-profile"
            for root in roots
            if (root / "browser-profile").is_dir()
        ]
        candidates.sort(key=lambda item: item.stat().st_mtime, reverse=True)
        for src in candidates:
            if copy_dir(src, profile_dst):
                migrated.append(f"browser-profile/ ← {src}")
                break

    MIGRATION_REPORT[:] = migrated
    return migrated


@dataclass
class Config:
    browser_path: str = ""
    profile_dir: str = str(DEFAULT_PROFILE_DIR)
    debug_port: int = 9222
    search_count: int = 20
    min_delay: float = 5.0
    max_delay: float = 15.0
    word_source: str = "mixed"  # hot | local | mixed
    type_delay_ms: int = 45
    enable_scroll: bool = True
    headless: bool = True
    enable_tasks: bool = True
    task_dwell_seconds: int = 12
    task_click_delay: float = 1.5
    task_timeout_seconds: int = 90
    search_retries: int = 2
    skip_completed_today: bool = True
    enable_dapi_claims: bool = True
    rewards_access_token: str = ""
    profile_tokens: dict[str, str] = field(default_factory=dict)
    # Legacy display names, imported once into profile-names.json.
    profile_account_names: dict[str, str] = field(default_factory=dict)
    webhook_enabled: bool = False
    webhook_url: str = ""
    run_all_accounts: bool = False
    accounts_file: str = "accounts.json"
    proxy_server: str = ""
    word_language: str = "zh"  # zh | en
    region: str = "cn"  # cn | us | other
    account_profiles: str = "default"
    schedule_enabled: bool = False
    schedule_hour: int = 9
    schedule_minute: int = 0
    schedule_jitter_minutes: int = 30
    log_level: str = "INFO"
    appearance: str = "system"  # system | light | dark
    # Gentle background mode: small cycles spread over the day.
    gentle_mode: bool = True
    cycle_searches: int = 3
    cycle_tasks: int = 2
    cycle_interval_minutes: int = 30
    cycle_search_gap_seconds: int = 40
    # Updates: a Gitee/GitHub release (owner/repo) or a JSON manifest.
    update_provider: str = "github"  # gitee | github
    update_repo: str = "zhang-junxiong/Microsoft-Bing-Rewards"
    update_manifest_url: str = ""
    # Optional download mirror prefix for GitHub assets, e.g. https://gh-proxy.com/
    update_mirror: str = ""
    check_updates_on_start: bool = True
    # Warn when the balance drops by at least this many points between reads.
    balance_drop_alert: int = 500

    @property
    def run_headless(self) -> bool:
        return self.gentle_mode or self.headless

    def validate(self) -> None:
        if self.debug_port < 1024 or self.debug_port > 65535:
            raise ConfigFieldError("debug_port", "调试端口需在 1024-65535 之间")
        if self.search_count < 1 or self.search_count > 200:
            raise ConfigFieldError("search_count", "搜索次数需在 1-200 之间")
        if not 1 <= self.min_delay <= 600:
            raise ConfigFieldError("min_delay", "最小延迟需在 1–600 秒之间")
        if not 1 <= self.max_delay <= 600:
            raise ConfigFieldError("max_delay", "最大延迟需在 1–600 秒之间")
        if self.type_delay_ms < 0:
            raise ConfigFieldError("type_delay_ms", "输入延迟不能为负数")
        if self.min_delay > self.max_delay:
            raise ConfigFieldError("max_delay", "最小延迟不能大于最大延迟")
        if self.word_source not in ("hot", "local", "mixed"):
            raise ConfigFieldError("word_source", "搜索词来源只能是 hot / local / mixed")
        if self.task_dwell_seconds < 1 or self.task_dwell_seconds > 120:
            raise ConfigFieldError("task_dwell_seconds", "任务停留时间需在 1-120 秒之间")
        if not 0 <= self.task_click_delay <= 60:
            raise ConfigFieldError("task_click_delay", "任务点击间隔需在 0-60 秒之间")
        if self.task_timeout_seconds < 10 or self.task_timeout_seconds > 600:
            raise ConfigFieldError("task_timeout_seconds", "任务完成等待需在 10-600 秒之间")
        if self.search_retries < 0 or self.search_retries > 5:
            raise ConfigFieldError("search_retries", "搜索重试次数需在 0-5 之间")
        if self.word_language not in ("zh", "en"):
            raise ConfigFieldError("word_language", "搜索词语言只能是 zh / en")
        if self.region not in ("cn", "us", "other"):
            raise ConfigFieldError("region", "地区只能是 cn / us / other")
        if not 0 <= self.schedule_hour <= 23:
            raise ConfigFieldError("schedule_hour", "定时小时需在 0-23 之间")
        if not 0 <= self.schedule_minute <= 59:
            raise ConfigFieldError("schedule_minute", "定时分钟需在 0-59 之间")
        if not 0 <= self.schedule_jitter_minutes <= 180:
            raise ConfigFieldError("schedule_jitter_minutes", "定时随机偏移需在 0-180 分钟之间")
        if self.appearance not in ("system", "light", "dark"):
            raise ConfigFieldError("appearance", "外观只能是 system / light / dark")
        if self.cycle_searches < 1 or self.cycle_searches > 10:
            raise ConfigFieldError("cycle_searches", "每轮搜索次数需在 1-10 之间")
        if self.cycle_tasks < 1 or self.cycle_tasks > 10:
            raise ConfigFieldError("cycle_tasks", "每轮任务数需在 1-10 之间")
        if self.cycle_interval_minutes < 5 or self.cycle_interval_minutes > 240:
            raise ConfigFieldError("cycle_interval_minutes", "轮间隔需在 5-240 分钟之间")
        if self.cycle_search_gap_seconds < 5 or self.cycle_search_gap_seconds > 300:
            raise ConfigFieldError("cycle_search_gap_seconds", "搜索间隔需在 5-300 秒之间")
        repo = self.update_repo.strip().strip("/")
        if self.update_provider not in ("gitee", "github"):
            raise ConfigFieldError("update_provider", "更新源只能是 gitee / github")
        mirror = self.update_mirror.strip()
        if mirror and not re.match(r"https?://", mirror):
            raise ConfigFieldError("update_mirror", "下载镜像需要以 http:// 或 https:// 开头")
        if repo and not re.fullmatch(r"[\w.\-]+/[\w.\-]+", repo):
            raise ConfigFieldError("update_repo", "更新仓库格式应为 用户名/仓库名")
        manifest = self.update_manifest_url.strip()
        if manifest and not re.match(r"https?://", manifest, re.IGNORECASE):
            raise ConfigFieldError("update_manifest_url", "更新清单需以 http:// 或 https:// 开头")
        if not 0 <= self.balance_drop_alert <= 1000000:
            raise ConfigFieldError("balance_drop_alert", "积分提醒阈值需在 0-1000000 之间")

    @classmethod
    def load(cls, path: Path = CONFIG_PATH) -> "Config":
        if not Path(path).exists() and (APP_DIR / "config.json").exists():
            path = APP_DIR / "config.json"
        data = {}
        if Path(path).exists():
            try:
                saved = json.loads(Path(path).read_text(encoding="utf-8"))
                if isinstance(saved, dict):
                    data = saved
            except (OSError, ValueError):
                pass
        cfg = cls()
        for key in cfg.__dataclass_fields__:
            if key == "rewards_access_token":
                continue  # Legacy values have no profile identity.
            if key in ("profile_tokens", "profile_account_names"):
                values = data.get(key)
                if isinstance(values, dict):
                    setattr(cfg, key, {
                        k: unprotect(v) for k, v in values.items() if isinstance(v, str)
                    })
            elif key in data:
                setattr(cfg, key, data[key])
        return cfg

    def save(self, path: Path = CONFIG_PATH) -> None:
        self.validate()
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=path.parent, delete=False
            ) as stream:
                temp_path = Path(stream.name)
                data = asdict(self)
                data.pop("rewards_access_token", None)
                data["profile_tokens"] = {
                    key: protect(value) for key, value in self.profile_tokens.items()
                }
                json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
            temp_path.replace(path)
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)
