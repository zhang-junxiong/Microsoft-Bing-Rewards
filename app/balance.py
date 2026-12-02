"""Read the Rewards balance from whichever surface currently answers.

The 2026 dashboard no longer exposes ``#id_rc`` on ``rewards.bing.com`` and the
legacy ``/api/getuserinfo`` endpoint can redirect to sign-in, which is why the
balance tile used to stay empty. Four independent sources are tried, cheapest
first, and the one that worked is reported so a future layout change is easy to
diagnose:

1. DOM: known ids and the header ``aria-label`` ("俊雄 张。19,249 分。").
2. ``rewards.bing.com/api/getuserinfo?type=1`` in page context (same cookies).
3. The Bing Rewards flyout (``/rewards/panelflyout``) whose rendered view model
   carries ``userInfo.balance`` *and* the account's auto-redeem item and orders.
4. The mobile ``dapi`` endpoint when a token is available.

The flyout is the only source that also says whether 自动兑换 is enabled, so a
full read (run start/end, manual refresh) prefers it. A signed-out flyout still
renders with ``isRewardsUser=false`` and ``balance=0``; that must never be
mistaken for a real zero balance.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import quote

from playwright.sync_api import Page

from .logger import Logger

REWARDS_HOST = "rewards.bing.com"
FLYOUT_URL = (
    "https://www.bing.com/rewards/panelflyout?channel=bingflyout"
    "&partnerId=BingRewards&isDarkMode=0&ru=" + quote("https://www.bing.com/", safe="")
)
USERINFO_API = "/api/getuserinfo?type=1"

BALANCE_JS = r"""
(known) => {
  const visible = el => {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    if (rect.width < 2 || rect.height < 2) return false;
    const style = getComputedStyle(el);
    return style.visibility !== 'hidden' && style.display !== 'none';
  };
  const number = text => {
    if (!/^(?:\d+|\d{1,3}(?:,\d{3})+)$/.test(text)) return null;
    const amount = Number(text.replaceAll(',', ''));
    return Number.isSafeInteger(amount) ? amount : null;
  };
  for (const selector of known) {
    let elements;
    try { elements = document.querySelectorAll(selector); } catch { continue; }
    for (const el of elements) {
      if (!visible(el)) continue;
      const amount = number((el.innerText || '').trim());
      if (amount !== null) return { points: amount, source: 'selector:' + selector };
    }
  }
  // The Bing / Rewards header exposes the balance in an aria-label such as
  // "俊雄 张。19,299 分。"; the text itself may sit in a nested element.
  const controls = document.querySelectorAll(
    "#id_p[aria-label], #mectrl_main_trigger[aria-label], #id_rh [aria-label], " +
    "#id_rc[aria-label], :is(header, [role='banner'], #id_rh) " +
    ":is(button, a, [role='button'], span)[aria-label]"
  );
  for (const el of controls) {
    if (!visible(el)) continue;
    const label = (el.getAttribute('aria-label') || '').trim();
    // The label is "俊雄 张。566 分。查看个人资料", so allow trailing text.
    const match = label.match(/^.+?[。.]\s*([\d,]+)\s*(?:积分|分|points?)(?![a-z])/i);
    if (!match) continue;
    const amount = number(match[1]);
    if (amount !== null) return { points: amount, source: 'aria-label' };
  }
  return { points: null, source: '' };
}
"""

DEFAULT_KNOWN_SELECTORS = [
    "#availablePoints",
    "[data-bi-id='available-points']",
    "#id_rc",
    "#id_rh #id_rc",
    "[data-testid='availablePoints']",
    "[data-testid*='balance']",
    ":is(header, [role='banner'], #id_rh) .rewards-points",
]


def _first_int(*values: Any) -> int | None:
    for value in values:
        if isinstance(value, bool):
            continue
        if isinstance(value, int):
            if value >= 0:
                return value
        elif isinstance(value, float) and value.is_integer() and value >= 0:
            return int(value)
        elif isinstance(value, str):
            text = value.strip().replace(",", "")
            if re.fullmatch(r"\d{1,9}", text):
                return int(text)
    return None


def describe_auto_redeem(value: Any) -> str:
    """Turn the flyout's auto-redeem item into a short human label."""
    if not value:
        return ""
    if isinstance(value, str):
        text = value.strip()
        if text.lower() in {"", "none", "null", "false", "0", "n/a", "na"}:
            return ""
        return text[:60]
    if isinstance(value, dict):
        attributes = value.get("attributes")
        if not isinstance(attributes, dict):
            attributes = {}
        for candidate in (
            value.get("title"),
            attributes.get("title"),
            value.get("name"),
            attributes.get("name"),
            value.get("productName"),
            attributes.get("productName"),
            value.get("catalogItemName"),
            attributes.get("catalogItemName"),
        ):
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()[:60]
        offer = value.get("offerId") or attributes.get("offerid")
        if isinstance(offer, str) and offer.strip():
            return offer.strip()[:60]
        return "已开启"
    return "已开启"


