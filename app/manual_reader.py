"""Open official pages for the user and read visible Rewards progress."""
from __future__ import annotations

import atexit
import hashlib
import os
import queue
import re
import threading
from concurrent.futures import Future
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Error as BrowserError, sync_playwright

from .browser_session import open_background_page, profile_in_use
from .config import APP_DIR
from .manual_models import (BALANCE_JS, DOM_CARDS_JS, LISTING_STATE_JS, QUEST_CARDS_JS, REWARDS_BASE,
                            RewardsTask, TaskListing, TodayProgress)
from .profiles import AccountIdentity, profile_path

DASHBOARD_URL = REWARDS_BASE + "/dashboard"
EARN_URL = REWARDS_BASE + "/earn"
BING_HOME = "https://www.bing.com/"
OFFICIAL_PAGES = {DASHBOARD_URL, EARN_URL, BING_HOME}

HEADER_JS = r"""() => {
    const visible = el => el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden';
    const items = selector => Array.from(document.querySelectorAll(selector)).filter(visible);
    const texts = selector => items(selector).map(el => (el.innerText || '').trim()).filter(Boolean);
    const email = texts('#mectrl_currentAccount_secondary');
    const name = texts('#id_n, #mectrl_currentAccount_primary')[0] || '';
    const signedIn = Boolean(name || email.length || items('#id_p, #mectrl_currentAccount').length);
    const signedOut = items('#id_a, button, a').some(el =>
        /^(sign in|登录|登入)$/i.test((el.innerText || el.getAttribute('aria-label') || '').trim()));
    const balance = (""" + BALANCE_JS + r""")();
    return {name, email, signedIn, signedOut, balance};
}"""


def prefer_browser(browser_path: str = "") -> Path | None:
    bundled = APP_DIR / "chrome" / "chrome.exe"
    if bundled.is_file():
        return bundled
    if browser_path:
        candidate = Path(browser_path)
        return candidate if candidate.is_file() else None
    for relative in ("Google/Chrome/Application/chrome.exe", "Microsoft/Edge/Application/msedge.exe"):
        for name in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
            if os.environ.get(name):
                candidate = Path(os.environ[name]) / relative
                if candidate.is_file():
                    return candidate
    return None


def _offer_id(href: str) -> str:
    match = re.search(r'BTDSUOID%3A%22([^%]+)%22|BTDSUOID:"([^"]+)"', href)
    if match:
        return match.group(1) or match.group(2)
    return "dom-" + hashlib.md5(href.encode()).hexdigest()[:16]


def _listing(page, source: str) -> TaskListing:
    tasks = {}
    complete_read = True
    scripts = [DOM_CARDS_JS, QUEST_CARDS_JS] if source == "earn" else [DOM_CARDS_JS]
    for script in scripts:
        try:
            for card in page.evaluate(script):
                href, title = card["href"], card["title"]
                if not href or not title:
                    complete_read = False
                    continue
                if script == QUEST_CARDS_JS:
                    total = int(card["total"])
                    if total <= 0:
                        complete_read = False
                        continue
                    key = "quest-" + hashlib.md5(href.encode()).hexdigest()[:12]
                    task = RewardsTask(key, title, "quest", int(card["progress"]) >= total, source="quest")
                else:
                    complete = card.get("complete") is True
                    key = _offer_id(href)
                    task = RewardsTask(key, title, "activity", complete, source=source,
                                       hidden=bool(card.get("disabled")) and not complete)
                tasks.setdefault(key, task)
        except (BrowserError, TypeError, ValueError, KeyError, AttributeError):
            complete_read = False
    try:
        state = page.evaluate(LISTING_STATE_JS, [source, bool(tasks)])
    except BrowserError:
        state = "unknown"
    error = ""
    if state == "loading":
        error = "页面仍在加载，待刷新"
    elif not complete_read or not (state == "empty" or state == "ready" and tasks):
        error = "列表未完整读取，待刷新"
    return TaskListing([task for task in tasks.values() if not task.hidden], error)


def _source(page, source):
    url = DASHBOARD_URL if source == "daily" else EARN_URL
    try:
        response = page.goto(url, wait_until="domcontentloaded", timeout=18000)
        current = urlsplit(page.url)
        if current.hostname in {"login.live.com", "login.microsoftonline.com"}:
            raise RuntimeError("请打开官网并登录，再刷新今日进度。")
        paths = {"", "/dashboard"} if source == "daily" else {"/earn"}
        if ((response is not None and not response.ok) or current.scheme != "https"
                or current.hostname not in {"rewards.bing.com", "rewards.microsoft.com"}
                or current.path.rstrip("/") not in paths):
            return {}, TaskListing([], "无法读取对应官网页面")
        page.wait_for_timeout(1000)
        header = page.evaluate(HEADER_JS) or {}
        if header.get("signedOut") and not header.get("signedIn"):
            raise RuntimeError("请打开官网并登录，再刷新今日进度。")
        return header, _listing(page, source)
    except BrowserError:
        return {}, TaskListing([], "页面未能读取，待刷新")


def _email(header: dict) -> str:
    values = {text.strip().casefold() for text in header.get("email", []) if isinstance(text, str)
              and re.fullmatch(r"[\w.+%'-]+@[\w.-]+\.[a-zA-Z]{2,}", text.strip())}
    if len(values) != 1:
        return ""
    return values.pop()


