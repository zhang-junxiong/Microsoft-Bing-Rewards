"""Desktop overview for the manual edition of Bing Rewards Desktop."""
from __future__ import annotations

import json
import queue
import tempfile
import threading
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import messagebox, simpledialog, ttk

from .accounts import load_accounts, ordered_profiles
from .config import DATA_DIR, asset_path
from .manual_reader import open_official, read_today
from .overview import OverviewReading, observation_time, official_task_page
from .profiles import AccountBindings, AccountChoice, LEGACY_LABEL, ProfileNames, profile_key
from .scheduling import DailyReminder
from .state import DailyState, quota_day
from .theme import FONT_BODY, FONT_CAPTION, FONT_SECTION, FONT_TITLE, apply_theme, palette_for
from .widgets import Button, StatTile


WINDOW_TITLE = "Bing Rewards Desktop · 手动操作版"


def _preferences(path: Path) -> dict:
    try:
        values = json.loads(path.read_text(encoding="utf-8"))
        return values if isinstance(values, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_reminder(path: Path, values: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
            tmp_path = Path(stream.name)
            json.dump(values, stream)
        tmp_path.replace(path)
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


class ManualApp:
    def __init__(self, root: tk.Tk, *, remind: bool = False, data_dir: Path = DATA_DIR) -> None:
        self.root, self.data_dir = root, Path(data_dir)
        config = _preferences(self.data_dir / "config.json")
        local = _preferences(self.data_dir / "manual-settings.json")
        accounts = load_accounts(str(self.data_dir / str(config.get("accounts_file") or "accounts.json")),
                                 enabled_only=False)
        self.profiles = ordered_profiles(self.data_dir, str(config.get("profile_dir") or "browser-profile"),
                                         str(config.get("account_profiles") or "default"), accounts)
        self.bindings = AccountBindings(self.data_dir / "account-bindings.json")
        self.names = ProfileNames(self.data_dir / "profile-names.json")
        self.profile_display: dict[str, str] = {}
        self.profile_keys: dict[str, str] = {}
        self._refresh_profile_labels()
        self.readings: dict[str, OverviewReading] = {}
        self.balances: dict[str, tuple[int, float]] = {}
        self.view_key: str | None = None
        self.store: DailyState | None = None
        self.cancel = threading.Event()
        self.results = queue.Queue()
        self.busy = False
        self.closed = False
        self.today = quota_day()
        self.day_timer = self.poll_timer = None
        self.reminder_open = False
        self.reminder_dialog = None
        self.schedule = {key: local.get(key, config.get(key, value)) for key, value in (
            ("schedule_enabled", False), ("schedule_hour", 9), ("schedule_minute", 0),
            ("schedule_jitter_minutes", 0))}
        self.profile_name = tk.StringVar(
            root, next(iter(self.profile_display.values()))
        )
        self.reminder_status = tk.StringVar(root, "每日提醒已关闭")
        self.palette = palette_for(str(config.get("appearance") or "system"))
        apply_theme(root, self.palette)
        root.title(WINDOW_TITLE)
        root.geometry("950x740")
        root.minsize(780, 650)
        icon = asset_path("app.ico")
        if icon:
            try:
                root.iconbitmap(str(icon))
            except tk.TclError:
                pass
        self._build()
        self._select_profile()
        self.reminder = DailyReminder(root, self.show_reminder, self._next_reminder)
        try:
            self._apply_reminder()
        except (TypeError, ValueError):
            self.schedule.update(schedule_enabled=False, schedule_hour=9, schedule_minute=0,
                                 schedule_jitter_minutes=0)
            self.reminder_status.set("提醒时间无效，请重新设置")
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.day_timer = root.after(30_000, self._check_day)
        if remind:
            root.after_idle(self.show_reminder)

    @property
    def profile(self) -> Path:
        key = self.profile_keys.get(self.profile_name.get(), self.profile_name.get())
        return self.profiles[key]

    def _refresh_profile_labels(self) -> None:
        current = "default"
        if hasattr(self, "profile_name"):
            current = self.profile_keys.get(self.profile_name.get(), self.profile_name.get())
        displays = {}
        for key, path in self.profiles.items():
            label = self.names.get(path) or self.bindings.active_label(path)
            base = "默认档案" if key == "default" else key
            if label:
                displays[key] = f"{label} · {base}"
            else:
                displays[key] = "默认档案（未登录）" if key == "default" else base
        self.profile_display = displays
        self.profile_keys = {display: key for key, display in displays.items()}
        if hasattr(self, "profile_combo"):
            self.profile_combo.configure(values=list(displays.values()))
        if hasattr(self, "profile_name"):
            self.profile_name.set(displays.get(current, next(iter(displays.values()), "")))

    def _build(self) -> None:
        p = self.palette
        body = tk.Frame(self.root, bg=p["bg"], padx=24, pady=16)
        body.pack(fill="both", expand=True)
        toolbar = tk.Frame(body, bg=p["bg"])
        toolbar.pack(fill="x")
        tk.Label(toolbar, text="今日进度", font=FONT_TITLE, bg=p["bg"], fg=p["text_strong"]).pack(side="left")
        self.refresh_btn = Button(toolbar, p, "刷新今日进度", "primary", self.refresh, parent_bg=p["bg"])
        self.refresh_btn.pack(side="right")
        self.web_btn = Button(toolbar, p, "打开官网 / 登录", "default", self.open_dashboard, parent_bg=p["bg"])
        self.web_btn.pack(side="right", padx=8)
        self.bing_btn = Button(toolbar, p, "打开必应搜索", "ghost", lambda: self._open("https://www.bing.com/"),
                               parent_bg=p["bg"])
        self.bing_btn.pack(side="right")

        account = tk.Frame(body, bg=p["bg"])
        account.pack(fill="x", pady=(12, 10))
        tk.Label(account, text="浏览器档案", font=FONT_BODY, bg=p["bg"], fg=p["text"]).pack(side="left")
        self.profile_combo = ttk.Combobox(account, textvariable=self.profile_name,
                                          values=list(self.profile_display.values()),
                                          state="readonly", width=24)
        self.profile_combo.pack(side="left", padx=8)
        self.profile_combo.bind("<<ComboboxSelected>>", self._select_profile)
        self.choose_btn = Button(account, p, "选择账号记录…", "ghost",
                                 lambda: self.refresh(manual=True), parent_bg=p["bg"])
        self.choose_btn.pack(side="left", padx=(0, 8))
        self.account_text = tk.Label(account, font=FONT_CAPTION, bg=p["bg"], fg=p["muted"], anchor="w")
        self.account_text.pack(side="left", fill="x", expand=True)

        stats = tk.Frame(body, bg=p["bg"])
        stats.pack(fill="x")
        self.balance_tile = StatTile(stats, p, "积分余额", "—", "官网余额")
        self.search_tile = StatTile(stats, p, "本机搜索次数", "—", "来自本机已有的今日记录")
        self.pending_tile = StatTile(stats, p, "待核实任务", "—", "本地记录中仍待确认")
        for index, tile in enumerate((self.balance_tile, self.search_tile, self.pending_tile)):
            stats.columnconfigure(index, weight=1, uniform="stat")
            tile.grid(row=0, column=index, sticky="nsew", padx=(0 if index == 0 else 8, 0))
        self.sources = tk.Label(body, anchor="w", justify="left", font=FONT_CAPTION,
                                bg=p["bg"], fg=p["muted"], wraplength=700)
        self.sources.pack(fill="x", pady=(8, 12))

        tk.Label(body, text="任务明细", font=FONT_SECTION, bg=p["bg"], fg=p["text_strong"]).pack(anchor="w")
        table = tk.Frame(body, bg=p["bg"])
        table.pack(fill="both", expand=True, pady=(6, 4))
        self.listing = ttk.Treeview(table, columns=("task", "status", "time"), show="headings",
                                    selectmode="browse", height=5)
        for col, title, width in (("task", "任务", 280), ("status", "状态", 118), ("time", "最近核实", 130)):
            self.listing.heading(col, text=title)
            self.listing.column(col, width=width, minwidth=90, stretch=(col == "task"))
        scroll = ttk.Scrollbar(table, orient="vertical", command=self.listing.yview)
        scroll.pack(side="right", fill="y")
        self.listing.configure(yscrollcommand=scroll.set)
        self.listing.pack(side="left", fill="both", expand=True)
        self.listing.bind("<<TreeviewSelect>>", self._show_reason)
        details = tk.Frame(body, bg=p["bg"])
        details.pack(fill="x")
        self.source_btn = Button(details, p, "打开对应官网", "default", self.open_source, parent_bg=p["bg"])
        self.source_btn.pack(side="right")
        self.reason = tk.Label(details, font=FONT_BODY, bg=p["bg"], fg=p["text"], anchor="w",
                               justify="left", wraplength=520)
        self.reason.pack(side="left", fill="x", expand=True)
        footer = tk.Frame(body, bg=p["bg"])
        footer.pack(fill="x", pady=(12, 0))
        tk.Label(footer, textvariable=self.reminder_status, font=FONT_CAPTION, fg=p["muted"],
                 bg=p["bg"]).pack(side="left")
        Button(footer, p, "每日提醒设置", "ghost", self._edit_reminder,
               parent_bg=p["bg"]).pack(side="right")

    def _state_path(self, key: str) -> Path:
        path = self.data_dir / "states" / "by-profile" / f"{key}.json"
        if path.is_file() or key != profile_key(self.profile):
            return path
        standard = (self.data_dir / "profiles" / self.profile.name).resolve()
        default = (self.data_dir / "browser-profile").resolve()
        matches = {p for p in self.profiles.values() if p.name.casefold() == self.profile.name.casefold()}
        legacy = self.data_dir / "states" / (self.profile.name + ".json")
        if self.profile in {default, standard} and matches == {self.profile} and legacy.is_file():
            return legacy
        if self.profile == default and (self.data_dir / "state.json").is_file():
            return self.data_dir / "state.json"
        return path

    def _select_profile(self, _event=None) -> None:
        label = self.bindings.active_label(self.profile)
        self.view_key = self.bindings.active_key(self.profile) if label else None
        self.store = DailyState(path=self._state_path(self.view_key)) if self.view_key else None
        self.account_text.config(text=f"上次选择的账号记录：{label} · 刷新可核验当前身份" if label else "请刷新以核验登录账号")
        self._render()

    def _clear_view(self, message: str) -> None:
        self.view_key, self.store = None, None
        self.account_text.configure(text=message)
        self._render()

    def _choose_account(self, directory: Path, prompt: AccountChoice) -> str | None:
        identity = prompt.identity
        source = identity.email or identity.display_name or "官网未提供账号标识"
        body = f"档案：{directory.name}\n当前登录：{source}"
        if prompt.fixed:
            yes = messagebox.askokcancel("切换账号记录", f"{body}\n切换到「{prompt.suggested}」？", parent=self.root)
            return prompt.suggested if yes else None
        if prompt.labels:
            body += "\n已有记录：" + "、".join(prompt.labels)
        if LEGACY_LABEL in prompt.labels:
            body += "\n确认旧记录属于此账号时，可选择「原档案记录」。"
        body += "\n输入已有记录名称，或为当前账号命名新记录。"
        return simpledialog.askstring("确认账号记录", body, initialvalue=prompt.suggested, parent=self.root)

    def refresh(self, *, manual: bool = False) -> None:
        profile = self.profile
        self._start_job("choose" if manual else "read", lambda: read_today(profile, stop_event=self.cancel))

    def _start_job(self, kind, work) -> None:
        if self.busy or self.closed:
            return
        profile = self.profile
        self.busy = True
        self._clear_view("正在打开浏览器…" if kind == "open" else "正在读取官网进度…")
        for button in (self.refresh_btn, self.web_btn, self.bing_btn, self.choose_btn):
            button.set_enabled(False)
        self.profile_combo.configure(state="disabled")

        def worker():
            try:
                self.results.put((profile, kind, work(), None))
            except Exception as exc:
                self.results.put((profile, kind, None, exc))

        threading.Thread(target=worker, name="manual-browser-job").start()
        self.poll_timer = self.root.after(80, self._receive)

    def _receive(self) -> None:
        self.poll_timer = None
        try:
            profile, kind, result, error = self.results.get_nowait()
        except queue.Empty:
            self.poll_timer = self.root.after(80, self._receive)
            return
        self.busy = False
        if self.closed:
            self.root.destroy()
            return
        self.profile_combo.configure(state="readonly")
        for button in (self.refresh_btn, self.web_btn, self.bing_btn, self.choose_btn):
            button.set_enabled(True)
        if profile != self.profile:
            return
        if error:
            self._clear_view(str(error))
            return
        if kind == "open":
            self._clear_view("已打开官网。返回后可刷新今日进度。")
            return
        identity, progress = result
        try:
            config = _preferences(self.data_dir / "config.json")
            legacy = profile_key(profile)
            tokens = config.get("profile_tokens") or {}
            old_names = config.get("profile_account_names") or {}
            if not isinstance(tokens, dict) or not isinstance(old_names, dict):
                raise ValueError("请检查配置文件中的档案记录设置")
            has_legacy = (self._state_path(legacy).is_file() or legacy in tokens
                          or legacy in old_names)
            key = self.bindings.resolve(profile, identity, self._choose_account,
                                        has_legacy, previous_name=self.names.get(profile, refresh=True),
                                        protected_keys=tokens, manual=kind == "choose")
        except (ValueError, OSError) as exc:
            self._clear_view(f"账号记录无法绑定：{exc}")
            return
        if not key:
            self._clear_view("账号尚未确认，可再次刷新")
            return
        self.view_key, self.store = key, DailyState(path=self._state_path(key))
        self.readings.setdefault(key, OverviewReading()).update(progress)
        if progress.points is not None:
            self.balances[key] = (progress.points, progress.balance_checked_at)
        for listing in (progress.daily, progress.earn):
            self.store.reconcile_completed(listing.tasks, listing.checked_at)
        who = identity.display_name or identity.email or "已手动核对"
        if identity.display_name:
            try:
                self.names.set(profile, identity.display_name)
            except (OSError, ValueError):
                pass
        self._refresh_profile_labels()
        self.account_text.config(text=f"最近核验：{who} · 本地记录：{self.bindings.active_label(profile)}")
        self._render()

    def _render(self) -> None:
        reading = self.readings.get(self.view_key) or OverviewReading()
        self.sources.configure(text=reading.description())
        balance = self.balances.get(self.view_key)
        if self.store and self.store.last_run and self.store.last_run.final_points is not None:
            run = self.store.last_run
            if balance is None or run.finished_at > balance[1]:
                balance = run.final_points, run.finished_at
        self.balance_tile.value.set(f"{balance[0]:,}" if balance else "—")
        self.balance_tile.note.set(observation_time(balance[1]) if balance else "官网余额")
        self.search_tile.value.set(str(self.store.searches_done()) if self.store else "—")
        self.pending_tile.value.set(str(self.store.task_breakdown()[2]) if self.store else "—")
        rows = reading.rows(self.store.task_records() if self.store else [])
        self.rows = {row.key: row for row in rows}
        self.listing.delete(*self.listing.get_children())
        for row in rows:
            self.listing.insert("", "end", iid=row.key, values=(row.title, row.status, observation_time(row.checked_at)))
        if rows:
            self.listing.selection_set(rows[0].key)
        self._show_reason()

    def _show_reason(self, _event=None) -> None:
        selected = self.listing.selection()
        row = self.rows.get(selected[0]) if selected else None
        self.reason.config(text=row.reason if row else "当前没有可显示的任务明细")
        self.source_btn.set_enabled(row is not None)

    def open_dashboard(self) -> None:
        self._open(official_task_page("daily"))

    def open_source(self) -> None:
        selected = self.listing.selection()
        if selected and selected[0] in self.rows:
            self._open(official_task_page(self.rows[selected[0]].source))

    def _open(self, url: str) -> None:
        profile = self.profile
        self._start_job("open", lambda: open_official(profile, url))

    def _check_day(self) -> None:
        if self.today != quota_day():
            self.today = quota_day()
            self._render()
        self.day_timer = self.root.after(30_000, self._check_day)

    def _next_reminder(self, when: datetime | None) -> None:
        self.reminder_status.set(f"下次每日提醒 {when:%m-%d %H:%M}" if when else "每日提醒已关闭")

    def _apply_reminder(self) -> None:
        self.reminder.configure(self.schedule["schedule_enabled"], self.schedule["schedule_hour"],
                                self.schedule["schedule_minute"], self.schedule["schedule_jitter_minutes"])

    def _edit_reminder(self) -> None:
        if self.reminder_dialog and self.reminder_dialog.winfo_exists():
            self.reminder_dialog.lift()
            return
        win = self.reminder_dialog = tk.Toplevel(self.root)
        win.title("每日提醒设置")
        win.transient(self.root)
        content = ttk.Frame(win, padding=18)
        content.pack()
        enabled = tk.BooleanVar(win, value=self.schedule["schedule_enabled"])
        clock = tk.StringVar(win, value=f'{self.schedule["schedule_hour"]:02d}:{self.schedule["schedule_minute"]:02d}')
        ttk.Checkbutton(content, text="应用打开时每日提醒", variable=enabled).pack(anchor="w")
        ttk.Label(content, text="本地时间（24 小时制）").pack(anchor="w", pady=(12, 4))
        ttk.Entry(content, textvariable=clock, width=12).pack(anchor="w")

        def save():
            try:
                hour, minute = (int(n) for n in clock.get().strip().split(":"))
                datetime(2000, 1, 1, hour, minute)
                settings = dict(schedule_enabled=enabled.get(), schedule_hour=hour, schedule_minute=minute,
                                schedule_jitter_minutes=0)
                _save_reminder(self.data_dir / "manual-settings.json", settings)
            except ValueError:
                messagebox.showerror("提醒时间无效", "请输入 00:00–23:59 之间的时间。", parent=win)
                return
            except OSError as exc:
                messagebox.showerror("提醒设置未保存", str(exc), parent=win)
                return
            self.schedule = settings
            self._apply_reminder()
            win.destroy()
        ttk.Button(content, text="保存提醒", command=save).pack(anchor="e", pady=(12, 0))

    def show_reminder(self) -> None:
        if self.closed or self.reminder_open:
            return
        self.root.deiconify()
        self.root.lift()
        self.reminder_open = True
        try:
            messagebox.showinfo("每日提醒", "已到提醒时间。你可以刷新今日进度，或前往官网手动处理。", parent=self.root)
        finally:
            self.reminder_open = False

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.cancel.set()
        self.reminder.configure(False, 0, 0, 0)
        self.root.after_cancel(self.day_timer)
        if self.busy:
            self.account_text.config(text="正在关闭浏览器读取会话…")
        else:
            self.root.destroy()
