# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = ["datashader>=0.16", "pandas", "pyarrow>=17", "pyproj", "pillow", "numpy", "orjson"]
# ///
"""Render a Koblin-style movie of moving flight trails.

Each frame shows, for every aircraft, the last --trail minutes of its track,
fading from bright at the aircraft's current position to dark at the tail.
All frames share one brightness scale, so busy and quiet hours are comparable.

Usage:
    # quick preview: two hours, small
    uv run scripts/render_movie.py parquet/2026-11-12-us -o renders/preview.mp4 \
        --start 2026-11-12T14:00 --end 2026-11-12T16:00 --width 960
    # one Eastern day, 03:00 to 03:00 (spans two UTC files, so pass both)
    uv run scripts/render_movie.py parquet/2026-11-12-us parquet/2026-11-13-us -o renders/2026-11-12-us.mp4 \
        --day 2026-11-12

    # zoomed on New York over a basemap; the clock shows the nearest airport's time zone
    uv run scripts/render_movie.py parquet/2026-11-12-us -o renders/nyc.mp4 --bbox=-75.2,39.8,-72.4,41.6 \
        --start 2026-11-12T16:00 --end 2026-11-12T18:00 --basemap land,states,runways --width 960

Frames are piped straight into ffmpeg (must be on PATH).
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import datashader as ds
import numpy as np
import pandas as pd
import pyarrow.compute as pc
import pyarrow.dataset as pads
from PIL import Image, ImageDraw, ImageFont
from pyproj import Transformer

from basemap import AERO_PATH, RUNWAY_CACHE, draw as draw_basemap, draw_labels, draw_legend, parse_layers
from airports import airports_for_view
from style import FONT, THEMES, alt_colours, over as style_over
from flightgeo import VIEWS, after_hold_mask, extent_for, parse_aspect, exposure_scale, hold_mask, local_day_window, parse_time, view_and_tz, view_extent

# Koblin's trail style: dim green-grey tails rising to white heads.
PALETTES = {
    "koblin": ["#000000", "#0d1a14", "#2a4a3a", "#6f8f80", "#c8d8d0", "#ffffff"],
    "white": ["#000000", "#2a2a2a", "#808080", "#ffffff"],
    "blue": ["#000000", "#0b0b3a", "#22228a", "#4a4ad0", "#8f8fef", "#ffffff"],
    "amber": ["#000000", "#1a0d00", "#663300", "#cc6a00", "#ffb340", "#fff2cc"],
    "gold": ["#000000", "#1a1608", "#4d4419", "#998a3a", "#e6d58a", "#fffbe6"],
}
HOLD_PALETTE = "amber"  # aircraft while holding, with --holds
AFTER_PALETTE = "gold"  # from leaving a hold to landing, when the holds table has land_t
BASE_DIM = 0.6          # other traffic is dimmed to this, with --holds

AIRLINER_CATEGORIES = ["A3", "A4", "A5"]
FONT_CANDIDATES = [
    "/System/Library/Fonts/Helvetica.ttc",
    "/System/Library/Fonts/SFNS.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]


def make_lut(colors: list[str], n: int = 256) -> np.ndarray:
    rgb = np.array([[int(c[i : i + 2], 16) for i in (1, 3, 5)] for c in colors], dtype=np.float64)
    stops = np.linspace(0, 1, len(colors))
    x = np.linspace(0, 1, n)
    return np.stack([np.interp(x, stops, rgb[:, k]) for k in range(3)], axis=1).astype(np.uint8)


def load_area(view: dict):
    """Only load points near a --bbox (half its size around it); preset views load everything, as before."""
    if view in VIEWS.values():
        return None
    w, s, e, n = view["bbox"]
    mx, my = (e - w) / 2, (n - s) / 2
    return (w - mx, s - my, e + mx, n + my)


def load(paths: list[Path], categories, start, end, trail_s, area=None) -> pd.DataFrame:
    frames = []
    for i, p in enumerate(paths):
        filt = None
        exprs = []
        if categories:
            exprs.append(pc.field("category").isin(categories))
        # Load a trail's worth of history before the start so the first frame isn't empty.
        if start is not None:
            exprs.append(pc.field("t") >= start - trail_s)
        if end is not None:
            exprs.append(pc.field("t") <= end)
        if area is not None:
            w, so, e, n = area
            exprs.append((pc.field("lon") >= w) & (pc.field("lon") <= e) & (pc.field("lat") >= so)
                         & (pc.field("lat") <= n))
        for e in exprs:
            filt = e if filt is None else filt & e
        df = pads.dataset(str(p), format="parquet").to_table(
            columns=["leg_id", "icao", "t", "lon", "lat", "alt"], filter=filt).to_pandas()
        # leg_id is only unique within one converter output; keep days apart.
        df["leg_id"] += i << 44
        frames.append(df)
    return pd.concat(frames, ignore_index=True) if len(frames) > 1 else frames[0]


def load_font(size: int):
    for f in FONT_CANDIDATES:
        try:
            return ImageFont.truetype(f, size)
        except OSError:
            continue
    return ImageFont.load_default()


def frame_size(view: dict, width: int) -> tuple[int, int]:
    """Even pixel dimensions for the view at about this width (x264 needs even sizes)."""
    transformer = Transformer.from_crs("EPSG:4326", view["proj"], always_xy=True)
    x0, y0, x1, y1 = extent_for(view, transformer)
    width = width - width % 2
    height = int(round(width * (y1 - y0) / (x1 - x0)))
    return width, height - height % 2


def frames(paths: list[Path], view: dict, width: int, tz: ZoneInfo, categories, start, end, *, step: float = 60,
           trail_min: float = 15, fade: float = 2.0, exposure: float = 0.6, palette: str = "koblin",
           line_width: float = 0, labels: bool = True, highlights=(), log=lambda msg: None,
           basemap: list[str] | None = None, aero: Path = AERO_PATH, cache_dir: Path = RUNWAY_CACHE,
           holds: pd.DataFrame | None = None, theme: str | None = None, airports=None, airport_labels=None,
           legend: bool = True):
    """Yield the movie's frames as HxWx3 uint8 arrays (size from frame_size). `exposure` is used as given."""
    t0 = time.time()
    trail_s = trail_min * 60
    df = load(paths, categories, start, end, trail_s, load_area(view))
    if df.empty:
        raise ValueError("no points match the filters")
    if start is None:
        start = float(df["t"].min())
    data_end = float(df["t"].max())
    if end is None:
        end = data_end
    elif end > data_end + 600:
        log(f"warning: data ends at {datetime.fromtimestamp(data_end, tz):%d %b %H:%M %Z}, before the requested end; "
            "stopping there (pass the next day's Parquet for a full day)")
        end = data_end
    log(f"loaded {len(df):,} points ({time.time() - t0:.1f}s)")

    transformer = Transformer.from_crs("EPSG:4326", view["proj"], always_xy=True)
    x, y = transformer.transform(df["lon"].to_numpy(np.float64), df["lat"].to_numpy(np.float64))
    leg = df["leg_id"].to_numpy()
    t = df["t"].to_numpy()
    alt = df["alt"].to_numpy(np.float64, na_value=np.nan)
    if np.isfinite(alt).any():
        alt = np.where(np.isfinite(alt), alt, np.nanmedian(alt))

    # Aircraft ids as small integers, for the "N planes" counter.
    ac = pd.factorize(df["icao"])[0].astype(np.int32)
    # points flown while holding, drawn in amber
    held = hold_mask(df["icao"].to_numpy(), t, holds) if holds is not None else None
    after = after_hold_mask(df["icao"].to_numpy(), t, holds) if holds is not None else None

    # Global time order so each frame's window is a contiguous slice.
    order = np.argsort(t, kind="stable")
    t, x, y, leg, ac, alt = t[order], np.asarray(x)[order], np.asarray(y)[order], leg[order], ac[order], alt[order]
    if held is not None:
        held, after = held[order], after[order]
    del df, order
    log(f"prepared ({time.time() - t0:.1f}s)")

    x0, y0, x1, y1 = extent_for(view, transformer)
    width, height = frame_size(view, width)
    canvas = ds.Canvas(plot_width=width, plot_height=height, x_range=(x0, x1), y_range=(y0, y1))
    lut = make_lut(PALETTES[palette])
    hold_lut = make_lut(PALETTES[HOLD_PALETTE])
    after_lut = make_lut(PALETTES[AFTER_PALETTE])

    font = load_font(max(12, width // 80))
    margin = width // 40

    times = np.arange(start, end + 1e-9, step)
    log(f"{len(times)} frames, {width}x{height}")

    th = THEMES[theme] if theme else None
    empty = np.full((height, width, 3), th["bg"] if th else 0, dtype=np.uint8)
    if basemap:
        empty = draw_basemap(basemap, view["bbox"], transformer, (x0, y0, x1, y1), width, height, aero=aero,
                             cache_dir=cache_dir, theme=theme, airports=airports)
    if th:
        font = ImageFont.truetype(str(FONT), max(12, width // 80))
        label_size = max(12, width // 70)
    for T in times:
        lo, hi = np.searchsorted(t, [T - trail_s, T], side="right")
        if hi - lo >= 2:
            # Regroup the window by leg (stable keeps time order within each leg).
            sel = lo + np.argsort(leg[lo:hi], kind="stable")
            lg = leg[sel]
            brk = np.empty(len(sel), dtype=bool)
            brk[0] = False
            np.not_equal(lg[1:], lg[:-1], out=brk[1:])
            pos = np.arange(len(sel)) + np.cumsum(brk)
            n = len(sel) + int(brk.sum())
            xs = np.full(n, np.nan)
            ys = np.full(n, np.nan)
            ws = np.zeros(n)
            xs[pos] = x[sel]
            ys[pos] = y[sel]
            ws[pos] = (1.0 - (T - t[sel]) / trail_s) ** fade
            def tone(weights, table):
                agg = canvas.line(pd.DataFrame({"x": xs, "y": ys, "w": weights}), "x", "y", agg=ds.sum("w"),
                                  line_width=line_width)
                v = np.nan_to_num(agg.to_numpy()[::-1])  # datashader's y axis points up
                # Exposure tone map: additive light that saturates smoothly, same for every frame.
                v = 1.0 - np.exp(-v * exposure)
                return table[(v * 255).astype(np.uint8)]

            def grid(weights):
                agg = canvas.line(pd.DataFrame({"x": xs, "y": ys, "w": weights}), "x", "y", agg=ds.sum("w"),
                                  line_width=line_width)
                return np.nan_to_num(agg.to_numpy()[::-1])  # datashader's y axis points up

            if th:
                hw = np.zeros(n, dtype=bool)
                if held is not None:
                    hw[pos] = held[sel] | after[sel]
                rgb = style_over(empty, th["muted"], 0.85 * (1.0 - np.exp(-grid(np.where(hw, 0.0, ws)) * exposure)))
                if hw.any():
                    av = np.zeros(n)
                    av[pos] = alt[sel]
                    sw = grid(np.where(hw, ws, 0.0))
                    mean = grid(np.where(hw, ws * av, 0.0)) / np.where(sw > 0, sw, 1.0)
                    colours = alt_colours(mean.ravel(), th["scale"]).reshape(height, width, 3)
                    rgb = style_over(rgb, colours, 1.0 - np.exp(-sw * exposure * 3))
            elif held is None:
                rgb = tone(ws, lut)
            else:
                hw = np.zeros(n, dtype=bool)
                hw[pos] = held[sel]
                aw = np.zeros(n, dtype=bool)
                aw[pos] = after[sel]
                rgb = (tone(np.where(hw | aw, 0.0, ws), lut) * BASE_DIM).astype(np.uint8)
                if aw.any():
                    rgb = np.maximum(rgb, tone(np.where(aw, ws, 0.0), after_lut))
                if hw.any():
                    rgb = np.maximum(rgb, tone(np.where(hw, ws, 0.0), hold_lut))
            if basemap and not th:
                rgb = np.maximum(empty, rgb)
        else:
            rgb = empty.copy()

        if th and (airport_labels or (legend and holds is not None)):
            img = Image.fromarray(rgb)
            if airport_labels:
                draw_labels(img, airport_labels, transformer, (x0, y0, x1, y1), theme, label_size)
            if legend and holds is not None:
                draw_legend(img, th["scale"], theme, label_size)
            rgb = np.asarray(img)

        if labels:
            # Distinct aircraft reporting in the last 90s. Counting legs alive at instant T
            # undercounts at day-file boundaries, where every leg ends and restarts.
            a, b = np.searchsorted(t, [T - 90, T], side="right")
            planes = len(np.unique(ac[a:b]))
            local = datetime.fromtimestamp(T, tz)
            img = Image.fromarray(rgb)
            d = ImageDraw.Draw(img)
            text = th["muted"] if th else (200, 200, 200)
            halo = dict(stroke_width=2, stroke_fill=th["bg"]) if th else {}
            corner = (margin, margin) if th and legend and holds is not None else (margin, height - margin)
            d.text(corner, f"{planes:,} planes", font=font, fill=text, anchor="lt" if corner[1] == margin else "ls",
                   **halo)  # the legend, when shown, takes the bottom-left corner
            clock_color = (255, 85, 70) if any(a <= T <= b for a, b in highlights) else text
            d.text((width - margin, height - margin), local.strftime("%-d %b  %-H:%M %Z"), font=font,
                   fill=clock_color, anchor="rs", **halo)
            rgb = np.asarray(img)
        yield rgb


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("parquet", type=Path, nargs="+")
    ap.add_argument("-o", "--out", type=Path, required=True, help="output .mp4")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--view", choices=sorted(VIEWS), help="preset area (default us)")
    g.add_argument("--bbox", help="frame this box instead, W,S,E,N in degrees (local equal-area projection); write --bbox=W,... "
                   "when W is negative")
    ap.add_argument("--theme", choices=["light", "dark"], help="the t100 look: grey traffic, holders coloured by "
                    "altitude (with --holds), runways and IATA codes for the top airports (default: the classic look)")
    ap.add_argument("--top-airports", type=int, default=100,
                    help="with --theme: runways and labels for this many of the region's busiest airports (default 100)")
    ap.add_argument("--aspect", help="frame a --bbox at this shape, e.g. 16:9 or 4:3 (default: the box's own)")
    ap.add_argument("--basemap", help="layers to draw underneath, comma list of land,states,runways")
    ap.add_argument("--aero", type=Path, default=AERO_PATH, help="runways source (airportcity aero.geojsonseq)")
    ap.add_argument("--t100-db", type=Path, help="t100.db, for --bbox time zones (default ../t100/t100.db)")
    ap.add_argument("--holds", type=Path, help="holds table (icao, t0, t1), e.g. analysis/holds_placed.parquet: "
                    "draw aircraft in amber while they hold")
    ap.add_argument("--day", help="local date (YYYY-MM-DD) to render, from --day-start to the same time next day; "
                    "pass the Parquet for this day and the next")
    ap.add_argument("--day-start", default="03:00", help="local start time for --day (default 03:00)")
    ap.add_argument("--start", help="UTC start, ISO format (default: start of data; ignored with --day)")
    ap.add_argument("--end", help="UTC end, ISO format (default: end of data; ignored with --day)")
    ap.add_argument("--width", type=int, default=1920, help="video width in pixels (default 1920)")
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--step", type=float, default=60, help="seconds of real time per frame (default 60)")
    ap.add_argument("--trail", type=float, default=15, help="trail length in minutes (default 15)")
    ap.add_argument("--fade", type=float, default=2.0, help="trail fade exponent; higher = shorter bright head (default 2)")
    ap.add_argument("--exposure", type=float, default=0.6,
                    help="brightness; higher saturates corridors sooner (default 0.6)")
    ap.add_argument("--categories", default=",".join(AIRLINER_CATEGORIES), help="comma list or 'all'")
    ap.add_argument("--palette", choices=sorted(PALETTES), default="koblin")
    ap.add_argument("--line-width", type=float, default=0, help=">0 for antialiased lines (slower)")
    ap.add_argument("--tz", help="time zone for the clock and --day (default: the view's, or for --bbox the "
                    "nearest airport's)")
    ap.add_argument("--no-labels", action="store_true", help="omit plane count and clock")
    ap.add_argument("--highlight", nargs=2, action="append", default=[], metavar=("START", "END"),
                    help="tint the clock red between two local times, e.g. "
                         "--highlight '2026-11-13 15:54' '2026-11-13 20:15' (repeatable)")
    ap.add_argument("--crf", type=int, default=18, help="x264 quality, lower = better (default 18)")
    opts = ap.parse_args()

    try:
        view, tz = view_and_tz(opts.view, opts.bbox, opts.tz, opts.t100_db)
        if opts.aspect:
            if not opts.bbox:
                raise ValueError("--aspect only applies with --bbox")
            view = dict(view, aspect=parse_aspect(opts.aspect))
        layers = parse_layers(opts.basemap)
    except ValueError as e:
        ap.error(str(e))
    categories = None if opts.categories == "all" else [c.strip() for c in opts.categories.split(",") if c.strip()]
    highlights = []
    for a, b in opts.highlight:
        ha, hb = (datetime.fromisoformat(v).replace(tzinfo=tz).timestamp() for v in (a, b))
        highlights.append((ha, hb))

    if len(opts.parquet) > 1 and not (opts.day or opts.start or opts.end):
        print(f"warning: {len(opts.parquet)} Parquet folders but no --day, --start or --end; rendering the whole "
              "span of all of them. For one local day, add e.g. --day YYYY-MM-DD", file=sys.stderr)
    if opts.day:
        start, end = local_day_window(opts.day, opts.day_start, tz)
    else:
        start, end = parse_time(opts.start), parse_time(opts.end)
    tops = airports_for_view(view, opts.top_airports) if opts.theme and opts.top_airports else None
    width, height = frame_size(view, opts.width)
    exposure = opts.exposure * exposure_scale(view, width, bool(opts.bbox))
    write_movie(frames(opts.parquet, view, opts.width, tz, categories, start, end, step=opts.step,
                       trail_min=opts.trail, fade=opts.fade, exposure=exposure, palette=opts.palette,
                       line_width=opts.line_width, labels=not opts.no_labels, highlights=highlights,
                       log=lambda m: print(m, file=sys.stderr), basemap=layers, aero=opts.aero,
                       holds=pd.read_parquet(opts.holds) if opts.holds else None, theme=opts.theme,
                       airports=tops, airport_labels=tops),
                width, height, opts.out, opts.fps, opts.crf)


def write_movie(frame_iter, width: int, height: int, out: Path, fps: int = 30, crf: int = 18) -> None:
    """Pipe frames into ffmpeg (libx264)."""
    t0 = time.time()
    out.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = subprocess.Popen(
        ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{width}x{height}",
         "-r", str(fps), "-i", "-", "-c:v", "libx264", "-preset", "slow", "-crf", str(crf),
         "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out)],
        stdin=subprocess.PIPE,
    )
    try:
        for i, rgb in enumerate(frame_iter):
            ffmpeg.stdin.write(np.ascontiguousarray(rgb).tobytes())
            if i % 30 == 0:
                print(f"\rframe {i + 1}  {time.time() - t0:.0f}s", end="", file=sys.stderr)
    except ValueError as e:
        ffmpeg.stdin.close()
        ffmpeg.wait()
        sys.exit(str(e))
    ffmpeg.stdin.close()
    rc = ffmpeg.wait()
    print(file=sys.stderr)
    if rc != 0:
        sys.exit(f"ffmpeg exited with {rc}")
    print(f"wrote {out}  ({time.time() - t0:.0f}s)", file=sys.stderr)


if __name__ == "__main__":
    main()
