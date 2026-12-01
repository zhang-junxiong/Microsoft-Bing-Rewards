"""Desktop entry point for the manual Rewards edition."""
from __future__ import annotations

import os
import sys
import tkinter as tk
from hashlib import sha256
from pathlib import Path

from app.config import DATA_DIR
from app.manual_gui import ManualApp
from app.manual_reader import close_browsers
from app.window_signals import WindowSignal


def _check_home(root: tk.Tk) -> bool:
    """Map the ordinary home window and check its controls in the Tk event loop."""
    required = {"今日进度", "刷新今日进度", "本机搜索次数"}
    visible = set()

    def inspect():
        children = [root]
        while children:
            widget = children.pop()
            children.extend(widget.winfo_children())
            if widget.winfo_viewable() and "text" in widget.keys():
                visible.add(str(widget.cget("text")))
        root.quit()

    root.deiconify()
    root.after(200, inspect)
    root.mainloop()
    return root.winfo_viewable() and "手动操作版" in root.title() and required <= visible


def main() -> int:
    if "--check-package" in sys.argv:
        root = tk.Tk()
        try:
            ManualApp(root)
            return 0 if _check_home(root) else 1
        finally:
            root.destroy()
            close_browsers()

    # Full and Lite share one window for the same data directory. Isolated
    # data directories used in startup checks get independent Windows events.
    identity = os.path.normcase(str(Path(DATA_DIR).resolve()))
    name = "Local\\BingRewardsManual_" + sha256(identity.encode()).hexdigest()[:20]
    reminder = WindowSignal(name + "_reminder")
    wake = WindowSignal(name + "_home")
    try:
        remind = "--remind" in sys.argv
        if wake.already_open:
            (reminder if remind else wake).send_to_owner()
            return 0
        root = tk.Tk()
        app = ManualApp(root, remind=remind)

        def poll():
            if wake.consume():
                root.deiconify()
                root.lift()
            if reminder.consume():
                app.show_reminder()
            root.after(500, poll)

        root.after(500, poll)
        root.mainloop()
        return 0
    finally:
        close_browsers()
        wake.close()
        reminder.close()


if __name__ == "__main__":
    raise SystemExit(main())
