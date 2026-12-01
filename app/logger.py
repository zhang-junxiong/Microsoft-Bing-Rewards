from __future__ import annotations

import re
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path

from .config import LOG_DIR

_LEVELS = {"DEBUG": 10, "INFO": 20, "WARN": 30, "ERROR": 40}
DISPLAY_LINE_LIMIT = 2000
LOG_RETENTION_DAYS = 14
SNAPSHOT_LIMIT = 50
_PRUNED: set[Path] = set()


def prune_logs(log_dir: Path, keep_days: int = LOG_RETENTION_DAYS,
               snapshot_limit: int = SNAPSHOT_LIMIT) -> None:
    """Drop old daily logs and cap diagnostic snapshots."""
    log_dir = Path(log_dir)
    try:
        resolved = log_dir.resolve()
    except OSError:
        return
    if resolved in _PRUNED:
        return
    _PRUNED.add(resolved)
    cutoff = time.time() - max(1, keep_days) * 86400
    try:
        for path in log_dir.glob("bing-rewards-[0-9]*.log"):
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink(missing_ok=True)
            except OSError:
                continue
        snapshots = []
        for path in log_dir.glob("snapshot-*.html"):
            try:
                snapshots.append((path.stat().st_mtime, path))
            except OSError:
                continue
        snapshots.sort(reverse=True)
        for index, (stamp, path) in enumerate(snapshots):
            if index < snapshot_limit and stamp >= cutoff:
                continue
            try:
                path.unlink(missing_ok=True)
            except OSError:
                continue
    except OSError:
        pass


class Logger:
    """Thread-safe logger that writes to a file and feeds a GUI queue."""

    def __init__(self, level: str = "INFO", log_dir: Path = LOG_DIR) -> None:
        self.threshold = _LEVELS.get(str(level).upper(), 20)
        self._pending: deque[str] = deque(maxlen=DISPLAY_LINE_LIMIT)
        self._pending_lock = threading.Lock()
        self._lock = threading.Lock()
        log_dir = Path(log_dir)
        log_dir.mkdir(parents=True, exist_ok=True)
        prune_logs(log_dir)
        self.file = log_dir / f"bing-rewards-{datetime.now():%Y%m%d}.log"

    def _write(self, level: str, message: str) -> None:
        if _LEVELS.get(level, 20) < self.threshold:
            return
        line = f"[{datetime.now():%H:%M:%S}] [{level}] {message}"
        with self._lock:
            with open(self.file, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
            with self._pending_lock:
                self._pending.append(line)

    def debug(self, msg: str) -> None:
        self._write("DEBUG", msg)

    def info(self, msg: str) -> None:
        self._write("INFO", msg)

    def warn(self, msg: str) -> None:
        self._write("WARN", msg)

    def error(self, msg: str) -> None:
        self._write("ERROR", msg)

    def drain(self) -> list[str]:
        with self._pending_lock:
            lines = list(self._pending)
            self._pending.clear()
            return lines

    def position(self) -> int:
        """Return the byte offset of the next entry in this process's log."""
        with self._lock:
            try:
                return self.file.stat().st_size
            except FileNotFoundError:
                return 0

    def read_range(self, filename: str, start: int, end: int) -> list[str]:
        """Read a bounded tail of a completed run, including runs from prior days."""
        if not re.fullmatch(r"bing-rewards-[0-9]{8}\.log", filename):
            raise ValueError("无效的日志文件名")
        if not 0 <= start <= end:
            raise ValueError("无效的日志区间")
        path = self.file.parent / filename
        with path.open("rb") as stream:
            if stream.seek(0, 2) < end:
                raise ValueError("日志文件已截断")
            # Cap synchronous disk I/O when a very long run is opened from the GUI.
            offset = max(start, end - 2 * 1024 * 1024)
            stream.seek(offset)
            data = stream.read(end - offset)
        if offset > start:
            _, _, data = data.partition(b"\n")
        return data.decode("utf-8", errors="replace").splitlines()[-DISPLAY_LINE_LIMIT:]
