# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = ["datashader>=0.16", "numpy", "pandas", "pyarrow>=17", "pyproj", "pillow", "orjson", "jinja2"]
# ///
"""Render the hour before and after each runway switch found by runway_flow.py, and a page listing them.

Usage:
    uv run scripts/runway_report.py                       # every region runway_flow.py has written
    uv run scripts/runway_report.py --region us --airports SFO,DEN --force

Each still is 80 km wide at 16:9, centred on the airport, light theme: traffic below 10,000 ft above the field in
grey, the airport's arrivals in orange and departures in blue, runways and IATA codes (no coastline: the 1:50m one
is too coarse at this scale), the window's local
times and the pattern in it. Stills are reused unless --force (their names include the window and LOOK).
Writes renders/runway/index.html: the airports, then an airport's switches, then one switch with its stills and a
link into the browser player (--site) 15 minutes before the changeover. Links to days the player's
data/index.json doesn't list are greyed out (--no-check skips reading it).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import datashader as ds
import numpy as np
import pandas as pd
from PIL import Image, ImageDraw, ImageFont
from pyproj import Transformer

import airports as ap
import pages
from basemap import draw as draw_basemap, draw_labels
from flightgeo import VIEWS, bbox_view, extent_for
from render_still import with_breaks
from runway_flow import LEAD_S, SITE, load, player_link
from style import FONT, THEMES, density_alpha, over

ARR, DEP = (0xE3, 0x6D, 0x2A), (0x2C, 0x4F, 0xB5)  # t100 orange; deep blue
BOX_KM = 80.0
CEILING = 10000.0   # ft above the field
WIDTH = 1200
LOOK = "rw-v4"       # in every still's name: bump when the look changes
THEME = "light"


def box(lat: float, lon: float, km: float = BOX_KM, aspect: float = 16 / 9) -> tuple:
    dlon = km / 2 / (111.32 * math.cos(math.radians(lat)))
    dlat = km / aspect / 2 / 111.32
    return (lon - dlon, lat - dlat, lon + dlon, lat + dlat)


def _text(d: ImageDraw.ImageDraw, xy, s: str, font, fill, bg, anchor="la"):
    d.text(xy, s, font=font, fill=fill, stroke_width=max(2, font.size // 6), stroke_fill=bg, anchor=anchor)


def render_window(pts: pd.DataFrame, kinds: dict, lat: float, lon: float, width: int = WIDTH,
                  layers=("land", "runways"), labels=(), airports=None, title: str = "", subtitle: str = "",
                  key: bool = True) -> np.ndarray:
    """One still: pts [leg, t, lat, lon] (already cut to the window), kinds {leg: "arr"/"dep"} for this airport's
    movements; every other leg grey. Returns HxWx3 uint8."""
    th = THEMES[THEME]
    bb = box(lat, lon)
    view = bbox_view(bb, 16 / 9)
    tr = Transformer.from_crs("EPSG:4326", view["proj"], always_xy=True)
    x0, y0, x1, y1 = extent = extent_for(view, tr)
    height = int(round(width * (y1 - y0) / (x1 - x0)))
    canvas = ds.Canvas(plot_width=width, plot_height=height, x_range=(x0, x1), y_range=(y0, y1))
    rgb = np.full((height, width, 3), th["bg"], dtype=np.uint8)
    # runways within 10 km of a listed airport (Denver's spread past the basemap's default 6 km), drawn last:
    # every arrival and departure runs along one and would hide it
    base = draw_basemap(list(layers), bb, tr, extent, width, height, theme=THEME, airports=airports,
                        runway_km=10.0) if layers else None
    if len(pts):
        p = pts.sort_values(["leg", "t"], kind="stable")
        x, y = (np.asarray(v) for v in tr.transform(p["lon"].to_numpy(float), p["lat"].to_numpy(float)))
        leg = p["leg"].to_numpy()
        kind = p["leg"].map(kinds).fillna("").to_numpy()

        def count(sel):
            if not sel.any():
                return None
            xb, yb = with_breaks(x[sel], y[sel], leg[sel])
            return canvas.line(pd.DataFrame({"x": xb, "y": yb}), "x", "y", agg=ds.count()).to_numpy()[::-1]

        for sel, colour, floor, top in ((kind == "", th["muted"], 0.2, 0.7), (kind == "dep", DEP, 0.55, 1.0),
                                        (kind == "arr", ARR, 0.55, 1.0)):
            c = count(sel)
            if c is not None:
                rgb = over(rgb, colour, density_alpha(c, floor, top))
    if base is not None:
        drawn = (base != np.asarray(th["bg"], dtype=np.uint8)).any(axis=-1)
        rgb[drawn] = base[drawn]
    img = Image.fromarray(rgb)
    size = max(12, width // 70)
    if labels:
        draw_labels(img, list(labels), tr, extent, THEME, size)
    d = ImageDraw.Draw(img)
    font = ImageFont.truetype(str(FONT), size)
    small = ImageFont.truetype(str(FONT), max(10, int(size * 0.8)))
    if title:
        _text(d, (size, size), title, font, th["ink"], th["bg"])
    if subtitle:
        _text(d, (size, size * 2.4), subtitle, small, th["muted"], th["bg"])
    if key:
        yk = height - size * 2
        for i, (label, colour) in enumerate((("arrivals", ARR), ("departures", DEP))):
            xk = size + i * size * 9
            d.line([(xk, yk), (xk + size * 1.5, yk)], fill=colour, width=max(3, size // 4))
            _text(d, (xk + size * 2, yk), label, small, th["muted"], th["bg"], anchor="lm")
    return np.asarray(img)


def _local(t: float, tz: ZoneInfo, fmt: str) -> str:
    return datetime.fromtimestamp(t, timezone.utc).astimezone(tz).strftime(fmt)


def _span(t0: float, t1: float, tz: ZoneInfo) -> str:
    h = (t1 - t0) / 3600
    return f"{_local(t0, tz, '%a %d %b %H:%M')}–{_local(t1, tz, '%H:%M %Z')} ({round(h, 2):g} h)"


def still_name(sw, which: str) -> str:
    t0, t1 = (sw.before_t0, sw.before_t1) if which == "before" else (sw.after_t0, sw.after_t1)
    h = hashlib.sha1(f"{LOOK}|{sw.airport}|{t0:.0f}|{t1:.0f}".encode()).hexdigest()[:8]
    return f"{sw.airport}-{_local(sw.change_t0, ZoneInfo('UTC'), '%Y%m%d-%H%M')}-{which}-{h}.png"


def published_days(url: str) -> set[str] | None:
    """The exports the browser player has (its data/index.json), or None if it can't be read."""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "flightpatterns-report"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return set(json.loads(r.read())["datasets"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def event(sw, before: str, after: str, published: set[str] | None) -> dict:
    """One switch as the page shows it. published: the player's exports (None: unknown, so not greyed out)."""
    tz = ZoneInfo(sw.tz)
    url = player_link(sw.change_t0, sw.lat, sw.lon, sw.region)
    data = url.split("?data=")[1].split("&")[0]
    gap = f" · quiet {sw.gap_s / 60:.0f} min" if sw.gap_s > 1800 else ""
    # the player's clock is the region's; give the airport's too when it differs
    at, here = (_local(sw.change_t0 - LEAD_S, z, "%H:%M %Z") for z in (ZoneInfo(VIEWS[sw.region]["tz"]), tz))
    if here != at:
        at += f" ({here})"
    return dict(id=_local(sw.change_t0, tz, "%Y-%m-%dT%H:%M"), when=_local(sw.change_t0, tz, "%a %d %b %H:%M %Z"),
                **{"from": sw.from_dir}, to=sw.to_dir, span=_span(sw.change_t0, sw.change_t1, tz),
                changeover=f"changeover {(sw.change_t1 - sw.change_t0) / 60:.0f} min{gap} · turn {sw.turn_deg}°",
                before=sw.before, after=sw.after,
                windows=[_span(sw.before_t0, sw.before_t1, tz), _span(sw.after_t0, sw.after_t1, tz)],
                stills=[f"stills/{before}", f"stills/{after}"], url=url,
                player_at=at, data=data,
                published=None if published is None else data in published)





