# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = ["datashader>=0.16", "numpy", "pandas", "pyarrow>=17", "pyproj", "pillow", "orjson"]
# ///
"""Holding by airport area for the /holding pages: one region's local day of holds as JSON, plus stills of the
notable areas. update_web.py runs it for every whole day it exports in the US and Europe.

Usage:
    uv run scripts/holding_web.py --region us --day 2026-12-01 --flights analysis/flights-us-....parquet \\
        --parquet parquet/2026-12-01-us parquet/2026-12-02-us
    # a back-fill, oldest first, so each day's usual comes from the days before it
    uv run scripts/holding_web.py --region us --days 2026-11-09..2026-12-12 --flights analysis/flights-us-*.parquet \\
        --parquet parquet/*-us --offline

Writes, under -o (web/data/holding)/<region>/:
  index.json            the record: processed days, each day's file, the places file, and per area (by the IATA code
                        of its busiest airport, lower case) its name, time zone, position, per day
                        [minutes, flights, peak, longest], and its stills by day. Starts from the live site's (--site), overlaid by local
                        days the site lacks, so a laptop run never drops days the Action published.
  days/<date>-<h>.json  per area: the measures, usual, score, landings and diverted, the image, the longest flights
                        (with player links) and every counted hold as [x, y, alt_min, alt_max, minutes, local hour]
  places-<h>.json       the holding spots of the last 28 processed days, per area
  img/<date>-<code>-<h>.png   stills of the notable areas (holding.notable)
Positions are whole metres in the region view's projection, as in the player's basemap-<view>.json.gz. <h> is the
start of the file's SHA-1. Holds per UTC folder are cached as analysis/holds-<folder>.parquet.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tempfile
import urllib.error
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from pyproj import Transformer

import region_config
from airports import Airport, airport_info, major_airports
from flightgeo import VIEWS, extent_for
from holding import assign_areas, counted, day_rows, notable, usual
from rank_holds import _leader_clusters, event_window, local_day

ROOT = Path(__file__).resolve().parent.parent
HOLDING_REGIONS = ("us", "europe")
TOP_FLIGHTS = 10
PLACE_KM = 10.0
PLACE_DAYS = 28
PLAYER_KM = 200.0   # a player link frames about this much ground across
WINDOW_S = 7200.0   # stills: the holds within an hour either side of the peak, followed to their landings


def _hash(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()[:8]


def _num(v) -> float | None:
    """A float for JSON, None for a missing value."""
    return None if v is None or pd.isna(v) else float(v)


def _str(v) -> str | None:
    return None if v is None or (not isinstance(v, str) and pd.isna(v)) or v == "" else str(v)


def _dump(doc) -> bytes:
    return json.dumps(doc, separators=(",", ":"), allow_nan=False).encode()


def _region_geo(region: str):
    view = VIEWS[region]
    tr = Transformer.from_crs("EPSG:4326", view["proj"], always_xy=True)
    return view, tr, extent_for(view, tr)


def player_link(region: str, callsign: str, icao: str, t0: float, t1: float, x: float, y: float) -> str:
    """The player paused in the middle of a hold, zoomed round it: the day and clock are the region export's (its
    time zone, from 03:00), not the area's, and the flight is named by callsign, aircraft and first-seen UTC time."""
    tz = ZoneInfo(region_config.tz(region))
    mid = (t0 + t1) / 2
    _, _, (x0, _, x1, _) = _region_geo(region)
    zoom = (x1 - x0) / (PLAYER_KM * 1000)
    seen = datetime.fromtimestamp(t0, timezone.utc).strftime("%H%M")
    clock = datetime.fromtimestamp(mid, tz).strftime("%H%M")
    return (f"/{region}/{local_day(mid, tz)}?flight={callsign}-{icao}-{seen}Z"
            f"#{clock}/{zoom:.2f}/{x / 1000:.2f}/{y / 1000:.2f}")


def day_folders(region: str, day: str, folders: list[Path]) -> list[Path]:
    """The Parquet folders local day `day` needs (update_web.utc_days); stops if one is missing, since a day without
    them all is partial."""
    from update_web import utc_days
    by_name = {Path(f).name: Path(f) for f in folders}
    need = [f"{d}-{region}" for d in utc_days(region, date.fromisoformat(day))]
    missing = [n for n in need if n not in by_name]
    if missing:
        raise SystemExit(f"{day}-{region}: no {', '.join(missing)}; holding is only made for whole days")
    return [by_name[n] for n in need]


# --- the index ------------------------------------------------------------------------------------------------------

