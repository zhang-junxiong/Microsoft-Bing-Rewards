from __future__ import annotations

import json
from pathlib import Path

from .config import APP_DIR, DATA_DIR
from .logger import Logger
from .manual_models import BALANCE_JS, BALANCE_SELECTORS

# selectors.json ships with the app (and is refreshed on every build). A copy
# placed in DATA_DIR acts as an explicit user override that survives updates.
SELECTORS_PATH = APP_DIR / "selectors.json"
USER_SELECTORS_PATH = DATA_DIR / "selectors.json"

DEFAULT_SELECTORS: dict = {
    "task_candidates": [
        "a[href*='quest']",
        "a[href*='task']",
        "a[href*='earn']",
        "button:not([disabled])",
        "a[role='button']:not([disabled])",
    ],
    "task_cards": [
        "a[target='_blank'][href*='bing.com']",
        "a[target='_blank'][href*='rewards.bing.com']",
        "a[href*='/search?q=']",
        "a[href*='quest']",
    ],
    "task_keywords": [
        "完成", "开始", "去", "投票", "测验", "阅读", "打卡", "任务",
        "complete", "start", "earn", "quest", "poll", "quiz",
    ],
    "done_keywords": ["已完成", "完成 ✓", "已领取", "completed", "done", "claimed"],
    "points": BALANCE_SELECTORS,
    "task_domains": ["rewards.bing.com", "www.bing.com", "bing.com", "microsoft.com", "msn.com", "live.com"],
    "anomaly_markers": [
        "验证码", "captcha", "unusual traffic", "异常流量",
        "verify you are human", "人机验证",
    ],
}


class Selectors:
    """User-editable DOM selectors and keywords, with safe defaults."""

    def __init__(self, logger: Logger | None = None, path: Path | None = None) -> None:
        self.logger = logger
        if path is None:
            path = USER_SELECTORS_PATH if USER_SELECTORS_PATH.exists() else SELECTORS_PATH
        self.path = Path(path)
        self.data = dict(DEFAULT_SELECTORS)
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
            for key, value in loaded.items():
                if key in self.data and isinstance(value, list) and all(
                    isinstance(item, str) for item in value
                ):
                    self.data[key] = value
        except Exception as exc:
            if self.logger:
                self.logger.warn(f"读取 selectors.json 失败，使用默认配置：{exc}")

    @property
    def candidate_selector(self) -> str:
        return ", ".join(self.data["task_candidates"])

    @property
    def task_cards(self) -> list[str]:
        return self.data["task_cards"]

    @property
    def task_keywords(self) -> list[str]:
        return self.data["task_keywords"]

    @property
    def done_keywords(self) -> list[str]:
        return self.data["done_keywords"]

    @property
    def points_selectors(self) -> list[str]:
        # Old user overrides may still include the shipped page-wide selectors.
        retired = {".rewards-points", "[data-bi-id*='points']", "[class*='points']",
                   "[id*='points']", "[class*='point'], [id*='point']"}
        configured = self.data["points"]
        if retired.isdisjoint(configured):
            return configured
        custom = [selector for selector in configured if selector not in retired]
        return list(dict.fromkeys([*custom, *BALANCE_SELECTORS]))

    def read_balance(self, page) -> int | None:
        try:
            value = page.evaluate(BALANCE_JS, self.points_selectors)
            if type(value) is int and value >= 0:
                return value
        except Exception as exc:
            if self.logger:
                self.logger.debug(f"读取积分失败：{exc}")
        return None

    @property
    def task_domains(self) -> list[str]:
        return self.data["task_domains"]

    @property
    def anomaly_markers(self) -> list[str]:
        return self.data["anomaly_markers"]