def main(argv=None) -> None:
    a_ = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    a_.add_argument("--analysis", type=Path, default=Path("analysis/runway"))
    a_.add_argument("--region", action="append", choices=sorted(ap.REGION_BBOX))
    a_.add_argument("--airports", help="comma-separated IATA codes (default: all)")
    a_.add_argument("-o", "--out", type=Path, default=Path("renders/runway"))
    a_.add_argument("--width", type=int, default=WIDTH)
    a_.add_argument("--force", action="store_true", help="re-render existing stills")
    a_.add_argument("--site", default=SITE, help=f"the browser player's links (default {SITE})")
    a_.add_argument("--no-check", action="store_true", help="don't read the player's data/index.json")
    a = a_.parse_args(argv)
    regions = a.region or [r for r in sorted(ap.REGION_BBOX) if (a.analysis / f"switches-{r}.csv").exists()]
    want = {c.strip().upper() for c in a.airports.split(",")} if a.airports else None
    stills = a.out / "stills"
    stills.mkdir(parents=True, exist_ok=True)
    (a.out / FONT.name).write_bytes(FONT.read_bytes())
    elev = ap._elevations(ap.T100_DB)
    published = None if a.no_check else published_days(a.site + "data/index.json")
    if published is None and not a.no_check:
        print(f"warning: couldn't read {a.site}data/index.json; links aren't checked", file=sys.stderr)
    data = []
    for region in regions:
        sws = pd.read_csv(a.analysis / f"switches-{region}.csv")
        if want:
            sws = sws[sws["airport"].isin(want)]
        if sws.empty:
            continue
        movs = pd.read_parquet(a.analysis / f"movements-{region}.parquet")
        paths = [Path(p) for p in json.loads((a.analysis / f"sources-{region}.json").read_text())]
        missing = [p for p in paths if not p.exists()]
        if missing:
            sys.exit(f"{len(missing)} Parquet folders runway_flow.py read are gone (e.g. {missing[0]}); re-run it")
        majors = ap.major_airports(region)
        top = [(m.code, m.lat, m.lon) for m in majors]
        entry = dict(region=region, label="US" if region == "us" else "Europe", airports=[])
        data.append(entry)
        for code, group in sws.groupby("airport", sort=False):
            g0 = group.iloc[0]
            events = []
            entry["airports"].append(dict(code=code, name=g0["name"], events=events))
            todo = [sw for sw in group.itertuples()
                    if a.force or not all((stills / still_name(sw, w)).exists() for w in ("before", "after"))]
            pts = None
            if todo:
                bb = box(g0.lat, g0.lon)
                w, s, e, n = bb
                mx, my = (e - w) / 2, (n - s) / 2
                pts = load(paths, [(w - mx, s - my, e + mx, n + my)], elev.get(code, 0.0) + CEILING,
                           ["A3", "A4", "A5"])
                print(f"{code}: {len(pts):,} points for {len(todo)} switches", file=sys.stderr)
            kinds = dict(zip(movs.loc[movs["airport"] == code, "leg"], movs.loc[movs["airport"] == code, "kind"]))
            # runways only: Natural Earth's 1:50m coast is far too coarse at 80 km (a finer one needs the OSM extracts)
            layers = ["runways"]
            for sw in group.itertuples():
                tz = ZoneInfo(sw.tz)
                names = {}
                for which, t0, t1, pat in (("before", sw.before_t0, sw.before_t1, sw.before),
                                           ("after", sw.after_t0, sw.after_t1, sw.after)):
                    names[which] = still_name(sw, which)
                    out = stills / names[which]
                    if out.exists() and not a.force:
                        continue
                    win = pts[(pts["t"] >= t0) & (pts["t"] <= t1)]
                    title = f"{code} {which} · {sw.from_dir if which == 'before' else sw.to_dir} · {_span(t0, t1, tz)}"
                    img = render_window(win, kinds, sw.lat, sw.lon, a.width, layers, top, top, title, pat)
                    Image.fromarray(img).save(out)
                events.append(event(sw, names["before"], names["after"], published))
    gone = sorted({e["data"] for r in data for x in r["airports"] for e in x["events"] if e["published"] is False})
    if gone:
        print(f"warning: not in the player, so their links are greyed out: {', '.join(gone)}", file=sys.stderr)
    page = pages.render("runway.html.j2", regions=data)
    (a.out / "index.html").write_text(page)
    print(f"-> {a.out / 'index.html'}", file=sys.stderr)


if __name__ == "__main__":
    main()
