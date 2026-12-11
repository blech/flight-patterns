# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = ["datashader>=0.16", "pandas", "pyarrow>=17", "pyproj", "pillow", "numpy", "orjson"]
# ///
"""Build the holding-patterns report: a zoomed still of every event, movies of the best, maps of where holds recur.

Usage:
    uv run scripts/report.py                      # reads analysis/ and parquet/, writes renders/report/index.html
    uv run scripts/report.py --movies 3 --force   # redo every render

Renders that already exist are kept unless --force, so re-running after a change to the page is quick.
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import html
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
from PIL import Image

import render_movie
import render_still
from basemap import AERO_PATH, RUNWAY_CACHE
from style import FONT
import region_config
from airports import airport_info, major_airports
from flightgeo import VIEWS, bbox_view, exposure_scale

AIRLINERS = ["A3", "A4", "A5"]
REGION_TITLES = {name: r.get("short") or r["name"] for name, r in region_config.REGIONS.items()}


def render_key(ev) -> str:
    """A file name for an event's renders, from what they show (area, day, window, box), not its rank, so a re-run
    after re-ranking never reuses another event's pictures."""
    spec = f"{LOOK},{ev.t_start:.0f},{ev.t_end:.0f},{ev.bbox_w:.3f},{ev.bbox_s:.3f},{ev.bbox_e:.3f},{ev.bbox_n:.3f}"
    area = re.sub(r"[^A-Za-z0-9.]+", "_", str(ev.area))
    return f"{ev.region}-{area}-{ev.day}-{hashlib.sha1(spec.encode()).hexdigest()[:8]}"


def parquet_dirs(root: Path, region: str) -> dict[str, Path]:
    """UTC date -> Parquet directory, for parquet/<YYYY-MM-DD>-<region>."""
    out = {}
    for p in sorted(root.glob(f"*-{region}")):
        m = re.fullmatch(r"(\d{4}-\d{2}-\d{2})-" + re.escape(region), p.name)
        if m and p.is_dir():
            out[m.group(1)] = p
    return out


def dirs_for(dirs: dict[str, Path], t0: float, t1: float) -> list[Path]:
    d0 = datetime.fromtimestamp(t0, timezone.utc).date().isoformat()
    d1 = datetime.fromtimestamp(t1, timezone.utc).date().isoformat()
    return [p for d, p in dirs.items() if d0 <= d <= d1]


def layers_for(region: str) -> list[str]:
    return ["land", "states", "runways"] if region == "us" else ["land", "runways"]


STILL_THEME, MOVIE_THEME = "light", "dark"
TOP_AIRPORTS = 100  # runways and labels for this many of the region's busiest airports
LOOK = "t100-v1"    # part of every render's file name: bump when the look changes so old renders aren't reused


def top_airports(region: str, n: int = TOP_AIRPORTS) -> list[tuple[str, float, float]]:
    try:
        return [(a.code, a.lat, a.lon) for a in major_airports(region, n=n)]
    except Exception as e:  # the T-100 databases are optional: draw every runway and label nothing
        print(f"warning: no airport list for {region} ({e}); drawing all runways, no labels", file=sys.stderr)
        return []


def event_labels(top: list, holds: pd.DataFrame, ev) -> list[tuple[str, float, float]]:
    """The region's top airports plus every airport an aircraft holding in this event landed at."""
    out = list(top)
    have = {c for c, _, _ in out}
    if "land_code" in holds:
        w = holds[(holds["t1"] >= ev.t_start) & (holds["t0"] <= ev.t_end) & holds["land_code"].notna()]
        for code in w["land_code"].unique():
            info = airport_info(code)
            if code not in have and info:
                out.append((code, info[2], info[3]))
                have.add(code)
    return out


def fmt_num(v: float) -> str:
    return f"{v:.0f}" if float(v).is_integer() else f"{v:.1f}"


def fmt_alt(lo: float, hi: float) -> str:
    return f"{lo:,.0f}–{hi:,.0f} ft" if lo == lo and hi == hi else "altitude unknown"


