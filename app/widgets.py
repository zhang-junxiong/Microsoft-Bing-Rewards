"""Small, composable desktop controls.

These are application-level styled parts, not imitations of a web component
library. Every control resolves its colours from a semantic palette and keeps
rest / hover / pressed / focus / selected / disabled states distinct.
"""
from __future__ import annotations

import os
import tkinter as tk
from tkinter import font as tkfont

from .theme import (
    FONT,
    FONT_BODY,
    FONT_BODY_BOLD,
    FONT_CAPTION,
    FONT_SECTION,
    FONT_STAT,
)


def rounded_rect(canvas: tk.Canvas, x1: float, y1: float, x2: float, y2: float,
                 radius: float, **kwargs):
    """Draw a rounded rectangle with one coherent silhouette."""
    r = max(0.0, min(radius, (x2 - x1) / 2, (y2 - y1) / 2))
    points = [
        x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
        x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1,
    ]
    return canvas.create_polygon(points, smooth=True, **kwargs)


class Badge(tk.Canvas):
    """A state pill: a dot plus text, so status is never colour-only."""

    VARIANTS = {
        "neutral": ("muted", "hover"),
        "info": ("primary", "primary_soft"),
        "success": ("success", "success_soft"),
        "warning": ("warning", "warning_soft"),
        "danger": ("danger", "danger_soft"),
    }

    def __init__(self, parent: tk.Widget, palette: dict, text: str = "就绪",
                 variant: str = "neutral", parent_bg: str | None = None) -> None:
        super().__init__(
            parent, height=28, width=10, bd=0, highlightthickness=0,
            bg=parent_bg or palette["surface"], takefocus=0, cursor="arrow",
        )
        self._palette = palette
        self._text = text
        self._variant = variant
        self._parent_bg = parent_bg or palette["surface"]
        self._measure = tkfont.Font(family=FONT, size=9)
        self.bind("<Configure>", lambda _: self._paint())
        self._paint()

    def set(self, text: str, variant: str = "neutral") -> None:
        if text == self._text and variant == self._variant:
            return
        self._text, self._variant = text, variant
        self._paint()

    def set_palette(self, palette: dict, parent_bg: str | None = None) -> None:
        self._palette = palette
        self._parent_bg = parent_bg or palette["surface"]
        self.configure(bg=self._parent_bg)
        self._paint()

    def _paint(self) -> None:
        width = self._measure.measure(self._text) + 36
        if int(self.cget("width")) != width:
            self.configure(width=width)
        self.delete("all")
        fg_key, bg_key = self.VARIANTS.get(self._variant, self.VARIANTS["neutral"])
        p = self._palette
        rounded_rect(self, 1, 2, width - 1, 26, 12, fill=p[bg_key], outline="")
        self.create_oval(10, 11, 16, 17, fill=p[fg_key], outline="")
        text_color = p["text"] if self._variant == "neutral" else p[fg_key]
        self.create_text(
            22, 14, text=self._text, anchor="w", font=FONT_CAPTION, fill=text_color
        )


