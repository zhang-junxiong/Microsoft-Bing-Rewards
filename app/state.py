from __future__ import annotations

import json
import math
import tempfile
import threading
import time
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, time as dt_time, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Iterable

from .config import DATA_DIR
from .logger import Logger

if TYPE_CHECKING:
    from .manual_models import RewardsTask

STATE_PATH = DATA_DIR / "state.json"


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def quota_day(now: datetime | None = None) -> str:
    """Return the Rewards quota day (UTC). In Beijing it resets at 08:00."""
    moment = now or _utc_now()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).date().isoformat()


def quota_date(timestamp: float | None) -> str:
    """Return the quota day that contains a local timestamp."""
    if timestamp is None:
        return ""
    return datetime.fromtimestamp(timestamp, timezone.utc).date().isoformat()


def next_quota_reset(now: datetime | None = None) -> datetime:
    """Return the next UTC midnight as an aware datetime."""
    moment = now or _utc_now()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    upcoming = moment.astimezone(timezone.utc).date() + timedelta(days=1)
    return datetime.combine(upcoming, dt_time.min, tzinfo=timezone.utc)


def minutes_to_quota_reset(now: datetime | None = None) -> float:
    moment = now or _utc_now()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return max(0.0, (next_quota_reset(moment) - moment).total_seconds() / 60.0)


@dataclass(frozen=True)
class TaskRecord:
    key: str
    title: str
    status: str
    reason: str
    checked_at: float | None
    source: str = ""

    def supersedes(self, previous: str | None) -> bool:
        """A later incomplete observation cannot replace a verified receipt."""
        if previous == "confirmed":
            return self.status == "confirmed"
        if previous == "already_claimed":
            return self.status in {"confirmed", "already_claimed"}
        return previous != "official_complete" or self.status != "pending"

    @classmethod
    def from_record(cls, value: dict) -> "TaskRecord | None":
        try:
            item = cls(**value)
            if (not all(isinstance(text, str) for text in
                        (item.key, item.title, item.reason, item.source))
                    or not item.key or item.status not in
                    {"pending", "already_claimed", "official_complete", "confirmed"}):
                return None
            if item.checked_at is not None:
                date.fromtimestamp(item.checked_at)
            return item
        except (ValueError, TypeError, OSError, OverflowError):
            return None


@dataclass(frozen=True)
class RunSummary:
    status: str
    detail: str
    finished_at: float
    search_ok: int
    search_failed: int
    task_confirmed: int
    task_attempted: int
    final_points: int | None
    log_file: str
    log_start: int
    log_end: int
    task_already_claimed: int = 0
    auto_redeem: str = ""
    balance_note: str = ""

    @classmethod
    def from_record(cls, record: dict | None) -> "RunSummary | None":
        if not isinstance(record, dict):
            return None
        try:
            run = cls(**record)
            if (run.status not in {"已完成", "部分完成", "失败", "已停止"}
                    or not isinstance(run.detail, str) or not isinstance(run.log_file, str)
                    or not isinstance(run.finished_at, (int, float))
                    or not math.isfinite(run.finished_at)):
                return None
            # Check that the stored value can be displayed on this platform.
            date.fromtimestamp(run.finished_at)
            counts = (run.search_ok, run.search_failed, run.task_confirmed,
                      run.task_attempted, run.task_already_claimed, run.log_start, run.log_end)
            if any(type(count) is not int or count < 0 for count in counts):
                return None
            if run.task_confirmed + run.task_already_claimed > run.task_attempted:
                return None
            if run.final_points is not None and type(run.final_points) is not int:
                return None
            if not isinstance(run.auto_redeem, str) or not isinstance(run.balance_note, str):
                return None
            return run
        except (ValueError, TypeError, OSError, OverflowError):
            return None