ASPECT = 16 / 9  # event stills and movies share this frame shape (1600x900, 960x540)
TRAIL_MIN = 5  # about one holding circuit: overflights become short dashes, holds stay loops


def holds_near(holds: pd.DataFrame, ev) -> pd.DataFrame:
    """Holds overlapping the event's window (with a trail's slack): the ones to draw in amber."""
    cols = [c for c in ("icao", "t0", "t1", "land_t") if c in holds]
    return holds[(holds["t1"] >= ev.t_start - TRAIL_MIN * 60) & (holds["t0"] <= ev.t_end)][cols]


def render_event_still(ev, paths, out: Path, width: int, cache: Path, aero: Path, log, holds=None, airports=None,
                       labels=None) -> None:
    view = bbox_view((ev.bbox_w, ev.bbox_s, ev.bbox_e, ev.bbox_n), aspect=ASPECT)
    rgb = render_still.render(paths, view, width, AIRLINERS, ev.t_start, ev.t_end, basemap=layers_for(ev.region),
                              aero=aero, cache_dir=cache, log=log, holds=holds, theme=STILL_THEME,
                              airports=airports or None, labels=labels)
    out.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(rgb).save(out)


def render_event_movie(ev, paths, out: Path, width: int, cache: Path, aero: Path, log, holds=None, airports=None,
                       labels=None) -> None:
    view = bbox_view((ev.bbox_w, ev.bbox_s, ev.bbox_e, ev.bbox_n), aspect=ASPECT)
    w, h = render_movie.frame_size(view, width)
    exposure = 0.6 * exposure_scale(view, w, True)
    frames = render_movie.frames(paths, view, width, ZoneInfo(ev.tz), AIRLINERS, ev.t_start, ev.t_end, step=30,
                                 trail_min=TRAIL_MIN, exposure=exposure, basemap=layers_for(ev.region), aero=aero,
                                 cache_dir=cache, log=log, holds=holds, theme=MOVIE_THEME,
                                 airports=airports or None, airport_labels=labels)
    render_movie.write_movie(frames, w, h, out, fps=30)


def render_places_map(region: str, holds: pd.DataFrame, paths, out: Path, width: int, cache: Path, aero: Path,
                      log) -> None:
    spans = holds[holds["region"] == region][["icao", "t0", "t1"]]
    # only hold spans are drawn, so every line is a hold: coloured by altitude on the light theme
    rgb = render_still.render(paths, VIEWS[region], width, AIRLINERS, float(spans["t0"].min()),
                              float(spans["t1"].max()) + 1, basemap=["land", "states"] if region == "us" else ["land"],
                              spans=spans, holds=spans, aero=aero, cache_dir=cache, log=log, theme=STILL_THEME)
    out.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(rgb).save(out)


CSS = """
:root { --bg: #ffffff; --fg: #09090b; --muted: #71717a; --line: #d3d3d3; --accent: #e36d2a; }
@media (prefers-color-scheme: dark) {
  :root { --bg: #09090b; --fg: #fafafa; --muted: #a1a1aa; --line: #343436; --accent: #ec863f; }
}
@font-face { font-family: "B612 Mono"; src: url("b612-mono.ttf"); }
body { background: var(--bg); color: var(--fg); font: 15px/1.45 -apple-system, Helvetica, sans-serif;
       margin: 2em auto; max-width: 1100px; padding: 0 1em; }
h1, h2, h3 { font-weight: 500; } h3 { margin-bottom: .2em; }
.event { margin: 2.5em 0; } .meta { color: var(--muted); margin: .2em 0 .6em; }
img, video { width: 100%; height: auto; display: block; margin: .4em 0; border: 1px solid var(--line); }
table { border-collapse: collapse; width: 100%; } td, th { padding: .25em .6em; text-align: right;
       border-bottom: 1px solid var(--line); }
td:first-child, th:first-child, td:nth-child(2), th:nth-child(2) { text-align: left; }
td:first-child { font-family: "B612 Mono", ui-monospace, monospace; font-size: .8125rem; }
th { color: var(--muted); font-weight: 500; }
"""


