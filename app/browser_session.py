import sys
from contextlib import suppress
from pathlib import Path
from uuid import uuid4

from playwright.sync_api import BrowserContext, Error, Page


def profile_in_use(profile: Path) -> bool:
    if (profile / "SingletonLock").exists():
        return True
    if sys.platform == "win32":
        # Chromium holds this file without read sharing while the profile is open.
        try:
            with (profile / "lockfile").open("rb"):
                pass
        except FileNotFoundError:
            pass
        except PermissionError:
            return True
    return False


def open_background_page(context: BrowserContext) -> Page:
    """Open an inactive, identifiable tab in an existing Chromium window."""
    browser = context.browser
    if browser is None or not context.pages:
        raise ValueError("请先关闭此档案的官网窗口，再刷新今日进度。")
    marker = f"about:blank#{uuid4().hex}"
    session = browser.new_browser_cdp_session()
    target = None
    try:
        with context.expect_page(lambda page: page.url == marker, timeout=5000) as opened:
            target = session.send("Target.createTarget", {"url": marker, "background": True})
        return opened.value
    except Error as exc:
        if target:
            with suppress(Error):
                session.send("Target.closeTarget", {"targetId": target["targetId"]})
        raise ValueError("浏览器未能打开后台标签。请先关闭此档案的官网窗口，再刷新今日进度。") from exc
    finally:
        with suppress(Error):
            session.detach()
