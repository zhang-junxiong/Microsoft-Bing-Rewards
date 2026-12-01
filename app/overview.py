"""Presentation of the most recent read-only Rewards observation for an account."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from .manual_models import REWARDS_BASE, TaskListing, TodayProgress
from .state import TaskRecord, quota_date, quota_day


def observation_time(stamp: float | None) -> str:
    return datetime.fromtimestamp(stamp).strftime("%m-%d %H:%M") if stamp is not None else "时间未知"


def official_task_page(source: str) -> str:
    return f"{REWARDS_BASE}/earn" if source in {"earn", "quest"} else f"{REWARDS_BASE}/dashboard"


@dataclass(frozen=True)
class TaskRow:
    key: str
    title: str
    status: str
    reason: str
    checked_at: float | None
    source: str


class OverviewReading:
    def __init__(self) -> None:
        self.latest: TodayProgress | None = None
        self.last_complete: dict[str, TaskListing] = {}

    def update(self, progress: TodayProgress) -> None:
        self.latest = progress
        for name, listing in (("daily", progress.daily), ("earn", progress.earn)):
            if not listing.error:
                self.last_complete[name] = listing

    def description(self) -> str:
        if self.latest is None:
            return "尚未刷新官网进度"
        result = self.latest
        balance = "已读取" if result.points is not None else "未读到"
        if result.points is None and result.balance_error:
            balance = f"未读到 · {result.balance_error[:48]}"
        today = quota_day()
        if quota_date(result.balance_checked_at) != today:
            balance = "今日尚未刷新，上次核验"
        lines = [f"积分余额　{balance} · {observation_time(result.balance_checked_at)}"]
        if result.auto_redeem:
            lines.append(f"自动兑换　已开启 · {result.auto_redeem}")
        for name, label, listing in (("daily", "每日任务", result.daily), ("earn", "更多活动", result.earn)):
            cards = sum(not task.hidden and not task.is_search for task in listing.tasks)
            status = f"已读取 {cards} 项"
            if listing.error:
                status = listing.error
                if cards:
                    status += f"（本次读到 {cards} 项）"
            line = f"{label}　{status} · {observation_time(listing.checked_at)}"
            previous = self.last_complete.get(name)
            if quota_date(listing.checked_at) != today:
                lines.append(f"{label}　今日尚未刷新 · 上次核验 {observation_time(listing.checked_at)}")
                continue
            if listing.error and previous is not None:
                line += f" · 上次完整读取 {observation_time(previous.checked_at)}"
            lines.append(line)
        return "\n".join(lines)

    def rows(self, records: list[TaskRecord]) -> list[TaskRow]:
        rows = {}
        if self.latest is not None:
            for name, current in (("daily", self.latest.daily), ("earn", self.latest.earn)):
                previous = self.last_complete.get(name)
                listings = [previous, current] if current.error and previous else [current]
                for listing in listings:
                    if quota_date(listing.checked_at) != quota_day():
                        continue
                    for task in listing.tasks:
                        if task.hidden or task.is_search:
                            continue
                        status = "官网已完成" if task.complete else "官网列出"
                        reason = "官网页面的任务状态"
                        if listing is not current:
                            status, reason = "待刷新", "本次未读到此项，保留上次完整读取的记录"
                            if task.key in rows:
                                continue
                        rows[task.key] = TaskRow(task.key, task.title, status, reason,
                                                 listing.checked_at, task.source)
        labels = {"confirmed": "本次已确认", "already_claimed": "此前已领取",
                  "official_complete": "官网已完成", "pending": "待核实"}
        for record in records:
            rows[record.key] = TaskRow(record.key, record.title, labels[record.status],
                                       record.reason, record.checked_at, record.source)
        return sorted(rows.values(), key=lambda row: (row.status != "待核实", row.title, row.key))
