from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TASK_NAME = "BingRewardsDesktop"


def main() -> int:
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from app.config import Config

    config = Config.load()
    # Register the same checkout that supplied this installer. A previous
    # build left in dist/ may not understand the reminder command.
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    interpreter = pythonw if pythonw.exists() else Path(sys.executable)
    command = f'"{interpreter}" "{ROOT / "main.py"}" --remind'

    time_text = f"{config.schedule_hour:02d}:{config.schedule_minute:02d}"
    args = [
        "schtasks",
        "/Create",
        "/SC",
        "DAILY",
        "/TN",
        TASK_NAME,
        "/TR",
        command,
        "/ST",
        time_text,
        "/IT",
        "/F",
    ]
    print("注册 Windows 计划任务：")
    print("  " + " ".join(args))
    if "--dry-run" in sys.argv:
        print("dry-run：未实际创建计划任务。")
        return 0
    try:
        subprocess.run(args, check=True)
    except Exception as exc:
        print(f"注册失败：{exc}")
        print("可以手动在“任务计划程序”中创建，程序参数使用 --remind。")
        return 1
    print(f"已创建每日提醒 {TASK_NAME}，时间 {time_text}。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
