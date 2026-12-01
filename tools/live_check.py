"""Live check against the real Rewards account.

Read-only by default: login state, points, task list, dashboard card matching,
dapi token. Nothing is clicked.

  python tools/live_check.py
  python tools/live_check.py --task 2      # really run the 2nd pending task
  python tools/live_check.py --close       # close the browser this tool opened
"""
from __future__ import annotations

import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from app.browser import BrowserController  # noqa: E402
from app.config import DATA_DIR, Config  # noqa: E402
from app.logger import Logger  # noqa: E402
from app.profiles import profile_key  # noqa: E402
from app.rewards_api import DapiClient, RewardsAPI  # noqa: E402
from app.task_runner import TaskRunner  # noqa: E402


class EchoLogger(Logger):
    def _write(self, level: str, message: str) -> None:
        super()._write(level, message)
        if level != "DEBUG":
            print(f"  [{level}] {message}")


def line(task) -> str:
    return (
        f"{task.title[:44]:<46} type={task.task_type or '-':<12} "
        f"done={str(task.complete):<5} pts={task.point_max:<3} id={task.offer_id[:16]}"
    )


def pending_tasks(snapshot) -> list:
    if snapshot is None:
        return []
    return [t for t in snapshot.tasks if not t.complete and not t.is_search]


def collect_cards(controller, page, tries: int = 8) -> list[dict]:
    cards: list[dict] = []
    for _ in range(tries):
        cards = controller.task_cards(page)
        if cards:
            break
        page.wait_for_timeout(1000)
    return cards


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--task", type=int, default=0)
    parser.add_argument("--close", action="store_true")
    args = parser.parse_args()

    config = Config.load()
    logger = EchoLogger(config.log_level)
    controller = BrowserController(
        logger,
        browser_path=config.browser_path or "",
        profile_dir=config.profile_dir,
        debug_port=config.debug_port,
        headless=False,
        region=config.region,
        proxy_server=config.proxy_server,
    )

    if args.close:
        page = controller.start()
        try:
            cdp = page.context.new_cdp_session(page)
            cdp.send("Browser.close")
        finally:
            controller.detach()
        print("browser closed")
        return 0

    print(f"DATA_DIR : {DATA_DIR}")
    print(f"profile  : {controller.profile_dir}")
    print(f"chrome   : {controller.browser_path}")

    page = controller.start()
    try:
        print("\n=== 登录检查 ===")
        ok, message = controller.check_login(page)
        print(("已登录" if ok else "未登录"), "|", message, "|", page.url)

        api = RewardsAPI(logger)
        snapshot = api.get_snapshot(page)
        print("\n=== Rewards 数据 ===")
        if snapshot is None:
            print("读取失败：", api.last_error)
            print("\n浏览器保持打开，可在窗口里手动登录后重新运行本脚本。")
            return 2
        print(f"积分 {snapshot.points} | 地区 {snapshot.country} | 任务 {len(snapshot.tasks)}")

        daily = [t for t in snapshot.tasks if t.source == "daily"]
        print(f"\nDaily Set 共 {len(daily)} 项：")
        for task in daily:
            print("  " + line(task))

        pending = pending_tasks(snapshot)
        print(f"\n未完成任务 {len(pending)} 项：")
        for index, task in enumerate(pending, 1):
            print(f"  {index:>2}. " + line(task))

        print("\n=== dashboard 任务卡 ===")
        controller.goto_dashboard(page)
        cards = collect_cards(controller, page)
        print(f"可点击卡片 {len(cards)} 个")
        for card in cards[:8]:
            print(f"  [{card['index']}] {(card.get('text') or '')[:64]!r}")

        print("\n=== 任务 -> 卡片匹配（只匹配，不点击）===")
        for index, task in enumerate(pending[:10], 1):
            card = controller._match_task_card(cards, task)
            where = f"卡片 [{card['index']}]" if card else "未匹配到卡片"
            print(f"  {index:>2}. {where:<12} <- {task.title[:40]}")

        print("\n=== dapi token ===")
        token = config.profile_tokens.get(profile_key(controller.profile_dir), "")
        if token:
            print(f"使用本地保存的 token（长度 {len(token)}）")
        else:
            token = api.discover_access_token(page) or ""
            print("本地无 token；浏览器发现" + ("成功" if token else "失败"))
        if token:
            country = snapshot.country or (
                config.region if config.region in ("cn", "us") else "cn"
            )
            dapi = DapiClient(logger, token, country)
            print("validate :", dapi.validate())
            data = dapi.get_data()
            if data:
                balance = (data.get("balance") or {})
                print("dapi /me : ok | balance =", balance.get("available") or balance)
            else:
                print("dapi /me : 失败")

        if args.task:
            if not (1 <= args.task <= len(pending)):
                print(f"\n任务序号超出范围（1-{len(pending)}）")
                return 2
            target = pending[args.task - 1]
            print(f"\n=== 实际执行任务 {args.task}：{target.title} ===")
            runner = TaskRunner(logger, config, controller, api)
            before = snapshot.points
            outcome = runner._click_and_verify(page, target)
            print(f"结果：{outcome.status} | {outcome.message}")
            after = api.get_snapshot(page)
            if after is not None:
                delta = None if before is None or after.points is None else after.points - before
                print(f"积分：{before} -> {after.points}（变化 {delta}）")
                remaining = pending_tasks(after)
                print(f"剩余未完成任务：{len(remaining)}")
        return 0
    finally:
        controller.detach()
        print("\n浏览器保持打开（便于手动登录）。要关闭请运行：")
        print("  python tools/live_check.py --close")


if __name__ == "__main__":
    raise SystemExit(main())