def empty_index(region: str) -> dict:
    _, _, extent = _region_geo(region)
    return {"version": 1, "region": region, "tz": region_config.tz(region), "extent": [round(v) for v in extent],
            "days": [], "files": {}, "places": None, "areas": {}}


def merge_index(live: dict | None, local: dict | None) -> dict | None:
    """The live index, plus the days only the local one has (with their rows and files)."""
    if not live or not local:
        return live or local
    out = json.loads(json.dumps(live))
    extra = [d for d in local["days"] if d not in set(live["days"])]
    out["days"] = sorted(set(live["days"]) | set(extra))
    for d in extra:
        out["files"][d] = local["files"][d]
    for code, area in local["areas"].items():
        mine = out["areas"].setdefault(code, {k: v for k, v in area.items() if k not in ("days", "images")}
                                       | {"days": {}, "images": {}})
        mine.setdefault("images", {})
        for d in extra:
            if d in area["days"]:
                mine["days"][d] = area["days"][d]
            if d in area.get("images", {}):
                mine["images"][d] = area["images"][d]
    return out


def _fetch(site: str, path: str) -> bytes | None:
    import livesite
    try:
        return livesite.fetch(f"{site}/data/holding/{path}")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def load_index(region: str, out: Path, site: str | None) -> dict:
    """The index to add to: the live site's (unless site is None) merged with the local one."""
    path = Path(out) / region / "index.json"
    local = json.loads(path.read_text()) if path.exists() else None
    live = None
    if site:
        raw = _fetch(site, f"{region}/index.json")
        live = json.loads(raw) if raw else None
    return merge_index(live, local) or empty_index(region)


def _day_file(region: str, out: Path, name: str, site: str | None) -> dict | None:
    path = Path(out) / region / name
    if not path.exists() and site:
        raw = _fetch(site, f"{region}/{name}")
        if raw:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
    return json.loads(path.read_text()) if path.exists() else None


# --- one day --------------------------------------------------------------------------------------------------------

def _area_point(code: str, airports: list[Airport]) -> tuple[float, float] | None:
    for a in airports:
        if a.code.lower() == code:
            return a.lat, a.lon
    info = airport_info(code.upper())
    return (info[2], info[3]) if info else None


def _top_flights(region: str, g: pd.DataFrame, tr) -> list[dict]:
    out = []
    for fid, f in g.groupby("flight_id"):
        x, y = tr.transform(float(f["lon"].mean()), float(f["lat"].mean()))
        r = f.iloc[0]
        t0, t1 = float(f["t0"].min()), float(f["t1"].max())
        callsign = str(r["fcallsign"]).strip()
        out.append(dict(callsign=callsign, icao=str(r["icao"]), type=_str(r["ftype"]),
                        origin=_str(r["origin"]), dest=_str(r["dest"]),
                        minutes=round(float(f["minutes"].sum()), 1), turns=int(f["turns"].sum()),
                        alt_min=_num(f["alt_min"].min()), alt_max=_num(f["alt_max"].max()), t0=t0, t1=t1,
                        player=player_link(region, callsign, str(r["icao"]), t0, t1, x, y)))
    return sorted(out, key=lambda d: -d["minutes"])[:TOP_FLIGHTS]


def default_render(region: str, holds: pd.DataFrame):
    """A still renderer for process_day: report.py's light event still, with the region's top airports labelled."""
    import report

    top = report.top_airports(region)

    def render(ev, paths, png: Path) -> None:
        near = report.holds_near(holds, ev)
        report.render_event_still(ev, paths, png, 1600, report.RUNWAY_CACHE, report.AERO_PATH,
                                  lambda m: print(m, file=sys.stderr), holds=near, airports=top,
                                  labels=report.event_labels(top, holds, ev))
    return render


