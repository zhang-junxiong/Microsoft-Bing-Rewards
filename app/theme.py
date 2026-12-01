"""Design tokens for the desktop UI.

Raw colour values live only here (in the theme layer), per the GPUI Kit
Design Guides. Everything the UI paints resolves a semantic role from a
palette, so light / dark / custom values stay consistent.
"""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

FONT = "Microsoft YaHei UI"
FONT_NUM = "Segoe UI"
MONO = "Consolas"

# A small, repeated scale: 2, 4, 8, 12, 16, 24, 32.
S1, S2, S3, S4, S5, S6, S7 = 2, 4, 8, 12, 16, 24, 32
SPACE_XS, SPACE_SM, SPACE_MD, SPACE_LG, SPACE_XL = S1, S3, S4, S5, S6
SPACE_XL2 = S7

# Typography stays near 10 / 11 / 12 / 14 / 18 / 26.
FONT_CAPTION = (FONT, 9)
FONT_BODY = (FONT, 10)
FONT_BODY_BOLD = (FONT, 10, "bold")
FONT_LABEL = (FONT, 10)
FONT_SECTION = (FONT, 12, "bold")
FONT_TITLE = (FONT, 17, "bold")
FONT_STAT = (FONT_NUM, 25, "bold")
FONT_STAT_SMALL = (FONT_NUM, 14, "bold")
FONT_MONO = (MONO, 9)

LIGHT: dict[str, str] = {
    "bg": "#F6F8FB",
    "surface": "#FFFFFF",
    "surface_alt": "#F8FAFC",
    "sidebar": "#FFFFFF",
    "text": "#1F2328",
    "text_strong": "#111418",
    "muted": "#6B7280",
    "border": "#E3E8EF",
    "border_strong": "#CBD5E1",
    "primary": "#2F6FED",
    "primary_hover": "#2559C7",
    "primary_pressed": "#1E4AA8",
    "on_primary": "#FFFFFF",
    "primary_soft": "#E9F0FE",
    "success": "#16794A",
    "success_soft": "#E6F6EC",
    "warning": "#9A6700",
    "warning_soft": "#FFF4D6",
    "danger": "#C9383B",
    "danger_soft": "#FDECEC",
    "hover": "#F1F4F8",
    "selection": "#E9F0FE",
    "focus": "#2F6FED",
}

DARK: dict[str, str] = {
    "bg": "#131720",
    "surface": "#1B2130",
    "surface_alt": "#171C28",
    "sidebar": "#171C28",
    "text": "#E6EAF2",
    "text_strong": "#FFFFFF",
    "muted": "#98A2B6",
    "border": "#2A3342",
    "border_strong": "#3A465A",
    "primary": "#5B8CFF",
    "primary_hover": "#76A0FF",
    "primary_pressed": "#3F6FE0",
    "on_primary": "#0B1220",
    "primary_soft": "#1E2C4A",
    "success": "#4ADE80",
    "success_soft": "#143527",
    "warning": "#F2C94C",
    "warning_soft": "#3A3116",
    "danger": "#FF8080",
    "danger_soft": "#3A1F24",
    "hover": "#222B3B",
    "selection": "#24365C",
    "focus": "#7AA5FF",
}

PALETTES = {"light": LIGHT, "dark": DARK}


def system_mode() -> str:
    """Follow the Windows app light/dark setting when available."""
    try:
        import winreg

        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        )
        value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
        return "light" if value else "dark"
    except Exception:
        return "light"


def resolve_mode(mode: str) -> str:
    if mode in PALETTES:
        return mode
    return system_mode()


def palette_for(mode: str) -> dict[str, str]:
    return PALETTES[resolve_mode(mode)]


def apply_theme(root: tk.Tk, palette: dict[str, str]) -> ttk.Style:
    """Apply semantic tokens to ttk styles for the current palette."""
    root.configure(bg=palette["bg"])
    style = ttk.Style()
    style.theme_use("clam")
    style.configure(
        ".",
        font=FONT_BODY,
        background=palette["bg"],
        foreground=palette["text"],
        fieldbackground=palette["surface"],
        bordercolor=palette["border"],
        insertcolor=palette["text"],
        focuscolor=palette["focus"],
    )
    style.configure("App.TFrame", background=palette["bg"])
    style.configure("Surface.TFrame", background=palette["surface"])
    style.configure("Sidebar.TFrame", background=palette["sidebar"])
    style.configure(
        "TEntry",
        fieldbackground=palette["surface"],
        foreground=palette["text"],
        bordercolor=palette["border"],
        lightcolor=palette["border"],
        darkcolor=palette["border"],
        insertcolor=palette["text"],
        padding=6,
    )
    style.map(
        "TEntry",
        fieldbackground=[("disabled", palette["surface_alt"])],
        foreground=[("disabled", palette["muted"])],
        bordercolor=[("focus", palette["focus"])],
    )
    style.configure(
        "TCombobox",
        fieldbackground=palette["surface"],
        foreground=palette["text"],
        background=palette["surface"],
        bordercolor=palette["border"],
        arrowcolor=palette["muted"],
        lightcolor=palette["border"],
        darkcolor=palette["border"],
        padding=5,
    )
    style.map(
        "TCombobox",
        fieldbackground=[("disabled", palette["surface_alt"])],
        foreground=[("disabled", palette["muted"])],
    )
    style.configure(
        "TCheckbutton",
        background=palette["surface"],
        foreground=palette["text"],
        focuscolor=palette["surface"],
        indicatorcolor=palette["surface"],
        indicatorbackground=palette["surface"],
        bordercolor=palette["border_strong"],
        padding=4,
    )
    style.map(
        "TCheckbutton",
        background=[("active", palette["surface"])],
        foreground=[("disabled", palette["muted"])],
        indicatorcolor=[("selected", palette["primary"]), ("active", palette["surface"])],
    )
    style.configure(
        "Horizontal.TProgressbar",
        background=palette["primary"],
        troughcolor=palette["border"],
        bordercolor=palette["border"],
        lightcolor=palette["primary"],
        darkcolor=palette["primary"],
        thickness=8,
    )
    style.configure(
        "Vertical.TScrollbar",
        background=palette["border_strong"],
        troughcolor=palette["bg"],
        bordercolor=palette["bg"],
        arrowcolor=palette["muted"],
        lightcolor=palette["border_strong"],
        darkcolor=palette["border_strong"],
    )
    return style


# Backwards-compatible aliases for any module still importing these names.
COLORS = LIGHT
