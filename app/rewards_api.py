from __future__ import annotations

import hashlib
import json
import re
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Iterable
from urllib.parse import urlsplit

import requests
from playwright.sync_api import Page

from .balance import BalanceReader, BalanceReading
from .logger import Logger
from .manual_models import (
    DOM_CARDS_JS, LISTING_STATE_JS, QUEST_CARDS_JS, REWARDS_BASE,
    RewardsTask, TaskListing, TodayProgress,
)
from .selectors import Selectors

DAPI_BASE = "https://prod.rewardsplatform.microsoft.com/dapi"
DAPI_APP_VERSION = "34.5.441112006"

def _num(value: Any, default: int = 0) -> int:
    try:
        return int(str(value).replace(",", ""))
    except Exception:
        return default


def _bool(value: Any) -> bool:
    return str(value).strip().lower() in ("true", "1", "yes", "y")


@dataclass
class RewardsSnapshot:
    points: int | None
    country: str
    tasks: list[RewardsTask]
    raw: dict
    daily_error: str = ""
    balance: BalanceReading | None = None


class RewardsAPI:
    """Read Rewards state through the same JSON endpoint the dashboard uses."""

    def __init__(self, logger: Logger, stop_event: threading.Event | None = None) -> None:
        self.logger = logger
        self.stop_event = stop_event or threading.Event()
        self.last_error = ""
        self.selectors = Selectors(logger)
        self.balances = BalanceReader(logger)
        self.token = ""
        self.last_balance: BalanceReading | None = None

    @staticmethod
    def _at_source(page: Page, paths: tuple[str, ...]) -> bool:
        url = urlsplit(page.url)
        return (url.scheme == "https" and url.hostname == "rewards.bing.com"
                and url.path.rstrip("/") in paths)

    def _ensure_rewards(self, page: Page, *, refresh: bool = False) -> bool:
        if self.stop_event.is_set():
            return False
        paths = ("", "/dashboard")
        if not refresh and self._at_source(page, paths):
            return True
        try:
            response = page.goto(
                f"{REWARDS_BASE}/dashboard",
                wait_until="domcontentloaded",
                timeout=30000,
            )
            page.wait_for_timeout(500)
            return (response is None or response.ok) and self._at_source(page, paths)
        except Exception as exc:
            self.last_error = str(exc)
            return False

    def get_userinfo(self, page: Page) -> dict | None:
        if not self._ensure_rewards(page):
            return None
        try:
            result = page.evaluate(
                """
                async () => {
                  try {
                    const r = await fetch('/api/getuserinfo?type=1', {
                      credentials: 'include', signal: AbortSignal.timeout(15000),
                      headers: { 'Accept': 'application/json' }
                    });
                    if (!r.ok) return { __error__: `HTTP ${r.status}` };
                    return await r.json();
                  } catch (e) {
                    return { __error__: String(e) };
                  }
                }
                """
            )
        except Exception as exc:
            self.last_error = str(exc)
            self.logger.warn(f"读取 Rewards API 失败：{exc}")
            return None
        if not isinstance(result, dict) or "__error__" in result:
            self.last_error = str(result.get("__error__")) if isinstance(result, dict) else "empty response"
            self.logger.warn(f"Rewards API 不可用：{self.last_error}")
            return None
        return result

    def read_balance(self, page: Page, *, full: bool = False,
                     want_auto_redeem: bool | None = None) -> BalanceReading:
        """Read the balance from whichever surface answers (DOM, API or flyout)."""
        if self.stop_event.is_set():
            return BalanceReading(None, error="已取消")
        reading = self.balances.read(
            page,
            token=self.token,
            full=full,
            want_auto_redeem=want_auto_redeem,
            known=self.selectors.points_selectors,
            on_error=lambda message: (
                self.logger.warn(f"积分读取：{message}") if full
                else self.logger.debug(f"积分读取：{message}")
            ),
        )
        if reading.ok:
            self.last_balance = reading
        return reading

    def get_points(self, page: Page) -> int | None:
        """Read the balance from any rewards/bing page without opening a tab."""
        if self.stop_event.is_set():
            return None
        return self.read_balance(page).points

    def _read_cards(self, page: Page, script: str) -> list[dict] | None:
        try:
            cards = page.evaluate(script)
            if isinstance(cards, list) and all(isinstance(card, dict) for card in cards):
                return cards
        except Exception as exc:
            self.last_error = str(exc)
            self.logger.warn(f"读取任务卡失败：{exc}")
        return None

    def get_dom_tasks(self, page: Page) -> list[dict]:
        return self._read_cards(page, DOM_CARDS_JS) or []

    def _listing_state(self, page: Page, source: str, has_cards: bool) -> str:
        try:
            state = page.evaluate(LISTING_STATE_JS, [source, has_cards])
            if state in ("ready", "empty", "loading"):
                return state
        except Exception:
            pass
        return "unknown"

    @staticmethod
    def _offer_id_from_href(href: str) -> str:
        match = re.search(r"BTDSUOID%3A%22([^%]+)%22", href)
        if match:
            return match.group(1)
        match = re.search(r'BTDSUOID:"([^"]+)"', href)
        if match:
            return match.group(1)
        return "dom-" + hashlib.md5(href.encode("utf-8")).hexdigest()[:16]

    def _task_from_card(self, card: dict, source: str = "daily") -> RewardsTask | None:
        title = str(card.get("title") or "").strip()
        href = str(card.get("href") or "")
        if not title or not href:
            return None
        return RewardsTask(
            offer_id=self._offer_id_from_href(href),
            title=title,
            task_type="urlreward",
            complete=card.get("complete") is True,
            # A visible, completed card can be disabled because it has already
            # been claimed. Keep its explicit completion evidence for review.
            hidden=bool(card.get("disabled")) and card.get("complete") is not True,
            destination=href,
            point_max=_num(card.get("points")),
            source=source,
            attributes={"description": card.get("description") or ""},
        )

    def get_earn_tasks(self, page: Page) -> list[RewardsTask]:
        return self.read_earn_listing(page).tasks

    def read_earn_listing(self, page: Page) -> TaskListing:
        """Read card and quest listings without opening any individual activity."""
        if self.stop_event.is_set():
            return TaskListing([], "刷新已取消")
        try:
            response = page.goto(f"{REWARDS_BASE}/earn", wait_until="domcontentloaded", timeout=30000)
            if (response is not None and not response.ok) or not self._at_source(page, ("/earn",)):
                return TaskListing([], "未能打开更多活动页")
        except Exception as exc:
            self.logger.warn(f"打开 earn 页失败：{exc}")
            return TaskListing([], "未能打开更多活动页")
        if self.stop_event.is_set():
            return TaskListing([], "刷新已取消")
        # Poll for the cards instead of sleeping a fixed 2.5s: they usually
        # appear in ~300ms, and a slow network still gets the full window.
        cards = None
        deadline = time.time() + 2.5
        while time.time() < deadline:
            cards = self._read_cards(page, DOM_CARDS_JS)
            if cards:
                break
            if self.stop_event.is_set():
                return TaskListing([], "刷新已取消")
            page.wait_for_timeout(200)
        page.wait_for_timeout(150)
        quest_cards = self._read_cards(page, QUEST_CARDS_JS)
        tasks: list[RewardsTask] = []
        seen: set[str] = set()
        for card in cards or []:
            task = self._task_from_card(card, source="earn")
            if task is None or task.key in seen:
                continue
            seen.add(task.key)
            tasks.append(task)

        for item in quest_cards or []:
            progress = _num(item.get("progress"))
            total = _num(item.get("total"))
            if total <= 0:
                continue
            href = str(item.get("href") or "")
            offer_id = "quest-" + hashlib.md5(href.encode("utf-8")).hexdigest()[:12]
            if offer_id in seen:
                continue
            seen.add(offer_id)
            tasks.append(
                RewardsTask(
                    offer_id=offer_id,
                    title=str(item.get("title") or "打卡任务"),
                    task_type="quest",
                    complete=progress >= total,
                    destination=href,
                    point_max=_num(item.get("points")),
                    source="quest",
                    attributes={"progress": progress, "total": total},
                )
            )
        state = self._listing_state(page, "earn", bool(tasks))
        if state == "loading":
            return TaskListing(tasks, "更多活动仍在加载，待刷新")
        if cards is None or quest_cards is None or state == "unknown":
            return TaskListing(tasks, "更多活动列表未完整读取")
        if not tasks and state != "empty":
            return TaskListing([], "未识别更多活动列表")
        return TaskListing(tasks)

    def quest_progress(self, page: Page) -> tuple[int, int] | None:
        try:
            text = page.inner_text("body")
        except Exception:
            return None
        match = re.search(r"(\d+)\s*/\s*(\d+)\s*个任务", text)
        if match:
            return int(match.group(1)), int(match.group(2))
        return None

    def get_snapshot(self, page: Page, *, refresh: bool = False) -> RewardsSnapshot | None:
        """Read points and tasks from the rendered dashboard.

        The 2026 dashboard is server-rendered and no longer calls
        /api/getuserinfo; the legacy JSON endpoint now redirects to sign-in.
        Cards are the source of truth, with the API kept as a fallback for
        layouts where it still answers.
        """
        if not self._ensure_rewards(page, refresh=refresh):
            return None
        reading = self.read_balance(page)
        points = reading.points
        if self.stop_event.is_set():
            return None
        tasks: list[RewardsTask] = []
        seen: set[str] = set()
        cards = self._read_cards(page, DOM_CARDS_JS)
        for card in cards or []:
            task = self._task_from_card(card)
            if task is None or task.key in seen:
                continue
            seen.add(task.key)
            tasks.append(task)
        daily_error = ""
        state = self._listing_state(page, "daily", bool(tasks))
        if state == "loading":
            daily_error = "每日任务仍在加载，待刷新"
        elif cards is None or state == "unknown":
            daily_error = "每日任务列表未能读取"
        elif not tasks and state != "empty":
            daily_error = "未识别每日任务列表"
        if tasks or not daily_error or points is not None:
            return RewardsSnapshot(points, "", tasks, {"source": "dom"}, daily_error, reading)
        data = self.get_userinfo(page)
        if data is None:
            return None
        try:
            snapshot = self.parse_snapshot(data)
        except (AttributeError, TypeError, ValueError) as exc:
            self.logger.warn(f"概览数据结构无法识别：{exc}")
            return None
        if snapshot.points is None and points is not None:
            snapshot = RewardsSnapshot(points, snapshot.country, snapshot.tasks,
                                       snapshot.raw, snapshot.daily_error, reading)
        return snapshot

    def read_today(self, page: Page, *, want_auto_redeem: bool = True) -> TodayProgress:
        """Read the dashboard and earn page independently for a manual refresh."""
        reading = self.read_balance(page, full=want_auto_redeem,
                                    want_auto_redeem=want_auto_redeem)
        # check_login already opened the dashboard; only navigate when we are
        # not there, otherwise every refresh pays for a second page load.
        snapshot = self.get_snapshot(page) if self._ensure_rewards(page) else None
        checked_at = time.time()
        if snapshot is None:
            points = reading.points
            daily = TaskListing([], "未能读取概览页", checked_at)
        else:
            points = snapshot.points if snapshot.points is not None else reading.points
            today = datetime.now().date()
            current = []
            daily_error = snapshot.daily_error
            for task in snapshot.tasks:
                if task.source != "daily" or task.hidden:
                    continue
                if task.daily_set_date:
                    day = self._daily_date(task.daily_set_date)
                    if day is None:
                        daily_error = "部分每日任务的日期无法识别"
                        continue
                    if day != today:
                        continue
                current.append(task)
            daily = TaskListing(current, daily_error, checked_at)
        earn = self.read_earn_listing(page)
        earn.tasks = [task for task in earn.tasks if not task.hidden]
        if snapshot is not None and snapshot.balance is not None and snapshot.balance.ok:
            reading = snapshot.balance
        return TodayProgress(
            points, checked_at, daily, earn,
            balance_source=reading.source,
            auto_redeem=reading.auto_redeem,
            orders=reading.orders,
            balance_error="" if reading.ok else reading.error,
        )

    def parse_snapshot(self, data: dict) -> RewardsSnapshot:
        dashboard = data.get("dashboard")
        if not isinstance(dashboard, dict):
            return RewardsSnapshot(None, "", [], data, "未识别概览数据")
        user_status = dashboard.get("userStatus")
        if not isinstance(user_status, dict):
            user_status = {}
        points_raw = user_status.get("availablePoints")
        amount = str(points_raw).strip().replace(",", "")
        points = int(amount) if re.fullmatch(r"[0-9]+", amount) else None
        country = str(
            user_status.get("country")
            or (dashboard.get("profile") or {}).get("attributes", {}).get("country")
            or ""
        ).lower()

        tasks: list[RewardsTask] = []
        daily = dashboard.get("dailySetPromotions") or {}
        if isinstance(daily, dict):
            for date_key, promotions in daily.items():
                for item in self._iter_promotions(promotions):
                    task = self._parse_task(item, "daily", str(date_key))
                    if task:
                        tasks.append(task)
        else:
            for item in self._iter_promotions(daily):
                task = self._parse_task(item, "daily")
                if task:
                    tasks.append(task)

        for key in ("morePromotions", "morePromotionsWithoutPromotionalItems"):
            for item in self._iter_promotions(dashboard.get(key)):
                task = self._parse_task(item, "more")
                if task:
                    tasks.append(task)

        for card in self._iter_promotions(dashboard.get("punchCards")):
            parent = self._parse_task(card, "punchcard")
            if parent:
                tasks.append(parent)
            for child in self._iter_promotions(card.get("childPromotions")):
                child_task = self._parse_task(child, "punchcard")
                if child_task:
                    tasks.append(child_task)

        seen: set[str] = set()
        unique: list[RewardsTask] = []
        for task in tasks:
            if not task.key or task.key in seen:
                continue
            seen.add(task.key)
            unique.append(task)

        daily_list = dashboard.get("dailySetPromotions")
        daily_error = ""
        if not isinstance(daily_list, (list, dict)):
            daily_error = "缺少每日任务列表"
        elif isinstance(daily_list, dict) and daily_list:
            today = datetime.now().date()
            if not any(self._daily_date(key) == today for key in daily_list):
                daily_error = "缺少今天的每日任务列表"
        return RewardsSnapshot(points, country, unique, data, daily_error)

    @staticmethod
    def _daily_date(value: str) -> date | None:
        for date_format in ("%m/%d/%Y", "%Y-%m-%d"):
            try:
                return datetime.strptime(value, date_format).date()
            except ValueError:
                continue
        return None

    @staticmethod
    def _iter_promotions(value: Any) -> Iterable[dict]:
        if isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    yield item
                elif isinstance(item, list):
                    yield from RewardsAPI._iter_promotions(item)
        elif isinstance(value, dict):
            yield value

    def _parse_task(
        self, item: dict, source: str, daily_set_date: str = ""
    ) -> RewardsTask | None:
        attrs = item.get("attributes") or {}
        offer_id = str(
            item.get("offerId")
            or item.get("offerid")
            or attrs.get("offerid")
            or item.get("name")
            or ""
        )
        title = str(
            item.get("title")
            or attrs.get("title")
            or item.get("name")
            or ""
        )
        if not offer_id and not title:
            return None
        task_type = str(
            item.get("promotionType")
            or attrs.get("type")
            or item.get("type")
            or ""
        ).lower()
        complete = _bool(
            item.get("complete", attrs.get("complete", item.get("isCompleted", False)))
        )
        destination = str(
            item.get("destination")
            or attrs.get("destination")
            or item.get("destinationUrl")
            or ""
        )
        point_max = _num(
            item.get("pointProgressMax")
            or attrs.get("pointmax")
            or attrs.get("max")
            or item.get("points")
        )
        offer_hash = str(
            item.get("hash")
            or attrs.get("hash")
            or item.get("offerHash")
            or ""
        )
        hidden = _bool(item.get("hidden", attrs.get("hidden", False)))
        return RewardsTask(
            offer_id=offer_id,
            title=title or offer_id,
            task_type=task_type,
            complete=complete,
            destination=destination,
            point_max=point_max,
            daily_set_date=daily_set_date,
            offer_hash=offer_hash,
            source=source,
            hidden=hidden,
            attributes=attrs,
        )

    def task_complete(self, page: Page, task: RewardsTask) -> bool | None:
        if not task.offer_id:
            return None
        cards = self.get_dom_tasks(page)
        if cards:
            for card in cards:
                current = self._task_from_card(card)
                if current is None:
                    continue
                if current.offer_id == task.offer_id:
                    return current.complete
            return None
        snapshot = self.get_snapshot(page)
        if snapshot is None:
            return None
        for current in snapshot.tasks:
            if current.offer_id == task.offer_id and current.daily_set_date == task.daily_set_date:
                return current.complete
        return None

    def discover_access_token(self, page: Page) -> str | None:
        """Best-effort discovery of a Rewards/MSAL access token from browser storage."""
        try:
            values = page.evaluate(
                """
                () => {
                  const out = [];
                  for (const store of [localStorage, sessionStorage]) {
                    for (let i = 0; i < store.length; i++) {
                      const key = store.key(i);
                      const value = store.getItem(key) || '';
                      if (value.length < 100) continue;
                      if (!/token|secret|credential|msal/i.test(key + value.slice(0, 300))) continue;
                      out.push(value);
                    }
                  }
                  return out;
                }
                """
            )
        except Exception:
            return None
        for raw in values or []:
            token = self._extract_token(raw)
            if token:
                return token
        return None

    @staticmethod
    def _extract_token(raw: str) -> str | None:
        candidates = [raw]
        if raw.lstrip().startswith("{"):
            try:
                data = json.loads(raw)
                for key in ("secret", "access_token", "accessToken", "token"):
                    value = data.get(key)
                    if isinstance(value, str):
                        candidates.append(value)
            except Exception:
                pass
        for value in candidates:
            value = value.strip().strip('"')
            if value.count(".") == 2 and len(value) > 120:
                return value
        return None