def _read_page(page, stop_event=None) -> tuple[AccountIdentity, TodayProgress]:
    def check():
        if stop_event is not None and stop_event.is_set():
            raise InterruptedError("读取已取消")

    check()
    first, daily = _source(page, "daily")
    check()
    last, earn = _source(page, "earn")
    check()
    before, after = _email(first), _email(last)
    if before and after and before != after:
        raise RuntimeError("读取期间登录账号已改变，请重新刷新。")
    if not any(h.get("signedIn") or h.get("balance") is not None for h in (first, last)):
        raise RuntimeError("未能核验登录账号，请在官网确认登录后重试。")
    points, observed = None, daily.checked_at
    for header, listing in ((first, daily), (last, earn)):
        value = str(header.get("balance", "")).replace(",", "")
        if value.isascii() and value.isdigit():
            points, observed = int(value), listing.checked_at
    source, auto_redeem = "", ""
    if points is None:
        # The 2026 dashboard no longer renders a balance element; the JSON
        # endpoint and the Bing flyout still carry it.
        from .balance import BalanceReader

        reader = BalanceReader(None)
        reading = reader.from_userinfo_api(page)
        if not reading.ok:
            reading = reader.from_flyout(page)
        if reading.ok:
            points, observed = reading.points, earn.checked_at
            source, auto_redeem = reading.source, reading.auto_redeem
    identity = AccountIdentity(last.get("name") or first.get("name") or "", after or before)
    return identity, TodayProgress(
        points, observed, daily, earn,
        balance_source=source, auto_redeem=auto_redeem,
    )


class _BrowserWindows:
    """Playwright contexts stay on one worker thread. Manual tabs stay open for the user."""
    def __init__(self):
        self.driver = None
        self.windows = {}

    def _context(self, profile, executable, *, visible):
        context = self.windows.get(profile)
        if context is not None:
            # The user may have closed the last window while the worker was
            # idle. A command pumps the pending close events from the driver.
            if context.pages:
                try:
                    context.pages[0].wait_for_timeout(0)
                except BrowserError:
                    pass
            browser = context.browser
            if context.pages and (browser is None or browser.is_connected()):
                return context, True
            self.windows.pop(profile, None)
        if profile_in_use(profile):
            raise RuntimeError("此浏览器档案正在其他窗口或程序中使用。请先关闭对应窗口或等待运行结束，再重试。")
        if self.driver is None:
            self.driver = sync_playwright().start()
        profile.mkdir(parents=True, exist_ok=True)
        try:
            context = self.driver.chromium.launch_persistent_context(
                str(profile), executable_path=str(executable), headless=not visible,
                no_viewport=True, chromium_sandbox=True, timeout=20000,
            )
        except BrowserError as exc:
            raise RuntimeError("无法打开浏览器档案。请检查浏览器路径；若此档案正在其他程序中使用，请关闭对应窗口后重试。") from exc
        if visible:
            self.windows[profile] = context
        return context, False

    def visit(self, profile, executable, url):
        context, existing = self._context(profile, executable, visible=True)
        page = context.new_page() if existing or not context.pages else context.pages[0]
        try:
            page.goto(url, wait_until="commit", timeout=18000)
            page.bring_to_front()
        except BrowserError:
            if not existing:
                self.windows.pop(profile, None)
                context.close()
            else:
                page.close()
            raise

    def read(self, profile, executable, stop_event):
        if stop_event is not None and stop_event.is_set():
            raise InterruptedError("读取已取消")
        context, existing = self._context(profile, executable, visible=False)
        try:
            page = open_background_page(context) if existing else context.new_page()
            try:
                return _read_page(page, stop_event)
            finally:
                if not page.is_closed():
                    page.close()
        finally:
            if not existing:
                context.close()

    def close(self):
        for context in self.windows.values():
            try:
                context.close()
            except BrowserError:
                pass
        self.windows.clear()
        if self.driver is not None:
            self.driver.stop()


_jobs = queue.Queue()
_lock = threading.Lock()
_thread = None


def _serve():
    windows = _BrowserWindows()
    try:
        while True:
            job = _jobs.get()
            if job is None:
                return
            method, args, result = job
            try:
                result.set_result(method(windows, *args))
            except Exception as exc:
                result.set_exception(exc)
    finally:
        windows.close()


def _call(method, profile, browser_path, *args):
    global _thread
    executable = prefer_browser(browser_path)
    if executable is None:
        raise RuntimeError("未找到浏览器。请安装 Chrome 或 Edge，或选择可用的浏览器路径。")
    result = Future()
    with _lock:
        if _thread is None:
            _thread = threading.Thread(target=_serve, name="manual-browser", daemon=True)
            _thread.start()
        _jobs.put((method, (profile_path(profile), executable, *args), result))
    return result.result()


def read_today(profile: str | Path, *, browser_path: str = "", stop_event=None) -> tuple[AccountIdentity, TodayProgress]:
    return _call(_BrowserWindows.read, profile, browser_path, stop_event)


def open_official(profile: str | Path, url: str = DASHBOARD_URL, *, browser_path: str = "") -> None:
    if url not in OFFICIAL_PAGES:
        raise ValueError("请选择官网概览、更多活动或 Bing 首页。")
    _call(_BrowserWindows.visit, profile, browser_path, url)


def close_browsers() -> None:
    global _thread
    with _lock:
        if _thread is not None:
            _jobs.put(None)
            _thread.join()
            _thread = None


atexit.register(close_browsers)
