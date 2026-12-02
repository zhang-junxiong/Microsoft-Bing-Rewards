from __future__ import annotations

import json
import os
import random
import re
import socket
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import parse_qs, urljoin, urlparse

import requests
from playwright.sync_api import Page, sync_playwright

from .balance import BalanceReader
from .browser_session import open_background_page, profile_in_use
from .config import APP_DIR, LOG_DIR
from .logger import Logger
from .rewards_api import RewardsAPI
from .profiles import AccountIdentity, profile_key, profile_path
from .sanitize import sanitize_text
from .selectors import Selectors

def installed_browsers() -> list[str]:
    """Chrome / Edge installed on this machine, newest preference first."""
    found: list[str] = []
    for executable in ("Google/Chrome/Application/chrome.exe",
                       "Microsoft/Edge/Application/msedge.exe"):
        for variable in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
            base = os.environ.get(variable)
            if not base:
                continue
            candidate = Path(base) / executable
            if candidate.is_file() and str(candidate) not in found:
                found.append(str(candidate))
    return found


def preferred_chrome() -> Optional[str]:
    bundled = APP_DIR / "chrome" / "chrome.exe"
    if bundled.is_file():
        return str(bundled)
    browsers = installed_browsers()
    return browsers[0] if browsers else None


class BrowserController:
    """Launch a dedicated Chrome profile with CDP and drive it via Playwright."""

    def __init__(
        self,
        logger: Logger,
        browser_path: str = "",
        profile_dir: str = "",
        debug_port: int = 9222,
        headless: bool = False,
        region: str = "cn",
        proxy_server: str = "",
        stop_event: threading.Event | None = None,
    ) -> None:
        self.logger = logger
        self.selectors = Selectors(logger)
        self.balances = BalanceReader(logger)
        self.anomaly_callback: Callable[[str], None] | None = None
        self.region = region
        self.proxy_server = proxy_server.strip()
        if browser_path:
            self.browser_path = browser_path
        else:
            chrome = preferred_chrome()
            if not chrome:
                raise RuntimeError(
                    "未找到可用浏览器。请安装 Chrome 或 Edge，或在设置中指定可执行文件。"
                )
            self.browser_path = chrome
        self.profile_dir = profile_path(profile_dir)
        self.debug_port = int(debug_port)
        self.headless = headless
        self.stop_event = stop_event or threading.Event()
        self._pw = None
        self._browser = None
        self._page: Optional[Page] = None
        self._proc = None
        self._port_file = self.profile_dir / ".cdp-port"
        self._session_record: str | None = None
        self._dapi_token = ""
        self._token_missing_seen = False
        self._token_session = None

    def check_cancelled(self) -> None:
        if self.stop_event.is_set():
            raise InterruptedError("操作已停止")

    def _websocket(self, port: int) -> str:
        for host in ("127.0.0.1", "[::1]"):
            try:
                response = requests.get(
                    f"http://{host}:{port}/json/version", timeout=1, allow_redirects=False
                )
                if response.status_code == 200:
                    path = urlparse(response.json()["webSocketDebuggerUrl"]).path
                    if re.fullmatch(r"/devtools/browser/[\w-]+", path):
                        return f"ws://{host}:{port}{path}"
            except Exception:
                continue
        return ""

    def _saved_session(self) -> str:
        try:
            saved = json.loads(self._port_file.read_text(encoding="utf-8"))
            if isinstance(saved, dict) and saved.get("profile") == profile_key(self.profile_dir):
                port = int(saved["port"])
                if 1 <= port <= 65535:
                    websocket = self._websocket(port)
                    if websocket and urlparse(websocket).path == saved["browser"]:
                        self.debug_port = port
                        return websocket
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return ""

    def _save_session(self, websocket: str) -> None:
        try:
            self.profile_dir.mkdir(parents=True, exist_ok=True)
            saved = {"profile": profile_key(self.profile_dir), "port": self.debug_port,
                     "browser": urlparse(websocket).path}
            record = json.dumps(saved)
            self._port_file.write_text(record, encoding="utf-8")
            self._session_record = record
        except OSError as exc:
            self.logger.warn(f"无法保存档案连接信息：{exc}")

    def _clear_saved_port(self) -> None:
        try:
            if self._session_record and self._port_file.read_text(encoding="utf-8") == self._session_record:
                self._port_file.unlink(missing_ok=True)
        except Exception:
            pass

    def _port_free(self, port: int) -> bool:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                sock.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False

    def _choose_debug_port(self) -> None:
        base = self.debug_port
        for port in range(base, min(base + 30, 65536)):
            if self._port_free(port):
                if port != base:
                    self.logger.warn(
                        f"CDP 端口 {base} 被占用，使用空闲端口 {port}"
                    )
                self.debug_port = port
                return
        raise RuntimeError(f"找不到可用的 CDP 端口（从 {base} 开始尝试 30 个）")

    def _notify_anomaly(self, message: str) -> None:
        self.logger.warn(f"检测到异常：{message}")
        if self.anomaly_callback is not None:
            try:
                self.anomaly_callback(message)
            except Exception:
                pass

    def _check_anomaly(self, page: Page) -> bool:
        try:
            if not page.url or page.url == "about:blank":
                return False
            # Only visible text: bundled scripts often mention captcha terms.
            text = (page.locator("body").inner_text(timeout=1500) or "")[:30000].lower()
            for marker in self.selectors.anomaly_markers:
                if marker.lower() in text:
                    self._notify_anomaly(f"页面出现“{marker}”提示：{page.url}")
                    self.save_snapshot(page, "anomaly")
                    return True
        except Exception:
            pass
        return False

    def save_snapshot(self, page: Page, tag: str) -> Optional[Path]:
        """Save a sanitized HTML snapshot for diagnostics."""
        try:
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            html = sanitize_text(page.content()[:500000])
            path = LOG_DIR / f"snapshot-{tag}-{datetime.now():%Y%m%d-%H%M%S}.html"
            path.write_text(html, encoding="utf-8")
            self.logger.info(f"已保存页面快照：{path.name}")
            return path
        except Exception as exc:
            self.logger.warn(f"保存页面快照失败：{exc}")
            return None

    def read_points(self, page: Page) -> Optional[int]:
        if self.stop_event.is_set():
            return None
        return self.balances.read(
            page, token=self._dapi_token,
            known=self.selectors.points_selectors,
            on_error=lambda message: self.logger.debug(f"积分读取：{message}"),
        ).points

    def read_account_name(self, page: Page) -> str:
        """Return the signed-in display name, e.g. from 俊雄 张。19,249 分。"""
        try:
            name = page.evaluate(
                """
                () => {
                  for (const el of document.querySelectorAll('[aria-label]')) {
                    const label = el.getAttribute('aria-label') || '';
                    const match = label.match(
                      /^(.+?)[。.]\\s*[\\d,]+\\s*(?:积分|分|points?)(?![a-z])/i
                    );
                    if (match && match[1].trim()) return match[1].trim();
                  }
                  const nick = document.querySelector(
                    '#id_n, #mectrl_currentAccount_primary'
                  );
                  return nick ? (nick.textContent || '').trim() : '';
                }
                """
            )
            return str(name or "").strip()
        except Exception as exc:
            self.logger.debug(f"读取账号名失败：{exc}")
            return ""

    def read_account_identity(self, page: Page) -> AccountIdentity:
        """Read an email only if the current-account control explicitly displays it."""
        name = self.read_account_name(page)
        host = (urlparse(page.url).hostname or "").lower()
        if host not in {"bing.com", "www.bing.com", "cn.bing.com", "rewards.bing.com",
                        "rewards.microsoft.com"}:
            return AccountIdentity(name)
        try:
            # #id_n and the avatar labels can contain a nickname that looks
            # like an email, including a nickname shared by two accounts.
            values = page.locator("#mectrl_currentAccount_secondary:visible").all_inner_texts()
            emails = {value.strip().casefold() for value in values if isinstance(value, str)
                      and re.fullmatch(r"[\w.+%'-]+@[\w.-]+\.[a-zA-Z]{2,}", value.strip())
                      and ".." not in value}
            return AccountIdentity(name, emails.pop() if len(emails) == 1 else "")
        except Exception:
            return AccountIdentity(name)

    def _launch(self) -> str:
        if not Path(self.browser_path).exists():
            raise RuntimeError(f"浏览器路径不存在：{self.browser_path}")
        if profile_in_use(self.profile_dir):
            raise RuntimeError("此浏览器档案正在其他窗口或程序中使用。请先关闭对应窗口或等待运行结束，再重试。")
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        # The bundled Chrome is first; if it cannot start (missing runtime,
        # blocked by policy, wrong architecture), fall back to an installed one
        # so a new machine still gets a login window.
        candidates = [self.browser_path]
        candidates += [path for path in installed_browsers() if path != self.browser_path]
        errors: list[str] = []
        for path in candidates:
            try:
                return self._launch_with(path)
            except RuntimeError as exc:
                errors.append(f"{Path(path).name}: {exc}")
                if len(candidates) > 1:
                    self.logger.warn(f"浏览器启动失败，尝试下一个：{path}（{exc}）")
        raise RuntimeError("未能启动浏览器：" + "；".join(errors))

    def _launch_with(self, path: str) -> str:
        args = [
            path,
            f"--remote-debugging-port={self.debug_port}",
            f"--user-data-dir={self.profile_dir}",
            "--enable-automation",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-popup-blocking",
            "about:blank",
        ]
        if self.headless:
            args.append("--headless=new")
        if self.proxy_server:
            args.append(f"--proxy-server={self.proxy_server}")
        mode = "后台" if self.headless else "可见窗口"
        self.logger.info(f"启动 Chrome（{mode}）：{path}")
        proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self._proc = proc
        try:
            for _ in range(80):
                self.check_cancelled()
                if proc.poll() is not None:
                    raise RuntimeError("浏览器进程已退出")
                websocket = self._websocket(self.debug_port)
                if websocket:
                    self.logger.info("Chrome 调试端口已就绪")
                    return websocket
                self.stop_event.wait(0.5)
            raise RuntimeError("调试端口未就绪，请检查端口占用或档案锁定")
        except Exception:
            self._kill_process(proc)
            raise

    @staticmethod
    def _kill_process(proc) -> None:
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except Exception:
                    proc.kill()
        except Exception:
            pass

    def start(self, *, read_only: bool = False) -> Page:
        try:
            return self._start(read_only=read_only)
        except Exception:
            self.shutdown()
            raise

    def _start(self, *, read_only: bool) -> Page:
        self.check_cancelled()
        websocket = self._saved_session()
        if websocket:
            self.logger.info("复用所选档案的浏览器会话")
        else:
            self.check_cancelled()
            self._choose_debug_port()
            websocket = self._launch()

        last_error: Exception | None = None
        for _ in range(3):
            self.check_cancelled()
            try:
                self._pw = sync_playwright().start()
                self._browser = self._pw.chromium.connect_over_cdp(websocket, timeout=15000)
                session = self._browser.new_browser_cdp_session()
                try:
                    args = session.send("Browser.getBrowserCommandLine")["arguments"]
                    paths = [arg.split("=", 1)[1].strip('"') for arg in args
                             if arg.startswith("--user-data-dir=")]
                    actual = Path(paths[0]) if len(paths) == 1 else None
                    if actual is None or not actual.is_absolute() or actual.resolve() != self.profile_dir:
                        raise ValueError("浏览器与所选档案不一致，已取消连接")
                    actual_headless = any(arg.split("=", 1)[0] == "--headless" for arg in args)
                    background_tab = read_only and self.headless and not actual_headless
                    if self.headless != actual_headless and not background_tab:
                        if self.headless:
                            raise ValueError("此档案的官网窗口仍然开着。请关闭该档案的浏览器窗口后，再开始后台运行。")
                        raise ValueError("此档案正在后台使用。请等待本次运行结束，或先停止运行，再打开奖励页。")
                finally:
                    session.detach()
                self.check_cancelled()
                contexts = self._browser.contexts
                context = contexts[0] if contexts else self._browser.new_context()
                self._page = open_background_page(context) if background_tab else context.new_page()
                self._page.set_default_timeout(15000)
                self._observe_dapi(self._page)
                self.check_cancelled()
                self._save_session(websocket)
                self.logger.info("已连接到 Chrome")
                return self._page
            except Exception as exc:
                last_error = exc
                self.close()
                if isinstance(exc, InterruptedError):
                    raise
                if isinstance(exc, ValueError):
                    break
                self.stop_event.wait(1)
        raise RuntimeError(f"连接 Chrome 失败：{last_error}")

    def open_rewards(self, page: Optional[Page] = None) -> Page:
        page = page or self._page
        if page is None:
            raise RuntimeError("浏览器尚未连接")
        page.goto("https://rewards.bing.com/", wait_until="domcontentloaded", timeout=30000)
        return page

    def goto_dashboard(self, page: Optional[Page] = None) -> Page:
        page = page or self._page
        if page is None:
            raise RuntimeError("浏览器尚未连接")
        page.goto(
            "https://rewards.bing.com/dashboard",
            wait_until="domcontentloaded",
            timeout=30000,
        )
        page.wait_for_timeout(1000)
        self.focus_page(page)
        return page

    def focus_page(self, page: Page) -> None:
        """Make the page visible/focused so dashboard cards have a real layout."""
        cdp = None
        try:
            cdp = page.context.new_cdp_session(page)
            cdp.send("Page.bringToFront")
            cdp.send("Emulation.setFocusEmulationEnabled", {"enabled": True})
            cdp.send("Page.setWebLifecycleState", {"state": "active"})
        except Exception as exc:
            self.logger.debug(f"聚焦页面失败：{exc}")
        finally:
            if cdp is not None:
                try:
                    cdp.detach()
                except Exception:
                    pass

    def task_cards(self, page: Page) -> list[dict]:
        try:
            cards = page.evaluate(
                """
                (selectors) => {
                  const list = Array.from(document.querySelectorAll(selectors.join(',')));
                  return list.map((el, index) => {
                    const rect = el.getBoundingClientRect();
                    const style = getComputedStyle(el);
                    return {
                      index,
                      text: (el.innerText || '').trim().slice(0, 200),
                      href: el.href || el.getAttribute('href') || '',
                      x: Math.round(rect.left + rect.width / 2),
                      y: Math.round(rect.top + rect.height / 2),
                      width: Math.round(rect.width),
                      height: Math.round(rect.height),
                      visible: style.display !== 'none' && style.visibility !== 'hidden'
                    };
                  }).filter(item => item.visible && item.width > 2 && item.height > 2);
                }
                """,
                self.selectors.task_cards,
            )
            return cards or []
        except Exception as exc:
            self.logger.debug(f"读取任务卡失败：{exc}")
            return []

    @staticmethod
    def _task_q(url: str) -> str:
        try:
            return (parse_qs(urlparse(url).query).get("q") or [""])[0]
        except Exception:
            return ""

    def _match_task_card(self, cards: list[dict], task) -> dict | None:
        title = (getattr(task, "title", "") or "").replace("\n", " ").strip()
        destination = getattr(task, "destination", "") or ""
        expected_q = self._task_q(destination)
        best: tuple[int, dict] | None = None
        for card in cards:
            text = (card.get("text") or "").replace("\n", " ")
            card_q = self._task_q(card.get("href") or "")
            score = 0
            if expected_q and card_q and expected_q.lower() in card_q.lower():
                score += 10
            if title and title[:6] in text:
                score += 6
            if title and title[:4] in text:
                score += 3
            if score and (best is None or score > best[0]):
                best = (score, card)
        return best[1] if best else None

    @staticmethod
    def _url_key(url: str) -> tuple[str, str]:
        try:
            parsed = urlparse(url or "")
            return (parsed.netloc.lower(), parsed.path.rstrip("/"))
        except Exception:
            return ("", "")

    def _wait_new_page(
        self, page: Page, previous_pages: set[Page], timeout: int = 15,
        expected_url: str = "",
    ) -> Page | None:
        deadline = time.time() + timeout
        expected = self._url_key(expected_url)
        while time.time() < deadline:
            if self.stop_event.is_set():
                return None
            try:
                fresh = [candidate for candidate in page.context.pages
                         if candidate not in previous_pages and not candidate.is_closed()]
            except Exception:
                fresh = []
            if fresh:
                # Some Rewards cards use rel=noopener, so opener() is None even
                # though the card really opened a tab. Match the target first.
                if expected != ("", ""):
                    for candidate in fresh:
                        try:
                            if self._url_key(candidate.url) == expected:
                                return candidate
                        except Exception:
                            continue
                for candidate in fresh:
                    try:
                        if candidate.opener() == page:
                            return candidate
                    except Exception:
                        continue
            try:
                page.wait_for_timeout(500)
            except Exception:
                time.sleep(0.5)
        return None

    def trusted_click_card(self, page: Page, card: dict) -> Page | None:
        """Dispatch a trusted CDP mouse click on a dashboard task card."""
        self.focus_page(page)
        try:
            rect = page.evaluate(
                """
                (payload) => {
                  const list = Array.from(document.querySelectorAll(payload.selectors.join(',')))
                    .filter(el => {
                      const r = el.getBoundingClientRect();
                      const s = getComputedStyle(el);
                      return s.display !== 'none' && s.visibility !== 'hidden' && r.width > 2 && r.height > 2;
                    });
                  const el = list[payload.index];
                  if (!el) return null;
                  el.scrollIntoView({block: 'center', inline: 'center'});
                  const r = el.getBoundingClientRect();
                  return {x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2)};
                }
                """,
                {"selectors": self.selectors.task_cards, "index": card.get("index", 0)},
            )
        except Exception as exc:
            self.logger.warn(f"定位任务卡坐标失败：{exc}")
            return None
        if not rect:
            return None
        page.wait_for_timeout(250)
        self.check_cancelled()
        previous_pages = set(page.context.pages)
        cdp = None
        try:
            cdp = page.context.new_cdp_session(page)
            cdp.send(
                "Input.dispatchMouseEvent",
                {"type": "mouseMoved", "x": rect["x"], "y": rect["y"], "button": "none", "buttons": 0},
            )
            page.wait_for_timeout(120)
            cdp.send(
                "Input.dispatchMouseEvent",
                {"type": "mousePressed", "x": rect["x"], "y": rect["y"], "button": "left", "buttons": 1, "clickCount": 1},
            )
            page.wait_for_timeout(80)
            cdp.send(
                "Input.dispatchMouseEvent",
                {"type": "mouseReleased", "x": rect["x"], "y": rect["y"], "button": "left", "buttons": 0, "clickCount": 1},
            )
        except Exception as exc:
            self.logger.warn(f"trusted 点击失败：{exc}")
            return None
        finally:
            if cdp is not None:
                try:
                    cdp.detach()
                except Exception:
                    pass

        popup = self._wait_new_page(
            page, previous_pages, timeout=15, expected_url=card.get("href") or ""
        )
        if popup is not None and not self.stop_event.is_set():
            try:
                popup.wait_for_load_state("domcontentloaded", timeout=15000)
                popup.bring_to_front()
            except Exception:
                pass
            self.logger.info("任务已在新标签页打开")
        elif popup is None:
            self.logger.warn("点击后未捕获到新标签页")
        return popup

    def click_task(self, page: Page, task) -> Page | None:
        if getattr(task, "source", "") == "quest":
            url = getattr(task, "destination", "") or ""
            if not url.startswith("http"):
                url = "https://rewards.bing.com" + url
            page.goto(url, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(1500)
            self.focus_page(page)
            card = next(
                (item for item in self.task_cards(page)
                 if (item.get("href") or "").startswith("http")),
                None,
            )
            if card is None:
                self.logger.warn("打卡页没有可执行的步骤")
                return None
            return self.trusted_click_card(page, card)
        if getattr(task, "source", "") == "earn":
            page.goto(
                "https://rewards.bing.com/earn",
                wait_until="domcontentloaded",
                timeout=30000,
            )
            page.wait_for_timeout(1200)
            self.focus_page(page)
        else:
            page = self.goto_dashboard(page)
        cards: list[dict] = []
        for _ in range(10):
            self.check_cancelled()
            cards = self.task_cards(page)
            if cards:
                break
            page.wait_for_timeout(1000)
        if not cards:
            self.logger.warn("dashboard 没有可用任务卡")
            return None
        card = self._match_task_card(cards, task)
        if card is None:
            self.logger.warn(f"未匹配到任务卡：{getattr(task, 'title', '')}")
            return None
        return self.trusted_click_card(page, card)

    def close_popups(self, page: Page) -> None:
        try:
            page.evaluate(
                """
                () => {
                  const labels = ['Close', 'No thanks', '以后再说', '关闭', 'Dismiss'];
                  let closed = 0;
                  for (const button of document.querySelectorAll('button')) {
                    const text = (button.innerText || '').trim();
                    const aria = button.getAttribute('aria-label') || '';
                    if (labels.some(label => text === label || aria === label)) {
                      button.click();
                      closed += 1;
                    }
                  }
                  return closed;
                }
                """
            )
            page.wait_for_timeout(200)
        except Exception:
            pass

    def check_login(self, page: Optional[Page] = None) -> tuple[bool, str]:
        page = self.open_rewards(page)
        page.wait_for_timeout(600)
        if "login.live.com" in page.url:
            return False, "页面跳转到了登录页，请先登录 Microsoft 账户"

        sign_in = page.locator(
            "#id_a[aria-label='登录'], #id_a[aria-label='Sign in'], "
            "a:has-text('Sign in'), a:has-text('登录'), "
            "button:has-text('Sign in'), button:has-text('登录')"
        ).count()
        avatar = page.locator(
            "#id_p:visible, #id_n:visible, "
            "img[alt*='个人资料']:visible, img[src*='avatar']:visible"
        ).count()
        if sign_in and not avatar:
            return False, "未检测到登录状态，请在打开的奖励页面手动登录微软账户"

        points = self.read_points(page)
        # Reading the whole document is expensive; only do it when the cheap
        # signals were inconclusive.
        signed_out_hint = False
        if avatar == 0 and points is None:
            html = page.content()
            signed_out_hint = any(
                marker in html for marker in ("Sign out", "退出登录", "注销")
            )
        if avatar > 0 or points is not None or signed_out_hint:
            evidence = f"，积分 {points}" if points is not None else ""
            return True, f"已登录（检测到账户状态{evidence}）"
        return False, "无法确认登录状态，请先点击“打开奖励页并登录”完成登录"

    def bing_home_url(self) -> str:
        if self.region == "us":
            return "https://www.bing.com/?cc=us&setlang=en"
        if self.region == "cn":
            return "https://www.bing.com/?cc=cn&setlang=zh-cn"
        return "https://www.bing.com/"

    def _search_once(
        self, page: Page, term: str, type_delay_ms: int, enable_scroll: bool
    ) -> tuple[bool, str]:
        page.goto(self.bing_home_url(), wait_until="domcontentloaded", timeout=30000)
        box = page.locator("#sb_form_q, input[name='q']").first
        box.wait_for(state="visible", timeout=10000)
        self.check_cancelled()
        box.fill("")
        box.press_sequentially(term, delay=max(10, int(type_delay_ms)))
        self.check_cancelled()
        box.press("Enter")
        page.wait_for_load_state("domcontentloaded", timeout=30000)
        page.wait_for_timeout(600)

        if "bing.com/search" not in page.url or "q=" not in page.url:
            return False, "未跳转到搜索结果页"
        if self._check_anomaly(page):
            return False, "页面出现验证/异常提示，已暂停"
        results = page.locator("#b_results .b_algo, li.b_algo").count()
        if results == 0:
            return False, "未检测到搜索结果"

        if enable_scroll:
            for _ in range(random.randint(2, 4)):
                page.mouse.wheel(0, random.randint(250, 650))
                page.wait_for_timeout(random.randint(500, 1200))
        return True, f"检测到 {results} 条结果"

    def search(
        self,
        page: Page,
        term: str,
        type_delay_ms: int = 45,
        enable_scroll: bool = True,
        retries: int = 2,
    ) -> tuple[bool, str]:
        last_message = "未执行"
        for attempt in range(1, int(retries) + 2):
            self.check_cancelled()
            try:
                ok, last_message = self._search_once(
                    page, term, type_delay_ms, enable_scroll
                )
                if ok:
                    return True, last_message
                self.logger.warn(f"第 {attempt} 次搜索验证失败：{last_message}")
                if any(marker in last_message for marker in ("验证", "异常")):
                    return False, last_message
            except Exception as exc:
                last_message = str(exc)
                self.logger.warn(f"第 {attempt} 次搜索异常：{exc}")
            if attempt <= retries:
                self.stop_event.wait(1.5)
        return False, last_message

    def _task_candidates(self, page: Page) -> list[dict]:
        items: list[dict] = []
        locators = page.locator(self.selectors.candidate_selector)
        for index in range(locators.count()):
            try:
                element = locators.nth(index)
                text = (element.inner_text() or "").strip()
                aria = element.get_attribute("aria-label") or ""
                href = element.get_attribute("href") or ""
                combined = f"{text} {aria}".lower()

                if any(d in combined for d in self.selectors.done_keywords):
                    continue
                href_has_task = any(
                    k in href.lower() for k in ("quest", "task", "challenge")
                )
                if href:
                    path = urlparse(href).path.strip("/").lower()
                    if path in ("", "earn", "dashboard", "redeem", "about"):
                        continue
                    action_words = (
                        "完成", "开始", "去", "投票", "测验", "阅读", "打卡",
                        "participate", "poll", "quiz", "complete", "start",
                    )
                    if not href_has_task and not any(w in combined for w in action_words):
                        continue
                elif not any(k in combined for k in self.selectors.task_keywords):
                    continue
                if href and not href.startswith("http"):
                    href = urljoin(page.url, href)
                if href and not any(
                    domain in href for domain in self.selectors.task_domains
                ):
                    continue

                key = (href or text or aria)[:200]
                if not key:
                    continue
                items.append({"index": index, "key": key, "text": text or aria, "href": href})
            except Exception:
                continue

        seen: set[str] = set()
        unique: list[dict] = []
        for item in items:
            if item["key"] in seen:
                continue
            seen.add(item["key"])
            unique.append(item)
        return unique

    def collect_tasks(self, page: Page) -> list[dict]:
        result: list[dict] = []
        seen: set[str] = set()
        for source, url in (
            ("dashboard", "https://rewards.bing.com/dashboard"),
            ("earn", "https://rewards.bing.com/earn"),
        ):
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(1200)
                if self._check_anomaly(page):
                    continue
                candidates = self._task_candidates(page)
                self.logger.info(f"{source} 发现 {len(candidates)} 个候选任务")
                if not candidates:
                    self.save_snapshot(page, f"{source}-no-candidates")
                for item in candidates:
                    if item["key"] in seen:
                        continue
                    seen.add(item["key"])
                    result.append({**item, "source": source})
            except Exception as exc:
                self.logger.warn(f"收集 {source} 任务失败：{exc}")
        return result

    def open_task(self, page: Page, task: dict, dwell_seconds: int = 6) -> tuple[bool, str]:
        source = task.get("source", "earn")
        url = (
            "https://rewards.bing.com/dashboard"
            if source == "dashboard"
            else "https://rewards.bing.com/earn"
        )
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(800)
            if self._check_anomaly(page):
                return False, "任务页出现验证/异常提示"
            candidates = self._task_candidates(page)
            match = next((item for item in candidates if item["key"] == task["key"]), None)
            if match is None:
                return False, "任务已消失或已完成，跳过"

            if match["href"].startswith("http"):
                popup = page.context.new_page()
                try:
                    popup.goto(match["href"], wait_until="domcontentloaded", timeout=20000)
                    popup.wait_for_timeout(dwell_seconds * 1000)
                finally:
                    popup.close()
            else:
                try:
                    with page.context.expect_page(timeout=3000) as popup_info:
                        page.locator(self.selectors.candidate_selector).nth(
                            match["index"]
                        ).click(timeout=5000)
                    popup = popup_info.value
                    try:
                        popup.wait_for_load_state("domcontentloaded", timeout=15000)
                        popup.wait_for_timeout(dwell_seconds * 1000)
                    finally:
                        popup.close()
                except Exception:
                    page.locator(self.selectors.candidate_selector).nth(
                        match["index"]
                    ).click(timeout=5000)
                    page.wait_for_timeout(dwell_seconds * 1000)

            page.goto(url, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(800)
            if match["href"]:
                for card in RewardsAPI(self.logger).get_dom_tasks(page):
                    href = card.get("href")
                    if href and urljoin(page.url, href) == match["href"] and card.get("complete") is True:
                        return True, "该任务已显示完成"
            self.save_snapshot(page, "task-unverified")
            return False, "缺少该任务的完成凭据，待核实"
        except Exception as exc:
            return False, f"任务点击异常：{exc}"

    def _observe_dapi(self, page: Page) -> None:
        """Capture the Bearer token from real dapi traffic when possible."""
        try:
            session = page.context.new_cdp_session(page)
            session.on("Network.requestWillBeSent", self._capture_dapi_token)
            session.send("Network.enable")
            self._token_session = session
        except Exception as exc:
            self.logger.debug(f"无法监听 dapi 请求：{exc}")

    def _capture_dapi_token(self, params) -> None:
        try:
            request = params.get("request") or {}
            url = str(request.get("url") or "")
            if "rewardsplatform.microsoft.com" not in url and "/dapi" not in url:
                return
            headers = request.get("headers") or {}
            for key, value in headers.items():
                if str(key).lower() != "authorization":
                    continue
                text = str(value).strip()
                if not text.lower().startswith("bearer "):
                    return
                token = text[7:].strip()
                if len(token) > 120 and token != self._dapi_token:
                    self._dapi_token = token
                    self._token_missing_seen = False
                    self.logger.info("已从浏览器请求捕获 dapi token")
                return
        except Exception:
            pass

    def known_token(self) -> str:
        return self._dapi_token

    def remember_token(self, token: str) -> None:
        if token:
            self._dapi_token = token
            self._token_missing_seen = False

    def detach(self) -> None:
        """Stop the Playwright driver but leave the browser page open."""
        try:
            if self._token_session is not None:
                self._token_session.detach()
        except Exception:
            pass
        self._token_session = None
        try:
            if self._pw is not None:
                self._pw.stop()
        except Exception:
            pass
        self._page = None
        self._browser = None
        self._pw = None

    def page_closed(self) -> bool:
        try:
            return self._page is None or self._page.is_closed()
        except Exception:
            return True

    def restart(self) -> Page:
        """Reconnect to the same Chrome profile (or relaunch) with a fresh tab."""
        self.close()
        self.detach()
        return self.start()

    def ensure_page(self, page: Optional[Page] = None) -> Page:
        """Return a live page, reopening one if the tab or browser was closed."""
        for candidate in (page, self._page):
            try:
                if candidate is not None and not candidate.is_closed():
                    self._page = candidate
                    return candidate
            except Exception:
                continue
        self.logger.warn("浏览器页面已关闭，正在重新连接")
        return self.restart()

    def close(self) -> None:
        try:
            if self._page is not None and not self._page.is_closed():
                self._page.close()
        except Exception:
            pass
        self.detach()

    def shutdown(self) -> None:
        """Close the page and terminate a Chrome process we launched."""
        self.close()
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        self._clear_saved_port()
        try:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=5)
            except Exception:
                pass