@dataclass
class DapiResult:
    points: int
    balance: int | None
    duplicate: bool
    raw: dict


class DapiClient:
    """Minimal client for the Bing app dapi endpoint (requires an OAuth token)."""

    def __init__(
        self,
        logger: Logger,
        token: str,
        country: str = "cn",
    ) -> None:
        self.logger = logger
        self.token = token
        self.country = country or "cn"
        self.session = requests.Session()

    @property
    def available(self) -> bool:
        return bool(self.token)

    def _headers(self, json_body: bool = False) -> dict:
        language = "zh-CN" if self.country.lower() == "cn" else "en-US"
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "*/*",
            "Accept-Language": f"{language},en;q=0.8",
            "User-Agent": (
                "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36"
            ),
            "X-Rewards-AppId": f"SAAndroid/{DAPI_APP_VERSION}",
            "X-Rewards-Country": self.country,
            "X-Rewards-Flights": "rwgobig",
            "X-Rewards-IsMobile": "",
            "X-Rewards-Language": language,
            "X-Rewards-PartnerId": "startapp",
        }
        if json_body:
            headers["Content-Type"] = "application/json"
        return headers

    def validate(self) -> bool:
        """False only when the server explicitly rejects the saved token."""
        if not self.available:
            return False
        try:
            resp = self.session.get(
                f"{DAPI_BASE}/me",
                params={"channel": "SAAndroid", "options": "511"},
                headers=self._headers(),
                timeout=15,
            )
            return resp.status_code not in (401, 403)
        except Exception:
            # A network hiccup must not throw away a token that may still work.
            return True

    def get_data(self) -> dict | None:
        if not self.available:
            return None
        try:
            resp = self.session.get(
                f"{DAPI_BASE}/me",
                params={"channel": "SAAndroid", "options": "511"},
                headers=self._headers(),
                timeout=20,
            )
            resp.raise_for_status()
            data = resp.json()
            return data.get("response") or data
        except Exception as exc:
            self.logger.warn(f"dapi 获取数据失败：{exc}")
            return None

    def _post_activity(self, payload: dict) -> DapiResult | None:
        if not self.available:
            return None
        try:
            resp = self.session.post(
                f"{DAPI_BASE}/me/activities",
                headers=self._headers(json_body=True),
                data=json.dumps(payload),
                timeout=20,
            )
            resp.raise_for_status()
            data = resp.json()
            response = data.get("response") or {}
            return DapiResult(
                points=_num((response.get("activity") or {}).get("p")),
                balance=_num(response.get("balance")) if response.get("balance") is not None else None,
                duplicate=_bool(response.get("isDuplicate")),
                raw=data,
            )
        except Exception as exc:
            self.logger.warn(f"dapi 领取失败：{exc}")
            return None

    def claim(self, offer_id: str) -> DapiResult | None:
        return self._post_activity(
            {
                "amount": 1,
                "country": self.country,
                "id": str(uuid.uuid4()),
                "type": 101,
                "attributes": {"offerid": offer_id},
            }
        )

    def app_check_in(self) -> DapiResult | None:
        return self._post_activity(
            {
                "amount": 1,
                "country": self.country,
                "id": str(uuid.uuid4()),
                "type": 103,
                "channel": "SAAndroid",
                "attributes": {},
                "risk_context": {},
            }
        )

    @staticmethod
    def is_claimable(task: RewardsTask) -> bool:
        if task.complete:
            return False
        if task.task_type == "checkin":
            return True
        if task.hidden:
            return False
        if task.task_type not in ("urlreward", "msnreadearn"):
            return False
        if "exploreonbing" in task.offer_id.lower():
            return False
        if task.point_max < 0:
            return False
        if task.daily_set_date:
            try:
                date_value = datetime.strptime(task.daily_set_date, "%m/%d/%Y").date()
                if date_value > datetime.now().date():
                    return False
            except Exception:
                pass
        return True
