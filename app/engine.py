from __future__ import annotations

import math
import random
import threading
import time
from pathlib import Path

from .accounts import Account, load_accounts
from .balance import BalanceReading
from .balance_history import BalanceHistory
from .browser import BrowserController
from .config import DATA_DIR, Config
from .logger import Logger
from .notify import send_webhook
from .profiles import (
    AccountBindings,
    AccountIdentity,
    ChooseAccount,
    ProfileNames,
    profile_key,
    profile_path,
)
from .rewards_api import RewardsAPI
from .state import DailyState, RunSummary, TaskRecord, minutes_to_quota_reset
from .task_runner import TaskRunner
from .word_provider import WordProvider


def _as_reading(value) -> BalanceReading:
    """Never trust a stubbed/foreign return value to behave like a reading."""
    if isinstance(value, BalanceReading):
        return value
    return BalanceReading(None, error="积分读取不可用")


def plan_cycle(
    needed: int,
    minutes_left: float,
    interval_minutes: float,
    base_per_cycle: int,
    hard_cap: int = 10,
) -> tuple[int, float]:
    """Spread remaining searches across the time left before the quota resets."""
    needed = max(0, int(needed))
    base = max(1, int(base_per_cycle))
    interval = max(5.0, float(interval_minutes))
    if needed == 0:
        return 0, interval
    minutes_left = max(0.0, float(minutes_left))
    cycles_left = max(1, int(minutes_left // interval)) if minutes_left else 1
    per_cycle = min(int(hard_cap), max(base, math.ceil(needed / cycles_left)))
    if per_cycle * cycles_left < needed:
        cycles_needed = max(1, math.ceil(needed / per_cycle))
        interval = max(5.0, minutes_left / cycles_needed - 1.0)
    if minutes_left and minutes_left < interval + 2:
        interval = max(5.0, minutes_left - 2.0)
    return per_cycle, interval


class AutomationEngine:
    """Runs tasks and searches in a background thread with pause/stop support."""
    def __init__(self, config: Config, logger: Logger) -> None:
        self.config = config
        self.logger = logger
        self._states: dict[str, DailyState] = {}
        self._lock = threading.Lock()
        self.bindings = AccountBindings(DATA_DIR / "account-bindings.json")
        self.names = ProfileNames(DATA_DIR / "profile-names.json")
        self.balances = BalanceHistory(logger, DATA_DIR / "balance-history.json")
        self.names.seed(config.profile_account_names)
        self.identity_callback: ChooseAccount | None = None
        self.identity_pending: set[Path] = set()
        self.state_store = self.state_for_profile(config.profile_dir)
        self.running_profile: Path | None = None
        self.stop_event = threading.Event()
        self._attention_reason = ""
        self.pause_event = threading.Event()
        self._thread: threading.Thread | None = None
        self.state = "idle"
        self.phase = ""
        self.current = 0
        self.total = 0
        self.alert_callback = None
        self.profile_override: str | None = None
        self.account_names: dict[Path, str] = {}

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> bool:
        if self.is_running():
            return False
        try:
            self.config.validate()
        except Exception as exc:
            self.logger.error(f"配置无效，无法开始：{exc}")
            return False
        self.stop_event.clear()
        self._attention_reason = ""
        self.pause_event.clear()
        with self._lock:
            self.state = "running"
            self.phase = "准备中"
            self.current = 0
            self.total = int(self.config.search_count)
        self._thread = threading.Thread(target=self._run, name="account-runner", daemon=False)
        self._thread.start()
        return True

    def stop(self) -> None:
        if not self.is_running():
            return
        self.stop_event.set()
        self.pause_event.clear()
        with self._lock:
            self.state = "stopping"

    def toggle_pause(self) -> bool:
        """Return True when the engine becomes paused, False when resumed."""
        if not self.is_running() or self.stop_event.is_set():
            return False
        if self.pause_event.is_set():
            self.pause_event.clear()
            with self._lock:
                self.state = "running"
            return False
        self.pause_event.set()
        with self._lock:
            self.state = "paused"
        return True

    def reset_today(self, profile: str | Path) -> bool:
        return self.state_for_profile(profile).reset()

    def record_balance(
        self, key: str, reading: BalanceReading, *, notify: bool = True
    ) -> str:
        """Store a balance sample and report drops / auto-redeem in plain words."""
        if not key or not reading.ok:
            return ""
        try:
            threshold = int(self.config.balance_drop_alert)
        except (TypeError, ValueError):
            threshold = 500
        events = self.balances.record(key, reading, drop_threshold=threshold)
        notes: list[str] = []
        for event in events:
            if event.kind == "auto_redeem":
                message = (
                    f"{event.message}。积分达到目标后会被自动扣除，"
                    "如需保留积分，请到官网兑换页关闭「自动兑换」。"
                )
                self.logger.warn(message)
            else:
                message = (
                    f"积分异常减少：{event.message}。若并非本人操作，"
                    "多半是官网「自动兑换」已触发，请到官网查看兑换记录。"
                )
                self.logger.warn(message)
            notes.append(message)
        if notes and notify and self.config.webhook_enabled and self.config.webhook_url:
            send_webhook(
                self.logger, self.config.webhook_url, "Bing Rewards 积分提醒",
                "\n".join(notes),
            )
        return "；".join(notes)

    def _handle_anomaly(self, message: str) -> None:
        if self.stop_event.is_set():
            return
        if self.config.run_headless:
            self._attention_reason = "官网需要人工处理，请打开奖励页检查后重新运行"
            self.stop_event.set()
            with self._lock:
                self.state = "stopping"
                self.phase = self._attention_reason
            self.logger.warn(f"{self._attention_reason}：{message}")
        else:
            self.pause_event.set()
            with self._lock:
                self.state = "paused"
                self.phase = "异常暂停"
            self.logger.warn(f"任务已因异常暂停：{message}")
        if self.alert_callback is not None:
            try:
                self.alert_callback(message)
            except Exception:
                pass

    def _wait_if_paused(self) -> None:
        while self.pause_event.is_set() and not self.stop_event.is_set():
            time.sleep(0.2)

    def _checkpoint(self) -> bool:
        if self.stop_event.is_set():
            return False
        self._wait_if_paused()
        return not self.stop_event.is_set()

    def _wait_cycle(self, cycles: int, minutes: float | None = None) -> bool:
        """Sleep between gentle cycles; stop interrupts, phase shows a countdown."""
        base = max(5.0, float(self.config.cycle_interval_minutes if minutes is None else minutes))
        delay = random.uniform(base * 60 * 0.8, base * 60 * 1.2)
        self.logger.info(f"第 {cycles} 轮结束，{delay / 60:.0f} 分钟后开始下一轮")
        deadline = time.time() + delay
        while time.time() < deadline:
            if self.stop_event.wait(1.0):
                return False
            self._wait_if_paused()
            left = max(0, int(deadline - time.time()))
            with self._lock:
                self.phase = f"挂机 · 下一轮约 {left // 60} 分 {left % 60} 秒后"
        return True

    def account_key(self, directory: str | Path) -> str:
        return self.bindings.active_key(directory)

    def account_label(self, directory: str | Path) -> str:
        return self.bindings.active_label(directory)

    def display_name(self, directory: str | Path) -> str:
        """Return the signed-in name for display; ownership stays in bindings."""
        profile = profile_path(directory)
        return (self.account_names.get(profile)
                or self.names.get(profile)
                or self.bindings.active_label(profile)
                or "")

    def invalidate_identity(self, directory: str | Path) -> None:
        profile = profile_path(directory)
        self.identity_pending.add(profile)
        self.account_names.pop(profile, None)

    def verify_account(self, directory: str | Path, identity: AccountIdentity,
                       choose: ChooseAccount | None, *, manual: bool = False) -> str | None:
        profile = profile_path(directory)
        self.invalidate_identity(profile)
        legacy_key = profile_key(profile)
        legacy = self._state_for_key(profile, legacy_key)
        has_legacy = (legacy.path.exists() or legacy_key in self.config.profile_tokens
                      or legacy_key in self.config.profile_account_names)
        key = self.bindings.resolve(profile, identity, choose, has_legacy,
                                    previous_name=self.names.get(profile, refresh=True),
                                    protected_keys=self.config.profile_tokens, manual=manual)
        if key:
            self.identity_pending.discard(profile)
            self.account_names[profile] = identity.display_name or self.account_label(profile)
            if identity.display_name:
                try:
                    self.names.set(profile, identity.display_name)
                except (OSError, ValueError) as exc:
                    self.logger.warn(f"无法保存账号显示名：{exc}")
        return key

    def state_for_profile(self, directory: str | Path) -> DailyState:
        profile = profile_path(directory)
        return self._state_for_key(profile, self.account_key(profile))

    def _state_for_key(self, profile: Path, key: str) -> DailyState:
        with self._lock:
            if key not in self._states:
                state_file = DATA_DIR / "states" / "by-profile" / f"{key}.json"
                if key == profile_key(profile) and not state_file.exists():
                    state_file = self._migrate_state(profile, state_file)
                self._states[key] = DailyState(self.logger, state_file)
            return self._states[key]

    def _migrate_state(self, profile: Path, destination: Path) -> Path:
        legacy = DATA_DIR / "states" / (profile.name + ".json")
        if legacy.is_file():
            builtin = profile_path(DATA_DIR / "browser-profile")
            standard = profile_path(DATA_DIR / "profiles" / profile.name)
            known = {builtin, profile_path(self.config.profile_dir)}
            if standard.is_dir():
                known.add(standard)
            known.update(profile_path(DATA_DIR / "profiles" / name.strip())
                         for name in self.config.account_profiles.split(",")
                         if name.strip() and name.strip() != "default")
            known.update(profile_path(account.profile_dir) for account in
                         load_accounts(self.config.accounts_file, enabled_only=False))
            matches = {path for path in known if path.name.casefold() == profile.name.casefold()}
            if matches != {profile} or profile not in {builtin, standard}:
                self.logger.warn("旧版记录不能唯一对应到标准档案，保留原文件供核对。")
                return destination
        elif profile == profile_path(DATA_DIR / "browser-profile"):
            legacy = DATA_DIR / "state.json"
        if legacy.is_file():
            try:
                destination.parent.mkdir(parents=True, exist_ok=True)
                legacy.rename(destination)
            except OSError as exc:
                self.logger.warn(f"暂时无法迁移已识别的档案记录，继续使用原文件：{exc}")
                return legacy
        return destination

    def _on_task_progress(self, current: int, total: int, label: str) -> None:
        with self._lock:
            self.phase = f"任务：{label}" if label else "任务"
            self.current = current
            self.total = total

    def _run(self) -> None:
        try:
            if self.config.run_all_accounts:
                by_directory = {}
                for account in load_accounts(self.config.accounts_file, self.logger):
                    by_directory.setdefault(profile_path(account.profile_dir), account)
                accounts = list(by_directory.values())
                if not accounts:
                    self.logger.warn("账号列表中没有可用的启用账号，本次运行已结束。")
                    return
                total = len(accounts)
                for index, account in enumerate(accounts, 1):
                    if self.stop_event.is_set():
                        break
                    with self._lock:
                        self.phase = f"账号 {index}/{total} · {account.name}"
                        self.current = index - 1
                        self.total = total
                    self._run_account(account, self.config.debug_port + (index - 1) * 2)
            else:
                directory = self.profile_override or self.config.profile_dir
                account = Account(
                    self.display_name(directory) or "未登录账号",
                    directory,
                    self.config.proxy_server,
                )
                self._run_account(account, self.config.debug_port)
        except Exception as exc:
            self.logger.error(f"执行失败：{exc}")
        finally:
            with self._lock:
                self.state = "idle"
                self.phase = ""
                self.current = 0
                self.total = 0
            self.logger.info("任务结束")

    def _run_account(self, account: Account, debug_port: int) -> None:
        controller: BrowserController | None = None
        initial_points: int | None = None
        final_points: int | None = None
        task_confirmed = 0
        task_attempted = 0
        task_already_claimed = 0
        run_tasks: dict[str, str] = {}
        search_ok = 0
        search_failed = 0
        status, detail = "失败", "运行未能完成，详见本次日志"
        incomplete_reason = ""
        balance_notes: list[str] = []
        auto_redeem = ""
        store = self.state_for_profile(account.profile_dir)
        # A failure before sign-in belongs to this browser directory only.
        # Preserve an existing account's last run until its identity is verified.
        save_summary = not self.account_label(account.profile_dir) and not store.path.exists()
        log_start = self.logger.position()
        who = self.display_name(account.profile_dir) or account.name or "未登录账号"

        def record_result(item: TaskRecord) -> None:
            nonlocal task_attempted, task_confirmed, task_already_claimed
            store.record_task_result(item)
            previous = run_tasks.get(item.key)
            if not item.supersedes(previous):
                return
            run_tasks[item.key] = item.status
            task_attempted = len(run_tasks)
            task_confirmed = sum(status == "confirmed" for status in run_tasks.values())
            task_already_claimed = sum(status == "already_claimed" for status in run_tasks.values())

        try:
            self.state_store = store
            self.running_profile = profile_path(account.profile_dir)
            self.invalidate_identity(self.running_profile)
            self.logger.info(
                f"开始运行：{who} | 档案={Path(account.profile_dir).name}"
            )
            controller = BrowserController(
                logger=self.logger,
                browser_path=self.config.browser_path,
                profile_dir=account.profile_dir,
                debug_port=debug_port,
                headless=self.config.run_headless,
                region=self.config.region,
                proxy_server=account.proxy,
                stop_event=self.stop_event,
            )
            controller.anomaly_callback = self._handle_anomaly
            if not self._checkpoint():
                return
            page = controller.start()
            api = RewardsAPI(self.logger, self.stop_event)

            if not self._checkpoint():
                return
            ok, message = controller.check_login(page)
            self.logger.info(message)
            if not ok:
                if self.config.run_headless:
                    detail = "请点击「打开奖励页并登录」，完成登录后重新运行"
                    self.logger.warn(detail)
                    return
                self.logger.warn("给你 15 秒时间在浏览器中登录，任务随后继续...")
                if self.stop_event.wait(15):
                    return
                ok, message = controller.check_login(page)
                self.logger.info(message)
                if not ok:
                    detail = "未检测到登录状态"
                    self.logger.error("仍未检测到登录状态，跳过该账号。")
                    return

            if not self._checkpoint():
                return
            identity = controller.read_account_identity(page)
            save_summary = False
            key = self.verify_account(account.profile_dir, identity, self.identity_callback)
            if not key:
                detail = "账号身份尚未确认，请核对当前账号记录"
                self.logger.warn(detail)
                return
            store = self.state_for_profile(account.profile_dir)
            self.state_store = store
            save_summary = True
            who = self.display_name(account.profile_dir) or account.name or "未登录账号"
            label = self.account_label(account.profile_dir)
            self.logger.info(f"当前账号：{who}" + (f" | 本地记录：{label}" if label else ""))

            if not self._checkpoint():
                return
            api.token = controller.known_token()
            # A full read also opens the Bing flyout, which reports the
            # account's 自动兑换 state next to the balance.
            start_reading = _as_reading(api.read_balance(page, full=True))
            auto_redeem = start_reading.auto_redeem
            if start_reading.ok:
                self.logger.info(
                    f"积分余额：{start_reading.points:,}"
                    f"（来源 {start_reading.source or '未知'}）"
                )
                note = self.record_balance(key, start_reading)
                if note:
                    balance_notes.append(note)
            else:
                self.logger.warn(f"本次未能读取积分余额：{start_reading.error}")
            snapshot = api.get_snapshot(page)
            if snapshot is not None:
                initial_points = (
                    snapshot.points if snapshot.points is not None else start_reading.points
                )
                self.logger.info(
                    f"Rewards 数据已读取 | 积分={snapshot.points if snapshot.points is not None else '未知'} "
                    f"| 任务={len(snapshot.tasks)}"
                )
            else:
                initial_points = start_reading.points
                self.logger.warn("初始进度未能读取，本次起始积分未知。")

            runner = None
            if self.config.enable_tasks:
                runner = TaskRunner(
                    logger=self.logger,
                    config=self.config,
                    account_key=key,
                    controller=controller,
                    api=api,
                    checkpoint=self._checkpoint,
                    wait_if_paused=self._wait_if_paused,
                    on_progress=self._on_task_progress,
                    is_done=self.state_store.should_skip_task,
                    was_attempted=self.state_store.is_task_attempted,
                    attempts=self.state_store.task_attempts,
                    on_snapshot=self.state_store.reconcile_completed,
                    on_record=record_result,
                    stop_event=self.stop_event,
                )

            gentle = bool(self.config.gentle_mode)
            cycles = 0
            stalled = 0
            no_gain_cycles = 0
            search_suspended = False
            previous_cycle_points: int | None = None
            searches_last_cycle = 0
            target = int(self.config.search_count)
            while True:
                if not self._checkpoint():
                    break
                cycles += 1
                page = controller.ensure_page(page)
                done_before = (
                    self.state_store.searches_done()
                    if self.config.skip_completed_today
                    else search_ok
                )
                needed = max(0, target - done_before)
                minutes_left = minutes_to_quota_reset()
                if gentle:
                    task_budget = random.randint(
                        max(1, int(self.config.cycle_tasks) - 1),
                        max(1, int(self.config.cycle_tasks)),
                    )
                    planned, wait_minutes = plan_cycle(
                        0 if search_suspended else needed,
                        minutes_left,
                        self.config.cycle_interval_minutes,
                        self.config.cycle_searches,
                    )
                    search_budget = planned
                    if needed and not search_suspended:
                        capacity = planned * max(1, int(minutes_left // wait_minutes))
                        self.logger.info(
                            f"本轮计划：搜索 {planned} 次 · 今日 {done_before}/{target} · "
                            f"距配额重置约 {minutes_left / 60:.1f} 小时"
                        )
                        if capacity < needed:
                            self.logger.warn(
                                f"距配额重置仅 {minutes_left:.0f} 分钟，"
                                f"剩余 {needed} 次搜索可能无法全部完成"
                            )
                else:
                    task_budget = None
                    search_budget = None

                outcomes: list = []
                cycle_confirmed = 0
                cycle_search_ok = 0
                if runner is not None:
                    outcomes = runner.run(page, limit=task_budget)
                    incomplete_reason = "任务列表未完整读取" if runner.last_listing_failed else ""
                    cycle_confirmed = sum(
                        1 for item in outcomes if item.status == "confirmed"
                    )

                if gentle:
                    cycle_points = runner.last_points if runner is not None else api.get_points(page)
                    if not isinstance(cycle_points, int):
                        cycle_points = None
                    if (searches_last_cycle and previous_cycle_points is not None
                            and cycle_points is not None):
                        if cycle_points <= previous_cycle_points:
                            no_gain_cycles += 1
                            self.logger.warn(
                                f"上一轮搜索后积分未增加（{previous_cycle_points} → "
                                f"{cycle_points}），连续 {no_gain_cycles} 轮"
                            )
                        else:
                            no_gain_cycles = 0
                    previous_cycle_points = cycle_points
                    if no_gain_cycles >= 2 and not search_suspended:
                        search_suspended = True
                        search_budget = 0
                        self.logger.warn(
                            "连续 2 轮搜索后积分未增加，判断今日搜索配额可能已满，"
                            "暂停搜索（任务阶段继续）"
                        )

                if not self._checkpoint():
                    break
                page = controller.ensure_page(page)
                done_searches = (
                    self.state_store.searches_done()
                    if self.config.skip_completed_today
                    else search_ok
                )
                remaining = max(0, target - done_searches)
                if search_budget is not None:
                    remaining = min(remaining, search_budget)
                words = (
                    WordProvider(self.logger).generate(
                        remaining, self.config.word_source, self.config.word_language
                    )
                    if remaining > 0
                    else []
                )
                if remaining == 0 and cycles == 1:
                    self.logger.info("今日搜索次数已完成，跳过搜索。")

                if gentle:
                    with self._lock:
                        self.total = int(self.config.search_count)
                        self.current = self.state_store.searches_done()
                else:
                    total = task_attempted + len(words)
                    with self._lock:
                        self.total = total
                        self.current = task_attempted

                if not words and not outcomes:
                    if cycles == 1 and not incomplete_reason:
                        self.logger.info("今日没有待执行的任务或搜索。")
                    break

                for index, term in enumerate(words, 1):
                    if not self._checkpoint():
                        break
                    with self._lock:
                        self.phase = "搜索"
                        if gentle:
                            self.current = self.state_store.searches_done()
                            self.total = int(self.config.search_count)
                        else:
                            self.current = task_attempted + index - 1
                    if gentle:
                        self.logger.info(
                            f"搜索 {index}/{len(words)}（今日 "
                            f"{self.state_store.searches_done()}/{self.config.search_count}）{term}"
                        )
                    else:
                        self.logger.info(
                            f"搜索 [{task_attempted + index}/{total}] {term}"
                        )
                    ok, message = controller.search(
                        page,
                        term,
                        type_delay_ms=self.config.type_delay_ms,
                        enable_scroll=self.config.enable_scroll,
                        retries=self.config.search_retries,
                    )
                    if not ok and "closed" in str(message).lower():
                        page = controller.ensure_page(page)
                        self.logger.warn("页面已关闭，已重新连接浏览器并重试本次搜索")
                        ok, message = controller.search(
                            page,
                            term,
                            type_delay_ms=self.config.type_delay_ms,
                            enable_scroll=self.config.enable_scroll,
                            retries=self.config.search_retries,
                        )
                    if ok:
                        self.state_store.record_search()
                        search_ok += 1
                        cycle_search_ok += 1
                        self.logger.info(f"搜索完成：{message}")
                    else:
                        search_failed += 1
                        self.logger.warn(f"搜索失败：{message}")
                    with self._lock:
                        if gentle:
                            self.current = self.state_store.searches_done()
                        else:
                            self.current = task_attempted + index
                    if index < len(words):
                        if gentle:
                            base = max(5.0, float(self.config.cycle_search_gap_seconds))
                            delay = random.uniform(base * 0.5, base * 1.5)
                        else:
                            delay = random.uniform(
                                self.config.min_delay, self.config.max_delay
                            )
                        self.logger.info(f"等待 {delay:.1f} 秒")
                        if self.stop_event.wait(delay):
                            break

                if not gentle:
                    break
                if self.stop_event.is_set():
                    break
                searches_last_cycle = cycle_search_ok
                if outcomes and cycle_confirmed == 0:
                    stalled += 1
                else:
                    stalled = 0
                if stalled >= 3:
                    incomplete_reason = "连续三轮没有核实新任务"
                    self.logger.warn("连续 3 轮没有任务被确认，结束挂机。")
                    break
                final_done = (
                    self.state_store.searches_done()
                    if self.config.skip_completed_today
                    else search_ok
                )
                if final_done >= self.config.search_count and not outcomes:
                    if not incomplete_reason:
                        self.logger.info("今日搜索与任务都已完成，结束挂机。")
                    break
                if cycles >= 24:
                    incomplete_reason = "已达到轮次上限"
                    self.logger.info("达到 24 轮上限，结束挂机。")
                    break
                if not self._wait_cycle(cycles, wait_minutes if gentle else None):
                    break

            if self.stop_event.is_set():
                return
            final_reading = _as_reading(api.read_balance(page, full=True))
            auto_redeem = final_reading.auto_redeem or auto_redeem
            if final_reading.ok:
                note = self.record_balance(key, final_reading)
                if note:
                    balance_notes.append(note)
            final_snapshot = api.get_snapshot(page)
            if final_snapshot is not None:
                final_points = (
                    final_snapshot.points if final_snapshot.points is not None
                    else final_reading.points
                )
                try:
                    resolved = store.reconcile_completed(final_snapshot.tasks, time.time())
                    if resolved:
                        self.logger.info(f"运行结束前核对：{resolved} 个待核实任务已显示完成")
                except Exception as exc:
                    self.logger.debug(f"运行结束对账失败：{exc}")
            elif final_reading.ok:
                final_points = final_reading.points
            searches_done = store.searches_done() if self.config.skip_completed_today else search_ok
            if search_failed and not (search_ok or task_confirmed):
                status, detail = "失败", "本次搜索未成功"
            elif incomplete_reason:
                status, detail = "部分完成", incomplete_reason
            elif search_failed or searches_done < self.config.search_count:
                status, detail = "部分完成", "部分搜索未完成"
            elif task_confirmed + task_already_claimed < task_attempted:
                status, detail = "部分完成", "有任务尚待核实"
            elif task_already_claimed and not (task_confirmed or search_ok):
                status, detail = "已完成", "本次核对的任务此前已领取"
            elif not (search_ok or task_attempted):
                status, detail = "已完成", "本次没有待处理项目"
            else:
                status, detail = "已完成", ""
            points_delta = (
                final_points - initial_points
                if final_points is not None and initial_points is not None
                else None
            )
            summary = (
                f"账号：{who}\n"
                f"任务：本次确认 {task_confirmed}，此前已领取 {task_already_claimed}，"
                f"待核实 {task_attempted - task_confirmed - task_already_claimed}\n"
                f"搜索：成功 {search_ok}，失败 {search_failed}\n"
                f"积分：{initial_points} → {final_points}"
                f"（{format(points_delta, '+d') if points_delta is not None else '未知'}）"
            )
            if auto_redeem:
                summary += f"\n自动兑换：已开启（{auto_redeem}）"
            if balance_notes:
                summary += "\n积分提醒：" + "；".join(balance_notes)
            self.logger.info("运行汇总：\n" + summary)
            if (not self.stop_event.is_set() and self.config.webhook_enabled
                    and self.config.webhook_url):
                send_webhook(
                    self.logger,
                    self.config.webhook_url,
                    f"Bing Rewards {status} · {who}",
                    summary,
                )
        except Exception as exc:
            if not self.stop_event.is_set():
                status = "部分完成" if search_ok or task_confirmed else "失败"
                detail = "运行发生异常，详见本次日志"
                self.logger.error(f"账号 {who} 执行失败：{exc}")
        finally:
            try:
                if controller is not None:
                    controller.shutdown()
            except Exception as exc:
                status, detail = "失败", "浏览器清理失败，详见本次日志"
                self.logger.error(f"关闭浏览器失败：{exc}")
            if self._attention_reason:
                status = "部分完成" if search_ok or task_confirmed else "失败"
                detail = self._attention_reason
            elif self.stop_event.is_set():
                status, detail = "已停止", "用户已停止本次运行"
            self.logger.info(f"本次运行结果：{status}")
            if save_summary:
                store.record_run(RunSummary(
                    status=status, detail=detail, finished_at=time.time(),
                    search_ok=search_ok, search_failed=search_failed,
                    task_confirmed=task_confirmed, task_attempted=task_attempted,
                    task_already_claimed=task_already_claimed,
                    final_points=final_points, log_file=self.logger.file.name,
                    log_start=log_start, log_end=self.logger.position(),
                    auto_redeem=auto_redeem,
                    balance_note="；".join(balance_notes),
                ))