class CheckToggle(tk.Canvas):
    """A checkbox whose state reads without ambiguity.

    The stock clam-theme ttk.Checkbutton draws an "x" for the *selected*
    state and a plain square for the unselected one. On Windows that reads as
    "off / error", the exact opposite of what it means. This control pairs a
    shape (filled box + white tick vs. empty box) with a word (开启 / 关闭),
    so the state never depends on a single glyph or on colour alone.
    """

    WIDTH = 82
    HEIGHT = 26

    def __init__(self, parent: tk.Widget, palette: dict, variable: tk.BooleanVar,
                 parent_bg: str | None = None, command=None) -> None:
        super().__init__(
            parent, width=self.WIDTH, height=self.HEIGHT, bd=0,
            highlightthickness=0, bg=parent_bg or palette["bg"],
            takefocus=1, cursor="hand2",
        )
        self._palette = palette
        self._parent_bg = parent_bg or palette["bg"]
        self._variable = variable
        self._command = command
        self._hovered = False
        self._focused = False
        self._trace = variable.trace_add("write", lambda *_: self._paint())
        self.bind("<ButtonRelease-1>", self._on_release)
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<FocusIn>", self._on_focus_in)
        self.bind("<FocusOut>", self._on_focus_out)
        self.bind("<space>", lambda _: self._toggle())
        self.bind("<Return>", lambda _: self._toggle())
        self.bind("<Destroy>", self._on_destroy)
        self._paint()

    def _on_destroy(self, _=None) -> None:
        try:
            self._variable.trace_remove("write", self._trace)
        except Exception:
            pass

    def _on_enter(self, _=None) -> None:
        self._hovered = True
        self._paint()

    def _on_leave(self, _=None) -> None:
        self._hovered = False
        self._paint()

    def _on_focus_in(self, _=None) -> None:
        self._focused = True
        self._paint()

    def _on_focus_out(self, _=None) -> None:
        self._focused = False
        self._paint()

    def _on_release(self, event) -> None:
        width, height = self.winfo_width(), self.winfo_height()
        if 0 <= event.x <= width and 0 <= event.y <= height:
            self._toggle()

    def _toggle(self) -> None:
        self.focus_set()
        self._variable.set(not bool(self._variable.get()))
        if self._command is not None:
            self._command()

    def set_palette(self, palette: dict, parent_bg: str | None = None) -> None:
        self._palette = palette
        self._parent_bg = parent_bg or palette["bg"]
        self.configure(bg=self._parent_bg)
        self._paint()

    def _paint(self) -> None:
        try:
            self.delete("all")
        except tk.TclError:
            return
        p = self._palette
        checked = bool(self._variable.get())

        if self._focused:
            rounded_rect(self, 0, 2, 22, 24, 6, outline=p["focus"], width=2)
        if checked:
            box_fill = p["primary_hover"] if self._hovered else p["primary"]
            box_outline = box_fill
        else:
            box_fill = p["surface"]
            box_outline = p["primary"] if self._hovered else p["border_strong"]
        rounded_rect(self, 1, 3, 21, 23, 5, fill=box_fill, outline=box_outline, width=1)

        if checked:
            self.create_line(
                5, 13, 9, 17, 17, 8,
                fill=p["on_primary"], width=2, joinstyle="round",
            )
        self.create_text(
            28, 13, anchor="w", text="开启" if checked else "关闭",
            font=FONT_CAPTION,
            fill=p["primary"] if checked else p["muted"],
        )


class NavItem(tk.Canvas):
    """Persistent navigation row; selection is the row's own surface."""

    HEIGHT = 38

    def __init__(self, parent: tk.Widget, palette: dict, text: str,
                 command, parent_bg: str | None = None) -> None:
        super().__init__(
            parent, height=self.HEIGHT, width=170, bd=0, highlightthickness=0,
            bg=parent_bg or palette["sidebar"], takefocus=1, cursor="arrow",
        )
        self._palette = palette
        self._parent_bg = parent_bg or palette["sidebar"]
        self._text = text
        self._command = command
        self.selected = False
        self.hovered = False
        self.pressed = False
        self.focused = False
        self.bind("<Configure>", lambda _: self._paint())
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)
        self.bind("<FocusIn>", self._on_focus_in)
        self.bind("<FocusOut>", self._on_focus_out)
        self.bind("<Return>", lambda _: self._activate())
        self.bind("<space>", lambda _: self._activate())
        self._paint()

    def _activate(self) -> None:
        self.focus_set()
        self._command()

    def _on_enter(self, _=None) -> None:
        self.hovered = True
        self._paint()

    def _on_leave(self, _=None) -> None:
        self.hovered = False
        self.pressed = False
        self._paint()

    def _on_press(self, _=None) -> None:
        self.pressed = True
        self._paint()

    def _on_release(self, event=None) -> None:
        was_pressed = self.pressed
        self.pressed = False
        self._paint()
        if was_pressed and event is not None:
            width, height = self.winfo_width(), self.winfo_height()
            if 0 <= event.x <= width and 0 <= event.y <= height:
                self._activate()

    def _on_focus_in(self, _=None) -> None:
        self.focused = True
        self._paint()

    def _on_focus_out(self, _=None) -> None:
        self.focused = False
        self._paint()

    def set_selected(self, selected: bool) -> None:
        self.selected = selected
        self._paint()

    def set_palette(self, palette: dict, parent_bg: str | None = None) -> None:
        self._palette = palette
        self._parent_bg = parent_bg or palette["sidebar"]
        self.configure(bg=self._parent_bg)
        self._paint()

    def _paint(self) -> None:
        width = max(self.winfo_width(), 120)
        height = max(self.winfo_height(), self.HEIGHT)
        self.delete("all")
        p = self._palette
        if self.selected:
            fill = p["selection"]
        elif self.pressed or self.hovered:
            fill = p["hover"]
        else:
            fill = self._parent_bg
        rounded_rect(self, 2, 1, width - 2, height - 1, 9, fill=fill, outline="")
        if self.focused:
            rounded_rect(
                self, 3, 2, width - 3, height - 2, 8,
                fill="", outline=p["focus"], width=2,
            )
        self.create_text(
            16, height / 2, text=self._text, anchor="w",
            font=FONT_BODY_BOLD if self.selected else FONT_BODY,
            fill=p["primary"] if self.selected else p["text"],
        )


