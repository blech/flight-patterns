# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = ["datashader>=0.16", "pandas", "pyarrow>=17", "pyproj", "pillow", "numpy", "orjson"]
# ///
"""Render a Koblin-style still image of flight traces with datashader.

Usage:
    uv run scripts/render_still.py parquet/2026-11-12-us -o renders/2026-11-12-us.png
    # one Eastern day, 03:00 to 03:00 (spans two UTC files, so pass both)
    uv run scripts/render_still.py parquet/2026-11-12-us parquet/2026-11-13-us -o renders/2026-11-12-us.png --day 2026-11-12
    uv run scripts/render_still.py parquet/2026-11-13-us -o renders/13-evening.png --start 2026-11-13T20:00 --end 2026-11-14T00:00
    uv run scripts/render_still.py parquet/2026-11-12-us -o renders/all.png --categories all --width 8000
    # zoomed on New York over land, state lines and runways (clock/day time zone from the nearest airport)
    uv run scripts/render_still.py parquet/2026-11-12-us -o renders/nyc.png --bbox=-75.2,39.8,-72.4,41.6 \
        --start 2026-11-12T15:00 --end 2026-11-12T19:00 --basemap land,states,runways
    # highlight flights from flights.py: a route (both ways), arrivals, an airline (callsign prefix) or a type
    uv run scripts/render_still.py parquet/2026-11-1[23]-us -o renders/jfk-sfo.png --day 2026-11-12 \
        --flights analysis/flights.parquet --route JFK-SFO

Every leg is drawn as a polyline; datashader counts how many lines cross each
pixel and the counts are tone-mapped onto a black -> blue -> white ramp.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import datashader as ds
import datashader.transfer_functions as tf
import numpy as np
import pandas as pd
import pyarrow.compute as pc
import pyarrow.dataset as pads
from PIL import Image
from pyproj import Transformer

from basemap import AERO_PATH, RUNWAY_CACHE, draw as draw_basemap, draw_key, draw_labels, draw_legend, draw_title, parse_layers
from airports import airports_for_view
from flights import select_flights
from style import GROUP_ORDER, THEMES, alt_colours, density_alpha, group_style, over as style_over
from flightgeo import VIEWS, after_hold_mask, extent_for, parse_aspect, hold_mask, local_day_window, parse_time, view_and_tz, view_extent

# Koblin-ish: faint blue lines, saturating to lavender and white at hubs/corridors.
PALETTES = {
    "koblin": ["#000000", "#0b0b3a", "#22228a", "#4a4ad0", "#8f8fef", "#d6d6ff", "#ffffff"],
    "white": ["#000000", "#303030", "#808080", "#d0d0d0", "#ffffff"],
    "amber": ["#000000", "#1a0d00", "#663300", "#cc6a00", "#ffb340", "#fff2cc"],
    "gold": ["#000000", "#1a1608", "#4d4419", "#998a3a", "#e6d58a", "#fffbe6"],
}

AIRLINER_CATEGORIES = ["A3", "A4", "A5"]
# Holds and after-hold tracks start at mid-brightness: log shading puts a pixel crossed once at the first colour,
# and a single gold track to a runway must stay visible next to a busy stack.
HIGHLIGHT = {
    "amber": ["#995000", "#cc6a00", "#ffb340", "#fff2cc"],
    "gold": ["#8c7d34", "#b3a04a", "#e6d58a", "#fffbe6"],
}
HOLD_PALETTE = "amber"  # aircraft while holding, with --holds
AFTER_PALETTE = "gold"  # from leaving a hold to landing, when the holds table has land_t
BASE_DIM = 0.6          # other traffic is dimmed to this, with --holds
GROUP_LEG = 1 << 60     # leg ids of --groups spans start here, apart from every converter output's


def load_points(path: Path, categories: list[str] | None, start: float | None, end: float | None,
                area: tuple[float, float, float, float] | None = None, columns=("leg_id", "t", "lon", "lat"),
                icaos: list[str] | None = None) -> pd.DataFrame:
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
    if icaos is not None:
        add(pc.field("icao").isin(icaos))
    if area is not None:
        w, so, e, n = area
        add((pc.field("lon") >= w) & (pc.field("lon") <= e) & (pc.field("lat") >= so) & (pc.field("lat") <= n))
    table = dataset.to_table(columns=list(columns), filter=filt)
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


def load_area(view: dict, is_bbox: bool):
    """Only load points near a --bbox (half its size around it); preset views load everything, as before."""
    if not is_bbox:
        return None
    w, s, e, n = view["bbox"]
    mx, my = (e - w) / 2, (n - s) / 2
    return (w - mx, s - my, e + mx, n + my)


def select_spans(df: pd.DataFrame, spans: pd.DataFrame) -> pd.DataFrame:
    """Keep points of each span's aircraft inside [t0, t1]; each span becomes its own line (leg_id = span number)."""
    df = df.sort_values(["icao", "t"], kind="stable").reset_index(drop=True)
    icao = df["icao"].to_numpy()
    t = df["t"].to_numpy()
    keep, ids = [], []
    sp = spans.sort_values(["icao", "t0"]).reset_index(drop=True)
    lo_by = {k: v for k, v in zip(*np.unique(icao, return_index=True))}
    hi_by = {k: v for k, v in zip(*np.unique(icao[::-1], return_index=True))}
    for k, r in enumerate(sp.itertuples()):
        if r.icao not in lo_by:
            continue
        a, b = lo_by[r.icao], len(icao) - hi_by[r.icao]
        i = a + np.searchsorted(t[a:b], r.t0, side="left")
        j = a + np.searchsorted(t[a:b], r.t1, side="right")
        keep.append(np.arange(i, j))
        ids.append(np.full(j - i, k, dtype=np.int64))
    if not keep:
        return df.iloc[0:0]
    idx = np.concatenate(keep)
    out = df.iloc[idx].copy()
    out["leg_id"] = np.concatenate(ids)
    return out.sort_values(["leg_id", "t"], kind="stable").reset_index(drop=True)


