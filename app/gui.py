"""Desktop UI.

Structure follows the GPUI Kit Design Guides: a stable sidebar-workspace
shell, the primary task (today's run) given the most space and the only
primary action in its decision area, restrained colour, visible states,
help next to fields, named confirmations, and a keyboard path.
"""
from __future__ import annotations

import queue
import sys
import time
import threading
import tkinter as tk
import webbrowser
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, simpledialog, ttk
from typing import Callable

from . import __version__
from .accounts import load_accounts, ordered_profiles
from .balance import BalanceReading
from .balance_history import BalanceSample
from .browser import BrowserController, preferred_chrome
from .config import (
    APP_DIR,
    CONFIG_PATH,
    DATA_DIR,
    DEFAULT_PROFILE_DIR,
    LOG_DIR,
    MIGRATION_REPORT,
    Config,
    ConfigFieldError,
    asset_path,
)
from .engine import AutomationEngine
from .logger import DISPLAY_LINE_LIMIT, Logger
from .log_view import LogBuffer, LogText
from .overview import OverviewReading, observation_time, official_task_page
from .profiles import LEGACY_LABEL, profile_path
from .rewards_api import RewardsAPI
from .scheduling import DailyReminder
from .sanitize import write_diagnostics
from .theme import (
    FONT,
    FONT_BODY,
    FONT_BODY_BOLD,
    FONT_CAPTION,
    FONT_MONO,
    FONT_SECTION,
    FONT_TITLE,
    SPACE_LG,
    SPACE_MD,
    SPACE_SM,
    SPACE_XL,
    SPACE_XS,
    apply_theme,
    palette_for,
)
from .updater import UpdateError, UpdateService
from .widgets import (
    Badge,
    Button,
    CheckToggle,
    NavItem,
    StatTile,
    Tooltip,
    confirm,
    hairline,
    info,
    open_path,
    section,
)

NAV_ITEMS = (
    ("home", "概览"),
    ("logs", "日志"),
    ("config", "设置"),
    ("about", "关于"),
)


