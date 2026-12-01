from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

from app.window_signals import WindowSignal as _ReminderSignal

_MUTEX = None
_MUTEX_NAME = "BingRewardsDesktop_SingleInstance_v02"
_ERROR_ALREADY_EXISTS = 183


def _acquire_single_instance() -> bool:
    global _MUTEX
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [
            wintypes.LPVOID,
            wintypes.BOOL,
            wintypes.LPCWSTR,
        ]
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        _MUTEX = kernel32.CreateMutexW(None, False, _MUTEX_NAME)
        return bool(_MUTEX) and ctypes.get_last_error() == _ERROR_ALREADY_EXISTS
    except Exception:
        return False


def main() -> None:
    if "--selftest" in sys.argv:
        from app.selftest import run

        check_package = "--check-package" in sys.argv
        try:
            ok = run(package_check=check_package,
                     require_browser=not (check_package and "--lite" in sys.argv))
        except Exception as exc:
            print(f"自检未通过：{exc}", file=sys.stderr)
            ok = False
        sys.exit(0 if ok else 1)

    if "--paths" in sys.argv:
        from app.config import APP_DIR, DATA_DIR, migrate_legacy_data

        print(f"APP_DIR : {APP_DIR}")
        print(f"DATA_DIR: {DATA_DIR}")
        print(f"migrated: {migrate_legacy_data()}")
        return

    remind = "--remind" in sys.argv or "--auto" in sys.argv
    # Publish the event before acquiring the instance mutex. A reminder arriving
    # during migration or GUI construction stays signalled until Tk consumes it.
    signal = _ReminderSignal()
    try:
        if _acquire_single_instance():
            if remind and signal.send_to_owner():
                return
            import tkinter as tk
            from tkinter import messagebox

            root = tk.Tk()
            root.withdraw()
            if remind:
                messagebox.showinfo(
                    "Bing Rewards Desktop · 每日提醒",
                    "已到设置的时间。请从系统托盘打开概览，查看当前档案和今日进度。",
                    parent=root,
                )
            else:
                messagebox.showinfo("提示", "程序已经在运行中，请勿重复启动。", parent=root)
            root.destroy()
            return

        # Older builds kept config/login next to the exe; rebuilds wiped them.
        from app.config import migrate_legacy_data
        migrate_legacy_data()
        from app.gui import App

        App(remind=remind, reminder_pending=signal.consume).run()
    finally:
        signal.close()


if __name__ == "__main__":
    main()