@dataclass(frozen=True)
class BalanceReading:
    points: int | None
    source: str = ""
    auto_redeem: str = ""
    orders: int | None = None
    checked_at: float = field(default_factory=time.time)
    error: str = ""

    @property
    def ok(self) -> bool:
        return self.points is not None

    def describe(self) -> str:
        if self.points is None:
            return self.error or "未读取到积分"
        text = f"{self.points:,}"
        if self.source:
            text += f"（{self.source}）"
        return text


def parse_flyout_payload(payload: Any) -> BalanceReading:
    """Extract balance, auto-redeem state and order count from flyout data."""
    if not isinstance(payload, dict):
        return BalanceReading(None, error="flyout 数据格式无法识别")
    if payload.get("isError"):
        message = payload.get("errorMessage") or "flyout 返回错误"
        return BalanceReading(None, error=str(message)[:160])
    user_info = payload.get("userInfo")
    if not isinstance(user_info, dict):
        user_info = {}
    flyout = payload.get("flyoutResult")
    if not isinstance(flyout, dict):
        flyout = {}
    status = flyout.get("userStatus")
    if not isinstance(status, dict):
        status = {}

    # A signed-out flyout still renders, with isRewardsUser=false and balance 0.
    # Treating that as a real balance would show "0 积分" for a logged-out tab.
    profile = user_info.get("profile")
    attributes = profile.get("attributes") if isinstance(profile, dict) else None
    signed_out = (
        user_info.get("isRewardsUser") is False
        or payload.get("isRewardsUser") is False
        or (isinstance(attributes, dict)
            and str(attributes.get("nonuser", "")).lower() == "true")
    )
    if signed_out:
        return BalanceReading(None, error="弹层显示当前未登录或未加入 Rewards")

    points = _first_int(
        user_info.get("balance"),
        status.get("availablePoints"),
        (user_info.get("account") or {}).get("balance")
        if isinstance(user_info.get("account"), dict) else None,
    )
    auto = (
        flyout.get("userAutoRedeemItem")
        or user_info.get("autoRedeemItem")
        or flyout.get("autoRedeemPromotion")
    )
    auto_label = describe_auto_redeem(auto)
    orders: int | None = None
    for value in (flyout.get("userOrders"), user_info.get("orders")):
        if isinstance(value, list):
            orders = len(value)
            break
    if points is None:
        return BalanceReading(None, auto_redeem=auto_label, orders=orders,
                              error="flyout 中未找到积分字段")
    return BalanceReading(points, "Bing 弹层", auto_redeem=auto_label, orders=orders)


def extract_view_model(html: str) -> Any:
    """Parse ``window.flyoutViewModel = {...}`` out of a rendered flyout page."""
    marker = html.find("window.flyoutViewModel")
    if marker < 0:
        raise ValueError("页面中没有 flyoutViewModel")
    start = html.find("{", marker)
    if start < 0:
        raise ValueError("flyoutViewModel 缺少 JSON 对象")
    value, _ = json.JSONDecoder().raw_decode(html[start:])
    return value


