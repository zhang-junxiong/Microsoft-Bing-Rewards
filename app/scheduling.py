from __future__ import annotations

import math
import random
from datetime import date, datetime, time, timedelta


class DailyReminder:
    """Keep one Tk timer for the next local calendar occurrence."""

    def __init__(self, root, on_due, on_next_time, clock=datetime.now, randint=random.randint):
        self.root = root
        self.on_due = on_due
        self.on_next_time = on_next_time
        self.clock = clock
        self.randint = randint
        self._settings: tuple[time, int] | None = None
        self._timer: str | None = None
        self._last_day: date | None = None

    def configure(self, enabled: bool, hour: int, minute: int, jitter: int) -> None:
        if enabled and (type(jitter) is not int or not 0 <= jitter <= 180):
            raise ValueError("定时随机偏移需为 0–180 之间的整数")
        settings = (time(hour, minute), jitter) if enabled else None
        if settings == self._settings:
            return
        if self._timer is not None:
            self.root.after_cancel(self._timer)
            self._timer = None
        self._settings = settings
        if settings is None:
            self.on_next_time(None)
        else:
            self._schedule_next()

    def _schedule_next(self) -> None:
        assert self._settings is not None
        at, jitter = self._settings
        now = self.clock()
        day = now.date()
        if self._last_day is not None:
            day = max(day, self._last_day + timedelta(days=1))
        while True:
            offset = self.randint(-jitter, jitter)
            target = datetime.combine(day, at) + timedelta(minutes=offset)
            if target > now:
                break
            day += timedelta(days=1)

        def fire() -> None:
            self._timer = None
            self._last_day = day
            self._schedule_next()
            self.on_due()

        delay_ms = math.ceil((target - now).total_seconds() * 1000)
        self._timer = self.root.after(delay_ms, fire)
        self.on_next_time(target)
