# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = ["datashader>=0.16", "pandas", "pyarrow>=17", "pyproj", "pillow", "numpy"]
# ///
"""Render a Koblin-style still image of flight traces with datashader.

Usage:
    uv run scripts/render_still.py parquet/2026-11-12-us -o renders/2026-11-12-us.png
    # one Eastern day, 03:00 to 03:00 (spans two UTC files, so pass both)
    uv run scripts/render_still.py parquet/2026-11-12-us parquet/2026-11-13-us -o renders/2026-11-12-us.png --day 2026-11-12
    uv run scripts/render_still.py parquet/2026-11-13-us -o renders/13-evening.png --start 2026-11-13T20:00 --end 2026-11-14T00:00
    uv run scripts/render_still.py parquet/2026-11-12-us -o renders/all.png --categories all --width 8000

Every leg is drawn as a polyline; datashader counts how many lines cross each
pixel and the counts are tone-mapped onto a black -> blue -> white ramp.
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import datashader as ds
import datashader.transfer_functions as tf
import numpy as np
import pandas as pd
import pyarrow.compute as pc
import pyarrow.dataset as pads
from pyproj import Transformer

# view: (west, south, east, north) of the framed area; proj: target CRS.
VIEWS = {
    "us": {"bbox": (-127.0, 22.0, -64.0, 51.0), "proj": "EPSG:5070", "tz": "America/New_York"},  # CONUS Albers
    "europe": {"bbox": (-15.0, 34.0, 35.0, 64.0), "proj": "EPSG:3035", "tz": "Europe/London"},  # ETRS89 LAEA
    "world": {"bbox": (-180.0, -60.0, 180.0, 80.0), "proj": "EPSG:8857", "tz": "UTC"},  # Equal Earth
}

# Koblin-ish: faint blue lines, saturating to lavender and white at hubs/corridors.
PALETTES = {
    "koblin": ["#000000", "#0b0b3a", "#22228a", "#4a4ad0", "#8f8fef", "#d6d6ff", "#ffffff"],
    "white": ["#000000", "#303030", "#808080", "#d0d0d0", "#ffffff"],
    "amber": ["#000000", "#1a0d00", "#663300", "#cc6a00", "#ffb340", "#fff2cc"],
}

AIRLINER_CATEGORIES = ["A3", "A4", "A5"]


def parse_time(s: str | None) -> float | None:
    if s is None:
        return None
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def local_day_window(day: str, day_start: str, tz: ZoneInfo) -> tuple[float, float]:
    """One local day starting at day_start (e.g. 03:00), as UTC unix seconds.
    Built from local wall-clock times so it stays at the same hour across DST changes."""
    d = date.fromisoformat(day)
    h, m = (int(v) for v in day_start.split(":"))
    start = datetime.combine(d, dtime(h, m), tzinfo=tz)
    end = datetime.combine(d + timedelta(days=1), dtime(h, m), tzinfo=tz)
    return start.timestamp(), end.timestamp()


def load_points(path: Path, categories: list[str] | None, start: float | None, end: float | None) -> pd.DataFrame:
    dataset = pads.dataset(str(path), format="parquet")
    filt = None

    def add(expr):
        nonlocal filt
        filt = expr if filt is None else filt & expr

    if categories:
        add(pc.field("category").isin(categories))
    if start is not None:
        add(pc.field("t") >= start)
    if end is not None:
        add(pc.field("t") < end)
    table = dataset.to_table(columns=["leg_id", "t", "lon", "lat"], filter=filt)
    df = table.to_pandas()
    # Part files are written leg by leg in time order, but don't rely on it.
    if not (df["leg_id"].is_monotonic_increasing):
        df = df.sort_values(["leg_id", "t"], kind="stable")
    return df


def with_breaks(x: np.ndarray, y: np.ndarray, leg: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Insert a NaN between legs so datashader draws them as separate lines."""
    new = np.empty(len(leg), dtype=bool)
    new[0] = False
    np.not_equal(leg[1:], leg[:-1], out=new[1:])
    shift = np.cumsum(new)
    n = len(x) + int(shift[-1])
    pos = np.arange(len(x)) + shift
    xo = np.full(n, np.nan)
    yo = np.full(n, np.nan)
    xo[pos] = x
    yo[pos] = y
    return xo, yo


