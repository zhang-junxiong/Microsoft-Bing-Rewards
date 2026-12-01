from __future__ import annotations

import threading

import pystray
from PIL import Image, ImageDraw

from .config import asset_path


class TrayIcon:
    """Minimal system tray icon with show/start-stop/quit actions."""

    def __init__(self, app) -> None:
        self.app = app
        self.icon = pystray.Icon(
            "BingRewardsDesktop",
            self._make_image(),
            "Bing Rewards Desktop",
            menu=pystray.Menu(
                pystray.MenuItem("显示窗口", self._show, default=True),
                pystray.MenuItem("开始 / 停止任务", self._toggle),
                pystray.MenuItem("退出", self._quit),
            ),
        )
        self._thread: threading.Thread | None = None

    @staticmethod
    def _make_image() -> Image.Image:
        path = asset_path("tray.png")
        if path is not None:
            try:
                return Image.open(path).convert("RGBA").resize((64, 64), Image.LANCZOS)
            except Exception:
                pass
        image = Image.new("RGB", (64, 64), "#2F6FED")
        draw = ImageDraw.Draw(image)
        draw.polygon([(32, 10), (39, 26), (56, 26), (42, 37), (47, 54), (32, 44),
                      (17, 54), (22, 37), (8, 26), (25, 26)], fill="white")
        return image

    def _show(self, icon, item) -> None:
        self.app.root.after(0, self.app.root.deiconify)

    def _toggle(self, icon, item) -> None:
        self.app.root.after(0, self.app._on_start if not self.app.engine.is_running() else self.app._on_stop)

    def _quit(self, icon, item) -> None:
        self.app.root.after(0, self.app._quit_app)

    def start(self) -> None:
        self._thread = threading.Thread(target=self.icon.run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        try:
            self.icon.stop()
        except Exception:
            pass
