# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = ["numpy", "pandas", "pyarrow>=17", "pyproj", "orjson"]
# ///
"""Find when the busiest airports switch runway direction (SFO from landing on 28 to landing on 19, say).

Usage:
    uv run scripts/runway_flow.py parquet/2026-11-*-us --region us -o analysis/runway/
    uv run scripts/runway_flow.py parquet/2026-11-*-us --region us --airports SFO,LAX -o analysis/runway/

Every leg near an airport (within its farthest runway end + 3 km, at least 6 km) and below field elevation +
1,500 ft is a movement: an arrival if it descends, a departure if it climbs, on the runway direction its track lines
up with (runway_dirs.py, from OpenStreetMap). The flow is decided by arrivals, which land into wind: arrivals go in
15-minute bins, a bin is labelled with a direction holding 75% of its arrivals, and a run of one label lasting an
hour with 8 arrivals is an episode. Two consecutive episodes with different directions are a switch; the changeover
runs from the last arrival of the first to the first arrival of the second. Each switch gets a window before and
after (an hour, stretched until it holds 20 movements, at most 3 h) and the pattern of arrivals and departures in
each.

Writes, in -o, per region: movements-<region>.parquet, episodes-<region>.csv, switches-<region>.csv (with
`player_view`, the browser player's #zoom/x/y for the airport, and `player_url`, a patterns.husk.org link 15 min
before the changeover) and sources-<region>.json (the folders read, in
order: leg ids depend on it, and runway_report.py checks it).
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pyarrow.compute as pc
import pyarrow.dataset as pads
from pyproj import Transformer

import airports as ap
import runway_dirs
from flightgeo import VIEWS, extent_for

AIRLINERS = ["A3", "A4", "A5"]
MAX_AGL = 1500.0   # ft above the field: approach and climb-out near the runway
MIN_RADIUS = 6.0   # km
CLIMB = 2.0        # ft/s: slower than this either way is neither an arrival nor a departure
TOL = 25.0         # degrees between a track and a runway direction


def _km(lat, lon, lat0, lon0):
    k = math.cos(math.radians(lat0))
    return np.hypot((lat - lat0) * 111.32, (lon - lon0) * 111.32 * k)


def classify(df: pd.DataFrame, lat: float, lon: float, elev: float, dirs: dict[str, float], radius_km: float,
             max_agl: float = MAX_AGL, min_points: int = 4) -> pd.DataFrame:
    """Movements [leg, icao, t, kind ("arr"/"dep"), dir] from points [leg, icao, t, lat, lon, alt, track]."""
    p = df[(_km(df["lat"].to_numpy(), df["lon"].to_numpy(), lat, lon) <= radius_km) &
           (df["alt"] <= elev + max_agl)].copy()
    cols = ["leg", "icao", "t", "kind", "dir"]
    if p.empty:
        return pd.DataFrame(columns=cols)
    g = p.groupby("leg")
    p["dt"] = p["t"] - g["t"].transform("min")
    tr = np.radians(p["track"].to_numpy(float))
    p["s"], p["c"] = np.sin(tr), np.cos(tr)
    p["dt2"], p["dta"] = p["dt"] ** 2, p["dt"] * p["alt"]
    a = p.groupby("leg").agg(n=("t", "size"), icao=("icao", "first"), t=("t", "median"), sdt=("dt", "sum"),
                             sa=("alt", "sum"), sdt2=("dt2", "sum"), sdta=("dta", "sum"), s=("s", "mean"),
                             c=("c", "mean"))
    a = a[a["n"] >= min_points]
    var = a["sdt2"] - a["sdt"] ** 2 / a["n"]
    slope = (a["sdta"] - a["sdt"] * a["sa"] / a["n"]) / var.where(var > 0)
    a["kind"] = np.where(slope > CLIMB, "dep", np.where(slope < -CLIMB, "arr", None))
    track = np.degrees(np.arctan2(a["s"], a["c"])) % 360
    a["dir"] = [runway_dirs.nearest(h, dirs, TOL) for h in track]
    a = a[a["kind"].notna() & a["dir"].notna()].reset_index()
    return a[cols].sort_values("t").reset_index(drop=True)


def episodes(t, d, bin_s: float = 900, share: float = 0.75, min_s: float = 3600, min_n: int = 8) -> list[dict]:
    """Spans of one arrival direction: [{"dir", "t0", "t1", "n"}] in time order, t0/t1 its first and last arrival."""
    t, d = np.asarray(t, float), np.asarray(d, object)
    o = np.argsort(t, kind="stable")
    t, d = t[o], d[o]
    b = np.floor(t / bin_s).astype(np.int64)
    runs: list[dict] = []
    for k in np.unique(b):
        sel = b == k
        names, counts = np.unique(d[sel], return_counts=True)
        top = counts.argmax()
        if counts[top] < share * sel.sum():
            continue  # mixed: neither ends nor breaks a run
        if runs and runs[-1]["dir"] == names[top]:
            runs[-1]["last"] = k
        else:
            runs.append({"dir": names[top], "first": k, "last": k})
    eps: list[dict] = []
    for r in runs:
        sel = (b >= r["first"]) & (b <= r["last"]) & (d == r["dir"])
        e = {"dir": str(r["dir"]), "t0": float(t[sel].min()), "t1": float(t[sel].max()), "n": int(sel.sum())}
        if e["t1"] - e["t0"] < min_s or e["n"] < min_n:
            continue
        if eps and eps[-1]["dir"] == e["dir"]:  # a short interruption between two runs of one direction
            eps[-1]["t1"], eps[-1]["n"] = e["t1"], eps[-1]["n"] + e["n"]
        else:
            eps.append(e)
    return eps


def switches(movs: pd.DataFrame, eps: list[dict], win_s: float = 3600, min_moves: int = 20,
             max_s: float = 3 * 3600, step: float = 900) -> list[dict]:
    """A switch between each pair of consecutive episodes, with the windows before and after it."""
    t = np.sort(movs["t"].to_numpy(float))

    def count(a, b):
        return int(np.searchsorted(t, b, side="right") - np.searchsorted(t, a, side="left"))

    out = []
    for a, b in zip(eps, eps[1:]):
        c0, c1 = a["t1"], b["t0"]
        lo = c0 - win_s
        while count(lo, c0) < min_moves and c0 - lo < max_s and lo > a["t0"]:
            lo -= step
        hi = c1 + win_s
        while count(c1, hi) < min_moves and hi - c1 < max_s and hi < b["t1"]:
            hi += step
        lo, hi = max(lo, a["t0"]), min(hi, b["t1"])
        inside = t[(t >= c0) & (t <= c1)]
        gap = float(np.diff(np.r_[c0, inside, c1]).max()) if c1 > c0 else 0.0
        out.append(dict(from_dir=a["dir"], to_dir=b["dir"], change_t0=c0, change_t1=c1, gap_s=gap,
                        before_t0=lo, before_t1=c0, after_t0=c1, after_t1=hi,
                        n_before=count(lo, c0), n_after=count(c1, hi)))
    return out


def turn(a: str, b: str, dirs: dict[str, float]) -> int:
    """Degrees between two runway directions (180 for a reversal, 90 for SFO's 28 to 19)."""
    return int(round(abs((dirs[a] - dirs[b] + 180) % 360 - 180)))


def pattern(movs: pd.DataFrame, t0: float, t1: float) -> str:
    """"arr 28 52 · dep 01 40, 28 9": directions used in [t0, t1] by kind, busiest first."""
    m = movs[(movs["t"] >= t0) & (movs["t"] <= t1)]
    parts = []
    for kind in ("arr", "dep"):
        c = m[m["kind"] == kind]["dir"].value_counts()
        c = sorted(c.items(), key=lambda kv: (-kv[1], kv[0]))
        if c:
            parts.append(f"{kind} " + ", ".join(f"{k} {n}" for k, n in c))
    return " · ".join(parts)


def player_view(lat: float, lon: float, region: str, box_km: float = 80.0) -> str:
    """The browser player's #zoom/x/y for a box_km-wide view centred on a point (x, y in km in the region view's
    projection; zoom 1 fits the whole region, so this is exact for a window of the region's shape)."""
    view = VIEWS[region]
    tr = Transformer.from_crs("EPSG:4326", view["proj"], always_xy=True)
    x, y = tr.transform(lon, lat)
    x0, _, x1, _ = extent_for(view, tr)
    zoom = min(64.0, max(1.0, (x1 - x0) / (box_km * 1000)))
    return f"#{zoom:.2f}/{x / 1000:.2f}/{y / 1000:.2f}"


SITE = "https://patterns.husk.org/"
DAY_START = (3, 0)  # export_web.py's --day-start: each export runs 03:00 to 03:00 on the region view's clock


LEAD_S = 900.0  # links start this long before the changeover, so trails have built up


def player_link(t: float, lat: float, lon: float, region: str, lead_s: float = LEAD_S, site: str = SITE) -> str:
    """A link to the browser player at lead_s before t, framed on the airport. The player's ?t= is clock time in
    the export's zone (the region view's, not the airport's) and ?data= the export whose 03:00-03:00 day holds it."""
    local = datetime.fromtimestamp(t - lead_s, timezone.utc).astimezone(ZoneInfo(VIEWS[region]["tz"]))
    day = (local - timedelta(hours=DAY_START[0], minutes=DAY_START[1])).date()
    return f"{site}?data={day}-{region}&t={local:%H%M}{player_view(lat, lon, region)}"


def load(paths: list[Path], boxes: list[tuple], max_alt: float, categories) -> pd.DataFrame:
    """Points inside any of the boxes (w, s, e, n) below max_alt, from every folder; leg ids kept apart per folder."""
    filt = None
    for w, s, e, n in boxes:
        f = (pc.field("lon") >= w) & (pc.field("lon") <= e) & (pc.field("lat") >= s) & (pc.field("lat") <= n)
        filt = f if filt is None else filt | f
    filt = filt & (pc.field("alt") <= max_alt)
    if categories:
        filt = filt & pc.field("category").isin(categories)
    frames = []
    for i, p in enumerate(paths):
        f = pads.dataset(str(p), format="parquet").to_table(
            columns=["icao", "leg_id", "t", "lat", "lon", "alt", "track"], filter=filt).to_pandas()
        f["leg"] = f.pop("leg_id") + (i << 44)
        frames.append(f)
    return pd.concat(frames, ignore_index=True)


def _iso(t: float, tz: ZoneInfo | None = None) -> str:
    d = datetime.fromtimestamp(t, timezone.utc)
    return (d.astimezone(tz) if tz else d).strftime("%Y-%m-%d %H:%M" + ("" if tz else "Z"))


def main(argv=None) -> None:
    ap_ = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap_.add_argument("paths", nargs="+", type=Path, help="Parquet folders, consecutive days of one region")
    ap_.add_argument("--region", choices=sorted(ap.REGION_BBOX), required=True)
    ap_.add_argument("--top", type=int, default=10, help="the region's busiest airports (default 10)")
    ap_.add_argument("--airports", help="comma-separated IATA codes instead of --top")
    ap_.add_argument("--categories", default=",".join(AIRLINERS), help="ADS-B categories, or 'all'")
    ap_.add_argument("-o", "--out", type=Path, default=Path("analysis/runway"))
    a = ap_.parse_args(argv)
    cats = None if a.categories == "all" else a.categories.split(",")

    majors = ap.major_airports(a.region)
    if a.airports:
        want = [c.strip().upper() for c in a.airports.split(",")]
        chosen = [m for m in majors if m.code in want]
        missing = sorted(set(want) - {m.code for m in chosen})
        if missing:
            print(f"warning: not among the region's major airports: {', '.join(missing)}", file=sys.stderr)
    else:
        chosen = majors[:a.top]
    elev = ap._elevations(ap.T100_DB)
    sites = []
    for m in chosen:
        dirs = runway_dirs.directions(m.lat, m.lon)
        if not dirs:
            print(f"warning: no runways found near {m.code}; skipped", file=sys.stderr)
            continue
        radius = max(MIN_RADIUS, runway_dirs.reach_km(m.lat, m.lon) + 3.0)
        dlat, dlon = radius / 111.32, radius / (111.32 * math.cos(math.radians(m.lat)))
        sites.append((m, dirs, radius, elev.get(m.code, 0.0), (m.lon - dlon, m.lat - dlat, m.lon + dlon, m.lat + dlat)))
    if not sites:
        sys.exit("no airports to look at")
    paths = sorted(a.paths)
    pts = load(paths, [s[4] for s in sites], max(s[3] for s in sites) + MAX_AGL, cats)
    print(f"{len(pts):,} low points near {len(sites)} airports from {len(paths)} folders", file=sys.stderr)

    all_movs, all_eps, rows = [], [], []
    for m, dirs, radius, el, (w, s, e, n) in sites:
        box = pts[(pts["lon"] >= w) & (pts["lon"] <= e) & (pts["lat"] >= s) & (pts["lat"] <= n)]
        movs = classify(box, m.lat, m.lon, el, dirs, radius)
        movs.insert(0, "airport", m.code)
        arr = movs[movs["kind"] == "arr"]
        eps = episodes(arr["t"], arr["dir"])
        sw = switches(movs, eps)
        tz = ZoneInfo(m.tz)
        print(f"{m.code}: {len(movs):,} movements, {len(eps)} episodes, {len(sw)} switches "
              f"(directions {', '.join(sorted(dirs))})", file=sys.stderr)
        all_movs.append(movs)
        all_eps += [dict(region=a.region, airport=m.code, **ep, t0_utc=_iso(ep["t0"]), t1_utc=_iso(ep["t1"]))
                    for ep in eps]
        for x in sw:
            rows.append(dict(region=a.region, airport=m.code, name=m.name, **x,
                             turn_deg=turn(x["from_dir"], x["to_dir"], dirs),
                             change_utc=_iso(x["change_t0"]), change_local=_iso(x["change_t0"], tz),
                             change_end_local=_iso(x["change_t1"], tz), tz=m.tz,
                             before=pattern(movs, x["before_t0"], x["before_t1"]),
                             after=pattern(movs, x["after_t0"], x["after_t1"]),
                             lat=m.lat, lon=m.lon, radius_km=radius,
                             player_view=player_view(m.lat, m.lon, a.region),
                             player_url=player_link(x["change_t0"], m.lat, m.lon, a.region)))
    a.out.mkdir(parents=True, exist_ok=True)
    pd.concat(all_movs, ignore_index=True).to_parquet(a.out / f"movements-{a.region}.parquet")
    pd.DataFrame(all_eps).to_csv(a.out / f"episodes-{a.region}.csv", index=False)
    pd.DataFrame(rows).to_csv(a.out / f"switches-{a.region}.csv", index=False)
    # leg ids depend on the folders and their order: the report checks it reads the same ones
    (a.out / f"sources-{a.region}.json").write_text(json.dumps([str(p.resolve()) for p in paths]))
    print(f"{len(rows)} switches -> {a.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