class App:
    def __init__(
        self, root: tk.Tk | None = None, remind: bool = False,
        reminder_pending: Callable[[], bool] | None = None,
    ) -> None:
        self.root = root or tk.Tk()
        self.config = Config.load()
        self.palette = palette_for(self.config.appearance)
        self.style = apply_theme(self.root, self.palette)

        self.root.title(f"Bing Rewards Desktop v{__version__}")
        # Fit small laptop screens (1366x768 at 125% scaling clips a fixed
        # 1000x720 window, which used to hide the login button).
        width = min(1000, max(860, self.root.winfo_screenwidth() - 120))
        height = min(720, max(560, self.root.winfo_screenheight() - 160))
        self.root.geometry(f"{width}x{height}")
        self.root.minsize(860, 560)
        self._set_window_icon()

        self.logger = Logger(self.config.log_level)
        self.logger.info(f"Bing Rewards Desktop v{__version__} · 数据目录 {DATA_DIR}")
        if getattr(sys, "frozen", False):
            try:
                built = datetime.fromtimestamp(Path(sys.executable).stat().st_mtime)
                self.logger.info(f"程序构建时间：{built:%Y-%m-%d %H:%M}")
            except OSError:
                pass
        self.engine = AutomationEngine(self.config, self.logger)
        self.engine.alert_callback = self._show_anomaly_alert
        self.engine.identity_callback = self._request_account_choice
        self._identity_requests = queue.Queue()

        self.active_profile = tk.StringVar(value="")
        self.appearance_var = tk.StringVar(value=self.config.appearance)
        self._schedule_status = tk.StringVar(value="每日提醒已关闭")
        self._reminder_pending = reminder_pending
        self._reminder_queued = False
        self._reminder_open = False
        self._daily_reminder = DailyReminder(
            self.root, self._queue_schedule_reminder, self._display_next_reminder
        )
        self.tray = None
        self._vars: dict[str, tk.Variable] = {}
        self._field_controls: dict = {}
        self._invalid_field: str | None = None
        self._panels: dict[str, tk.Frame] = {}
        self._nav_items: dict[str, NavItem] = {}
        self._active_panel = "home"
        self._poll_after = None
        self._presented = {}
        self._needs_attention = False
        self._live_log = LogBuffer()
        self._run_log: LogBuffer | None = None
        self._log_anchor = None
        self._log_level = tk.StringVar(value="全部")
        self._log_search = tk.StringVar(value="")
        self._log_dirty = True
        self._log_level.trace_add("write", self._log_filters_changed)
        self._log_search.trace_add("write", self._log_filters_changed)
        self._jobs: queue.Queue = queue.Queue()
        # Tk is single-threaded: worker threads must not call widgets or
        # root.after directly, so they hand callables/text over to _poll.
        self._ui_queue: queue.Queue = queue.Queue()
        self._status_queue: queue.Queue = queue.Queue()
        self._browser_busy = False
        self._browser_thread: threading.Thread | None = None
        self._browser_cancel = threading.Event()
        self._quitting = False
        self._account_shown = ""
        self._login_state = "unknown"
        self._login_banner_state = None
        self._profile_dirs: dict[str, str] = {}
        self._profile_keys: dict[str, str] = {}
        self._view_profile = None
        self._view_key = None
        self._view_store = None
        self._readings = {}
        self._details_open = False
        self._points_by_profile = {}
        self._points_checked_at = {}
        self._token_drafts = {}
        self._loaded_profile_token = ""
        self._brand_image = None
        self._about_image = None
        self._update_release = None
        self._update_busy = False
        self._update_status = tk.StringVar(value=f"当前版本 {__version__}")
        self._auto_update_checked = False

        self._bind_keys()
        self._build_ui()
        self._load_config_to_ui()

        if MIGRATION_REPORT:
            self.logger.info("已从旧版本迁移数据：" + "；".join(MIGRATION_REPORT))
            self.logger.info(f"登录状态与配置现在保存在 {DATA_DIR}，重新打包不会丢失")

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.bind("<Map>", self._on_window_map, add="+")
        self.root.bind("<Destroy>", self._on_window_destroy, add="+")
        self._poll()
        if remind:
            self._queue_schedule_reminder()
        if self.config.check_updates_on_start and self._update_configured():
            self.root.after(4000, lambda: self._check_updates(silent=True))

    # ------------------------------------------------------------------ setup

    def _set_window_icon(self) -> None:
        ico = asset_path("app.ico")
        if ico is not None:
            try:
                self.root.iconbitmap(str(ico))
            except Exception:
                pass
        png = asset_path("app.png")
        if png is not None:
            try:
                self._window_photo = tk.PhotoImage(file=str(png))
                self.root.iconphoto(True, self._window_photo)
            except Exception:
                pass

    def _bind_keys(self) -> None:
        for index, (key, _) in enumerate(NAV_ITEMS, 1):
            self.root.bind(
                f"<Alt-Key-{index}>",
                lambda _event, name=key: self._show_panel(name),
            )
        self.root.bind("<Control-s>", lambda _: self._save_config())
        self.root.bind("<Control-Return>", lambda _: self._on_start())
        self.root.bind_all("<MouseWheel>", self._route_wheel)

    def _route_wheel(self, event) -> None:
        widget = event.widget
        while widget is not None:
            if getattr(widget, "_scroll_region", False):
                widget.yview_scroll(-1 * (event.delta // 120), "units")
                return
            widget = getattr(widget, "master", None)

    # ------------------------------------------------------------------- shell

    def _build_ui(self) -> None:
        self._presented.clear()
        p = self.palette
        self.root.configure(bg=p["bg"])
        self.main = ttk.Frame(self.root, style="App.TFrame")
        self.main.grid(row=0, column=0, sticky="nsew")
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=1)
        self.main.columnconfigure(0, weight=1)
        self.main.rowconfigure(1, weight=1)

        self._build_header()
        self._build_body()
        self._build_footer()

        self._build_home(self._panels["home"])
        self._build_logs(self._panels["logs"])
        self._build_config(self._panels["config"])
        self._build_about(self._panels["about"])
        self._show_panel(self._active_panel)

    def _build_header(self) -> None:
        p = self.palette
        header = tk.Frame(self.main, bg=p["surface"], height=76)
        header.grid(row=0, column=0, sticky="ew")
        header.grid_propagate(False)
        hairline(header, p).pack(side="bottom", fill="x")

        left = tk.Frame(header, bg=p["surface"])
        left.pack(side="left", padx=SPACE_XL)
        png = asset_path("app.png")
        if png is not None:
            try:
                self._brand_image = tk.PhotoImage(file=str(png)).subsample(8, 8)
                tk.Label(left, image=self._brand_image, bg=p["surface"]).pack(
                    side="left", padx=(0, SPACE_MD)
                )
            except Exception:
                self._brand_image = None
        titles = tk.Frame(left, bg=p["surface"])
        titles.pack(side="left")
        tk.Label(
            titles, text="Bing Rewards Desktop", font=FONT_TITLE,
            bg=p["surface"], fg=p["text_strong"],
        ).pack(anchor="w")
        tk.Label(
            titles, text=f"v{__version__} · 本地自动化工作台", font=FONT_CAPTION,
            bg=p["surface"], fg=p["muted"],
        ).pack(anchor="w", pady=(2, 0))

        self.badge = Badge(header, p, "就绪", "neutral", parent_bg=p["surface"])
        self.badge.pack(side="right", padx=SPACE_XL, pady=22)

    def _build_body(self) -> None:
        p = self.palette
        body = tk.Frame(self.main, bg=p["bg"])
        body.grid(row=1, column=0, sticky="nsew")
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)

        sidebar = tk.Frame(
            body, bg=p["sidebar"], width=196,
            highlightbackground=p["border"], highlightthickness=1,
        )
        sidebar.grid(row=0, column=0, sticky="ns", padx=(SPACE_LG, 0), pady=SPACE_LG)
        sidebar.grid_propagate(False)
        tk.Label(
            sidebar, text="工作区", font=FONT_CAPTION,
            bg=p["sidebar"], fg=p["muted"],
        ).pack(anchor="w", padx=SPACE_LG, pady=(SPACE_LG, SPACE_SM))
        for key, label in NAV_ITEMS:
            item = NavItem(
                sidebar, p, label,
                lambda name=key: self._show_panel(name),
                parent_bg=p["sidebar"],
            )
            item.pack(fill="x", padx=SPACE_SM, pady=2)
            self._nav_items[key] = item
        tk.Frame(sidebar, bg=p["sidebar"]).pack(fill="both", expand=True)
        tk.Label(
            sidebar, text="Alt + 1…4 切换", font=FONT_CAPTION,
            bg=p["sidebar"], fg=p["muted"],
        ).pack(anchor="w", padx=SPACE_LG, pady=SPACE_MD)

        content = tk.Frame(body, bg=p["bg"])
        content.grid(row=0, column=1, sticky="nsew", padx=SPACE_LG, pady=SPACE_LG)
        content.columnconfigure(0, weight=1)
        content.rowconfigure(0, weight=1)
        for key, _ in NAV_ITEMS:
            panel = tk.Frame(content, bg=p["bg"])
            panel.grid(row=0, column=0, sticky="nsew")
            self._panels[key] = panel

    def _build_footer(self) -> None:
        p = self.palette
        footer = tk.Frame(
            self.main, bg=p["surface"], height=32,
            highlightbackground=p["border"], highlightthickness=1,
        )
        footer.grid(row=2, column=0, sticky="ew")
        footer.grid_propagate(False)
        tk.Label(
            footer, text="本地运行 · 数据保存在用户目录 · 请合理设置频率并遵守服务条款",
            font=FONT_CAPTION, bg=p["surface"], fg=p["muted"],
        ).pack(side="left", padx=SPACE_XL)
        self.footer_status = tk.Label(
            footer, text="", font=FONT_CAPTION, bg=p["surface"], fg=p["muted"],
        )
        self.footer_status.pack(side="right", padx=SPACE_XL)

    def _show_panel(self, name: str) -> None:
        self._active_panel = name
        self._panels[name].tkraise()
        for key, item in self._nav_items.items():
            item.set_selected(key == name)
        if name == "logs":
            self._refresh_log_if_needed()

    # -------------------------------------------------------------------- home

    def _build_login_banner(self, parent: tk.Frame) -> None:
        p = self.palette
        self.login_banner = tk.Frame(
            parent, bg=p["warning_soft"],
            highlightbackground=p["border"], highlightthickness=1,
        )
        inner = tk.Frame(self.login_banner, bg=p["warning_soft"])
        inner.pack(fill="x", padx=SPACE_MD, pady=SPACE_SM)
        self.login_banner_text = tk.Label(
            inner, text="", font=FONT_CAPTION, bg=p["warning_soft"], fg=p["warning"],
            anchor="w", justify="left", wraplength=520,
        )
        self.login_banner_text.pack(side="left", fill="x", expand=True)
        Button(
            inner, p, "打开登录页", "primary", self._open_rewards,
            parent_bg=p["warning_soft"],
        ).pack(side="right", padx=(SPACE_SM, 0))
        self._login_banner_state = None
        self.login_banner.pack(fill="x", pady=(SPACE_SM, 0))

    def _render_login_banner(self) -> None:
        state = self._login_state
        if state == "verified":
            if self.login_banner.winfo_ismapped():
                self.login_banner.pack_forget()
            self._login_banner_state = state
            return
        texts = {
            "unknown": (
                "还没有登录微软账户？点「打开登录页」，在弹出的 Chrome 窗口里登录；"
                "登录后回到这里点「刷新今日进度」。"
            ),
            "signed_out": "未检测到登录状态。请打开登录页完成登录，再点「刷新今日进度」。",
            "opened": "已打开奖励页。请在 Chrome 窗口里完成登录，然后点「刷新今日进度」核验。",
        }
        if self._login_banner_state != state:
            self.login_banner_text.configure(text=texts.get(state, texts["unknown"]))
            self._login_banner_state = state
        if not self.login_banner.winfo_ismapped():
            self.login_banner.pack(fill="x", pady=(SPACE_SM, 0), after=self._title_row)

    def _build_home(self, parent: tk.Frame) -> None:
        p = self.palette
        # Only the content region scrolls; the shell stays fixed.
        scrolled = self._make_scrollable(parent)
        parent = tk.Frame(scrolled, bg=p["bg"])
        parent.pack(fill="x", padx=SPACE_XL, pady=SPACE_LG)
        head = tk.Frame(parent, bg=p["bg"])
        head.pack(fill="x")
        title_row = tk.Frame(head, bg=p["bg"])
        title_row.pack(fill="x")
        tk.Label(title_row, text="今日进度", font=FONT_TITLE, bg=p["bg"],
                 fg=p["text_strong"]).pack(side="left")
        self.check_login_btn = Button(
            title_row, p, "刷新今日进度", "default", self._check_login, parent_bg=p["bg"],
        )
        self.check_login_btn.pack(side="right")
        self.login_btn_top = Button(
            title_row, p, "登录 Microsoft 账户", "default", self._open_rewards,
            parent_bg=p["bg"],
        )
        self.login_btn_top.pack(side="right", padx=(0, SPACE_SM))
        self._title_row = title_row
        self._build_login_banner(head)
        recent = tk.Frame(head, bg=p["bg"])
        recent.pack(fill="x", pady=(2, 0))
        self.last_run_label = tk.Label(
            recent, anchor="w", font=FONT_BODY_BOLD, bg=p["bg"], fg=p["text"],
        )
        self.last_run_label.pack(side="left")
        self.last_run_log = Button(
            recent, p, "查看本次日志", "ghost", self._open_last_run_log, parent_bg=p["bg"],
        )
        self.last_run_detail = tk.Label(
            head, anchor="w", justify="left", wraplength=640,
            font=FONT_CAPTION, bg=p["bg"], fg=p["muted"],
        )
        self.last_run_detail.pack(anchor="w", pady=(2, SPACE_MD))
        self._last_run_view = None

        stats = tk.Frame(parent, bg=p["bg"])
        stats.pack(fill="x", pady=(0, SPACE_MD))
        for column in range(3):
            stats.columnconfigure(column, weight=1, uniform="stat")
        self.points_tile = StatTile(stats, p, "积分余额", "—", "登录后读取")
        self.search_tile = StatTile(stats, p, "本机搜索次数", "0", "Rewards 配额日 08:00 重置")
        self.task_tile = StatTile(stats, p, "任务完成", "—", "按已核实的任务统计")
        self.task_tile.configure(takefocus=True)
        for widget in (self.task_tile, *self.task_tile.winfo_children()):
            widget.configure(cursor="hand2")
            widget.bind("<Button-1>", self._open_pending_details)
        self.task_tile.bind("<Return>", self._open_pending_details)
        self.task_tile.bind("<space>", self._open_pending_details)
        for column, tile in enumerate(
            (self.points_tile, self.search_tile, self.task_tile)
        ):
            tile.grid(
                row=0, column=column, sticky="nsew",
                padx=(0 if column == 0 else SPACE_MD),
            )

        source_row = tk.Frame(parent, bg=p["bg"])
        source_row.pack(fill="x", pady=(0, SPACE_SM))
        self.source_status = tk.Label(
            source_row, anchor="w", justify="left", wraplength=440,
            font=FONT_CAPTION, bg=p["bg"], fg=p["muted"],
        )
        self.source_status.pack(side="left", fill="x", expand=True)
        self.details_btn = Button(source_row, p, "查看任务明细", "default", self._toggle_task_details,
                                  parent_bg=p["bg"])
        self.details_btn.pack(side="right")
        self.details_area = tk.Frame(parent, bg=p["bg"])
        self.details_area.pack(fill="x")
        self.details_panel = tk.Frame(self.details_area, bg=p["bg"])
        self.task_list = ttk.Treeview(self.details_panel, columns=("title", "status", "time"),
                                      show="headings", selectmode="browse", height=5)
        for col, title, width in (("title", "任务", 215), ("status", "状态", 92), ("time", "最近核实", 110)):
            self.task_list.heading(col, text=title)
            self.task_list.column(col, width=width, minwidth=70, stretch=(col == "title"))
        self.task_list.grid(row=0, column=0, sticky="ew")
        scroll = ttk.Scrollbar(self.details_panel, orient="vertical", command=self.task_list.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        self.task_list.configure(yscrollcommand=scroll.set)
        self.details_panel.columnconfigure(0, weight=1)
        self.task_list.bind("<<TreeviewSelect>>", self._show_task_reason)
        self.task_reason = tk.Label(self.details_panel, anchor="w", justify="left", wraplength=420,
                                    font=FONT_CAPTION, bg=p["bg"], fg=p["text"])
        self.task_reason.grid(row=1, column=0, sticky="w", padx=(0, 135), pady=SPACE_SM)
        self.official_btn = Button(self.details_panel, p, "打开官网核对", "ghost",
                                   self._open_task_source, parent_bg=p["bg"])
        self.official_btn.grid(row=1, column=0, columnspan=2, sticky="e")
        self._task_rows = {}
        self._task_list_version = None
        if self._details_open:
            self.details_panel.pack(fill="x", pady=(0, SPACE_MD))
            self.details_btn.configure(text="收起任务明细")

        self._build_balance_panel(parent)

        card = tk.Frame(
            parent, bg=p["surface"],
            highlightbackground=p["border"], highlightthickness=1,
        )
        card.pack(fill="x")
        inner = tk.Frame(card, bg=p["surface"])
        inner.pack(fill="x", padx=SPACE_LG, pady=SPACE_LG)

        tk.Label(
            inner, text="运行", font=FONT_SECTION, bg=p["surface"], fg=p["text_strong"],
        ).pack(anchor="w")
        status_row = tk.Frame(inner, bg=p["surface"])
        status_row.pack(fill="x", pady=(SPACE_MD, SPACE_SM))
        self.run_status = tk.Label(
            status_row, text="就绪", font=FONT_BODY_BOLD,
            bg=p["surface"], fg=p["text_strong"],
        )
        self.run_status.pack(side="left")
        self.run_detail = tk.Label(
            status_row, text="尚未开始今日任务", font=FONT_CAPTION,
            bg=p["surface"], fg=p["muted"],
        )
        self.run_detail.pack(side="left", padx=SPACE_MD)
        self.progress = ttk.Progressbar(inner, mode="determinate")
        self.progress.pack(fill="x", pady=(0, SPACE_MD))

        actions = tk.Frame(inner, bg=p["surface"])
        actions.pack(fill="x")
        self.start_btn = Button(
            actions, p, "开始运行", "primary", self._on_start, parent_bg=p["surface"],
        )
        self.start_btn.pack(side="left", padx=(0, SPACE_SM))
        self.pause_btn = Button(
            actions, p, "暂停 / 继续", "ghost", self._on_pause, parent_bg=p["surface"],
        )
        self.pause_btn.pack(side="left", padx=(0, SPACE_SM))
        self.stop_btn = Button(
            actions, p, "停止", "ghost", self._on_stop, parent_bg=p["surface"],
        )
        self.stop_btn.pack(side="left")

        secondary = tk.Frame(inner, bg=p["surface"])
        secondary.pack(fill="x", pady=(SPACE_MD, 0))
        self.open_login_btn = Button(
            secondary, p, "打开奖励页并登录", "default", self._open_rewards,
            parent_bg=p["surface"],
        )
        self.open_login_btn.pack(side="left", padx=(0, SPACE_SM))
        profile_label = tk.Label(
            secondary, text="浏览器档案", font=FONT_BODY,
            bg=p["surface"], fg=p["text"],
        )
        profile_label.pack(side="left")
        Tooltip(
            profile_label, p,
            "档案是浏览器数据目录。同一档案中的不同微软账号可绑定独立的本地记录。",
        )
        self.profile_combo = ttk.Combobox(
            secondary, textvariable=self.active_profile, state="readonly", width=20,
        )
        self.profile_combo.pack(side="left", padx=(SPACE_SM, 0))
        self.profile_combo.bind("<<ComboboxSelected>>", self._on_profile_selected)
        Button(secondary, p, "选择账号记录…", "ghost",
               lambda: self._check_login(manual=True), parent_bg=p["surface"]).pack(side="left", padx=SPACE_SM)
        self.account_label = tk.Label(
            inner, text="", font=FONT_CAPTION, bg=p["surface"], fg=p["muted"],
            anchor="w",
        )
        self.account_label.pack(fill="x", pady=(SPACE_SM, 0))
        self.browser_status = tk.Label(
            inner, text="", font=FONT_CAPTION, bg=p["surface"], fg=p["muted"],
            anchor="w",
        )
        self.browser_status.pack(fill="x", pady=(2, 0))

        maintenance = section(
            parent, p, "账户与维护", "登录状态保存在独立浏览器数据目录，不影响日常浏览器",
        )
        maintenance.master.pack(fill="x", pady=(SPACE_MD, 0))
        row = tk.Frame(maintenance, bg=p["bg"])
        row.pack(fill="x")
        Button(
            row, p, "重置今日记录…", "danger", self._reset_today, parent_bg=p["bg"],
        ).pack(side="left", padx=(0, SPACE_SM))
        Button(
            row, p, "导出诊断包", "default", self._export_diagnostics, parent_bg=p["bg"],
        ).pack(side="left", padx=(0, SPACE_SM))
        Button(
            row, p, "打开数据目录", "ghost",
            lambda: open_path(str(DATA_DIR)), parent_bg=p["bg"],
        ).pack(side="left")
        self._render_login_banner()

    def _build_balance_panel(self, parent: tk.Frame) -> None:
        p = self.palette
        card = tk.Frame(
            parent, bg=p["surface"],
            highlightbackground=p["border"], highlightthickness=1,
        )
        card.pack(fill="x", pady=(0, SPACE_MD))
        inner = tk.Frame(card, bg=p["surface"])
        inner.pack(fill="x", padx=SPACE_LG, pady=SPACE_MD)
        head = tk.Frame(inner, bg=p["surface"])
        head.pack(fill="x")
        tk.Label(
            head, text="积分与兑换", font=FONT_SECTION,
            bg=p["surface"], fg=p["text_strong"],
        ).pack(side="left")
        Button(
            head, p, "查看兑换记录", "ghost", self._open_redeem_page,
            parent_bg=p["surface"],
        ).pack(side="right")
        self.balance_alert = tk.Label(
            inner, text="", font=FONT_CAPTION, bg=p["danger_soft"], fg=p["danger"],
            anchor="w", justify="left", wraplength=600, padx=SPACE_SM, pady=SPACE_XS,
        )
        self.balance_history_label = tk.Label(
            inner, text="", font=FONT_MONO, bg=p["surface"], fg=p["muted"],
            anchor="w", justify="left",
        )
        self.balance_history_label.pack(fill="x", pady=(SPACE_SM, 0))
        self._balance_rendered = None
        self._render_balance_panel()

    def _open_redeem_page(self) -> None:
        webbrowser.open("https://rewards.bing.com/redeem")

    def _balance_samples(self, key, limit: int = 6) -> list[BalanceSample]:
        if not key:
            return []
        try:
            values = self.engine.balances.samples(key, limit)
        except Exception:
            return []
        return [item for item in values if isinstance(item, BalanceSample)] if isinstance(
            values, list) else []

    def _last_balance(self, key) -> BalanceSample | None:
        samples = self._balance_samples(key, 1)
        return samples[0] if samples else None

    def _render_balance_panel(self) -> None:
        key = self._view_key
        run = self._view_store.last_run if self._view_store is not None else None
        samples = self._balance_samples(key, 6)
        auto = ""
        if samples and samples[0].auto_redeem:
            auto = samples[0].auto_redeem
        if not auto and run is not None:
            auto = run.auto_redeem
        note = run.balance_note if run is not None else ""
        view = (
            key,
            tuple((item.points, item.checked_at, item.auto_redeem) for item in samples),
            auto, note,
        )
        if view == self._balance_rendered:
            return
        self._balance_rendered = view
        lines: list[str] = []
        chronological = list(reversed(samples))
        for index, sample in enumerate(chronological):
            delta = "—"
            if index:
                change = sample.points - chronological[index - 1].points
                if change:
                    delta = f"{change:+,}"
            stamp = datetime.fromtimestamp(sample.checked_at).strftime("%m-%d %H:%M")
            line = f"{stamp}   {delta:>7}   {sample.points:>9,}"
            if sample.source:
                line += f"   {sample.source}"
            lines.append(line)
        self.balance_history_label.configure(
            text="\n".join(lines) if lines
            else "还没有积分记录。运行一次或点「刷新今日进度」后会记录在这里。"
        )
        alert = note
        if not alert:
            parts: list[str] = []
            if len(samples) >= 2:
                change = samples[0].points - samples[1].points
                try:
                    threshold = max(1, int(self.config.balance_drop_alert or 0))
                except (TypeError, ValueError):
                    threshold = 500
                if change < 0 and abs(change) >= threshold:
                    parts.append(
                        f"积分减少 {abs(change):,}"
                        f"（{samples[1].points:,} → {samples[0].points:,}），"
                        "若不是本人兑换，多半是官网「自动兑换」已触发。"
                    )
            if auto:
                parts.append(
                    f"官网「自动兑换」已开启：{auto}。积分达到目标后会被自动扣除，"
                    "兑换记录请点右上角查看。"
                )
            alert = " ".join(parts)
        if alert:
            self.balance_alert.configure(text=alert)
            if not self.balance_alert.winfo_ismapped():
                self.balance_alert.pack(
                    fill="x", pady=(SPACE_SM, 0), before=self.balance_history_label
                )
        else:
            self.balance_alert.pack_forget()

    # -------------------------------------------------------------------- logs

    def _build_logs(self, parent: tk.Frame) -> None:
        p = self.palette
        head = tk.Frame(parent, bg=p["bg"])
        head.pack(fill="x")
        titles = tk.Frame(head, bg=p["bg"])
        titles.pack(side="left")
        tk.Label(
            titles, text="运行日志", font=FONT_TITLE, bg=p["bg"], fg=p["text_strong"],
        ).pack(anchor="w")
        self._log_source_label = tk.Label(
            titles, font=FONT_CAPTION, bg=p["bg"], fg=p["muted"],
        )
        self._log_source_label.pack(anchor="w", pady=(2, 0))
        toolbar = tk.Frame(head, bg=p["bg"])
        toolbar.pack(side="right")
        Button(
            toolbar, p, "清空显示", "ghost", self._clear_log, parent_bg=p["bg"],
        ).pack(side="left", padx=(0, SPACE_SM))
        Button(
            toolbar, p, "导出诊断包", "default", self._export_diagnostics,
            parent_bg=p["bg"],
        ).pack(side="left")

        filters = tk.Frame(parent, bg=p["bg"])
        filters.pack(fill="x", pady=(SPACE_SM, 0))
        tk.Label(filters, text="级别", font=FONT_BODY, bg=p["bg"], fg=p["text"]).pack(side="left")
        ttk.Combobox(
            filters, state="readonly", textvariable=self._log_level,
            values=("全部", "DEBUG", "INFO", "WARN", "ERROR"), width=7,
        ).pack(side="left", padx=(SPACE_XS, SPACE_MD))
        tk.Label(filters, text="搜索", font=FONT_BODY, bg=p["bg"], fg=p["text"]).pack(side="left")
        ttk.Entry(filters, textvariable=self._log_search, width=20).pack(
            side="left", fill="x", expand=True, padx=SPACE_XS,
        )
        Button(filters, p, "跳到末尾", "ghost", lambda: self.log_text.yview_moveto(1),
               parent_bg=p["bg"]).pack(side="right")
        self._back_to_live = Button(
            filters, p, "返回实时日志", "default", self._show_live_log, parent_bg=p["bg"],
        )

        frame = tk.Frame(parent, bg=p["border"])
        frame.pack(fill="both", expand=True, pady=(SPACE_MD, 0))
        self.log_text = LogText(
            frame, wrap="word", height=18, bg=p["surface"], fg=p["text"],
            font=FONT_MONO, insertbackground=p["text"], relief="flat", bd=0,
            highlightthickness=0, padx=SPACE_MD, pady=SPACE_MD,
        )
        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y", padx=(0, 1), pady=1)
        self.log_text.pack(side="left", fill="both", expand=True, padx=1, pady=1)
        self.log_text.tag_configure("placeholder", foreground=p["muted"])
        self.log_text.restore_anchor = self._log_anchor
        self.log_text.configure(state="disabled")
        self._log_dirty = True
        self._update_log_source_label()

        self.diag_status = tk.Label(
            parent, text="", font=FONT_CAPTION, bg=p["bg"], fg=p["muted"], anchor="w",
        )
        self.diag_status.pack(fill="x", pady=(SPACE_SM, 0))

    # ------------------------------------------------------------------ config

    def _make_scrollable(self, parent: tk.Widget) -> tk.Frame:
        p = self.palette
        holder = tk.Frame(parent, bg=p["bg"])
        holder.pack(side="left", fill="both", expand=True)
        canvas = tk.Canvas(holder, bg=p["bg"], highlightthickness=0, bd=0)
        canvas._scroll_region = True
        scrollbar = ttk.Scrollbar(holder, orient="vertical", command=canvas.yview)
        inner = tk.Frame(canvas, bg=p["bg"])
        window = canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        pending = {"id": None}

        def sync(_event=None) -> None:
            # Resizing fires <Configure> for every child; coalesce them or the
            # canvas recomputes its bbox dozens of times per drag.
            if pending["id"] is not None:
                return

            def apply():
                pending["id"] = None
                canvas.configure(scrollregion=canvas.bbox("all"))
                canvas.itemconfig(window, width=canvas.winfo_width())

            pending["id"] = canvas.after_idle(apply)

        inner.bind("<Configure>", sync)
        canvas.bind("<Configure>", sync)
        return inner

    def _add_section(self, parent: tk.Widget, title: str, help_text: str) -> tk.Frame:
        body = section(parent, self.palette, title, help_text)
        body.master.pack(fill="x", pady=(0, SPACE_MD))
        return body

    def _field(self, body: tk.Widget, row: int, label: str, key: str,
               help_text: str = "", kind: str = "entry", values=None,
               width: int = 30, browse: str = "", tip: str = "") -> None:
        p = self.palette
        label_widget = tk.Label(
            body, text=label, font=FONT_BODY, bg=p["bg"], fg=p["text"], anchor="w",
        )
        label_widget.grid(row=row, column=0, sticky="w", pady=4)
        if tip:
            Tooltip(label_widget, p, tip)

        var = tk.BooleanVar(value=False) if kind == "check" else tk.StringVar()
        self._vars[key] = var
        if kind == "check":
            widget = CheckToggle(body, p, var, parent_bg=p["bg"])
        elif kind == "combo":
            widget = ttk.Combobox(
                body, textvariable=var, values=values or [], state="readonly", width=width,
            )
        else:
            mask = "•" if key in {"rewards_access_token", "webhook_url", "proxy_server"} else ""
            widget = ttk.Entry(body, textvariable=var, width=width, show=mask)
        widget.grid(row=row, column=1, sticky="w", pady=4)

        if browse:
            Button(
                body, p, "浏览…", "ghost",
                lambda: self._pick_path(var, browse), parent_bg=p["bg"],
            ).grid(row=row, column=2, sticky="w", padx=SPACE_SM)
        hint = tk.Label(
            body, text=help_text, font=FONT_CAPTION, bg=p["bg"], fg=p["muted"],
            anchor="w", justify="left", wraplength=270,
        )
        hint.grid(row=row, column=3, sticky="w", padx=SPACE_MD)
        self._field_controls[key] = (widget, label, hint, help_text)

    def _build_config(self, parent: tk.Frame) -> None:
        p = self.palette
        outer = tk.Frame(parent, bg=p["bg"])
        outer.pack(fill="both", expand=True)

        savebar = tk.Frame(
            outer, bg=p["surface"],
            highlightbackground=p["border"], highlightthickness=1,
        )
        savebar.pack(side="bottom", fill="x")
        bar_inner = tk.Frame(savebar, bg=p["surface"])
        bar_inner.pack(fill="x", padx=SPACE_LG, pady=SPACE_MD)
        Button(
            bar_inner, p, "保存设置", "primary", self._save_config,
            parent_bg=p["surface"],
        ).pack(side="left")
        self.save_status = tk.Label(
            bar_inner, text="修改后保存，Ctrl + S 也可保存", font=FONT_CAPTION,
            bg=p["surface"], fg=p["muted"], anchor="w",
        )
        self.save_status.pack(side="left", padx=SPACE_MD)

        scrolled = self._make_scrollable(outer)
        self._settings_content = scrolled
        content = tk.Frame(scrolled, bg=p["bg"])
        content.pack(fill="x", padx=SPACE_XL, pady=SPACE_LG)

        group = self._add_section(
            content, "浏览器", "登录状态保存在所选档案的独立数据目录。",
        )
        self._field(group, 0, "浏览器路径", "browser_path", "自动查找随包 Chrome、已安装的 Chrome 或 Edge",
                   width=46, browse="file")
        self._field(group, 1, "浏览器数据目录", "profile_dir", "升级软件不会清除登录状态",
                   width=46, browse="dir")
        self._field(group, 2, "CDP 调试端口", "debug_port", "端口被占用时自动切换",
                   width=12)
        self._field(group, 3, "代理（可选）", "proxy_server", "例如 http://127.0.0.1:7890",
                   width=30)
        self._field(group, 4, "一次跑完时隐藏浏览器", "headless", "手动登录和打开官网时会显示窗口", kind="check")

        group = self._add_section(content, "搜索", "控制每日搜索次数与节奏。")
        self._field(group, 0, "搜索次数", "search_count", "1–200", width=12)
        self._field(group, 1, "最小间隔（秒）", "min_delay", width=12)
        self._field(group, 2, "最大间隔（秒）", "max_delay", width=12)
        self._field(group, 3, "输入延迟（毫秒/字）", "type_delay_ms", width=12)
        self._field(group, 4, "搜索词来源", "word_source", kind="combo",
                   values=("mixed", "hot", "local"), width=14)
        self._field(group, 5, "搜索词语言", "word_language", kind="combo",
                   values=("zh", "en"), width=14)
        self._field(group, 6, "搜索失败重试次数", "search_retries", width=12)
        self._field(group, 7, "搜索后随机滚动", "enable_scroll", kind="check")

        group = self._add_section(content, "任务", "按任务的完成标记、打卡进度或该任务的领取回执确认。")
        self._field(group, 0, "执行 Daily Set 等任务", "enable_tasks", kind="check")
        self._field(group, 1, "允许 dapi 领取", "enable_dapi_claims", kind="check")
        self._field(group, 2, "跳过今日已完成", "skip_completed_today", kind="check")
        self._field(group, 3, "任务停留时间（秒）", "task_dwell_seconds", width=12)
        self._field(group, 4, "任务点击间隔（秒）", "task_click_delay", width=12)
        self._field(group, 5, "任务完成等待（秒）", "task_timeout_seconds", width=12)
        self._field(group, 6, "dapi Token（可选）", "rewards_access_token",
                   "仅用于概览页选中的档案", width=46,
                   tip="手动填写的令牌按档案保存在本地配置中。留空时使用当前浏览器会话。")

        group = self._add_section(
            content, "挂机节奏",
            "开启后不再一次跑完：每轮做少量任务与搜索，间隔随机，直到今日目标完成。",
        )
        self._field(group, 0, "后台挂机模式", "gentle_mode", kind="check",
                   help_text="开启后在后台分轮运行，关闭后一次跑完")
        self._field(group, 1, "每轮搜索次数", "cycle_searches",
                   "实际在 N-1 ~ N 次之间随机", width=12)
        self._field(group, 2, "每轮任务数", "cycle_tasks",
                   "实际在 N-1 ~ N 个之间随机", width=12)
        self._field(group, 3, "轮间隔（分钟）", "cycle_interval_minutes",
                   "实际 0.8x ~ 1.2x 随机", width=12)
        self._field(group, 4, "搜索间隔（秒）", "cycle_search_gap_seconds",
                   "实际 0.5x ~ 1.5x 随机", width=12)

        group = self._add_section(content, "账户", "多账号时每个账号使用独立的数据目录与状态。")
        self._field(group, 0, "额外档案目录（逗号分隔）", "account_profiles",
                   "默认档案无需填写；名称只是目录，不是微软账号", width=30)
        self._field(group, 1, "多账号文件", "accounts_file", "相对路径在数据目录下查找", width=30)
        self._field(group, 2, "运行所有启用账号", "run_all_accounts", kind="check")
        self._field(group, 3, "地区", "region", kind="combo",
                   values=("cn", "us", "other"), width=14)

        group = self._add_section(content, "通知", "运行结束后推送一次汇总。")
        self._field(group, 0, "启用 Webhook", "webhook_enabled", kind="check")
        self._field(group, 1, "Webhook URL", "webhook_url", width=46)

        group = self._add_section(
            content, "更新与积分提醒",
            "更新包放在 Gitee / GitHub Release 的 zip 附件里，或改用自建的 JSON 清单。",
        )
        self._field(group, 0, "更新源", "update_provider", kind="combo",
                   values=("gitee", "github"), width=14)
        self._field(group, 1, "仓库", "update_repo", "格式：用户名/仓库名", width=30)
        self._field(group, 2, "下载镜像（可选）", "update_mirror",
                   "如 https://gh-proxy.com/，留空直连", width=40)
        self._field(group, 3, "更新清单地址（可选）", "update_manifest_url",
                   "优先于仓库；含 version/url/sha256", width=46)
        self._field(group, 4, "启动时检查更新", "check_updates_on_start", kind="check")
        self._field(group, 5, "积分异常提醒阈值", "balance_drop_alert",
                   "减少超过该值就提醒，0 关闭", width=12)

        group = self._add_section(content, "定时", "程序运行时，到点提醒你查看概览。更改时间后点击保存。")
        self._field(group, 0, "启用每日提醒", "schedule_enabled", kind="check")
        self._field(group, 1, "定时小时（0–23）", "schedule_hour", width=12)
        self._field(group, 2, "定时分钟（0–59）", "schedule_minute", width=12)
        self._field(group, 3, "随机偏移（分钟）", "schedule_jitter_minutes", width=12)
        tk.Label(
            group, textvariable=self._schedule_status, font=FONT_CAPTION,
            bg=p["bg"], fg=p["muted"], anchor="w",
        ).grid(row=4, column=0, columnspan=3, sticky="w", pady=4)

    # ------------------------------------------------------------------- about

    def _build_about(self, parent: tk.Frame) -> None:
        p = self.palette
        scrolled = self._make_scrollable(parent)
        parent = tk.Frame(scrolled, bg=p["bg"])
        parent.pack(fill="x", padx=SPACE_XL, pady=SPACE_LG)
        head = tk.Frame(parent, bg=p["bg"])
        head.pack(fill="x", pady=(0, SPACE_LG))
        tk.Label(
            head, text="关于", font=FONT_TITLE, bg=p["bg"], fg=p["text_strong"],
        ).pack(anchor="w")

        card = tk.Frame(
            parent, bg=p["surface"],
            highlightbackground=p["border"], highlightthickness=1,
        )
        card.pack(fill="x")
        top = tk.Frame(card, bg=p["surface"])
        top.pack(fill="x", padx=SPACE_LG, pady=SPACE_LG)
        png = asset_path("app.png")
        if png is not None:
            try:
                self._about_image = tk.PhotoImage(file=str(png)).subsample(4, 4)
                tk.Label(top, image=self._about_image, bg=p["surface"]).pack(
                    side="left", padx=(0, SPACE_LG)
                )
            except Exception:
                self._about_image = None
        titles = tk.Frame(top, bg=p["surface"])
        titles.pack(side="left")
        tk.Label(
            titles, text="Bing Rewards Desktop", font=FONT_SECTION,
            bg=p["surface"], fg=p["text_strong"],
        ).pack(anchor="w")
        tk.Label(
            titles, text=f"版本 {__version__} · 本地运行，不上传任何数据",
            font=FONT_CAPTION, bg=p["surface"], fg=p["muted"],
        ).pack(anchor="w", pady=(2, 0))

        info_frame = tk.Frame(card, bg=p["surface"])
        info_frame.pack(fill="x", padx=SPACE_LG, pady=(0, SPACE_LG))
        browser = self.config.browser_path or preferred_chrome()
        if self.config.browser_path:
            browser_source = "手动指定"
        elif browser == str(APP_DIR / "chrome" / "chrome.exe"):
            browser_source = "内置"
        else:
            browser_source = "系统"
        rows = (
            ("程序目录", str(APP_DIR)),
            ("数据目录", str(DATA_DIR)),
            ("登录数据", str(DEFAULT_PROFILE_DIR)),
            ("浏览器", f"{browser_source} · {browser}" if browser else "未找到"),
            ("运行日志", str(LOG_DIR)),
        )
        for row_index, (label, value) in enumerate(rows):
            tk.Label(
                info_frame, text=label, font=FONT_BODY,
                bg=p["surface"], fg=p["muted"], width=12, anchor="w",
            ).grid(row=row_index, column=0, sticky="w", pady=3)
            tk.Label(
                info_frame, text=value, font=FONT_CAPTION,
                bg=p["surface"], fg=p["text"], anchor="w", justify="left",
                wraplength=560,
            ).grid(row=row_index, column=1, sticky="w", pady=3)
        Button(
            info_frame, p, "打开数据目录", "default",
            lambda: open_path(str(DATA_DIR)), parent_bg=p["surface"],
        ).grid(row=len(rows), column=1, sticky="w", pady=(SPACE_MD, 0))

        update = self._add_section(
            parent, "更新",
            "从 Gitee Release 检查新版本；下载完成后会自动替换程序文件并重新启动。",
        )
        update.columnconfigure(0, weight=1)
        actions = tk.Frame(update, bg=p["bg"])
        actions.grid(row=0, column=0, sticky="w")
        self.update_check_btn = Button(
            actions, p, "检查更新", "default", self._check_updates, parent_bg=p["bg"],
        )
        self.update_check_btn.pack(side="left", padx=(0, SPACE_SM))
        self.update_install_btn = Button(
            actions, p, "下载并安装", "primary", self._install_update, parent_bg=p["bg"],
        )
        self.update_page_btn = Button(
            actions, p, "打开发布页", "ghost", self._open_release_page, parent_bg=p["bg"],
        )
        tk.Label(
            update, textvariable=self._update_status, font=FONT_CAPTION,
            bg=p["bg"], fg=p["muted"], anchor="w", justify="left", wraplength=640,
        ).grid(row=1, column=0, sticky="w", pady=(SPACE_SM, 0))
        self.update_progress = ttk.Progressbar(update, mode="determinate")
        self.update_progress.grid(row=2, column=0, sticky="ew", pady=(SPACE_SM, 0))
        self.update_progress.grid_remove()
        if self._update_release is not None:
            self._show_update_actions(self._update_release)
        if not self._update_configured():
            self.update_check_btn.set_enabled(False)
            self._update_status.set(
                f"当前版本 {__version__} · 还没有配置更新源，请在设置页填写 Gitee 仓库或更新清单地址"
            )

        appearance = self._add_section(
            parent, "外观", "跟随系统会自动使用 Windows 的应用主题；切换后当前界面会立即重建。",
        )
        appearance.columnconfigure(3, weight=1)
        tk.Label(
            appearance, text="主题", font=FONT_BODY, bg=p["bg"], fg=p["text"], anchor="w",
        ).grid(row=0, column=0, sticky="w", pady=4)
        appearance_combo = ttk.Combobox(
            appearance, textvariable=self.appearance_var, state="readonly", width=14,
            values=("system", "light", "dark"),
        )
        appearance_combo.grid(row=0, column=1, sticky="w", pady=4)
        appearance_combo.bind("<<ComboboxSelected>>", self._on_appearance_change)

        keys = self._add_section(parent, "键盘", "所有主要操作都可以不用鼠标完成。")
        shortcuts = (
            "Alt + 1…4    切换工作区",
            "Ctrl + S    保存设置",
            "Ctrl + Enter    开始运行",
            "Esc    关闭对话框并回到触发位置",
        )
        for index, text in enumerate(shortcuts):
            tk.Label(
                keys, text=text, font=FONT_MONO, bg=p["bg"], fg=p["muted"], anchor="w",
            ).grid(row=index, column=0, sticky="w", pady=2)

        terms = tk.Label(
            parent, text="Microsoft Rewards 服务条款",
            font=(FONT, 10, "underline"), bg=p["bg"], fg=p["primary"], cursor="hand2",
        )
        terms.pack(anchor="w", pady=(SPACE_MD, 0))
        terms.bind(
            "<Button-1>",
            lambda _: webbrowser.open("https://www.microsoft.com/en-us/servicesagreement"),
        )
        tk.Label(
            parent,
            text="本工具仅在本机模拟日常操作。请合理设置频率，并自行承担账户风险。",
            font=FONT_CAPTION, bg=p["bg"], fg=p["muted"], wraplength=760, justify="left",
        ).pack(anchor="w", pady=(SPACE_MD, 0))

    # ----------------------------------------------------------------- update

    def _update_configured(self) -> bool:
        return bool(
            self.config.update_repo.strip() or self.config.update_manifest_url.strip()
        )

    def _update_service(self) -> UpdateService:
        return UpdateService(
            self.logger, self.config.update_repo, self.config.update_manifest_url,
            proxy=self.config.proxy_server, provider=self.config.update_provider,
            mirror=self.config.update_mirror,
        )

    def _show_update_actions(self, release) -> None:
        if not self.update_install_btn.winfo_ismapped():
            self.update_install_btn.pack(side="left", padx=(0, SPACE_SM))
        if release is not None and release.page_url and not self.update_page_btn.winfo_ismapped():
            self.update_page_btn.pack(side="left")

    def _check_updates(self, silent: bool = False) -> None:
        if self._update_busy:
            return
        if not self._update_configured():
            if not silent:
                info(self.root, self.palette, "还没有更新源",
                     "请在「设置 → 更新与积分提醒」里填写 Gitee 仓库（用户名/仓库名）"
                     "或更新清单地址。")
            return
        self._update_busy = True
        self.update_check_btn.set_enabled(False)
        self._update_status.set(f"正在检查更新（当前 {__version__}）…")
        service = self._update_service()

        def work() -> None:
            try:
                release = service.check()
                error = ""
            except UpdateError as exc:
                release, error = None, str(exc)
            except Exception as exc:  # pragma: no cover - defensive
                release, error = None, f"检查更新失败：{exc}"
            self._post_ui(lambda: done(release, error))

        def done(release, error: str) -> None:
            self._update_busy = False
            self.update_check_btn.set_enabled(True)
            if error:
                self._update_status.set(error)
                if not silent:
                    info(self.root, self.palette, "检查更新失败", error)
                return
            if release is None:
                self._update_status.set(f"已是最新版本（{__version__}）")
                self._update_release = None
                if not silent:
                    info(self.root, self.palette, "已是最新版本",
                         f"当前版本 {__version__}，没有更新的发布。")
                return
            self._update_release = release
            notes = [line for line in release.notes.splitlines() if line.strip()][:4]
            detail = f"发现新版本 {release.version}（当前 {__version__}）"
            if notes:
                detail += "\n" + "\n".join(notes)
            self._update_status.set(detail)
            self._show_update_actions(release)
            self.logger.info(f"发现新版本 {release.version}（当前 {__version__}）")
            if not silent:
                info(self.root, self.palette, f"发现新版本 {release.version}",
                     "可以在「关于 → 更新」里下载并安装，或打开发布页手动下载。")

        threading.Thread(target=work, name="update-check", daemon=True).start()

    def _install_update(self) -> None:
        release = self._update_release
        if release is None or self._update_busy:
            return
        if self.engine.is_running():
            info(self.root, self.palette, "请先停止运行",
                 "任务运行期间不能替换程序文件。停止后再安装更新。")
            return
        if not getattr(sys, "frozen", False):
            info(self.root, self.palette, "源码运行模式",
                 "当前不是打包版，无法自动替换文件。会先下载更新包并打开所在目录。")
        self._update_busy = True
        self.update_check_btn.set_enabled(False)
        self.update_install_btn.set_enabled(False)
        self.update_progress.grid()
        self.update_progress.configure(value=0, maximum=100)
        self._update_status.set(f"正在下载 {release.version}…")
        service = self._update_service()

        def progress(done_bytes: int, total: int) -> None:
            percent = int(done_bytes * 100 / total) if total else 0
            self._post_ui(lambda: self._show_download_progress(
                release.version, percent, done_bytes, total))

        def work() -> None:
            try:
                archive = service.download(release, progress)
                staged = service.stage(archive)
                result, error = (archive, staged), ""
            except UpdateError as exc:
                result, error = None, str(exc)
            except Exception as exc:  # pragma: no cover - defensive
                result, error = None, f"下载更新失败：{exc}"
            self._post_ui(lambda: done(result, error))

        def done(result, error: str) -> None:
            self._update_busy = False
            self.update_check_btn.set_enabled(True)
            self.update_install_btn.set_enabled(True)
            self.update_progress.grid_remove()
            if error:
                self._update_status.set(error)
                info(self.root, self.palette, "更新未能完成", error)
                return
            archive, staged = result
            self._update_status.set(f"{release.version} 已下载并解压，等待安装")
            if not getattr(sys, "frozen", False):
                self.logger.info(f"更新包已下载：{archive}")
                open_path(str(archive.parent))
                return
            if not confirm(
                self.root, self.palette, "安装并重新启动？",
                f"程序会关闭，把 {release.version} 的文件替换到当前目录，然后自动重新启动。",
                "安装并重启",
            ):
                return
            try:
                service.install(staged)
            except UpdateError as exc:
                self._update_status.set(str(exc))
                info(self.root, self.palette, "无法自动安装", str(exc))
                return
            self.logger.info(f"更新已就绪：{release.version}，正在退出以完成替换")
            self._quit_app()

        threading.Thread(target=work, name="update-download", daemon=True).start()

    def _show_download_progress(self, version: str, percent: int,
                                done_bytes: int, total: int) -> None:
        self.update_progress.configure(value=percent)
        size = f"{done_bytes / 1048576:.1f}"
        if total:
            size += f" / {total / 1048576:.1f} MB"
        else:
            size += " MB"
        self._update_status.set(f"正在下载 {version}：{size}（{percent}%）")

    def _open_release_page(self) -> None:
        release = self._update_release
        url = release.page_url if release is not None and release.page_url else ""
        if not url and self.config.update_repo.strip():
            url = f"https://gitee.com/{self.config.update_repo.strip().strip('/')}/releases"
        if url:
            webbrowser.open(url)

    # --------------------------------------------------------------- config IO

    def _on_appearance_change(self, _=None) -> None:
        mode = self.appearance_var.get()
        if mode == self.config.appearance:
            return
        updated = replace(self.config, appearance=mode)
        try:
            updated.save(CONFIG_PATH)
        except (ValueError, OSError) as exc:
            self.appearance_var.set(self.config.appearance)
            info(self.root, self.palette, "无法保存外观", str(exc))
            return
        self.config = updated
        self._rebuild_ui()

    def _rebuild_ui(self) -> None:
        current = self._active_panel
        directory = self._view_profile
        draft_owner = self._view_key
        self._log_anchor = self.log_text.reading_position()
        draft = {key: var.get() for key, var in self._vars.items()}
        self.palette = palette_for(self.config.appearance)
        apply_theme(self.root, self.palette)
        for child in list(self.root.winfo_children()):
            child.destroy()
        self._vars = {}
        self._field_controls = {}
        self._invalid_field = None
        self._panels = {}
        self._nav_items = {}
        # Widgets are new, so cached render keys must not short-circuit.
        self._last_run_view = None
        self._balance_rendered = None
        self._build_ui()
        # The new token widget starts empty. Bind it to the original view
        # before restoring the draft, even for a one-run profile override.
        self._view_profile = None
        self._refresh_profiles(view_directory=directory)
        for key, value in draft.items():
            if key == "rewards_access_token" and (not draft_owner or self._view_key != draft_owner):
                continue
            self._vars[key].set(value)
        self._show_panel(current)

    def _pick_path(self, var: tk.StringVar, kind: str) -> None:
        if kind == "file":
            path = filedialog.askopenfilename(
                title="选择 Chrome 或 Edge 可执行文件",
                filetypes=[("可执行文件", "*.exe"), ("所有文件", "*.*")],
            )
        else:
            path = filedialog.askdirectory(title="选择浏览器数据目录")
        if path:
            var.set(path)

    def _load_config_to_ui(self) -> None:
        values = {
            "browser_path": self.config.browser_path or (preferred_chrome() or ""),
            "profile_dir": self.config.profile_dir,
            "debug_port": str(self.config.debug_port),
            "proxy_server": self.config.proxy_server,
            "search_count": str(self.config.search_count),
            "min_delay": str(self.config.min_delay),
            "max_delay": str(self.config.max_delay),
            "type_delay_ms": str(self.config.type_delay_ms),
            "word_source": self.config.word_source,
            "word_language": self.config.word_language,
            "search_retries": str(self.config.search_retries),
            "task_dwell_seconds": str(self.config.task_dwell_seconds),
            "task_click_delay": str(self.config.task_click_delay),
            "task_timeout_seconds": str(self.config.task_timeout_seconds),
            "account_profiles": self.config.account_profiles,
            "accounts_file": self.config.accounts_file,
            "region": self.config.region,
            "webhook_url": self.config.webhook_url,
            "schedule_hour": str(self.config.schedule_hour),
            "schedule_minute": str(self.config.schedule_minute),
            "schedule_jitter_minutes": str(self.config.schedule_jitter_minutes),
            "cycle_searches": str(self.config.cycle_searches),
            "cycle_tasks": str(self.config.cycle_tasks),
            "cycle_interval_minutes": str(self.config.cycle_interval_minutes),
            "cycle_search_gap_seconds": str(self.config.cycle_search_gap_seconds),
            "update_provider": self.config.update_provider,
            "update_repo": self.config.update_repo,
            "update_mirror": self.config.update_mirror,
            "update_manifest_url": self.config.update_manifest_url,
            "balance_drop_alert": str(self.config.balance_drop_alert),
        }
        for key, value in values.items():
            self._vars[key].set(value)
        for key in (
            "headless", "enable_scroll", "enable_tasks", "enable_dapi_claims",
            "skip_completed_today", "run_all_accounts", "webhook_enabled",
            "schedule_enabled", "gentle_mode", "check_updates_on_start",
        ):
            self._vars[key].set(bool(getattr(self.config, key)))
        self.appearance_var.set(self.config.appearance)

        self._refresh_profiles()

    def _refresh_profiles(self, *, view_directory=None) -> None:
        self._account_paths = self._configured_account_paths(self.config)
        current = str(profile_path(self._selected_profile_dir())) if self.active_profile.get() else ""
        entries: list[tuple[str, str, str]] = []
        for key, resolved in self._account_paths.items():
            label = self.engine.display_name(resolved)
            base = "默认档案" if key == "default" else key
            if label:
                display = f"{label} · {base}"
            else:
                display = "默认档案（未登录）" if key == "default" else base
            entries.append((display, resolved, key))

        self._profile_dirs = {display: directory for display, directory, _ in entries}
        self._profile_keys = {display: key for display, _, key in entries}
        self.profile_combo.configure(values=[display for display, _, _ in entries])
        selected = next((display for display, directory, _ in entries if directory == current), None)
        if selected is None:
            selected = entries[0][0] if entries else ""
        self.active_profile.set(selected)
        self._display_profile(self._selected_profile_dir() if view_directory is None else view_directory)

    def _on_profile_selected(self, _event=None) -> None:
        self._display_profile(self._selected_profile_dir())

    def _display_profile(self, directory: str) -> None:
        profile = profile_path(directory)
        token_field = self._vars["rewards_access_token"]
        if self._view_profile is not None and self._view_key is not None:
            draft = token_field.get().strip()
            if draft != self._loaded_profile_token:
                self._token_drafts[self._view_key] = draft
            else:
                self._token_drafts.pop(self._view_key, None)
        self._view_profile = profile
        key = self._account_view_key(profile)
        self._view_key = key
        if key is not None and self._login_state == "unknown":
            self._login_state = "verified"
        self._view_store = self.engine.state_for_profile(profile) if key is not None else None
        self._loaded_profile_token = self.config.profile_tokens.get(key, "")
        token_field.set(self._token_drafts.get(key, self._loaded_profile_token))
        self._field_controls["rewards_access_token"][0].configure(state="normal" if key else "disabled")
        self._account_shown = self.engine.display_name(profile) if key else ""
        label = self.engine.account_label(profile) if key else ""
        account_text = "点「刷新今日进度」核验当前账号并读取进度"
        if label and self._account_shown:
            account_text = f"最近核验：{self._account_shown} · 本地记录：{label}"
        elif label:
            account_text = f"上次选择的本地记录：{label} · 刷新可核验当前登录"
        elif self._account_shown:
            account_text = f"最近核验：{self._account_shown} · 记录待确认"
        self.account_label.configure(text=account_text)
        self._render_sources()
        self._render_last_run()
        self._render_status(self.engine.is_running())

    def _render_last_run(self) -> None:
        run = self._view_store.last_run if self._view_store is not None else None
        checked = self._points_checked_at.get(self._view_key)
        sample = self._last_balance(self._view_key)
        if not isinstance(sample, BalanceSample):
            sample = None
        points = self._points_by_profile.get(self._view_key)
        if points is None and sample is not None:
            points = sample.points
        profile_name = self._profile_title(self._view_profile)
        view = (self._view_key, profile_name, run, checked, points, sample)
        if self._last_run_view == view:
            return
        self._last_run_view = view
        self._displayed_run = run
        balance_note = "登录后读取"
        if checked is not None:
            balance_note = datetime.fromtimestamp(checked).strftime("上次核验 %m-%d %H:%M")
        elif sample is not None:
            balance_note = datetime.fromtimestamp(sample.checked_at).strftime(
                "上次记录 %m-%d %H:%M"
            )
        if run is None:
            heading, detail = f"档案 {profile_name}", "还没有运行记录"
            if self._view_key is None:
                detail = "确认当前账号后可查看该账号的记录"
        else:
            ended = datetime.fromtimestamp(run.finished_at)
            heading = f"档案 {profile_name} · 最近运行{run.status}"
            balance = f"{run.final_points:,}" if run.final_points is not None else "未读取"
            prior = f" · 此前已领取 {run.task_already_claimed}" if run.task_already_claimed else ""
            detail = (
                f"{ended:%Y-%m-%d %H:%M:%S} 结束 · 任务确认 {run.task_confirmed}/{run.task_attempted}"
                f"{prior} · 搜索成功 {run.search_ok}，失败 {run.search_failed} · 结束余额 {balance}"
            )
            if run.detail:
                detail += f"\n{run.detail}"
            if run.balance_note:
                detail += f"\n积分提醒：{run.balance_note}"
            elif run.auto_redeem:
                detail += f"\n官网「自动兑换」已开启：{run.auto_redeem}"
            newest = checked
            if sample is not None and (newest is None or sample.checked_at > newest):
                newest = sample.checked_at
            if run.final_points is not None and (newest is None or run.finished_at > newest):
                points = run.final_points
                balance_note = f"运行结束 {ended:%m-%d %H:%M}"
        self.last_run_label.configure(text=heading)
        self.last_run_detail.configure(text=detail)
        if run is not None and run.log_end > run.log_start:
            self.last_run_log.pack(side="right")
        else:
            self.last_run_log.pack_forget()
        self.points_tile.value.set(f"{points:,}" if points is not None else "—")
        self.points_tile.note.set(balance_note)
        self._render_balance_panel()

    def _profile_title(self, directory) -> str:
        if directory:
            return self.engine.display_name(directory) or Path(str(directory)).name
        return self.active_profile.get() or "默认档案"

    def _open_last_run_log(self) -> None:
        run = self._displayed_run
        if run is not None:
            self._show_run_log(run.log_file, run.log_start, run.log_end)

    def _apply_profile_token(self, candidate: Config) -> None:
        candidate.rewards_access_token = ""
        token = self._vars["rewards_access_token"].get().strip()
        if token == self._loaded_profile_token:
            return
        if self._view_key is None or self._view_profile in self.engine.identity_pending:
            raise ConfigFieldError("rewards_access_token", "请先刷新今日进度并确认账号，再为该账号设置令牌。")
        if profile_path(self._selected_profile_dir(candidate)) != self._view_profile:
            raise ConfigFieldError("rewards_access_token", "档案路径已改变，请先还原令牌输入并保存新档案，再为它设置令牌。")
        candidate.profile_tokens = dict(candidate.profile_tokens)
        key = self._view_key
        if token:
            candidate.profile_tokens[key] = token
        else:
            candidate.profile_tokens.pop(key, None)

    def _config_from_form(self) -> Config:
        defaults = Config()
        values = {}
        for key, var in self._vars.items():
            # The token belongs to the profile shown when the field was edited.
            if key == "rewards_access_token":
                continue
            default = getattr(defaults, key)
            raw = var.get()
            if isinstance(default, bool):
                values[key] = bool(raw)
            elif isinstance(default, (int, float)):
                try:
                    values[key] = type(default)(raw)
                except (ValueError, TypeError) as exc:
                    message = "请输入整数" if isinstance(default, int) else "请输入有效数字"
                    raise ConfigFieldError(key, message) from exc
            else:
                values[key] = raw.strip()
        if values["browser_path"] == (preferred_chrome() or ""):
            values["browser_path"] = ""
        for key in ("profile_dir", "account_profiles", "accounts_file"):
            if not values[key]:
                values[key] = getattr(defaults, key)
        candidate = replace(self.config, **values)
        candidate.validate()
        self._apply_profile_token(candidate)
        return candidate

    def _clear_form_error(self) -> None:
        if self._invalid_field:
            _, _, hint, help_text = self._field_controls[self._invalid_field]
            hint.configure(text=help_text, fg=self.palette["muted"])
            self._invalid_field = None

    def _show_form_error(self, exc: ConfigFieldError) -> None:
        self._show_panel("config")
        detail = str(exc)
        if exc.field in self._field_controls:
            widget, label, hint, _ = self._field_controls[exc.field]
            self._invalid_field = exc.field
            hint.configure(text=detail, fg=self.palette["danger"])
            detail = f"{label} · {detail}"
            self.root.update_idletasks()
            content = self._settings_content
            offset = widget.winfo_rooty() - content.winfo_rooty() - SPACE_MD
            content.master.yview_moveto(max(0, offset) / max(1, content.winfo_height()))
            widget.focus_set()
        self.save_status.configure(text=detail, fg=self.palette["danger"])

    def _save_config(self, silent: bool = False) -> bool:
        self._clear_form_error()
        try:
            candidate = self._config_from_form()
            candidate.save(CONFIG_PATH)
        except ConfigFieldError as exc:
            self._show_form_error(exc)
            return False
        except (OSError, ValueError) as exc:
            self.save_status.configure(text=f"未能保存：{exc}", fg=self.palette["danger"])
            return False
        self.config = candidate
        if not self.engine.is_running():
            self.engine.config = candidate
        self._refresh_profiles()
        self._setup_schedule()
        if not silent:
            self.save_status.configure(
                text=f"已保存 · {datetime.now():%H:%M}", fg=self.palette["success"],
            )
        return True

    def _configured_account_paths(self, config: Config) -> dict[str, str]:
        accounts = load_accounts(str(DATA_DIR / config.accounts_file), self.logger, enabled_only=False)
        choices = ordered_profiles(DATA_DIR, config.profile_dir, config.account_profiles, accounts)
        return {name: str(path) for name, path in choices.items()}

    def _selected_profile_dir(self, config: Config | None = None) -> str:
        name = self.active_profile.get().strip()
        directories = getattr(self, "_profile_dirs", {})
        if name in directories:
            key = getattr(self, "_profile_keys", {}).get(name, "")
            if key == "default" and profile_path(directories[name]) == profile_path(self.config.profile_dir):
                return (config or self.config).profile_dir
            return directories[name]
        if not name or name == "default":
            return (config or self.config).profile_dir
        accounts = self._account_paths
        if config and config.accounts_file != self.config.accounts_file:
            accounts = self._configured_account_paths(config)
        return accounts.get(name, str(DATA_DIR / "profiles" / name))

    def _controller(self, directory, *, headless: bool) -> BrowserController:
        return BrowserController(
            logger=self.logger,
            browser_path=self.config.browser_path,
            profile_dir=str(directory),
            debug_port=self.config.debug_port,
            headless=headless,
            region=self.config.region,
            proxy_server=self.config.proxy_server,
            stop_event=self._browser_cancel,
        )

    # ----------------------------------------------------------------- actions

    def _on_start(self) -> None:
        if getattr(self, "_quitting", False) or self.engine.is_running() or self._browser_busy:
            return
        self._clear_form_error()
        try:
            candidate = self._config_from_form()
        except ConfigFieldError as exc:
            self._show_form_error(exc)
            return
        self.engine.config = candidate
        self.engine.profile_override = self._selected_profile_dir(candidate)
        if self.engine.start():
            self._display_profile(self.engine.profile_override)
            self._needs_attention = False
            self._show_panel("home")
        elif not self.engine.is_running():
            info(self.root, self.palette, "无法开始运行", "配置无效或浏览器无法启动，请检查设置页与日志。")

    def _on_stop(self) -> None:
        self.engine.stop()

    def _on_pause(self) -> None:
        paused = self.engine.toggle_pause()
        self.logger.info("任务已暂停" if paused else "任务已继续")

    def _show_anomaly_alert(self, message: str) -> None:
        if self._quitting:
            return
        self._needs_attention = True
        headless = self.engine.config.run_headless
        def show() -> None:
            if self._quitting or not self.root.focus_displayof():
                return
            if headless:
                advice = "后台运行已停止。请点击「打开奖励页并登录」，检查官网提示后重新运行。"
            elif not self.engine.stop_event.is_set():
                advice = "任务已暂停。在浏览器中处理完成后，点击「暂停 / 继续」恢复。"
            else:
                return
            info(self.root, self.palette, "检测到需要人工处理", f"{message}\n\n{advice}")
        self._post_ui(show)

    def _reset_today(self) -> None:
        if self._view_profile in self.engine.identity_pending or not self.engine.account_label(self._view_profile):
            info(self.root, self.palette, "请先确认账号", "请先刷新今日进度并选择要重置的账号记录。")
            return
        if self.engine.is_running():
            info(self.root, self.palette, "正在运行任务", "请先停止运行，再重置所选档案的记录。")
            return
        profile = self._view_profile
        if confirm(
            self.root, self.palette, "重置今日记录？",
            f"将清除档案「{self.active_profile.get()}」今天的搜索与任务记录。\n{profile}",
            "重置记录", danger=True,
        ) and not self.engine.is_running():
            if not self.engine.reset_today(profile):
                info(self.root, self.palette, "重置失败", "无法写入档案记录，请检查数据目录后重试。")

    def _export_diagnostics(self) -> None:
        if not confirm(
            self.root, self.palette, "导出诊断包？",
            "config.json  包含版本和常用诊断设置\n"
            "logs.txt  包含日志时间、级别和事件类别",
            "导出诊断包",
        ):
            return
        output = DATA_DIR / f"diagnostics-{datetime.now():%Y%m%d-%H%M%S-%f}.zip"
        try:
            write_diagnostics(output, CONFIG_PATH, LOG_DIR)
            self.diag_status.configure(
                text=f"最近导出：{output.name}", fg=self.palette["success"],
            )
            self.logger.info(f"诊断包已导出：{output.name}")
            info(
                self.root, self.palette, "诊断包已导出",
                f"文件：{output}\n\n压缩包中包含诊断设置和日志事件摘要。",
            )
        except Exception as exc:
            self.diag_status.configure(
                text=f"导出失败：{exc}", fg=self.palette["danger"],
            )

    def _submit_browser_job(self, label: str, work, done) -> None:
        """Run Chrome/CDP work off the UI thread.

        Starting Chrome and connecting CDP takes 5-15 seconds on first launch;
        doing it on the Tk thread froze the window and Windows marked it as
        "not responding". The worker only touches Playwright; every widget
        update happens back on the UI thread in _drain_jobs.
        """
        if self._quitting:
            return
        if self.engine.is_running():
            info(
                self.root, self.palette, "正在运行任务",
                "请先停止当前运行，再打开官网或刷新今日进度。",
            )
            return
        if self._browser_busy:
            return
        self._browser_busy = True
        for button in (self.open_login_btn, self.check_login_btn, self.login_btn_top):
            button.set_enabled(False)
        self.browser_status.configure(text=label, fg=self.palette["muted"])

        def runner() -> None:
            result, error = None, None
            try:
                result = work()
            except Exception as exc:  # keep the whole error for the dialog
                error = exc
            self._jobs.put((done, result, error))

        self._browser_thread = threading.Thread(target=runner, name="browser-job")
        self._browser_thread.start()

    def _drain_jobs(self) -> None:
        while True:
            try:
                done, result, error = self._jobs.get_nowait()
            except queue.Empty:
                return
            self._browser_busy = False
            if self._quitting:
                continue
            for button in (self.open_login_btn, self.check_login_btn, self.login_btn_top):
                try:
                    button.set_enabled(True)
                except tk.TclError:
                    pass
            try:
                self.browser_status.configure(text="")
            except tk.TclError:
                pass
            try:
                done(result, error)
            except Exception as exc:
                self.logger.warn(f"界面回调失败：{exc}")

    def _open_rewards(self) -> None:
        profile = self._view_profile

        def work() -> str:
            controller = self._controller(profile, headless=False)
            page = None
            try:
                page = controller.start()
                controller.check_cancelled()
                warning = ""
                try:
                    controller.open_rewards(page)
                except Exception as exc:
                    # Keep the window: the user still needs a place to sign in.
                    warning = str(exc)
                    self.logger.warn(f"奖励页加载失败，保留浏览器窗口：{exc}")
                    try:
                        page.goto("https://www.bing.com/", wait_until="domcontentloaded",
                                  timeout=20000)
                    except Exception:
                        pass
                try:
                    controller.focus_page(page)
                except Exception:
                    pass
                controller.check_cancelled()
                controller.detach()
                return warning
            except Exception:
                controller.shutdown()
                raise

        def done(warning, error) -> None:
            if error is not None:
                info(
                    self.root, self.palette, "无法打开浏览器",
                    f"档案：{profile}\n{error}\n\n"
                    "如果这台电脑没有 Chrome/Edge，请在设置里指定浏览器路径。",
                )
                return
            self.engine.invalidate_identity(profile)
            self._login_state = "opened"
            if self._view_profile == profile:
                self._display_profile(profile)
            self._render_login_banner()
            if warning:
                info(
                    self.root, self.palette, "浏览器已打开，但奖励页没加载出来",
                    f"档案：{profile}\n{warning}\n\n"
                    "请在这个 Chrome 窗口里手动打开 https://rewards.bing.com/ 完成登录，"
                    "然后回到软件点「刷新今日进度」。",
                )
            else:
                info(
                    self.root, self.palette, "已在浏览器中打开奖励页",
                    "请在浏览器窗口里登录微软账户（登录不在本软件界面内完成）。"
                    "登录后点「刷新今日进度」；开始后台运行前请关闭该档案的浏览器窗口。\n\n"
                    f"此窗口使用的档案：{profile}",
                )

        self._submit_browser_job("正在启动浏览器，首次可能需要 5–15 秒…", work, done)

    def _choose_account(self, directory, prompt) -> str | None:
        if self._quitting:
            return None
        identity = prompt.identity
        who = identity.email or identity.display_name or "官网未显示账号标识"
        body = f"浏览器档案：{directory.name}\n当前登录：{who}"
        if prompt.current_label:
            body += f"\n上次选用：{prompt.current_label}"
        if prompt.fixed:
            ok = confirm(self.root, self.palette, "切换账号记录", body +
                         f"\n\n切换到已绑定的「{prompt.suggested}」并读取其进度？", "切换记录")
            return prompt.suggested if ok else None
        if not identity.email:
            body += "\n官网未显示可核对的邮箱，请确认当前登录人。"
        if prompt.labels:
            body += "\n\n可选记录：" + "、".join(prompt.labels)
        if LEGACY_LABEL in prompt.labels:
            body += "\n选择「原档案记录」会沿用旧进度和手动保存的凭据，请核对归属。"
        body += "\n输入已有名称以继续使用该记录，或输入新名称单独保存。"
        return simpledialog.askstring("确认当前账号记录", body, initialvalue=prompt.suggested, parent=self.root)

    def _request_account_choice(self, directory, prompt) -> str | None:
        # Runs on the engine thread. Tk dialogs are serviced by the main thread.
        reply = queue.Queue(maxsize=1)
        finished = threading.Event()
        self.logger.info("账号记录需要核对，切回程序后可继续。")
        self._identity_requests.put((directory, prompt, reply, finished))
        try:
            while not self._quitting and not self.engine.stop_event.is_set():
                try:
                    return reply.get(timeout=0.2)
                except queue.Empty:
                    continue
            return None
        finally:
            finished.set()

    def _drain_identity_requests(self) -> None:
        if self._identity_requests.empty() or not self.root.focus_displayof():
            return
        try:
            directory, prompt, reply, finished = self._identity_requests.get_nowait()
        except queue.Empty:
            return
        choice = None
        try:
            if not finished.is_set() and not self._quitting and not self.engine.stop_event.is_set():
                self._sync_view_account()
                choice = self._choose_account(directory, prompt)
        finally:
            reply.put(choice)

    def _check_login(self, *, manual: bool = False) -> None:
        profile = self._view_profile

        def work():
            controller = self._controller(profile, headless=True)
            try:
                self._set_status_async("正在启动浏览器…")
                page = controller.start(read_only=True)
                controller.check_cancelled()
                self._set_status_async("正在核验登录状态…")
                ok, message = controller.check_login(page)
                controller.check_cancelled()
                if not ok:
                    return message, None, None
                identity = controller.read_account_identity(page)
                controller.check_cancelled()
                self._set_status_async("正在读取积分与任务…")
                # 自动兑换 only changes when a redemption happens, so checking
                # it once per half day keeps refreshes fast.
                engine = getattr(self, "engine", None)
                key = self._account_view_key(profile) if engine is not None else None
                last = engine.balances.last(key) if (engine is not None and key) else None
                want = not (
                    last is not None and last.auto_redeem
                    and time.time() - last.checked_at < 12 * 3600
                )
                progress = RewardsAPI(self.logger, controller.stop_event).read_today(
                    page, want_auto_redeem=want
                )
                controller.check_cancelled()
                if identity.email:
                    last_identity = controller.read_account_identity(page)
                    if last_identity.email and identity.email.casefold() != last_identity.email.casefold():
                        raise ValueError("读取期间登录账号已改变，请刷新当前账号的进度。")
            finally:
                controller.shutdown()
            return message, identity, progress

        def done(result, error) -> None:
            selected = profile == self._view_profile
            if error is not None:
                self.engine.invalidate_identity(profile)
                if selected:
                    self._login_state = (
                        "signed_out" if "登录" in str(error) else "unknown"
                    )
                    self._display_profile(profile)
                    info(self.root, self.palette, "无法刷新今日进度", str(error))
                return
            message, identity, progress = result
            if identity is None or not selected:
                self.engine.invalidate_identity(profile)
                if selected:
                    self._login_state = (
                        "signed_out" if "登录" in str(message) else "unknown"
                    )
                    self._display_profile(profile)
                    info(self.root, self.palette, "未能核验登录", message)
                return
            # Dialogs can run a nested Tk event loop. Hide the previous account
            # before showing a choice, including its cached task list and token.
            self.engine.invalidate_identity(profile)
            self._display_profile(profile)
            try:
                key = self.engine.verify_account(profile, identity, self._choose_account, manual=manual)
            except (OSError, ValueError) as exc:
                info(self.root, self.palette, "无法绑定账号记录", str(exc))
                return
            if key is None:
                return
            reading = self._readings.setdefault(key, OverviewReading())
            reading.update(progress)
            if progress.points is not None:
                self._points_by_profile[key] = progress.points
                self._points_checked_at[key] = progress.balance_checked_at
                self.engine.record_balance(key, BalanceReading(
                    progress.points, progress.balance_source, progress.auto_redeem,
                    progress.orders, progress.balance_checked_at,
                ))
            store = self.engine.state_for_profile(profile)
            for listing in (progress.daily, progress.earn):
                store.reconcile_completed(listing.tasks, listing.checked_at)
            self._login_state = "verified"
            self._display_profile(profile)
            self._account_shown = identity.display_name or self.engine.account_label(profile)
            self.account_label.configure(text=f"当前登录：{self._account_shown} · 本地记录：{self.engine.account_label(profile)}")

        self._submit_browser_job("正在核验登录并读取官网进度…", work, done)

    def _render_sources(self) -> None:
        self._sources_day = datetime.now().date()
        reading = self._readings.get(self._view_key)
        self.source_status.configure(text=reading.description() if reading else "尚未刷新官网进度")
        self._task_list_version = None
        if self._details_open:
            self._render_task_details()

    def _toggle_task_details(self) -> None:
        self._details_open = not self._details_open
        self.details_btn.configure(text="收起任务明细" if self._details_open else "查看任务明细")
        if self._details_open:
            self.details_panel.pack(fill="x", pady=(0, SPACE_MD))
            self._render_task_details()
            self.task_list.focus_set()
        else:
            self.details_panel.pack_forget()

    def _open_pending_details(self, _event=None) -> None:
        if not self._details_open:
            self._toggle_task_details()
        self._render_task_details()
        for row in self._task_rows.values():
            if row.status == "待核实":
                self.task_list.selection_set(row.key)
                self.task_list.focus(row.key)
                self.task_list.see(row.key)
                self._show_task_reason()
                break
        self.task_list.focus_set()

    def _render_task_details(self) -> None:
        revision = self._view_store.revision() if self._view_store is not None else None
        version = self._view_key, revision, datetime.now().date()
        if self._task_list_version == version:
            return
        self._task_list_version = version
        reading = self._readings.get(self._view_key) or OverviewReading()
        records = self._view_store.task_records() if self._view_store is not None else []
        previous = self.task_list.selection()
        rows = reading.rows(records)
        self.task_list.delete(*self.task_list.get_children())
        self._task_rows = {row.key: row for row in rows}
        for row in rows:
            self.task_list.insert("", "end", iid=row.key, values=(
                row.title, row.status, observation_time(row.checked_at)))
        if rows:
            first = previous[0] if previous and previous[0] in self._task_rows else rows[0].key
            self.task_list.selection_set(first)
            self.task_list.focus(first)
        self._show_task_reason()

    def _show_task_reason(self, _event=None) -> None:
        selected = self.task_list.selection()
        row = self._task_rows.get(selected[0]) if selected else None
        self.task_reason.configure(text=row.reason if row else "当前没有可显示的任务明细")
        self.official_btn.set_enabled(bool(row))

    def _open_task_source(self) -> None:
        selected = self.task_list.selection()
        if not selected or selected[0] not in self._task_rows or self._view_store is None:
            return
        url = official_task_page(self._task_rows[selected[0]].source)
        profile = self._view_profile

        def work():
            controller = self._controller(profile, headless=False)
            try:
                page = controller.start()
                page.goto(url, wait_until="domcontentloaded", timeout=30000)
                controller.check_cancelled()
            except Exception:
                controller.shutdown()
                raise
            controller.detach()

        def done(_result, error):
            if error is not None:
                info(self.root, self.palette, "无法打开官网", str(error))

        self._submit_browser_job("正在打开该任务所在的官网页面…", work, done)

    def _clear_log(self) -> None:
        if self._run_log is None:
            self.logger.drain()
            self._live_log = LogBuffer()
        else:
            self._run_log = LogBuffer()
        self._log_dirty = True
        self._refresh_log_if_needed()

    def _update_log_source_label(self) -> None:
        source = "实时日志" if self._run_log is None else "本次运行日志"
        self._log_source_label.configure(text=f"{source} · 最多显示最近 {DISPLAY_LINE_LIMIT} 行")
        if self._run_log is None:
            self._back_to_live.pack_forget()
        else:
            self._back_to_live.pack(side="right", padx=SPACE_XS)

    def _show_run_log(self, filename: str, start: int, end: int) -> None:
        try:
            lines = self.logger.read_range(filename, start, end)
        except (OSError, ValueError) as exc:
            info(self.root, self.palette, "无法读取本次日志", str(exc))
            return
        self._run_log = LogBuffer()
        self._run_log.extend(lines)
        self._log_dirty = True
        self._update_log_source_label()
        self._show_panel("logs")

    def _show_live_log(self) -> None:
        self._run_log = None
        self._log_dirty = True
        self._update_log_source_label()
        self._refresh_log_if_needed()

    def _append_log_lines(self, lines: list[str]) -> None:
        self._live_log.extend(lines)
        if self._run_log is None and lines:
            self._log_dirty = True

    def _log_filters_changed(self, *_) -> None:
        self._log_dirty = True
        self._refresh_log_if_needed()

    def _refresh_log_if_needed(self) -> None:
        if self._log_dirty and self._active_panel == "logs" and self.root.winfo_ismapped():
            source = self._live_log if self._run_log is None else self._run_log
            self.log_text.render(source, self._log_level.get(), self._log_search.get())
            self._log_dirty = False

    # ------------------------------------------------------------------- state

    def _on_window_map(self, event) -> None:
        if event.widget is self.root and self._poll_after is not None:
            self.root.after_cancel(self._poll_after)
            self._poll_after = self.root.after_idle(self._poll)

    def _on_window_destroy(self, event) -> None:
        if event.widget is self.root and self._poll_after is not None:
            self.root.after_cancel(self._poll_after)
            self._poll_after = None

    def _poll(self) -> None:
        self._poll_after = None
        if self._quitting:
            return
        self._receive_schedule_reminder()
        self._drain_identity_requests()
        self._drain_ui()
        self._drain_status()
        self._drain_jobs()
        lines = self.logger.drain()
        if lines:
            self._append_log_lines(lines)
        visible = self.root.winfo_ismapped()
        running = self.engine.is_running()
        if visible:
            self._sync_view_account()
            self._render_status(running)
            if self._active_panel == "home":
                if self._sources_day != datetime.now().date():
                    self._render_sources()
                self._render_last_run()
                if self._details_open:
                    self._render_task_details()
            elif self._active_panel == "logs":
                self._refresh_log_if_needed()
        interval = 200 if visible and (running or self._browser_busy) else 1000
        self._poll_after = self.root.after(interval, self._poll)

    def _post_ui(self, action) -> None:
        """Queue a callable for the UI thread (safe from any worker)."""
        self._ui_queue.put(action)

    def _drain_ui(self) -> None:
        for _ in range(32):
            try:
                action = self._ui_queue.get_nowait()
            except queue.Empty:
                return
            try:
                action()
            except Exception as exc:  # pragma: no cover - defensive
                self.logger.warn(f"界面回调失败：{exc}")

    def _set_status_async(self, text: str) -> None:
        queue_ = getattr(self, "_status_queue", None)
        if queue_ is not None:
            queue_.put(text)

    def _drain_status(self) -> None:
        text = None
        while True:
            try:
                text = self._status_queue.get_nowait()
            except queue.Empty:
                break
        if text and hasattr(self, "browser_status"):
            self.browser_status.configure(text=text, fg=self.palette["muted"])

    def _sync_view_account(self) -> None:
        profile = self._view_profile
        if profile is not None:
            key = self._account_view_key(profile)
            if key != self._view_key:
                self._display_profile(profile)

    def _account_view_key(self, profile):
        if profile in self.engine.identity_pending or not self.engine.account_label(profile):
            return None
        return self.engine.account_key(profile)

    def _render_status(self, running: bool) -> None:
        self._render_login_banner()
        viewing_run = self._view_profile == self.engine.running_profile
        engine_account = self.engine.account_names.get(self._view_profile, "") if viewing_run and running else ""
        if engine_account and engine_account != self._account_shown:
            self._account_shown = engine_account
            self.account_label.configure(text=f"当前登录：{engine_account} · 本地记录：{self.engine.account_label(self._view_profile)}")

        state = self.engine.state
        phase = f" · {self.engine.phase}" if self.engine.phase else ""
        if running and not viewing_run and self.engine.running_profile:
            running_name = (self.engine.display_name(self.engine.running_profile)
                            or self.engine.running_profile.name)
            phase = f" · 运行档案 {running_name}{phase}"
        if state == "running":
            text = f"运行中{phase}：{self.engine.current}/{self.engine.total}"
            badge = ("运行中", "info")
        elif state == "paused":
            text = f"已暂停{phase}：{self.engine.current}/{self.engine.total}"
            badge = ("已暂停", "warning")
        elif state == "stopping":
            text = "正在停止…"
            badge = ("正在停止", "warning")
        else:
            text = "就绪"
            badge = ("需要处理", "danger") if self._needs_attention else ("就绪", "neutral")
        self.badge.set(*badge)
        searches = self._view_store.searches_done() if self._view_store is not None else None
        if searches != self._presented.get("footer"):
            self.footer_status.configure(text=f"本机今日已记录 {searches} 次搜索" if searches is not None else "账号待核验")
            self._presented["footer"] = searches
        if self._active_panel != "home":
            return
        detail = self.engine.phase or ("等待手动开始" if state == "idle" else "当前动作")
        if (text, detail) != self._presented.get("status"):
            self.run_status.configure(text=text)
            self.run_detail.configure(text=detail)
            self._presented["status"] = text, detail

        goal = self.engine.config.search_count if running and viewing_run else self.config.search_count
        confirmed, previous, pending = self._view_store.task_breakdown() if self._view_store is not None else (0, 0, 0)
        daily = self._view_key, searches, goal, confirmed, previous, pending
        if daily != self._presented.get("daily"):
            self.search_tile.value.set(f"{searches} / {goal}" if searches is not None else "—")
            self.task_tile.value.set(str(confirmed) if searches is not None else "—")
            self.task_tile.note.set(f"此前已完成 {previous} 项 · 待核实 {pending} 项" if searches is not None else "请先确认当前账号")
            self._presented["daily"] = daily
        progress = self.engine.current, self.engine.total
        if progress != self._presented.get("progress"):
            current, total = progress
            self.progress.configure(maximum=total or 1, value=current if total else 0)
            self._presented["progress"] = progress
        buttons = running, self._browser_busy
        if buttons != self._presented.get("buttons"):
            self.start_btn.set_enabled(not running and not self._browser_busy)
            self.stop_btn.set_enabled(running)
            self.pause_btn.set_enabled(running)
            self._presented["buttons"] = buttons

    def _quit_app(self) -> None:
        if self._quitting:
            return
        if self.engine.is_running() and not confirm(
            self.root, self.palette, "停止任务并退出？",
            "当前运行会被中断，已完成的搜索不会回滚。",
            "停止并退出", danger=True,
        ):
            return
        self._quitting = True
        self._browser_cancel.set()
        self.engine.stop()
        self._daily_reminder.configure(False, 0, 0, 0)
        if self.engine.is_running() or (self._browser_thread and self._browser_thread.is_alive()):
            self.root.deiconify()
            self._show_panel("home")
            self.run_status.configure(text="正在停止并退出…")
            self.run_detail.configure(text="正在等待后台操作结束并释放浏览器资源")
            self.badge.set("正在退出", "warning")
            for button in (self.start_btn, self.stop_btn, self.pause_btn,
                           self.open_login_btn, self.check_login_btn):
                button.set_enabled(False)
        self._finish_quit()

    def _finish_quit(self) -> None:
        if self.engine.is_running() or (self._browser_thread and self._browser_thread.is_alive()):
            self.root.after(80, self._finish_quit)
            return
        self.logger.info("程序退出")
        self.root.destroy()

    def _on_close(self) -> None:
        if self._quitting:
            return
        if self.tray is not None:
            self.root.withdraw()
            self.logger.info("已最小化到系统托盘")
        else:
            self._quit_app()

    def _setup_schedule(self) -> None:
        try:
            self._daily_reminder.configure(
                self.config.schedule_enabled,
                self.config.schedule_hour,
                self.config.schedule_minute,
                self.config.schedule_jitter_minutes,
            )
        except (TypeError, ValueError) as exc:
            self._daily_reminder.configure(False, 0, 0, 0)
            self._schedule_status.set("定时设置无效，请检查时间和随机偏移")
            self.logger.warn(f"定时设置无效：{exc}")

    def _display_next_reminder(self, target: datetime | None) -> None:
        text = f"下次提醒：{target:%Y-%m-%d %H:%M}" if target else "每日提醒已关闭"
        self._schedule_status.set(text)
        self.logger.info(text)

    def _receive_schedule_reminder(self) -> None:
        if self._reminder_pending is not None and self._reminder_pending():
            self._queue_schedule_reminder()

    def _queue_schedule_reminder(self) -> None:
        if self._reminder_open or self._reminder_queued:
            return
        self._reminder_queued = True
        self.root.after_idle(self._show_schedule_reminder)

    def _show_schedule_reminder(self) -> None:
        self._reminder_queued = False
        if getattr(self, "_quitting", False):
            return
        self._reminder_open = True
        try:
            self.root.deiconify()
            self.root.lift()
            self._show_panel("home")
            info(self.root, self.palette, "每日提醒", "已到设置的时间，请查看当前档案和今日进度。")
        finally:
            self._reminder_open = False

    def run(self) -> None:
        try:
            from .tray import TrayIcon

            self.tray = TrayIcon(self)
            self.tray.start()
            self.logger.info("系统托盘已启动")
        except Exception as exc:
            self.logger.warn(f"系统托盘启动失败：{exc}")
            self.tray = None
        self._setup_schedule()
        self.root.mainloop()
        if self.tray is not None:
            self.tray.stop()