def view_extent(bbox, transformer) -> tuple[float, float, float, float]:
    """Projected envelope of the bbox edges (densified, since edges curve)."""
    w, s, e, n = bbox
    k = 200
    lons = np.concatenate([np.linspace(w, e, k), np.full(k, e), np.linspace(e, w, k), np.full(k, w)])
    lats = np.concatenate([np.full(k, s), np.linspace(s, n, k), np.full(k, n), np.linspace(n, s, k)])
    xs, ys = transformer.transform(lons, lats)
    return float(np.min(xs)), float(np.min(ys)), float(np.max(xs)), float(np.max(ys))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("parquet", type=Path, nargs="+", help="Parquet directories from traces_to_parquet.py")
    ap.add_argument("-o", "--out", type=Path, required=True, help="output PNG")
    ap.add_argument("--view", choices=sorted(VIEWS), default="us")
    ap.add_argument("--width", type=int, default=3000, help="image width in pixels (default 3000)")
    ap.add_argument("--categories", default=",".join(AIRLINER_CATEGORIES),
                    help="comma-separated ADS-B categories, or 'all' (default A3,A4,A5)")
    ap.add_argument("--day", help="local date (YYYY-MM-DD), from --day-start to the same time next day; "
                    "pass the Parquet for this day and the next")
    ap.add_argument("--day-start", default="03:00", help="local start time for --day (default 03:00)")
    ap.add_argument("--start", help="UTC start time, ISO format (e.g. 2026-11-13T20:00); ignored with --day")
    ap.add_argument("--end", help="UTC end time, ISO format; ignored with --day")
    ap.add_argument("--palette", choices=sorted(PALETTES), default="koblin")
    ap.add_argument("--how", choices=["log", "eq_hist", "cbrt", "linear"], default="log",
                    help="tone mapping of line counts (default log; eq_hist is brighter and flatter)")
    ap.add_argument("--line-width", type=float, default=0,
                    help="0 = fast 1px lines; >0 = antialiased lines of that width (slower, smoother)")
    opts = ap.parse_args()

    categories = None if opts.categories == "all" else [c.strip() for c in opts.categories.split(",") if c.strip()]
    view = VIEWS[opts.view]
    t0 = time.time()

    if len(opts.parquet) > 1 and not (opts.day or opts.start or opts.end):
        print(f"warning: {len(opts.parquet)} Parquet folders but no --day, --start or --end; rendering the whole "
              "span of all of them. For one local day, add e.g. --day YYYY-MM-DD", file=sys.stderr)
    if opts.day:
        start, end = local_day_window(opts.day, opts.day_start, ZoneInfo(view["tz"]))
    else:
        start, end = parse_time(opts.start), parse_time(opts.end)
    frames = []
    for i, p in enumerate(opts.parquet):
        f = load_points(p, categories, start, end)
        f["leg_id"] += i << 44  # leg_id is only unique within one converter output
        frames.append(f)
    df = pd.concat(frames, ignore_index=True) if len(frames) > 1 else frames[0]
    if df.empty:
        sys.exit("no points match the filters")
    print(f"loaded {len(df):,} points, {df['leg_id'].nunique():,} legs  ({time.time() - t0:.1f}s)", file=sys.stderr)

    transformer = Transformer.from_crs("EPSG:4326", view["proj"], always_xy=True)
    x, y = transformer.transform(df["lon"].to_numpy(np.float64), df["lat"].to_numpy(np.float64))
    xb, yb = with_breaks(np.asarray(x), np.asarray(y), df["leg_id"].to_numpy())
    lines = pd.DataFrame({"x": xb, "y": yb})
    del df, x, y, xb, yb
    print(f"projected to {view['proj']}  ({time.time() - t0:.1f}s)", file=sys.stderr)

    x0, y0, x1, y1 = view_extent(view["bbox"], transformer)
    height = int(round(opts.width * (y1 - y0) / (x1 - x0)))
    canvas = ds.Canvas(plot_width=opts.width, plot_height=height, x_range=(x0, x1), y_range=(y0, y1))
    agg = canvas.line(lines, "x", "y", agg=ds.count(), line_width=opts.line_width)
    print(f"aggregated {opts.width}x{height}, max {int(agg.max())} lines/pixel  ({time.time() - t0:.1f}s)", file=sys.stderr)

    img = tf.shade(agg, cmap=PALETTES[opts.palette], how=opts.how)
    img = tf.set_background(img, "black")
    opts.out.parent.mkdir(parents=True, exist_ok=True)
    img.to_pil().convert("RGB").save(opts.out)
    print(f"wrote {opts.out}  ({time.time() - t0:.1f}s)", file=sys.stderr)


if __name__ == "__main__":
    main()