def _text(v) -> str:
    return "" if v is None or v != v else str(v)


def event_html(n: int, ev, img: str, video: str | None) -> str:
    tz = ZoneInfo(ev.tz)
    peak = datetime.fromtimestamp(ev.peak_t, tz)
    a, b = datetime.fromtimestamp(ev.t_start, tz), datetime.fromtimestamp(ev.t_end, tz)
    parts_l = [f"Landed: {_text(getattr(ev, 'landings', ''))}"] if _text(getattr(ev, "landings", "")) else []
    if _text(getattr(ev, "diverted", "")):
        parts_l.append(f"diverted: {_text(ev.diverted)}")
    landed_text = html.escape(" · ".join(parts_l))
    other = {0: "no other day above usual", 1: "1 other day above usual"}.get(
        int(ev.other_days_above), f"{int(ev.other_days_above)} other days above usual")
    parts = [f'<div class="event"><h3>{n}. {html.escape(str(ev.area_name))}</h3>',
             f'<p class="meta">{peak:%a %-d %b %Y}, peak {peak:%H:%M %Z} — peak {int(ev.peak)} aircraft '
             f'(usual {fmt_num(ev.usual_peak)}) · {other} · {fmt_alt(ev.alt_min, ev.alt_max)} · '
             f'shown {a:%H:%M}–{b:%H:%M}</p>',
             *([f'<p class="meta">{landed_text}</p>'] if landed_text else []),
             f'<img src="{img}" alt="Holding patterns near {html.escape(str(ev.area_name))}">']
    if video:
        parts.append(f'<video controls src="{video}" preload="none" poster="{img}"></video>')
    parts.append("</div>")
    return "\n".join(parts)


