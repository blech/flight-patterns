# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = ["datashader>=0.16", "numpy", "pandas", "pyarrow>=17", "pyproj", "pillow", "orjson"]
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


CSS = """
:root { --bg:#fff; --fg:#09090b; --muted:#71717a; --line:#e4e4e7; --accent:#e36d2a; --hover:#f4f4f5; }
@media (prefers-color-scheme: dark) {
  :root { --bg:#09090b; --fg:#fafafa; --muted:#a1a1aa; --line:#27272a; --hover:#18181b; } }
@font-face { font-family: "B612 Mono"; src: url("B612Mono-Regular.ttf"); }
body { background:var(--bg); color:var(--fg); font:15px/1.5 system-ui, sans-serif; margin:2rem auto; max-width:1500px;
       padding:0 1rem; }
h1, h2 { font-weight:600; } h2 { margin-top:2rem; }
a { color:inherit; } .mono, code { font-family:"B612 Mono", ui-monospace, monospace; font-size:13px; }
.meta { color:var(--muted); } h1 .mono { font-size:inherit; }
.crumbs { margin-bottom:1rem; } .crumbs a { text-decoration:none; color:var(--muted); } .crumbs a:hover { color:var(--fg); }
ul.list { list-style:none; padding:0; margin:0; border-top:1px solid var(--line); max-width:46rem; }
ul.list a { display:flex; gap:1rem; padding:.45rem .5rem; border-bottom:1px solid var(--line); text-decoration:none; }
ul.list a:hover { background:var(--hover); } ul.list .grow { flex:1; } ul.list .meta { white-space:nowrap; }
.pair { display:grid; grid-template-columns:1fr 1fr; gap:.5rem; margin:1rem 0; }
.pair figure { margin:0; } .pair img { width:100%; display:block; } .pair figcaption { color:var(--muted); font-size:13px; }
@media (max-width:900px) { .pair { grid-template-columns:1fr; } }
.player { display:inline-block; padding:.4rem .8rem; border:1px solid var(--accent); border-radius:4px;
          text-decoration:none; } .player:hover { background:var(--accent); color:#fff; }
.player.off { border-color:var(--line); color:var(--muted); pointer-events:none; }
.step { float:right; } .step a { text-decoration:none; margin-left:1rem; }
"""

# The page: airports, then an airport's switches, then one switch. The choice lives in the hash (#SFO,
# #SFO/2026-11-13T06:10, airport local time) so a switch can be linked to and Back works.
SCRIPT = r"""
const DATA = JSON.parse(document.getElementById("data").textContent);
const main = document.querySelector("main");
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
const airports = DATA.regions.flatMap((r) => r.airports);
const find = (code) => airports.find((a) => a.code === code);
const crumbs = (...parts) => `<nav class="crumbs">${[`<a href="#">Runway switches</a>`, ...parts].join(" › ")}</nav>`;

function home() {
  return DATA.regions.map((r) => `<h2>${esc(r.label)}</h2><ul class="list">` + r.airports.map((a) =>
    `<li><a href="#${esc(a.code)}"><span class="mono">${esc(a.code)}</span><span class="grow">${esc(a.name)}</span>
     <span class="meta">${a.events.length} switch${a.events.length === 1 ? "" : "es"}</span></a></li>`).join("") +
    `</ul>`).join("");
}

function airport(a) {
  return crumbs(`<span class="mono">${esc(a.code)}</span>`) + `<h1>${esc(a.code)} · ${esc(a.name)}</h1>` +
    `<ul class="list">` + a.events.map((e) =>
      `<li><a href="#${esc(a.code)}/${esc(e.id)}"><span class="mono">${esc(e.when)}</span>
       <span class="mono grow">${esc(e.from)} → ${esc(e.to)}</span><span class="meta">${esc(e.changeover)}</span></a></li>`
    ).join("") + `</ul>`;
}

function detail(a, i) {
  const e = a.events[i], prev = a.events[i - 1], next = a.events[i + 1];
  const step = (x, label) => x ? `<a href="#${esc(a.code)}/${esc(x.id)}">${label}</a>` : "";
  const player = e.published === false
    ? `<span class="player off">${esc(e.data)} isn't in the player</span>`
    : `<a class="player" href="${esc(e.url)}">Open in the player at ${esc(e.player_at)} ↗</a>`;
  return crumbs(`<a href="#${esc(a.code)}" class="mono">${esc(a.code)}</a>`, `<span class="mono">${esc(e.when)}</span>`) +
    `<span class="step">${step(prev, "← earlier")}${step(next, "later →")}</span>` +
    `<h1><span class="mono">${esc(a.code)} ${esc(e.from)} → ${esc(e.to)}</span> · ${esc(e.span)}</h1>` +
    `<p class="meta">${esc(e.changeover)} · before <span class="mono">${esc(e.before)}</span>
     · after <span class="mono">${esc(e.after)}</span></p>` +
    `<div class="pair">` + ["before", "after"].map((w, k) =>
      `<figure><img src="${esc(e.stills[k])}" alt="${w}"><figcaption>${w}: ${esc(e.windows[k])}</figcaption></figure>`
    ).join("") + `</div>` + `<p>${player} <span class="meta mono">${esc(e.url)}</span></p>`;
}

function route() {
  const [code, id] = decodeURIComponent(location.hash.slice(1)).split("/");
  const a = code && find(code);
  const i = a && id ? a.events.findIndex((e) => e.id === id) : -1;
  main.innerHTML = i >= 0 ? detail(a, i) : a ? airport(a) : home();
  document.querySelector("header").hidden = !!a;
  document.title = ["Runway switches", a && a.code, i >= 0 && a.events[i].when].filter(Boolean).reverse().join(" · ");
  window.scrollTo(0, 0);
}

// on a switch, ← and → step through the airport's switches
document.addEventListener("keydown", (ev) => {
  const link = document.querySelector(`.step a:${ev.key === "ArrowLeft" ? "first" : "last"}-child`);
  if ((ev.key === "ArrowLeft" || ev.key === "ArrowRight") && link &&
      link.textContent.includes(ev.key === "ArrowLeft" ? "earlier" : "later")) location.hash = link.hash;
});
addEventListener("hashchange", route);
route();
"""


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
    blob = json.dumps(dict(regions=data), ensure_ascii=False).replace("</", "<\\/")
    page = f"""<!doctype html><html lang="en"><meta charset="utf-8"><title>Runway switches</title>
<meta name="viewport" content="width=device-width, initial-scale=1"><style>{CSS}</style>
<header><h1>Runway switches</h1><p class="meta">When the busiest airports change the direction they land in: the window before each
changeover and the window after (an hour, longer at night until it holds 20 movements). Arrivals orange, departures
blue, other traffic below 10,000 ft grey.</p></header>
<main></main>
<script type="application/json" id="data">{blob}</script>
<script>{SCRIPT}</script></html>"""
    (a.out / "index.html").write_text(page)
    print(f"-> {a.out / 'index.html'}", file=sys.stderr)


if __name__ == "__main__":
    main()
