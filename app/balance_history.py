"""Persist balance samples per account and flag abnormal drops.

A 19,000-point drop is not something the automation can cause: Microsoft
Rewards' own 自动兑换 (auto-redeem) converts points into a gift card once the
goal is reached. The tool cannot switch that off, but it can notice it, keep a
local trail, and tell the user instead of silently showing a smaller number.
"""
from __future__ import annotations

import json
import tempfile
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable

from .balance import BalanceReading
from .config import DATA_DIR
from .logger import Logger

HISTORY_PATH = DATA_DIR / "balance-history.json"
MAX_SAMPLES = 200


@dataclass(frozen=True)
class BalanceSample:
    points: int
    checked_at: float
    source: str = ""
    auto_redeem: str = ""
    alerted: bool = False

    @classmethod
    def from_record(cls, value: dict) -> "BalanceSample | None":
        try:
            sample = cls(**value)
            if type(sample.points) is not int or sample.points < 0:
                return None
            if not isinstance(sample.checked_at, (int, float)) or sample.checked_at <= 0:
                return None
            return sample
        except (TypeError, ValueError):
            return None


@dataclass(frozen=True)
class BalanceEvent:
    kind: str  # drop | auto_redeem
    delta: int
    points: int
    message: str


class BalanceHistory:
    """A small, atomic JSON trail of balance readings per account."""

    def __init__(self, logger: Logger | None = None, path: Path = HISTORY_PATH) -> None:
        self.logger = logger
        self.path = Path(path)
        self._lock = threading.RLock()
        self._data: dict[str, list[BalanceSample]] = {}
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            if self.logger:
                self.logger.warn(f"读取积分历史失败，已忽略：{exc}")
            return
        if not isinstance(saved, dict):
            return
        accounts = saved.get("accounts")
        if not isinstance(accounts, dict):
            return
        for key, values in accounts.items():
            if not isinstance(key, str) or not isinstance(values, list):
                continue
            samples = [item for item in (BalanceSample.from_record(v) for v in values
                                         if isinstance(v, dict)) if item is not None]
            if samples:
                self._data[key] = samples[-MAX_SAMPLES:]

    def _save(self) -> bool:
        temp_path = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.path.parent, delete=False
            ) as stream:
                temp_path = Path(stream.name)
                json.dump(
                    {"accounts": {key: [asdict(item) for item in values]
                                  for key, values in self._data.items()}},
                    stream, ensure_ascii=False, indent=2,
                )
            temp_path.replace(self.path)
            return True
        except OSError as exc:
            if self.logger:
                self.logger.warn(f"保存积分历史失败：{exc}")
            return False
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)

    def samples(self, key: str, limit: int = 8) -> list[BalanceSample]:
        """Return the newest samples first."""
        with self._lock:
            values = self._data.get(key, [])
            return list(reversed(values[-limit:]))

    def last(self, key: str) -> BalanceSample | None:
        with self._lock:
            values = self._data.get(key)
            return values[-1] if values else None

    def record(
        self,
        key: str,
        reading: BalanceReading,
        *,
        drop_threshold: int = 500,
    ) -> list[BalanceEvent]:
        """Append a reading and return any events worth telling the user about."""
        if not key or not reading.ok:
            return []
        points = int(reading.points)
        with self._lock:
            values = list(self._data.get(key, []))
            previous = values[-1] if values else None
            events: list[BalanceEvent] = []
            alerted = False
            if previous is not None and points < previous.points:
                delta = points - previous.points
                if drop_threshold > 0 and abs(delta) >= drop_threshold and not previous.alerted:
                    alerted = True
                    events.append(BalanceEvent(
                        "drop", delta, points,
                        f"积分减少 {abs(delta):,}（{previous.points:,} → {points:,}）",
                    ))
            if reading.auto_redeem and (
                previous is None or previous.auto_redeem != reading.auto_redeem
            ):
                events.append(BalanceEvent(
                    "auto_redeem", 0, points,
                    f"官网「自动兑换」已开启：{reading.auto_redeem}",
                ))
            sample = BalanceSample(
                points=points,
                checked_at=max(
                    float(reading.checked_at or time.time()),
                    previous.checked_at if previous is not None else 0.0,
                ),
                source=reading.source,
                auto_redeem=reading.auto_redeem,
                alerted=alerted,
            )
            if previous is not None and previous.points == points and (
                abs(sample.checked_at - previous.checked_at) < 60
            ):
                # Same reading moments later: refresh the timestamp only.
                values[-1] = BalanceSample(
                    points, sample.checked_at, sample.source or previous.source,
                    sample.auto_redeem or previous.auto_redeem, previous.alerted,
                )
            else:
                values.append(sample)
            self._data[key] = values[-MAX_SAMPLES:]
            self._save()
            return events

    def prune(self, keys: Iterable[str]) -> None:
        """Drop accounts that no longer exist."""
        keep = set(keys)
        with self._lock:
            removed = [key for key in self._data if key not in keep]
            for key in removed:
                self._data.pop(key, None)
            if removed:
                self._save()
