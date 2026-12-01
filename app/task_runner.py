from __future__ import annotations

import random
import threading
import time
from dataclasses import dataclass
from typing import Callable, Iterable
from urllib.parse import urljoin, urlsplit

from playwright.sync_api import Page

from .browser import BrowserController
from .config import Config
from .logger import Logger
from .rewards_api import REWARDS_BASE, DapiClient, RewardsAPI, RewardsTask
from .sanitize import sanitize_text
from .state import TaskRecord


MAX_TASK_ATTEMPTS = 2


@dataclass
class TaskOutcome:
    task: RewardsTask
    status: str
    message: str
    points: int = 0
    already_claimed: bool = False


class TaskInteraction:
    """Best-effort interaction with a task page (quiz/poll/read/urlreward)."""

    def __init__(self, logger: Logger, stop_event: threading.Event | None = None) -> None:
        self.logger = logger
        self.stop_event = stop_event

    def handle(self, page: Page, task: RewardsTask) -> str:
        try:
            page.wait_for_timeout(1500)
            if self.stop_event is not None and self.stop_event.is_set():
                return "stopped"
            if "login.live.com" in page.url:
                return "needs_login"
            text = f"{task.title} {task.destination} {page.url}".lower()
            if any(
                k in text
                for k in (
                    "quiz", "测验", "问答", "poll", "投票", "survey", "调查",
                    "this or that", "would you rather", "choose",
                )
            ):
                return self._answer(page)
            if any(k in text for k in ("read", "阅读", "article")):
                self._scroll(page, 4)
                return "read"
            self._scroll(page, 2)
            return "dwell"
        except Exception as exc:
            self.logger.warn(f"任务页面交互失败：{exc}")
            return "error"

    def _scroll(self, page: Page, count: int) -> None:
        try:
            for _ in range(count):
                if self.stop_event is not None and self.stop_event.is_set():
                    return
                page.mouse.wheel(0, random.randint(300, 700))
                page.wait_for_timeout(random.randint(500, 900))
        except Exception:
            pass

    def _answer(self, page: Page) -> str:
        """Click the first option and submit. This is intentionally best-effort."""
        clicked = 0
        for _ in range(8):
            if self.stop_event is not None and self.stop_event.is_set():
                break
            try:
                options = page.locator(
                    "input[type=radio]:visible, [role=radio]:visible"
                )
                if options.count() == 0:
                    options = page.locator(
                        "form label:visible, [class*='answer']:visible"
                    )
                if options.count() == 0:
                    break
                choice = random.randrange(min(options.count(), 6))
                options.nth(choice).click(force=True, timeout=2500)
                clicked += 1
                page.wait_for_timeout(500)

                submit = page.locator(
                    "button:has-text('Submit'), button:has-text('提交'), "
                    "button:has-text('Next'), button:has-text('下一步'), "
                    "button:has-text('Continue'), button:has-text('继续')"
                )
                if submit.count() == 0:
                    break
                if self.stop_event is not None and self.stop_event.is_set():
                    break
                submit.first.click(timeout=3000)
                page.wait_for_timeout(1500)
            except Exception:
                break
        if clicked:
            self.logger.info("已尝试作答（best-effort，不保证正确）")
            return "attempted"
        return "unsupported"