def places_html(region: str, places: pd.DataFrame, img: str | None, n: int = 30) -> str:
    p = places[places["region"] == region].sort_values(["days_with_holds", "holds"], ascending=False).head(n)
    rows = "\n".join(
        f"<tr><td>{html.escape(str(r.airport))}</td><td>{html.escape(str(r.area_name))}</td>"
        f"<td>{r.lat:.2f}, {r.lon:.2f}</td><td>{int(r.days_with_holds)}</td><td>{int(r.holds)}</td>"
        f"<td>{int(r.aircraft)}</td><td>{fmt_num(r.usual_peak)}</td><td>{int(r.max_peak)}</td>"
        f"<td>{fmt_alt(r.alt_min, r.alt_max)}</td></tr>" for r in p.itertuples())
    im = f'<img src="{img}" alt="Where holds happened, {REGION_TITLES.get(region, region)}">' if img else ""
    return (f"<h3>{REGION_TITLES.get(region, region)}</h3>{im}<table><tr><th>Nearest</th><th>Area</th><th>Centre</th>"
            f"<th>Days</th><th>Holds</th><th>Aircraft</th><th>Usual peak</th><th>Biggest</th><th>Altitude</th></tr>"
            f"{rows}</table>")


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--analysis", type=Path, default=Path("analysis"), help="rank_holds.py output (default analysis/)")
    ap.add_argument("--parquet", type=Path, default=Path("parquet"), help="Parquet root (default parquet/)")
    ap.add_argument("-o", "--out", type=Path, default=Path("renders/report"))
    ap.add_argument("--movies", type=int, default=5, help="movies for the top N events per region (default 5)")
    ap.add_argument("--still-width", type=int, default=1600)
    ap.add_argument("--movie-width", type=int, default=960)
    ap.add_argument("--map-width", type=int, default=2400)
    ap.add_argument("--force", action="store_true", help="redo renders that already exist")
    ap.add_argument("--runway-cache", type=Path, default=RUNWAY_CACHE)
    ap.add_argument("--aero", type=Path, default=AERO_PATH)
    opts = ap.parse_args(argv)

    t0 = time.time()

    def log(msg):
        print(f"  {msg}", file=sys.stderr)

    events = pd.read_csv(opts.analysis / "events.csv", dtype={"area": str})
    places = pd.read_csv(opts.analysis / "places.csv", dtype={"area": str})
    holds = pd.read_parquet(opts.analysis / "holds_placed.parquet")
    regions = [r for r in REGION_TITLES if r in set(events["region"]) | set(places["region"])]
    sections = []
    for region in regions:
        dirs = parquet_dirs(opts.parquet, region)
        top = top_airports(region)
        ev = events[events["region"] == region].sort_values("score", ascending=False).reset_index(drop=True)
        blocks = []
        for i, e in enumerate(ev.itertuples(), 1):
            paths = dirs_for(dirs, e.t_start - 900, e.t_end)
            key = render_key(e)
            img = f"events/{key}.png"
            video = f"events/{key}.mp4" if i <= opts.movies else None
            if not paths:
                print(f"{region} #{i} {e.area_name}: no Parquet for its window; skipped", file=sys.stderr)
                continue
            if opts.force or not (opts.out / img).exists():
                print(f"{region} #{i} {e.area_name}: still  ({time.time() - t0:.0f}s)", file=sys.stderr)
                render_event_still(e, paths, opts.out / img, opts.still_width, opts.runway_cache, opts.aero, log,
                                   holds_near(holds, e), top, event_labels(top, holds, e))
            if video and (opts.force or not (opts.out / video).exists()):
                print(f"{region} #{i} {e.area_name}: movie  ({time.time() - t0:.0f}s)", file=sys.stderr)
                render_event_movie(e, paths, opts.out / video, opts.movie_width, opts.runway_cache, opts.aero, log,
                                   holds_near(holds, e), top, event_labels(top, holds, e))
            blocks.append(event_html(i, e, img, video))
        sections.append(f"<h2>{REGION_TITLES.get(region, region)} events</h2>\n" + "\n".join(blocks))

    place_blocks = []
    for region in regions:
        img = f"places/{region}.png"
        dirs = parquet_dirs(opts.parquet, region)
        rh = holds[holds["region"] == region]
        if len(rh) and dirs and (opts.force or not (opts.out / img).exists()):
            print(f"{region}: map of holds  ({time.time() - t0:.0f}s)", file=sys.stderr)
            render_places_map(region, holds, list(dirs.values()), opts.out / img, opts.map_width, opts.runway_cache,
                              opts.aero, log)
        place_blocks.append(places_html(region, places, img if (opts.out / img).exists() else None))
    sections.append("<h2>Where holds recur</h2>\n" + "\n".join(place_blocks))

    days = sorted({str(d) for d in events.get("day", [])})
    intro = ("<p>Stacks of aircraft flying holding loops at the same time. Each airport area appears once, on the day "
             "its stack most exceeded its usual (the median of its daily peaks). Each picture starts an hour before the "
             "peak and runs until the aircraft that held have landed: amber while holding, gold from the hold to the "
             "runway. A holding fix belongs to the airport most of its aircraft land at; landings elsewhere are "
             "listed as diversions. Airliners only. Data: adsb.lol (ODbL).</p>")
    page = (f"<!DOCTYPE html><html><head><meta charset=\"utf-8\"><title>Holding patterns</title>"
            f"<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\"><style>{CSS}</style></head>"
            f"<body><h1>Holding patterns{(', ' + days[0] + ' to ' + days[-1]) if days else ''}</h1>{intro}"
            + "\n".join(sections) + "</body></html>")
    opts.out.mkdir(parents=True, exist_ok=True)
    if FONT.exists() and not (opts.out / "b612-mono.ttf").exists():
        shutil.copy(FONT, opts.out / "b612-mono.ttf")
    (opts.out / "index.html").write_text(page)
    print(f"wrote {opts.out / 'index.html'}  ({time.time() - t0:.0f}s)", file=sys.stderr)


if __name__ == "__main__":
    main()