class Button(tk.Button):
    """Application command button. One primary per decision area."""

    def __init__(self, parent: tk.Widget, palette: dict, text: str,
                 variant: str = "default", command=None,
                 parent_bg: str | None = None, width: int | None = None) -> None:
        super().__init__(
            parent, text=text, command=command, relief="flat", bd=0,
            cursor="arrow", takefocus=1, highlightthickness=1,
            font=FONT_BODY_BOLD if variant == "primary" else FONT_BODY,
            padx=14, pady=6,
        )
        self._palette = palette
        self._variant = variant
        self._parent_bg = parent_bg or palette["surface"]
        self._hovered = False
        self._pressed = False
        self._enabled = True
        if width:
            self.configure(width=width)
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)
        self._paint()

    def _colors(self) -> tuple[str, str, str, str]:
        p = self._palette
        if self._variant == "primary":
            return p["primary"], p["on_primary"], p["primary_hover"], p["primary_pressed"]
        if self._variant == "ghost":
            return self._parent_bg, p["muted"], p["hover"], p["selection"]
        if self._variant == "danger":
            return self._parent_bg, p["danger"], p["danger_soft"], p["danger_soft"]
        return p["surface"], p["text"], p["hover"], p["selection"]

    def _paint(self) -> None:
        p = self._palette
        bg, fg, hover, pressed = self._colors()
        if not self._enabled:
            self.configure(
                state="disabled", bg=p["surface_alt"], fg=p["muted"],
                disabledforeground=p["muted"],
                highlightbackground=p["border"], highlightcolor=p["border"],
                activebackground=p["surface_alt"], activeforeground=p["muted"],
            )
            return
        if self._pressed:
            bg = pressed
        elif self._hovered:
            bg = hover
        border = p["border"] if self._variant in ("default", "danger") else self._parent_bg
        self.configure(
            state="normal", bg=bg, fg=fg, disabledforeground=p["muted"],
            highlightbackground=border, highlightcolor=p["focus"],
            activebackground=hover, activeforeground=fg,
        )

    def _on_enter(self, _=None) -> None:
        self._hovered = True
        self._paint()

    def _on_leave(self, _=None) -> None:
        self._hovered = False
        self._pressed = False
        self._paint()

    def _on_press(self, _=None) -> None:
        self._pressed = True
        self._paint()

    def _on_release(self, _=None) -> None:
        self._pressed = False
        self._paint()

    def set_enabled(self, enabled: bool) -> None:
        if self._enabled == enabled:
            return
        self._enabled = enabled
        self._paint()

    def set_palette(self, palette: dict, parent_bg: str | None = None) -> None:
        self._palette = palette
        self._parent_bg = parent_bg or palette["surface"]
        self.configure(font=FONT_BODY_BOLD if self._variant == "primary" else FONT_BODY)
        self._paint()