def process_day(region: str, day: str, holds: pd.DataFrame, flights: pd.DataFrame, index: dict, out: Path,
                paths: list[Path], airports: list[Airport], render=None, stills: bool = True,
                site: str | None = None) -> dict:
    """Add (or replace) one local day in index and write its day file, places file, stills and index.json.
    render(ev, paths, png) draws a still (default: default_render); ev has the event_window fields, code and
    region. Returns the day file's document."""
    out = Path(out)
    root = out / region
    _, tr, _ = _region_geo(region)
    a = assign_areas(counted(holds, flights), airports) if len(holds) else pd.DataFrame()
    area_of = {x.code: x.area for x in airports}
    if len(a):
        a["land_area"] = [area_of.get(c, c) if c else None for c in a["land_code"]]
        a["minutes"] = (a["t1"] - a["t0"]) / 60
    rows = day_rows(a, day) if len(a) else {}
    days = sorted(set(index["days"]) | {day})
    for code, r in rows.items():
        hist = index["areas"].get(code, {}).get("days", {})
        r["usual"] = usual(hist, days, day)
        r["score"] = round(r["minutes"] - (r["usual"]["minutes"] if r["usual"] else 0.0), 1)
    chosen = notable(rows) if stills else set()
    render = render or (default_render(region, a) if chosen else None)
    doc_areas = {}
    for code, r in rows.items():
        tz = ZoneInfo(r["tz"])
        g = a[a["code"] == code]
        first = g.groupby("flight_id")["t0"].transform("min")
        g = g[first.map(lambda v: local_day(v, tz)) == day]
        w = g[(g["t1"] >= r["peak_t"] - WINDOW_S / 2) & (g["t0"] <= r["peak_t"] + WINDOW_S / 2)]
        win = event_window(w, r["peak_t"], _area_point(code, airports), g["area"].iloc[0], WINDOW_S)
        image = None
        if code in chosen:
            ev = SimpleNamespace(**win, code=code, region=region, area=g["area"].iloc[0], day=day, tz=r["tz"])
            with tempfile.TemporaryDirectory() as tmp:
                png = Path(tmp) / "still.png"
                render(ev, paths, png)
                data = png.read_bytes()
            image = f"img/{day}-{code}-{_hash(data)}.png"
            (root / image).parent.mkdir(parents=True, exist_ok=True)
            (root / image).write_bytes(data)
        xs, ys = tr.transform(g["lon"].to_numpy(float), g["lat"].to_numpy(float))
        hours = [datetime.fromtimestamp(v, tz).hour for v in g["t0"]]
        doc_areas[code] = dict(name=r["name"], tz=r["tz"], minutes=r["minutes"], flights=r["flights"], peak=r["peak"],
                               peak_t=r["peak_t"], longest=r["longest"], usual=r["usual"], score=r["score"],
                               landings=win["landings"], diverted=win["diverted"], image=image,
                               top=_top_flights(region, g, tr),
                               holds=[[round(float(x)), round(float(y)), _num(lo), _num(hi), round(float(m), 1), h]
                                      for x, y, lo, hi, m, h in zip(xs, ys, g["alt_min"], g["alt_max"],
                                                                    g["minutes"], hours)])
    doc = {"date": day, "region": region, "areas": doc_areas}
    data = _dump(doc)
    name = f"days/{day}-{_hash(data)}.json"
    (root / name).parent.mkdir(parents=True, exist_ok=True)
    (root / name).write_bytes(data)

    index["days"] = days
    index["files"][day] = name
    for area in index["areas"].values():
        area["days"].pop(day, None)
        area.setdefault("images", {}).pop(day, None)
    for code, r in rows.items():
        area = index["areas"].setdefault(code, {"name": r["name"], "tz": r["tz"], "x": None, "y": None, "days": {},
                                                "images": {}})
        area["name"], area["tz"] = r["name"], r["tz"]
        if doc_areas[code]["image"]:
            area["images"][day] = doc_areas[code]["image"]
        if (p := _area_point(code, airports)) is not None:
            x, y = tr.transform(p[1], p[0])
            area["x"], area["y"] = round(float(x)), round(float(y))
        area["days"][day] = [r["minutes"], r["flights"], r["peak"], r["longest"]["minutes"]]
    index["areas"] = {c: v for c, v in index["areas"].items() if v["days"]}
    index["places"] = write_places(region, index, out, day, site)
    (root / "index.json").write_bytes(_dump(index))
    return doc


def write_places(region: str, index: dict, out: Path, day: str, site: str | None) -> str:
    """The holding spots over the last PLACE_DAYS processed days up to day: per area, holds clustered at PLACE_KM,
    each spot [x, y, share of the area's minutes, alt_min, alt_max, minutes per local hour]. Returns its name."""
    _, tr, _ = _region_geo(region)
    days = [d for d in index["days"] if d <= day][-PLACE_DAYS:]
    rows = []
    for d in days:
        doc = _day_file(region, out, index["files"][d], site)
        for code, area in (doc or {}).get("areas", {}).items():
            rows += [(code, *h) for h in area["holds"]]
    areas = {}
    if rows:
        df = pd.DataFrame(rows, columns=["code", "x", "y", "alt_min", "alt_max", "minutes", "hour"])
        df[["alt_min", "alt_max"]] = df[["alt_min", "alt_max"]].astype(float)
        lon, lat = tr.transform(df["x"].to_numpy(float), df["y"].to_numpy(float), direction="INVERSE")
        df["lat"], df["lon"] = lat, lon
        for code, g in df.groupby("code"):
            labels = _leader_clusters(g["lat"].to_numpy(float), g["lon"].to_numpy(float), PLACE_KM)
            total = float(g["minutes"].sum()) or 1.0
            spots = []
            for k in np.unique(labels):
                s = g[labels == k]
                hours = np.bincount(s["hour"].to_numpy(int), weights=s["minutes"].to_numpy(float), minlength=24)
                spots.append([round(float(s["x"].mean())), round(float(s["y"].mean())),
                              round(float(s["minutes"].sum()) / total, 3), _num(s["alt_min"].min()),
                              _num(s["alt_max"].max()), [round(float(v), 1) for v in hours]])
            areas[code] = sorted(spots, key=lambda sp: -sp[2])
    data = _dump({"from": days[0] if days else None, "to": days[-1] if days else None, "areas": areas})
    name = f"places-{_hash(data)}.json"
    (Path(out) / region / name).write_bytes(data)
    return name