def load(paths: list[Path], categories, start, end, area=None, spans: pd.DataFrame | None = None,
         with_icao: bool = False, with_alt: bool = False) -> pd.DataFrame:
    frames = []
    cols = ("leg_id", "icao", "t", "lon", "lat") if spans is not None or with_icao else ("leg_id", "t", "lon", "lat")
    if with_alt:
        cols = cols + ("alt",)
    for i, p in enumerate(paths):
        f = load_points(p, categories, start, end, area, cols,
                        None if spans is None else sorted(spans["icao"].unique()))
        f["leg_id"] += i << 44  # leg_id is only unique within one converter output
        frames.append(f)
    df = pd.concat(frames, ignore_index=True) if len(frames) > 1 else frames[0]
    return select_spans(df, spans) if spans is not None else df


def render(paths: list[Path], view: dict, width: int, categories, start, end, palette: str = "koblin",
           how: str = "log", line_width: float = 0, log=lambda msg: None, basemap: list[str] | None = None,
           spans: pd.DataFrame | None = None, aero: Path = AERO_PATH, cache_dir: Path = RUNWAY_CACHE,
           holds: pd.DataFrame | None = None, theme: str | None = None, airports=None, labels=None,
           legend: bool = True, groups: pd.DataFrame | None = None, title: str | None = None,
           group_width: float = 1.5, traffic: bool = True) -> np.ndarray:
    """Draw every leg in the window as a density image; returns an HxWx3 uint8 array.
    theme ("light"/"dark"): the t100 look instead: grey traffic on the theme background, aircraft that hold
    coloured by altitude from hold to landing, runways only near airports [(code, lat, lon)], IATA labels
    [(code, lat, lon)] and an altitude legend.
    basemap: layers drawn underneath; spans (icao, t0, t1): draw only those parts of those aircraft's tracks;
    holds (icao, t0, t1[, land_t]): draw aircraft in amber while they hold (and gold from then until land_t),
    everything else dimmed.
    groups (icao, t0, t1, group[, label]), with a theme: draw those spans of those aircraft in each group's colour
    (style.GROUP_STYLE: usual, arrivals, onward, diverted; others alike) over the grey traffic, with a key of the
    labels; spans are drawn whole even outside start..end (a usual route from the day before), in any category.
    title: drawn in the top-left corner, with a theme. traffic=False draws the groups alone, without other traffic."""
    t0 = time.time()
    if (groups is not None or title) and theme is None:
        raise ValueError("--groups and --title need --theme")
    if not traffic and groups is None:
        raise ValueError("--no-traffic needs --groups")
    is_bbox = view not in VIEWS.values()
    if traffic:
        df = load(paths, categories, start, end, load_area(view, is_bbox), spans, with_icao=holds is not None,
                  with_alt=theme is not None)
    else:
        df = pd.DataFrame({c: pd.Series(dtype=d) for c, d in
                           (("leg_id", "int64"), ("icao", object), ("t", "float64"), ("lon", "float32"),
                            ("lat", "float32"), ("alt", "float64"))})
    group = None
    if groups is not None and len(groups):
        gs = groups.sort_values(["icao", "t0"], kind="stable").reset_index(drop=True)  # select_spans' order
        g = load(paths, None, float(gs["t0"].min()), float(gs["t1"].max()), load_area(view, is_bbox), gs,
                 with_alt=True)
        group = np.r_[np.full(len(df), None, dtype=object), gs["group"].to_numpy(object)[g["leg_id"].to_numpy()]]
        g["leg_id"] = g["leg_id"] + GROUP_LEG
        df = pd.concat([df, g[df.columns.intersection(g.columns)]], ignore_index=True)
        if "label" in gs:
            groups = gs.drop_duplicates("group").set_index("group")["label"].to_dict()
        else:
            groups = {k: k for k in gs["group"].unique()}
    if df.empty:
        raise ValueError("no points match the filters")
    log(f"loaded {len(df):,} points, {df['leg_id'].nunique():,} legs  ({time.time() - t0:.1f}s)")

    transformer = Transformer.from_crs("EPSG:4326", view["proj"], always_xy=True)
    x, y = transformer.transform(df["lon"].to_numpy(np.float64), df["lat"].to_numpy(np.float64))
    x, y = np.asarray(x), np.asarray(y)
    leg = df["leg_id"].to_numpy()
    held = hold_mask(df["icao"].to_numpy(), df["t"].to_numpy(), holds) if holds is not None else None
    after = after_hold_mask(df["icao"].to_numpy(), df["t"].to_numpy(), holds) if holds is not None else None
    alt = df["alt"].to_numpy(np.float64, na_value=np.nan) if theme is not None else None
    del df
    log(f"projected to {view['proj']}  ({time.time() - t0:.1f}s)")

    x0, y0, x1, y1 = extent_for(view, transformer)
    height = int(round(width * (y1 - y0) / (x1 - x0)))
    canvas = ds.Canvas(plot_width=width, plot_height=height, x_range=(x0, x1), y_range=(y0, y1))

    if theme is not None:
        return _themed(theme, x, y, leg, alt, held, after, canvas, view, transformer, (x0, y0, x1, y1), width,
                       height, basemap, aero, cache_dir, airports, labels, legend, line_width, group,
                       groups if group is not None else None, title, group_width)

    def shade(sel, cmap):
        if sel is not None and not sel.any():
            return np.zeros((height, width, 3), dtype=np.uint8)
        xs, ys, lg = (x, y, leg) if sel is None else (x[sel], y[sel], runs[sel])
        xb, yb = with_breaks(xs, ys, lg)
        agg = canvas.line(pd.DataFrame({"x": xb, "y": yb}), "x", "y", agg=ds.count(), line_width=line_width)
        log(f"aggregated {width}x{height}, max {int(agg.max())} lines/pixel  ({time.time() - t0:.1f}s)")
        img = tf.set_background(tf.shade(agg, cmap=cmap, how=how), "black")
        return np.asarray(img.to_pil().convert("RGB"))

    if held is None:
        rgb = shade(None, PALETTES[palette])
    else:
        # a new line wherever the leg changes or the aircraft enters or leaves a hold or lands
        change = np.r_[False, (leg[1:] != leg[:-1]) | (held[1:] != held[:-1]) | (after[1:] != after[:-1])]
        runs = np.cumsum(change)
        base = (shade(~held & ~after, PALETTES[palette]) * BASE_DIM).astype(np.uint8)
        rgb = np.maximum(np.maximum(base, shade(after, HIGHLIGHT[AFTER_PALETTE])), shade(held, HIGHLIGHT[HOLD_PALETTE]))
    if basemap:
        base = draw_basemap(basemap, view["bbox"], transformer, (x0, y0, x1, y1), width, height, aero=aero,
                            cache_dir=cache_dir)
        rgb = np.maximum(base, rgb)
    return rgb


