from __future__ import annotations

from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory

from . import __version__
from .browser import preferred_chrome
from .config import APP_DIR, DATA_DIR, LOG_DIR, Config
from .logger import Logger
from .state import DailyState
from .word_provider import WordProvider


def run(*, package_check: bool = False, require_browser: bool = True) -> bool:
    print(f"Bing Rewards Desktop selftest v{__version__}")
    print(f"程序目录：{APP_DIR}")
    print(f"数据目录：{DATA_DIR}")
    ok = True

    playwright_missing = find_spec("playwright") is None
    print("Playwright：" + ("未安装" if playwright_missing else "已安装"))
    ok = ok and not playwright_missing

    pystray_missing = find_spec("pystray") is None
    print("系统托盘：" + ("未安装" if pystray_missing else "已安装"))
    ok = ok and not pystray_missing

    cfg = Config()
    try:
        cfg.validate()
        print("配置校验：通过")
    except Exception as exc:
        print(f"配置校验：失败（{exc}）")
        ok = False

    logger = Logger("DEBUG", LOG_DIR)
    words = WordProvider(logger).generate(5, "local")
    print(f"中文搜索词：{len(words)} 个，示例：{words[:3]}")
    if len(words) != 5:
        ok = False
    en_words = WordProvider(logger).generate(5, "local", "en")
    print(f"英文搜索词：{len(en_words)} 个，示例：{en_words[:2]}")
    if len(en_words) != 5:
        ok = False

    browser = preferred_chrome()
    print(f"使用 Chrome：{browser or '未找到'}")
    if not browser and require_browser:
        print("提示：请先安装 Chrome 或 Edge，或在设置中指定浏览器。")
        ok = False

    with TemporaryDirectory() as temp_dir:
        state = DailyState(logger, Path(temp_dir) / "state.json")
        state.record_search()
        state.record_task("selftest-task")
        if state.searches_done() != 1 or not state.is_task_done("selftest-task"):
            print("每日状态持久化：失败")
            ok = False
        else:
            print("每日状态持久化：通过")

    print("日志输出：")
    for line in logger.drain():
        print("  " + line)

    if package_check:
        import tkinter as tk
        from .gui import App
        from .tray import TrayIcon

        root = tk.Tk()
        root.withdraw()
        try:
            App(root)
            root.update_idletasks()
            TrayIcon._make_image().load()
        finally:
            root.destroy()
    print("自检结果：" + ("通过" if ok else "失败"))
    return ok