# --- command line ---------------------------------------------------------------------------------------------------

def cached_holds(folder: Path, cache_dir: Path) -> pd.DataFrame:
    """find_loops' holds for one UTC folder, cached as cache_dir/holds-<folder>.parquet while newer than it."""
    import find_loops
    cache = Path(cache_dir) / f"holds-{Path(folder).name}.parquet"
    if cache.exists() and cache.stat().st_mtime >= Path(folder).stat().st_mtime:
        return pd.read_parquet(cache)
    h = find_loops.holds_for_dir(Path(folder))
    cache.parent.mkdir(parents=True, exist_ok=True)
    h.to_parquet(cache, index=False)
    return h


def parse_days(spec: str) -> list[str]:
    a, _, b = spec.partition("..")
    d0, d1 = date.fromisoformat(a), date.fromisoformat(b or a)
    return [(d0 + timedelta(days=k)).isoformat() for k in range((d1 - d0).days + 1)]


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--region", required=True, choices=HOLDING_REGIONS)
    when = ap.add_mutually_exclusive_group(required=True)
    when.add_argument("--day", help="local day, YYYY-MM-DD")
    when.add_argument("--days", metavar="A..B", help="local days, oldest first (a back-fill)")
    ap.add_argument("--flights", type=Path, nargs="+", required=True, help="flights.py tables covering the days")
    ap.add_argument("--parquet", type=Path, nargs="+", required=True, help="the UTC days' Parquet folders")
    ap.add_argument("-o", "--out", type=Path, default=ROOT / "web" / "data" / "holding")
    ap.add_argument("--site", default=None, help="the live site to start from (default patterns.husk.org)")
    ap.add_argument("--offline", action="store_true", help="don't read the live site")
    ap.add_argument("--no-stills", action="store_true", help="write the JSON only")
    ap.add_argument("--cache", type=Path, default=ROOT / "analysis", help="where holds per UTC folder are cached")
    opts = ap.parse_args(argv)
    import livesite
    site = None if opts.offline else (opts.site or livesite.SITE_URL)
    days = [opts.day] if opts.day else parse_days(opts.days)
    need = {d: day_folders(opts.region, d, opts.parquet) for d in days}  # stops before any work if one is partial
    flights = pd.concat([pd.read_parquet(f, columns=["flight_id", "icao", "callsign", "t0", "t1", "origin", "dest",
                                                     "type", "category"]) for f in opts.flights], ignore_index=True)
    flights = flights.drop_duplicates(["icao", "t0"]).reset_index(drop=True)
    flights["flight_id"] = np.arange(len(flights))  # ids repeat across tables
    airports = major_airports(opts.region)
    index = load_index(opts.region, opts.out, site)
    loaded: dict[Path, pd.DataFrame] = {}
    for day in days:
        folders = need[day]
        for f in folders:
            if f not in loaded:
                loaded[f] = cached_holds(f, opts.cache)
        for f in [f for f in loaded if f not in folders]:
            del loaded[f]
        holds = pd.concat([loaded[f] for f in folders if len(loaded[f])], ignore_index=True) \
            if any(len(loaded[f]) for f in folders) else pd.DataFrame()
        neighbours = sorted({p for p in opts.parquet if p.name[:10] >= folders[0].name[:10]
                             and p.name[:10] <= (date.fromisoformat(folders[-1].name[:10]) + timedelta(days=1)).isoformat()})
        doc = process_day(opts.region, day, holds, flights, index, opts.out, neighbours, airports,
                          stills=not opts.no_stills, site=site)
        stills = sum(1 for a in doc["areas"].values() if a["image"])
        print(f"{day}-{opts.region}: {len(doc['areas'])} areas, {stills} stills", file=sys.stderr)


if __name__ == "__main__":
    main()