class TaskRunner:
    """Daily Set / More Promotions / Punch Cards runner."""

    def __init__(
        self,
        logger: Logger,
        config: Config,
        controller: BrowserController,
        api: RewardsAPI,
        checkpoint: Callable[[], bool] | None = None,
        wait_if_paused: Callable[[], None] | None = None,
        on_progress: Callable[[int, int, str], None] | None = None,
        is_done: Callable[[str], bool] | None = None,
        on_done: Callable[[str], None] | None = None,
        was_attempted: Callable[[str], bool] | None = None,
        on_attempt: Callable[[str], None] | None = None,
        attempts: Callable[[str], int] | None = None,
        on_snapshot: Callable[[Iterable[RewardsTask], float], int] | None = None,
        stop_event: threading.Event | None = None,
        on_record: Callable[[TaskRecord], None] | None = None,
        account_key: str | None = None,
    ) -> None:
        self.logger = logger
        self.config = config
        self.controller = controller
        self.api = api
        self.checkpoint = checkpoint or (lambda: True)
        self.wait_if_paused = wait_if_paused or (lambda: None)
        self.on_progress = on_progress
        self.is_done = is_done or (lambda key: False)
        self.on_done = on_done or (lambda key: None)
        self.on_record = on_record
        self.account_key = account_key
        self.stop_event = stop_event
        self.interaction = TaskInteraction(logger, stop_event)
        local_attempts: set[str] = set()
        self.was_attempted = was_attempted or local_attempts.__contains__
        self.on_attempt = on_attempt or local_attempts.add
        self.attempts = attempts or (lambda key: 0)
        self.on_snapshot = on_snapshot
        self.last_listing_failed = False
        self.last_points: int | None = None

    def _report(self, outcome: TaskOutcome) -> None:
        if self.on_record is None:
            return
        status = "pending"
        if outcome.status == "confirmed":
            status = "confirmed"
        elif outcome.already_claimed:
            status = "already_claimed"
        task = outcome.task
        self.on_record(TaskRecord(task.key, task.title or task.key, status,
                                  sanitize_text(outcome.message)[:500], time.time(), task.source))

    def _resolve_token(self, page: Page, country: str) -> str:
        """Use only credentials explicitly bound to this browser profile."""
        saved = self.config.profile_tokens.get(self.account_key, "") if self.account_key else ""
        if saved:
            probe = DapiClient(self.logger, saved, country)
            validator = getattr(probe, "validate", None)
            if validator is None or validator():
                self.logger.info("使用当前档案的 dapi token")
                return saved
        if saved:
            self.logger.warn("当前档案的 dapi token 已失效")
        known = getattr(self.controller, "known_token", None)
        if callable(known):
            value = known()
            if isinstance(value, str) and value:
                self.logger.info("使用浏览器会话捕获的 dapi token")
                return value
        token = self.api.discover_access_token(page) or ""
        if token:
            remember = getattr(self.controller, "remember_token", None)
            if callable(remember):
                remember(token)
        return token

    def run(self, page: Page, limit: int | None = None) -> list[TaskOutcome]:
        if not self.checkpoint():
            return []
        snapshot = self.api.get_snapshot(page)
        self.last_listing_failed = snapshot is None or bool(snapshot.daily_error)
        if snapshot is None:
            self.last_points = None
            self.logger.error("无法读取 Rewards 任务数据，跳过任务阶段")
            return []
        self.last_points = snapshot.points
        self.logger.info(f"当前积分：{snapshot.points if snapshot.points is not None else '未知'}")

        tasks = [
            task
            for task in snapshot.tasks
            if not task.complete and not task.hidden and not task.is_search
        ]
        if self.config.skip_completed_today:
            tasks = [task for task in tasks if not self.is_done(task.key)]

        known = {task.key for task in tasks}
        if not self.checkpoint():
            return []
        earn = self.api.read_earn_listing(page)
        if earn.error:
            self.last_listing_failed = True
            self.logger.warn(earn.error)
        for task in earn.tasks:
            if task.complete or task.hidden or task.is_search or task.key in known:
                continue
            if self.config.skip_completed_today and self.is_done(task.key):
                continue
            known.add(task.key)
            tasks.append(task)

        if self.on_snapshot is not None:
            try:
                resolved = self.on_snapshot([*snapshot.tasks, *earn.tasks], time.time())
                if resolved:
                    self.logger.info(f"已按官网状态核对 {resolved} 个待核实任务")
            except Exception as exc:
                self.logger.debug(f"任务对账失败：{exc}")
        if self.config.skip_completed_today:
            tasks = [task for task in tasks if not self.is_done(task.key)]

        tasks = [
            task
            for task in tasks
            if not (task.source == "quest" and self.was_attempted(task.key))
        ]
        before_cap = len(tasks)
        tasks = [task for task in tasks if self.attempts(task.key) < MAX_TASK_ATTEMPTS]
        if len(tasks) < before_cap:
            self.logger.info(
                f"跳过 {before_cap - len(tasks)} 个今日已尝试 {MAX_TASK_ATTEMPTS} 次的任务"
            )
        if limit is not None:
            tasks = tasks[: max(0, int(limit))]
        if not self.checkpoint():
            return []
        if not tasks:
            if self.last_listing_failed:
                self.logger.warn("任务列表未完整读取，待刷新后核对")
            else:
                self.logger.info("没有待处理的任务（已完成的会自动跳过）")
            return []

        country = (
            snapshot.country
            or (self.config.region if self.config.region in ("cn", "us") else "us")
        )
        token = self._resolve_token(page, country) if self.config.enable_dapi_claims else ""
        dapi = DapiClient(self.logger, token, country) if token else None
        if dapi is None:
            if getattr(self.controller, "token_missing_seen", False) is not True:
                self.logger.warn("未获取 dapi token；将只使用浏览器 trusted 点击，不做 API 领取")
                try:
                    self.controller.token_missing_seen = True
                except Exception:
                    pass
            else:
                self.logger.debug("仍未获取 dapi token；继续使用浏览器点击")
        else:
            self.logger.info("已获取 dapi token，可尝试 API 领取 urlreward / 阅读 / 签到")

        outcomes: list[TaskOutcome] = []
        total = len(tasks)
        if self.on_progress:
            self.on_progress(0, total, "准备任务")

        # Bing app daily check-in is separate from the web daily check-in.
        if dapi is not None and self.checkpoint():
            result = dapi.app_check_in()
            if result is not None and result.points > 0:
                self.logger.info(f"Bing App 签到成功：+{result.points}")

        for index, task in enumerate(tasks, 1):
            if not self.checkpoint():
                break
            self.wait_if_paused()
            self.on_attempt(task.key)
            self._report(TaskOutcome(task, "unconfirmed", "已开始处理，尚未收到该任务的完成凭据"))
            if self.on_progress:
                self.on_progress(index - 1, total, task.title)
            self.logger.info(f"任务 [{index}/{total}] {task.title}（{task.task_type or 'unknown'}）")

            if dapi is not None and DapiClient.is_claimable(task):
                claim_outcome = self._claim_with_dapi(dapi, task)
                if claim_outcome.status == "confirmed":
                    outcomes.append(claim_outcome)
                    self._report(claim_outcome)
                    self.logger.info(f"任务完成（dapi）：{claim_outcome.message}")
                    self.on_done(task.key)
                    self._delay()
                    continue
                if claim_outcome.status == "skipped":
                    outcomes.append(claim_outcome)
                    self._report(claim_outcome)
                    self.logger.info(f"任务跳过：{claim_outcome.message}")
                    self._delay()
                    continue
                self.logger.info(claim_outcome.message)

            if not self.checkpoint():
                break
            outcome = self._click_and_verify(page, task)
            outcomes.append(outcome)
            self._report(outcome)
            if outcome.status == "confirmed":
                self.logger.info(f"任务完成：{outcome.message}")
                self.on_done(task.key)
            else:
                self.logger.warn(f"任务未确认：{outcome.message}")
            self._delay()

        confirmed = sum(1 for item in outcomes if item.status == "confirmed")
        self.logger.info(f"任务阶段结束：确认完成 {confirmed}/{len(outcomes)}")
        return outcomes

    def _claim_with_dapi(self, dapi: DapiClient, task: RewardsTask) -> TaskOutcome:
        if task.task_type == "msnreadearn":
            total = 0
            for _ in range(8):
                if not self.checkpoint():
                    break
                result = dapi.claim(task.offer_id)
                if result is not None and result.duplicate and total == 0:
                    return TaskOutcome(task, "skipped", "今日已领取", already_claimed=True)
                if result is None or result.duplicate or result.points <= 0:
                    break
                total += result.points
            if total > 0:
                return TaskOutcome(task, "confirmed", f"阅读赚取 +{total}", total)
            return TaskOutcome(task, "skipped", "阅读暂无新增积分")

        result = dapi.claim(task.offer_id)
        if result is None:
            return TaskOutcome(task, "unconfirmed", "dapi 请求失败")
        if result.duplicate:
            return TaskOutcome(task, "skipped", "今日已领取", already_claimed=True)
        if result.points > 0:
            return TaskOutcome(task, "confirmed", f"dapi 领取 +{result.points}", result.points)
        return TaskOutcome(task, "fallback", "dapi 未返回积分，转浏览器点击")

    def _click_and_verify(self, page: Page, task: RewardsTask) -> TaskOutcome:
        popup = None
        try:
            try:
                popup = self.controller.click_task(page, task)
            except Exception as exc:
                if "closed" not in str(exc).lower():
                    raise
                page = self.controller.ensure_page(page)
                popup = self.controller.click_task(page, task)
            if popup is None:
                return TaskOutcome(task, "unconfirmed", "未捕获到任务新标签页")
            if not self.checkpoint():
                return TaskOutcome(task, "unconfirmed", "操作已停止")
            self.controller.close_popups(popup)
            status = self.interaction.handle(popup, task)
            if status == "needs_login":
                return TaskOutcome(task, "unconfirmed", "任务页要求重新登录")
            if not self._wait_on_page(popup, max(3, self.config.task_dwell_seconds)):
                return TaskOutcome(task, "unconfirmed", "操作已停止")
        except Exception as exc:
            return TaskOutcome(task, "failed", f"任务点击异常：{exc}")
        finally:
            if popup is not None:
                try:
                    popup.close()
                except Exception:
                    pass

        complete = self._poll_complete(page, task)
        if complete is True:
            if task.task_type == "quest":
                return TaskOutcome(task, "confirmed", "打卡进度已推进")
            return TaskOutcome(task, "confirmed", "该任务已显示完成")
        if complete is None:
            return TaskOutcome(task, "unconfirmed", "缺少该任务的完成凭据，待核实")
        return TaskOutcome(task, "unconfirmed", "尚未观察到该任务完成，待核实")

    def _poll_complete(
        self,
        page: Page,
        task: RewardsTask,
    ) -> bool | None:
        timeout = max(10, int(self.config.task_timeout_seconds))
        if task.task_type == "quest":
            # A locked punch-card step never moves; don't burn the full window.
            timeout = min(timeout, 40)
        deadline = time.time() + timeout
        last: bool | None = None
        while time.time() < deadline:
            if not self.checkpoint():
                return last
            self.wait_if_paused()
            if task.task_type == "quest":
                progress = self._quest_progress(page, task)
                before = task.attributes.get("progress")
                if (progress is not None and isinstance(before, int)
                        and progress[1] == task.attributes.get("total")
                        and 0 <= before < progress[0] <= progress[1]):
                    self.logger.info(
                        f"打卡进度：{before} → {progress[0]}/{progress[1]}"
                    )
                    return True
            else:
                last = self.api.task_complete(page, task)
                if last is True:
                    return True
            try:
                if not self._wait_on_page(page, min(15, max(3, timeout / 6))):
                    return last
            except Exception:
                if self.stop_event is None:
                    time.sleep(5)
                elif self.stop_event.wait(5):
                    return last
        return last

    def _quest_progress(self, page: Page, task: RewardsTask) -> tuple[int, int] | None:
        """Only accept progress displayed on this quest's own page."""
        try:
            page.reload(wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(1500)
            expected = urlsplit(urljoin(REWARDS_BASE, task.destination))._replace(fragment="")
            current = urlsplit(page.url)._replace(fragment="")
            if (expected.scheme != "https" or expected.netloc != "rewards.bing.com"
                    or not expected.path.startswith("/earn/quest/") or current != expected):
                return None
        except Exception:
            return None
        return self.api.quest_progress(page)

    def _wait_on_page(self, page: Page, seconds: float) -> bool:
        remaining = int(seconds * 1000)
        if self.stop_event is None:
            page.wait_for_timeout(remaining)
            return True
        while remaining > 0 and not self.stop_event.is_set():
            step = min(250, remaining)
            page.wait_for_timeout(step)
            remaining -= step
        return not self.stop_event.is_set()

    def _delay(self) -> None:
        if self.stop_event is not None:
            self.stop_event.wait(self.config.task_click_delay)
        elif self.config.task_click_delay > 0:
            time.sleep(float(self.config.task_click_delay))