class StatTile(tk.Frame):
    """A primary result: large value, short label, meaningful state."""

    def __init__(self, parent: tk.Widget, palette: dict, label: str,
                 value: str = "—", note: str = "") -> None:
        super().__init__(
            parent, bg=palette["surface"], bd=0,
            highlightbackground=palette["border"], highlightthickness=1,
        )
        self._palette = palette
        self.value = tk.StringVar(value=value)
        self.note = tk.StringVar(value=note)
        self.label_widget = tk.Label(
            self, text=label, font=FONT_CAPTION, bg=palette["surface"],
            fg=palette["muted"], anchor="w",
        )
        self.label_widget.pack(fill="x", padx=16, pady=(14, 0))
        self.value_widget = tk.Label(
            self, textvariable=self.value, font=FONT_STAT,
            bg=palette["surface"], fg=palette["text_strong"], anchor="w",
        )
        self.value_widget.pack(fill="x", padx=16, pady=(2, 0))
        self.note_widget = tk.Label(
            self, textvariable=self.note, font=FONT_CAPTION,
            bg=palette["surface"], fg=palette["muted"], anchor="w",
        )
        self.note_widget.pack(fill="x", padx=16, pady=(2, 14))

    def set_palette(self, palette: dict) -> None:
        self._palette = palette
        self.configure(bg=palette["surface"], highlightbackground=palette["border"])
        self.label_widget.configure(bg=palette["surface"], fg=palette["muted"])
        self.value_widget.configure(bg=palette["surface"], fg=palette["text_strong"])
        self.note_widget.configure(bg=palette["surface"], fg=palette["muted"])


class Tooltip:
    """Short explanation for an unfamiliar symbol, never for obvious actions."""

    def __init__(self, widget: tk.Widget, palette: dict, text: str) -> None:
        self.widget = widget
        self.palette = palette
        self.text = text
        self.job: str | None = None
        self.win: tk.Toplevel | None = None
        widget.bind("<Enter>", self._schedule)
        widget.bind("<Leave>", self._hide)
        widget.bind("<FocusIn>", self._schedule)
        widget.bind("<FocusOut>", self._hide)

    def _schedule(self, _=None) -> None:
        self._hide()
        self.job = self.widget.after(450, self._show)

    def _hide(self, _=None) -> None:
        if self.job:
            self.widget.after_cancel(self.job)
            self.job = None
        if self.win is not None:
            self.win.destroy()
            self.win = None

    def _show(self) -> None:
        p = self.palette
        win = tk.Toplevel(self.widget)
        win.wm_overrideredirect(True)
        win.configure(bg=p["border"])
        label = tk.Label(
            win, text=self.text, font=FONT_CAPTION, bg=p["surface"],
            fg=p["text"], justify="left", wraplength=260,
            padx=10, pady=6, anchor="w",
        )
        label.pack(padx=1, pady=1)
        x = self.widget.winfo_rootx() + 12
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
        win.wm_geometry(f"+{x}+{y}")
        self.win = win


def hairline(parent: tk.Widget, palette: dict, vertical: bool = False) -> tk.Frame:
    frame = tk.Frame(parent, bg=palette["border"], bd=0, highlightthickness=0)
    if vertical:
        frame.configure(width=1)
    else:
        frame.configure(height=1)
    return frame


def section(parent: tk.Widget, palette: dict, title: str,
            help_text: str = "") -> tk.Frame:
    """A settings group with a section title and help next to its fields."""
    outer = tk.Frame(parent, bg=parent.cget("bg"))
    tk.Label(
        outer, text=title, font=FONT_SECTION, bg=parent.cget("bg"),
        fg=palette["text_strong"], anchor="w",
    ).pack(anchor="w", pady=(0, 2))
    if help_text:
        tk.Label(
            outer, text=help_text, font=FONT_CAPTION, bg=parent.cget("bg"),
            fg=palette["muted"], anchor="w", justify="left", wraplength=560,
        ).pack(anchor="w", pady=(0, 10))
    body = tk.Frame(outer, bg=parent.cget("bg"))
    body.pack(fill="x")
    return body