class BalanceReader:
    """Try every known balance surface, cheapest first."""

    def __init__(self, logger: Logger) -> None:
        self.logger = logger
        self.last_error = ""
        self.last_source = ""

    # ------------------------------------------------------------- individual

    def from_dom(self, page: Page, known: list[str] | None = None) -> BalanceReading:
        selectors = list(known or DEFAULT_KNOWN_SELECTORS)
        try:
            result = page.evaluate(BALANCE_JS, selectors)
        except Exception as exc:
            self.last_error = f"DOM 读取失败：{exc}"
            return BalanceReading(None, error=self.last_error)
        if not isinstance(result, dict):
            return BalanceReading(None, error="DOM 读取结果无法识别")
        points = result.get("points")
        if type(points) is not int or points < 0:
            return BalanceReading(None, error="页面中没有可识别的积分数字")
        source = str(result.get("source") or "DOM")
        return BalanceReading(points, f"页面 {source}" if source else "页面")

    def from_userinfo_api(self, page: Page) -> BalanceReading:
        try:
            result = page.evaluate(
                """
                async (path) => {
                  try {
                    const r = await fetch(path, {
                      credentials: 'include',
                      signal: AbortSignal.timeout(8000),
                      headers: { 'Accept': 'application/json',
                                 'X-Requested-With': 'XMLHttpRequest' }
                    });
                    if (!r.ok) return { __error__: `HTTP ${r.status}` };
                    const text = await r.text();
                    if (!text.trim().startsWith('{')) return { __error__: 'non-json' };
                    return JSON.parse(text);
                  } catch (e) { return { __error__: String(e) }; }
                }
                """,
                USERINFO_API,
            )
        except Exception as exc:
            return BalanceReading(None, error=f"getuserinfo 失败：{exc}")
        if not isinstance(result, dict):
            return BalanceReading(None, error="getuserinfo 返回空")
        if "__error__" in result:
            return BalanceReading(None, error=f"getuserinfo 不可用（{result['__error__']}）")
        dashboard = result.get("dashboard")
        status = dashboard.get("userStatus") if isinstance(dashboard, dict) else None
        if isinstance(status, dict) and status.get("isRewardsUser") is False:
            return BalanceReading(None, error="getuserinfo 显示当前未登录")
        points = _first_int(status.get("availablePoints")) if isinstance(status, dict) else None
        if points is None:
            return BalanceReading(None, error="getuserinfo 中没有 availablePoints")
        auto = describe_auto_redeem(
            (dashboard or {}).get("autoRedeemItem") if isinstance(dashboard, dict) else None
        )
        return BalanceReading(points, "Rewards 接口", auto_redeem=auto)

    def from_flyout(self, page: Page) -> BalanceReading:
        """Open the Rewards flyout in a throwaway tab and read its view model."""
        tab = None
        context = page.context
        try:
            tab = context.new_page()
            tab.goto(FLYOUT_URL, wait_until="domcontentloaded", timeout=30000)
            try:
                tab.wait_for_function("() => !!window.flyoutViewModel", timeout=8000)
            except Exception:
                pass
            payload = None
            try:
                payload = tab.evaluate("() => window.flyoutViewModel || null")
            except Exception:
                payload = None
            if not isinstance(payload, dict):
                payload = extract_view_model(tab.content()[:800000])
            reading = parse_flyout_payload(payload)
            if reading.ok:
                reading = BalanceReading(
                    reading.points, reading.source, reading.auto_redeem,
                    reading.orders, reading.checked_at,
                )
            return reading
        except Exception as exc:
            return BalanceReading(None, error=f"Bing 弹层读取失败：{exc}")
        finally:
            if tab is not None:
                try:
                    tab.close()
                except Exception:
                    pass

    # ------------------------------------------------------------------ main

    def read(
        self,
        page: Page,
        *,
        token: str = "",
        full: bool = False,
        want_auto_redeem: bool | None = None,
        country: str = "cn",
        known: list[str] | None = None,
        on_error: Callable[[str], None] | None = None,
    ) -> BalanceReading:
        """Read the balance, cheapest surface first.

        ``want_auto_redeem`` (defaults to ``full``) opens the Bing flyout, the
        only source for 自动兑换. It costs a tab and a navigation, so a caller
        that already knows the state can skip it.
        """
        if want_auto_redeem is None:
            want_auto_redeem = full
        errors: list[str] = []
        host = ""
        try:
            from urllib.parse import urlsplit

            host = (urlsplit(page.url).hostname or "").lower()
        except Exception:
            pass

        # The header aria-label carries the balance on the 2026 dashboard, so
        # most reads finish without opening another tab.
        base: BalanceReading | None = None
        for attempt in (lambda: self.from_dom(page, known),
                        lambda: self.from_userinfo_api(page) if host == REWARDS_HOST
                        else BalanceReading(None, error="")):
            try:
                reading = attempt()
            except Exception as exc:  # pragma: no cover - defensive
                errors.append(str(exc))
                continue
            if reading.ok:
                base = reading
                break
            if reading.error:
                errors.append(reading.error)

        if base is not None and not want_auto_redeem:
            self.last_source = base.source
            self.last_error = ""
            if errors and on_error:
                on_error("；".join(errors))
            return base

        flyout = self.from_flyout(page)
        if flyout.ok:
            self.last_source = flyout.source
            self.last_error = ""
            if errors and on_error:
                on_error("；".join(errors))
            return flyout
        errors.append(flyout.error)
        if base is not None:
            self.last_source = base.source
            self.last_error = ""
            if on_error:
                on_error("；".join(errors))
            return base

        if token:
            reading = self._from_dapi(token, country)
            if reading.ok:
                self.last_source = reading.source
                self.last_error = ""
                return reading
            errors.append(reading.error)

        self.last_error = "；".join(errors[-3:]) or "未能读取积分"
        if on_error:
            on_error(self.last_error)
        return BalanceReading(None, error=self.last_error)

    def _from_dapi(self, token: str, country: str) -> BalanceReading:
        from .rewards_api import DapiClient

        client = DapiClient(self.logger, token, country)
        data = client.get_data()
        if not isinstance(data, dict):
            return BalanceReading(None, error="dapi 无响应")
        status = data.get("userStatus") if isinstance(data.get("userStatus"), dict) else {}
        account = data.get("account") if isinstance(data.get("account"), dict) else {}
        points = _first_int(data.get("balance"), status.get("availablePoints"),
                            account.get("balance"))
        if points is None:
            return BalanceReading(None, error="dapi 中没有余额字段")
        return BalanceReading(points, "dapi")