class DailyState:
    """Persist today's completed searches/tasks so a rerun does not repeat them."""

    def __init__(self, logger: Logger | None = None, path: Path = STATE_PATH) -> None:
        self.logger = logger
        self.path = Path(path)
        self._lock = threading.RLock()
        self._revision = 0
        self._breakdown: tuple[int, int, int] | None = None
        self.today = quota_day()
        self.data = self._empty()
        self.last_run: RunSummary | None = None
        self._load()

    def _empty(self) -> dict:
        return {
            "date": self.today, "searches": 0, "tasks": [],
            "attempted_tasks": [], "legacy_tasks": [], "task_records": {},
            "task_attempts": {},
        }

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8"))
            self.last_run = RunSummary.from_record(saved.get("last_run"))
            if saved.get("date") == self.today:
                self.data["searches"] = int(saved.get("searches", 0))
                if "attempted_tasks" in saved:
                    for key in ("tasks", "attempted_tasks", "legacy_tasks"):
                        self.data[key] = [k for k in saved.get(key, []) if isinstance(k, str) and k]
                    confirmed = set(self.data["tasks"])
                    known = confirmed.union(self.data["attempted_tasks"], self.data["legacy_tasks"])
                    values = saved.get("task_records", {})
                    if isinstance(values, dict):
                        for value in values.values():
                            item = TaskRecord.from_record(value)
                            if (item is not None and item.key in known
                                    and (item.status == "confirmed") == (item.key in confirmed)):
                                self.data["task_records"][item.key] = item
                else:
                    # Older builds stored unverified and confirmed keys together.
                    self.data["legacy_tasks"] = [
                        k for k in saved.get("tasks", []) if isinstance(k, str) and k
                    ]
                values = saved.get("task_attempts", {})
                if isinstance(values, dict):
                    for key, count in values.items():
                        if (isinstance(key, str) and key and type(count) is int
                                and 0 < count <= 50):
                            self.data["task_attempts"][key] = count
                for key in (*self.data["attempted_tasks"], *self.data["legacy_tasks"]):
                    self.data["task_attempts"].setdefault(key, 1)
        except Exception as exc:
            if self.logger:
                self.logger.warn(f"读取今日状态失败，已重置：{exc}")

    def _refresh_date(self) -> None:
        today = quota_day()
        if today != self.today:
            self.today = today
            self.data = self._empty()
            self.save()

    def save(self) -> bool:
        with self._lock:
            self._revision += 1
            self._breakdown = None
            temp_path = None
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(
                    mode="w", encoding="utf-8", dir=self.path.parent, delete=False
                ) as stream:
                    temp_path = Path(stream.name)
                    record = self.data.copy()
                    record["task_records"] = {
                        key: asdict(item) for key, item in self.data["task_records"].items()
                    }
                    if self.last_run is not None:
                        record["last_run"] = asdict(self.last_run)
                    json.dump(record, stream, ensure_ascii=False, indent=2)
                temp_path.replace(self.path)
                return True
            except OSError as exc:
                if self.logger:
                    self.logger.warn(f"保存今日状态失败：{exc}")
                return False
            finally:
                if temp_path:
                    temp_path.unlink(missing_ok=True)

    def record_run(self, result: RunSummary) -> bool:
        with self._lock:
            self.last_run = result
            return self.save()

    def searches_done(self) -> int:
        with self._lock:
            self._refresh_date()
            return int(self.data.get("searches", 0))

    def record_search(self, count: int = 1) -> None:
        with self._lock:
            self._refresh_date()
            self.data["searches"] += count
            self.save()

    def tasks_done(self) -> list[str]:
        with self._lock:
            self._refresh_date()
            return list(self.data["tasks"])

    def task_counts(self) -> tuple[int, int]:
        """Return unique confirmed tasks and unique attempts for today."""
        with self._lock:
            self._refresh_date()
            confirmed = set(self.data["tasks"])
            attempted = confirmed.union(self.data["attempted_tasks"], self.data["legacy_tasks"])
            return len(confirmed), len(attempted)

    def revision(self) -> int:
        with self._lock:
            self._refresh_date()
            return self._revision

    def task_breakdown(self) -> tuple[int, int, int]:
        """Confirmed in a run, previously completed, and still pending today."""
        with self._lock:
            self._refresh_date()
            if self._breakdown is None:
                confirmed, attempted = self.task_counts()
                previous = sum(
                    item.status in {"already_claimed", "official_complete"}
                    for item in self.data["task_records"].values()
                )
                self._breakdown = confirmed, previous, attempted - confirmed - previous
            return self._breakdown

    def task_records(self) -> list[TaskRecord]:
        with self._lock:
            self._refresh_date()
            records = dict(self.data["task_records"])
            confirmed = set(self.data["tasks"])
            for key in (*self.data["attempted_tasks"], *self.data["legacy_tasks"], *self.data["tasks"]):
                if key not in records:
                    status = "confirmed" if key in confirmed else "pending"
                    records[key] = TaskRecord(key, key, status, "旧记录未保存任务说明和时间", None)
            return list(records.values())

    def record_task_result(self, item: TaskRecord) -> None:
        """Update the daily outcome without losing earlier positive evidence."""
        with self._lock:
            self._refresh_date()
            previous = self.data["task_records"].get(item.key)
            previous_status = previous.status if previous is not None else None
            if item.key in self.data["tasks"]:
                previous_status = "confirmed"
            if not item.supersedes(previous_status):
                return
            self.data["task_records"][item.key] = item
            if item.key not in self.data["attempted_tasks"]:
                self.data["attempted_tasks"].append(item.key)
            if item.status == "confirmed" and item.key not in self.data["tasks"]:
                self.data["tasks"].append(item.key)
            self.save()

    def reconcile_completed(self, tasks: Iterable[RewardsTask], checked_at: float) -> int:
        """Use explicit matching official cards to resolve local pending entries."""
        with self._lock:
            self._refresh_date()
            if quota_date(checked_at) != self.today:
                return 0
            pending = {item.key: item for item in self.task_records() if item.status == "pending"}
            resolved = 0
            for task in tasks:
                if task.complete is not True or not task.offer_id:
                    continue
                item = pending.pop(task.key, None)
                if item is None or (item.checked_at is not None and checked_at < item.checked_at):
                    continue
                self.data["task_records"][task.key] = TaskRecord(
                    task.key, task.title or item.title, "official_complete",
                    "官方任务卡已显示完成，未提供到账信息", checked_at, task.source or item.source,
                )
                resolved += 1
            if resolved:
                self.save()
            return resolved

    def is_task_done(self, key: str) -> bool:
        return key in self.tasks_done()

    def should_skip_task(self, key: str) -> bool:
        with self._lock:
            self._refresh_date()
            item = self.data["task_records"].get(key)
            return (key in self.data["tasks"] or key in self.data["legacy_tasks"]
                    or (item is not None and item.status in {"already_claimed", "official_complete"}))

    def is_task_attempted(self, key: str) -> bool:
        with self._lock:
            self._refresh_date()
            return key in self.data["attempted_tasks"] or key in self.data["legacy_tasks"]

    def task_attempts(self, key: str) -> int:
        with self._lock:
            self._refresh_date()
            if key in self.data["legacy_tasks"]:
                return max(1, int(self.data["task_attempts"].get(key, 0)))
            return int(self.data["task_attempts"].get(key, 0))

    def record_attempt(self, key: str) -> None:
        with self._lock:
            self._refresh_date()
            self.data["task_attempts"][key] = int(self.data["task_attempts"].get(key, 0)) + 1
            if key not in self.data["attempted_tasks"]:
                self.data["attempted_tasks"].append(key)
            self.save()

    def record_task(self, key: str) -> None:
        with self._lock:
            self._refresh_date()
            if key not in self.data["tasks"]:
                item = self.data["task_records"].get(key)
                if item:
                    self.record_task_result(replace(item, status="confirmed", reason="该任务已确认",
                                                    checked_at=time.time()))
                    return
                self.data["tasks"].append(key)
                self.save()

    def reset(self) -> bool:
        with self._lock:
            previous_date, previous_data = self.today, self.data
            self.today = quota_day()
            self.data = self._empty()
            if not self.save():
                self.today, self.data = previous_date, previous_data
                return False
        if self.logger:
            self.logger.info("今日状态已重置")
        return True