def confirm(parent: tk.Widget, palette: dict, title: str, body: str,
            confirm_label: str, danger: bool = False) -> bool:
    """A compact, named decision. Escape dismisses and restores focus."""
    win = tk.Toplevel(parent)
    win.title(title)
    win.transient(parent.winfo_toplevel())
    win.resizable(False, False)
    win.configure(bg=palette["surface"])
    trigger = parent.focus_get()

    tk.Label(
        win, text=title, font=FONT_SECTION, bg=palette["surface"],
        fg=palette["text_strong"], anchor="w", justify="left",
    ).pack(anchor="w", padx=24, pady=(20, 8))
    tk.Label(
        win, text=body, font=FONT_BODY, bg=palette["surface"],
        fg=palette["muted"], anchor="w", justify="left", wraplength=380,
    ).pack(anchor="w", padx=24, pady=(0, 20))

    result = {"ok": False}
    actions = tk.Frame(win, bg=palette["surface"])
    actions.pack(fill="x", padx=24, pady=(0, 20))

    def close(ok: bool) -> None:
        result["ok"] = ok
        win.destroy()

    confirm_button = Button(
        actions, palette, confirm_label, variant="danger" if danger else "primary",
        command=lambda: close(True), parent_bg=palette["surface"],
    )
    confirm_button.pack(side="right", padx=(8, 0))
    cancel_button = Button(
        actions, palette, "取消", variant="default",
        command=lambda: close(False), parent_bg=palette["surface"],
    )
    cancel_button.pack(side="right")

    win.bind("<Escape>", lambda _: close(False))
    win.protocol("WM_DELETE_WINDOW", lambda: close(False))
    win.update_idletasks()
    width, height = win.winfo_width(), win.winfo_height()
    root = parent.winfo_toplevel()
    x = root.winfo_rootx() + (root.winfo_width() - width) // 2
    y = root.winfo_rooty() + (root.winfo_height() - height) // 3
    win.wm_geometry(f"+{max(x, 0)}+{max(y, 0)}")
    win.grab_set()
    cancel_button.focus_set()
    parent.wait_window(win)
    if trigger is not None:
        try:
            trigger.focus_set()
        except Exception:
            pass
    return result["ok"]


def info(parent: tk.Widget, palette: dict, title: str, body: str) -> None:
    """Pure acknowledgement: one OK button, no fake choice."""
    win = tk.Toplevel(parent)
    win.title(title)
    win.transient(parent.winfo_toplevel())
    win.resizable(False, False)
    win.configure(bg=palette["surface"])
    tk.Label(
        win, text=title, font=FONT_SECTION, bg=palette["surface"],
        fg=palette["text_strong"], anchor="w",
    ).pack(anchor="w", padx=24, pady=(20, 8))
    tk.Label(
        win, text=body, font=FONT_BODY, bg=palette["surface"],
        fg=palette["muted"], anchor="w", justify="left", wraplength=420,
    ).pack(anchor="w", padx=24, pady=(0, 20))
    Button(
        win, palette, "知道了", variant="primary", command=win.destroy,
        parent_bg=palette["surface"],
    ).pack(anchor="e", padx=24, pady=(0, 20))
    win.bind("<Escape>", lambda _: win.destroy())
    win.bind("<Return>", lambda _: win.destroy())
    win.protocol("WM_DELETE_WINDOW", win.destroy)
    win.update_idletasks()
    root = parent.winfo_toplevel()
    width, height = win.winfo_width(), win.winfo_height()
    win.wm_geometry(
        f"+{max(root.winfo_rootx() + (root.winfo_width() - width) // 2, 0)}"
        f"+{max(root.winfo_rooty() + (root.winfo_height() - height) // 3, 0)}"
    )
    win.grab_set()
    parent.wait_window(win)


def open_path(path: str) -> None:
    """Open a local folder in Explorer (an in-app command, not a link)."""
    try:
        os.startfile(path)  # type: ignore[attr-defined]
    except Exception:
        pass
