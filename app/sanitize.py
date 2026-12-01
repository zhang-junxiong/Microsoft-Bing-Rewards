from __future__ import annotations

import json
import re
import zipfile
from pathlib import Path

from . import __version__

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_BEARER = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9\-._~+/]+=*")
_TOKEN_QUERY = re.compile(
    r"(?i)(access_token|refresh_token|id_token|code|secret)=([^&\s\"'<>]+)"
)
_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b")


def sanitize_text(text: str) -> str:
    text = _EMAIL.sub("[email]", text)
    text = _BEARER.sub(r"\1[redacted]", text)
    text = _TOKEN_QUERY.sub(r"\1=[redacted]", text)
    text = _JWT.sub("[jwt]", text)
    return text


def sanitize_config(config: dict) -> dict:
    """Only include known settings whose values cannot contain free text."""
    cleaned = {"app_version": __version__}
    for key in (
        "headless", "enable_tasks", "skip_completed_today", "run_all_accounts",
        "schedule_enabled", "gentle_mode", "webhook_enabled", "enable_dapi_claims",
    ):
        if type(config.get(key)) is bool:
            cleaned[key] = config[key]
    for key in ("search_count", "search_retries", "task_timeout_seconds", "cycle_tasks"):
        if type(config.get(key)) is int and 0 <= config[key] <= 600:
            cleaned[key] = config[key]
    for key, choices in (
        ("appearance", ("system", "light", "dark")),
        ("log_level", ("DEBUG", "INFO", "WARN", "ERROR")),
    ):
        if config.get(key) in choices:
            cleaned[key] = config[key]
    return cleaned


_LOG_HEADER = re.compile(r"^\[([0-9]{2}:[0-9]{2}:[0-9]{2})\] \[(DEBUG|INFO|WARN|ERROR)\] ")
_EVENT_PREFIXES = (
    "配置无效", "启动 Chrome", "已连接到 Chrome", "读取任务卡失败", "无法读取 Rewards 任务数据",
    "仍未检测到登录状态", "检测到异常", "任务已因异常暂停", "任务完成", "任务未确认",
    "任务阶段结束", "搜索失败", "读取今日状态失败", "保存今日状态失败", "Webhook 通知失败",
    "运行汇总", "执行失败", "任务结束", "系统托盘启动失败", "已设置下次自动启动",
)


def write_diagnostics(output: Path, config_path: Path, log_dir: Path) -> None:
    """Export diagnostic settings and event categories without raw user content."""
    config = {}
    if config_path.is_file():
        try:
            saved = json.loads(config_path.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                config = saved
        except (UnicodeError, ValueError):
            pass
    target = output.open("xb")
    try:
        with target, zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("config.json", json.dumps(sanitize_config(config), indent=2))
            with archive.open("logs.txt", "w") as events:
                for path in sorted(log_dir.glob("bing-rewards-*.log")):
                    name = re.fullmatch(r"bing-rewards-([0-9]{8})\.log", path.name)
                    if not name or path.is_symlink() or not path.is_file():
                        continue
                    with path.open(encoding="utf-8", errors="replace") as source:
                        for line in source:
                            header = _LOG_HEADER.match(line)
                            if header:
                                message = line[header.end():]
                                category = next(
                                    (label for label in _EVENT_PREFIXES if message.startswith(label)),
                                    "其他事件",
                                )
                                entry = f"{name[1]} {header[1]} [{header[2]}] {category}\n"
                                events.write(entry.encode("utf-8"))
    except Exception:
        output.unlink(missing_ok=True)
        raise