def _themed(theme, x, y, leg, alt, held, after, canvas, view, transformer, extent, width, height, basemap, aero,
            cache_dir, airports, labels, legend, line_width, group=None, group_labels=None, title=None,
            group_width=1.5) -> np.ndarray:
    th = THEMES[theme]
    holder = (held | after) if held is not None else np.zeros(len(x), dtype=bool)
    grouped = np.zeros(len(x), dtype=bool) if group is None else np.array([g is not None for g in group])
    runs = np.cumsum(np.r_[False, (leg[1:] != leg[:-1]) | (holder[1:] != holder[:-1])])

    def lines(sel, extra=None):
        xb, yb = with_breaks(x[sel], y[sel], runs[sel])
        df = pd.DataFrame({"x": xb, "y": yb})
        if extra is not None:
            vb = np.full(len(xb), np.nan)
            vb[~np.isnan(xb)] = extra[sel]
            df["v"] = vb
        return df

    if basemap:
        rgb = draw_basemap(basemap, view["bbox"], transformer, extent, width, height, aero=aero, cache_dir=cache_dir,
                           theme=theme, airports=airports)
    else:
        rgb = np.full((height, width, 3), th["bg"], dtype=np.uint8)
    if (~holder & ~grouped).any():
        count = canvas.line(lines(~holder & ~grouped), "x", "y", agg=ds.count(),
                            line_width=line_width).to_numpy()[::-1]
        rgb = style_over(rgb, th["muted"], density_alpha(count, 0.25, 0.85))
    if holder.any():
        d = lines(holder, np.nan_to_num(alt, nan=np.nanmedian(alt) if np.isfinite(alt).any() else 10000.0))
        # datashader's y axis points up
        count = canvas.line(d, "x", "y", agg=ds.count(), line_width=line_width).to_numpy()[::-1]
        mean = canvas.line(d, "x", "y", agg=ds.mean("v"), line_width=line_width).to_numpy()[::-1]
        colours = alt_colours(mean.ravel(), th["scale"]).reshape(height, width, 3)
        rgb = style_over(rgb, colours, density_alpha(count, 0.75))
    key = []
    if group is not None:
        names = list(group_labels)
        for name in sorted(names, key=lambda n: GROUP_ORDER.index(n) if n in GROUP_ORDER else 1):
            sel = grouped & (group == name)
            if not sel.any():
                continue
            colour, top = group_style(theme, name)
            count = canvas.line(lines(sel), "x", "y", agg=ds.count(), line_width=group_width).to_numpy()[::-1]
            rgb = style_over(rgb, colour, density_alpha(count, top * 0.8, top))
            key.append((str(group_labels[name]), colour))
    img = Image.fromarray(rgb)
    size = max(12, width // 70)
    if labels:
        draw_labels(img, labels, transformer, extent, theme, size)
    if legend and holder.any():
        draw_legend(img, th["scale"], theme, size)
    elif legend and key:
        draw_key(img, key[::-1], theme, size)
    if title:
        draw_title(img, title, theme, size)
    return np.asarray(img)


def read_groups(path: Path | None) -> pd.DataFrame | None:
    if path is None:
        return None
    return pd.read_csv(path, dtype={"icao": str}) if path.suffix == ".csv" else pd.read_parquet(path)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("parquet", type=Path, nargs="+", help="Parquet directories from traces_to_parquet.py")
    ap.add_argument("-o", "--out", type=Path, required=True, help="output PNG")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--view", choices=sorted(VIEWS), help="preset area (default us)")
    g.add_argument("--bbox", help="frame this box instead, W,S,E,N in degrees (local equal-area projection); write --bbox=W,... "
                   "when W is negative")
    ap.add_argument("--tz", help="time zone for --day (default: the view's, or for --bbox the nearest airport's)")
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
    ap.add_argument("--flights", type=Path, help="flights table from flights.py: draw the flights chosen by "
                    "--route/--from/--into/--airline/--type in amber, like --holds")
    ap.add_argument("--route", help="with --flights: both directions between two airports, e.g. JFK-SFO "
                    "(each side may be a comma list: JFK,LGA,EWR-SFO)")
    ap.add_argument("--from", dest="origin", help="with --flights: flights from these airports (comma list)")
    ap.add_argument("--into", help="with --flights: flights into these airports (comma list)")
    ap.add_argument("--airline", help="with --flights: ICAO airline prefix of the callsign, e.g. JBU (comma list)")
    ap.add_argument("--type", help="with --flights: ICAO aircraft type, e.g. B738 or A388 (comma list)")
    ap.add_argument("--groups", type=Path, help="with --theme: table (CSV or Parquet) of icao, t0, t1 (UTC seconds), "
                    "group and optional label: draw each span in its group's colour (usual, arrivals, onward, "
                    "diverted), whole even outside the time window, with a key; diversion_renders.py writes them")
    ap.add_argument("--title", help="with --theme: a title in the top-left corner")
    ap.add_argument("--no-traffic", action="store_true", help="with --groups: draw the groups alone")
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
    try:
        view, tz = view_and_tz(opts.view, opts.bbox, opts.tz, opts.t100_db)
        if opts.aspect:
            if not opts.bbox:
                raise ValueError("--aspect only applies with --bbox")
            view = dict(view, aspect=parse_aspect(opts.aspect))
        layers = parse_layers(opts.basemap)
    except ValueError as e:
        ap.error(str(e))
    t0 = time.time()

    if len(opts.parquet) > 1 and not (opts.day or opts.start or opts.end):
        print(f"warning: {len(opts.parquet)} Parquet folders but no --day, --start or --end; rendering the whole "
              "span of all of them. For one local day, add e.g. --day YYYY-MM-DD", file=sys.stderr)
    if opts.day:
        start, end = local_day_window(opts.day, opts.day_start, tz)
    else:
        start, end = parse_time(opts.start), parse_time(opts.end)
    tops = airports_for_view(view, opts.top_airports) if opts.theme and opts.top_airports else None
    holds = pd.read_parquet(opts.holds) if opts.holds else None
    picks = (opts.route, opts.origin, opts.into, opts.airline, opts.type)
    if opts.flights:
        if holds is not None:
            ap.error("--flights and --holds both highlight; pass one")
        if not any(picks):
            ap.error("--flights needs --route, --from, --into, --airline or --type")
        fl = pd.read_parquet(opts.flights, columns=["icao", "origin", "dest", "airline", "type", "t0", "t1"])
        try:
            fl = select_flights(fl, *picks)
        except ValueError as e:
            ap.error(str(e))
        if start is not None:
            fl = fl[fl["t1"] >= start]
        if end is not None:
            fl = fl[fl["t0"] <= end]
        print(f"highlighting {len(fl):,} flights", file=sys.stderr)
        holds = fl[["icao", "t0", "t1"]]
    elif any(picks):
        ap.error("--route, --from, --into, --airline and --type need --flights")
    try:
        rgb = render(opts.parquet, view, opts.width, categories, start, end, opts.palette, opts.how,
                     opts.line_width, log=lambda m: print(m, file=sys.stderr), basemap=layers, aero=opts.aero,
                     holds=holds, theme=opts.theme, airports=tops, labels=tops, groups=read_groups(opts.groups),
                     title=opts.title, traffic=not opts.no_traffic)
    except ValueError as e:
        sys.exit(str(e))
    opts.out.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(rgb).save(opts.out)
    print(f"wrote {opts.out}  ({time.time() - t0:.1f}s)", file=sys.stderr)


if __name__ == "__main__":
    main()
