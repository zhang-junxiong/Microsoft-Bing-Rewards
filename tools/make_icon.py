"""Generate the app icon set.

Design notes (GPUI Kit Design Guides): one focal point, restrained accent,
geometric shapes that stay legible at 16px, no text baked into the raster.
Colours come from the app's theme tokens (primary / gold accent).
"""
from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
ASSETS.mkdir(parents=True, exist_ok=True)

S = 1024  # 4x supersampling for clean edges
PRIMARY_TOP = (59, 123, 240)
PRIMARY_BOTTOM = (29, 72, 191)
WHITE = (255, 255, 255, 255)
GOLD = (255, 199, 77, 255)


def star(cx: float, cy: float, outer: float, inner: float) -> list[tuple[float, float]]:
    points = []
    for index in range(10):
        angle = math.radians(-90 + index * 36)
        radius = outer if index % 2 == 0 else inner
        points.append((cx + radius * math.cos(angle), cy + radius * math.sin(angle)))
    return points


def render(with_dot: bool = True) -> Image.Image:
    base = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    gradient = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    gd = ImageDraw.Draw(gradient)
    for y in range(S):
        t = y / (S - 1)
        color = tuple(
            round(PRIMARY_TOP[i] * (1 - t) + PRIMARY_BOTTOM[i] * t) for i in range(3)
        )
        gd.line([(0, y), (S, y)], fill=color + (255,))

    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (0, 0, S - 1, S - 1), radius=round(S * 0.22), fill=255
    )
    base.paste(gradient, (0, 0), mask)

    draw = ImageDraw.Draw(base)
    # One clear focal point: a Rewards star, slightly above/left of centre.
    cx, cy = S * 0.465, S * 0.445
    draw.polygon(star(cx, cy, S * 0.295, S * 0.132), fill=WHITE)

    if with_dot:
        # A single earned-point accent, not a field of competing highlights.
        dx, dy, r = S * 0.775, S * 0.765, S * 0.078
        draw.ellipse(
            (dx - r - S * 0.011, dy - r - S * 0.011,
             dx + r + S * 0.011, dy + r + S * 0.011),
            fill=WHITE,
        )
        draw.ellipse((dx - r, dy - r, dx + r, dy + r), fill=GOLD)
    return base


def main() -> None:
    full = render(with_dot=True)
    small = render(with_dot=False)

    ico = ASSETS / "app.ico"
    sizes = [16, 20, 24, 32, 40, 48, 64, 128, 256]
    full.save(
        ico,
        format="ICO",
        sizes=[(n, n) for n in sizes],
        append_images=[small.resize((n, n), Image.LANCZOS) for n in (16, 20, 24, 32)],
    )

    full.resize((256, 256), Image.LANCZOS).save(ASSETS / "app.png")
    small.resize((64, 64), Image.LANCZOS).save(ASSETS / "tray.png")
    print("icon:", ico)
    print("png :", ASSETS / "app.png")
    print("tray:", ASSETS / "tray.png")


if __name__ == "__main__":
    main()
