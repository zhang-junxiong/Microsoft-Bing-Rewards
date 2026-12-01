"""Bounded live log and incremental rendering for the desktop text viewer."""
from __future__ import annotations

import re
import tkinter as tk
from bisect import bisect_left
from collections import deque
from itertools import islice

from .logger import DISPLAY_LINE_LIMIT

_HEADER = re.compile(r"^\[\d{2}:\d{2}:\d{2}\] \[(DEBUG|INFO|WARN|ERROR)\] ")


class LogBuffer:
    def __init__(self, limit: int = DISPLAY_LINE_LIMIT):
        self.rows: deque[tuple[str, str]] = deque(maxlen=limit)
        self.end = 0
        self._level = ""

    @property
    def start(self) -> int:
        return self.end - len(self.rows)

    def extend(self, messages: list[str]) -> None:
        for message in messages:
            for line in message.splitlines() or [""]:
                header = _HEADER.match(line)
                if header:
                    self._level = header[1]
                self.rows.append((self._level, line))
                self.end += 1

    def matching(self, cursor: int, level: str, query: str):
        first = max(cursor, self.start)
        for index, (severity, text) in enumerate(islice(self.rows, first - self.start, None), first):
            if level != "全部" and severity != level:
                continue
            if not query or query in text.casefold():
                yield index, text


class LogText(tk.Text):
    """Keep a stable logical-line anchor while entries arrive or expire."""

    def __init__(self, parent, **options):
        super().__init__(parent, **options)
        self._source: LogBuffer | None = None
        self._filters = ("", "")
        self._cursor = 0
        self._visible: list[int] = []
        self.restore_anchor: tuple[int, int] | None = None

    def reading_position(self) -> tuple[int, int] | None:
        if self._source is None:
            return self.restore_anchor
        if not self._visible or self.yview()[1] >= 0.999999:
            return None
        line, col = map(int, self.index("@0,0").split("."))
        return self._visible[min(line, len(self._visible)) - 1], col

    def render(self, source: LogBuffer, level: str, search: str) -> None:
        filters = (level, search.strip().casefold())
        rebuild = self._source is not source or self._filters != filters or self._cursor < source.start
        if not rebuild and self._cursor == source.end:
            return
        anchor = self.reading_position()
        if self._source is not None and self._source is not source:
            anchor = None
        added = list(source.matching(source.start if rebuild else self._cursor, *filters))
        expired = bisect_left(self._visible, source.start)
        self._source, self._filters, self._cursor = source, filters, source.end
        if not rebuild and not expired and not added and self._visible:
            return

        self.configure(state="normal")
        try:
            if rebuild or expired == len(self._visible):
                self.delete("1.0", "end")
                self._visible.clear()
            elif expired:
                self.delete("1.0", f"{expired + 1}.0")
                del self._visible[:expired]
            if added:
                separator = "\n" if self._visible else ""
                self.insert("end-1c", separator + "\n".join(text for _, text in added))
                self._visible.extend(index for index, _ in added)
            if not self._visible:
                message = "没有符合筛选条件的日志。" if source.rows else "暂无日志。"
                self.insert("1.0", message, "placeholder")
        finally:
            self.configure(state="disabled")
        if anchor is None:
            self.yview_moveto(1.0)
        elif self._visible:
            index, column = anchor
            row = min(bisect_left(self._visible, index), len(self._visible) - 1)
            self.yview(f"{row + 1}.{column if self._visible[row] == index else 0}")
