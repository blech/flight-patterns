"""Look of the themed renders: t100.husk.org colours, altitude scales, the B612 Mono font (needs numpy)."""
from __future__ import annotations

from pathlib import Path

import numpy as np

FONT = Path(__file__).resolve().parent.parent / "fonts" / "B612Mono-Regular.ttf"


def _rgb(h: str) -> tuple[int, int, int]:
    return int(h[1:3], 16), int(h[3:5], 16), int(h[5:7], 16)


# t100's --bg, --fg (ink), --muted and --line, light and dark
THEMES = {
    "light": {"bg": _rgb("#ffffff"), "ink": _rgb("#09090b"), "muted": _rgb("#71717a"), "line": _rgb("#d3d3d3"),
              "scale": "orange_blue"},
    "dark": {"bg": _rgb("#09090b"), "ink": _rgb("#fafafa"), "muted": _rgb("#a1a1aa"), "line": _rgb("#343436"),
             "scale": "fr24"},
}

# (altitude ft, colour). FR24's published 33-swatch legend, in order, with near-duplicate greens dropped and the
# rest re-spread so the busiest holding band (5,000-15,000 ft) gets a swatch every 1,000-1,500 ft; blue above,
# purple at cruise as on FR24.
SCALES = {
    "fr24": [(0, "#ffffff"), (500, "#fae176"), (1500, "#fbeb4e"), (2500, "#f3ff53"), (3500, "#d6fe51"),
             (5000, "#82fb4d"), (6000, "#75fb83"), (7000, "#75fba5"), (8000, "#75fbd4"), (9000, "#6be7fc"),
             (10500, "#56bdf9"), (12000, "#4ba5f8"), (13500, "#4294f7"), (15000, "#3376f6"), (17000, "#2253f5"),
             (19000, "#102ff5"), (21000, "#0000f5"), (24000, "#2002f5"), (27000, "#4708f5"), (30000, "#6e12f5"),
             (33000, "#891af5"), (36000, "#9f1ff6"), (39000, "#c62af6"), (42000, "#ea33dd")],
    # for white backgrounds: t100's orange accent, through magenta and purple, to deep blue
    "orange_blue": [(1000, "#e36d2a"), (6000, "#c2306b"), (12000, "#7a2a9a"), (20000, "#2c4fb5"),
                    (30000, "#0b2a6b")],
}


# render_still's --groups: (colour, strongest alpha) per group, drawn in this order (later on top). `usual` is
# faded so a diverted path reads against it; groups not named here take `other`.
GROUP_STYLE = {
    "light": {"usual": (_rgb("#3f7bd6"), 0.7), "arrivals": (_rgb("#e36d2a"), 0.9),
              "onward": (_rgb("#0f9488"), 0.95), "diverted": (_rgb("#d42a2a"), 1.0), "other": (_rgb("#7a2a9a"), 0.9)},
    "dark": {"usual": (_rgb("#7aa7ec"), 0.7), "arrivals": (_rgb("#fbbf24"), 0.9),
             "onward": (_rgb("#2dd4bf"), 0.95), "diverted": (_rgb("#ff5a5a"), 1.0), "other": (_rgb("#c084fc"), 0.9)},
}
GROUP_ORDER = ["usual", "other", "arrivals", "onward", "diverted"]


def group_style(theme: str, group: str) -> tuple[tuple[int, int, int], float]:
    styles = GROUP_STYLE[theme]
    return styles.get(group, styles["other"])


def alt_colours(alt_ft: np.ndarray, scale: str) -> np.ndarray:
    """RGB (N x 3 uint8) for altitudes in feet; unknown altitudes get the scale's middle colour."""
    stops = SCALES[scale]
    xs = np.array([a for a, _ in stops], dtype=float)
    cols = np.array([_rgb(c) for _, c in stops], dtype=float)
    a = np.asarray(alt_ft, dtype=float)
    a = np.where(np.isfinite(a), a, xs[len(xs) // 2])
    return np.stack([np.interp(a, xs, cols[:, k]) for k in range(3)], axis=-1).round().astype(np.uint8)


def legend_range(scale: str) -> tuple[float, float]:
    return (1000.0, 40000.0) if scale == "fr24" else (1000.0, 30000.0)


def over(base: np.ndarray, colour, alpha: np.ndarray) -> np.ndarray:
    """Paint colour (RGB, or an HxWx3 array) over base with per-pixel alpha (HxW, 0..1)."""
    a = np.clip(alpha, 0, 1)[..., None]
    return (base.astype(np.float32) * (1 - a) + np.asarray(colour, np.float32) * a).round().astype(np.uint8)


def density_alpha(count: np.ndarray, floor: float, top: float = 1.0) -> np.ndarray:
    """Alpha for a line-count image: 0 where nothing passed, from floor (one line) to top (the busiest pixel), log."""
    c = np.nan_to_num(count).astype(np.float64)
    m = c.max()
    if m <= 0:
        return np.zeros_like(c)
    a = floor + (top - floor) * np.log1p(c) / np.log1p(m)
    return np.where(c > 0, a, 0.0)
