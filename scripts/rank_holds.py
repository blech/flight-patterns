# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = ["numpy", "pandas", "pyarrow>=17"]
# ///
"""Rank unusual holding stacks and recurring holding places from find_loops.py output.

Usage:
    uv run scripts/rank_holds.py analysis/holds.parquet --days 2026-11-12..2026-11-15 -o analysis/

Writes places.csv (where holds recur, one row per holding fix), holds_placed.parquet (the holds used, with
place_id), daily_peaks.csv (each place's biggest stack per local day), area_peaks.csv (the same counted across each
airport area) and events.csv (per region, each area's best day, ranked by how far its stack exceeded its usual).
"""

from __future__ import annotations

import argparse
import math
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from airports import (T100_DB, T_AVIA_DB, Airport, airport_info, km_between, landing_codes, major_airports,
                      nearest, tz_near, REGION_BBOX)

AIRLINER_CATEGORIES = ["A3", "A4", "A5"]
KM_PER_DEG = 111.32


def _leader_clusters(lat: np.ndarray, lon: np.ndarray, radius_km: float, passes: int = 3) -> np.ndarray:
    """Assign points to centres no more than radius_km away (no chaining); centres move to their members' mean.
    Centres are kept in a grid of radius-sized cells, so each point only checks its neighbouring cells."""
    labels = np.full(len(lat), -1)
    cos = np.cos(np.radians(lat))
    centres: list[tuple[float, float]] = []
    for _ in range(passes):
        if centres:
            k = labels
            n = np.bincount(k, minlength=len(centres))
            keep = n > 0
            clat = np.bincount(k, weights=lat, minlength=len(centres))[keep] / n[keep]
            clon = np.bincount(k, weights=lon, minlength=len(centres))[keep] / n[keep]
            centres = list(zip(clat, clon))
        cell = radius_km / KM_PER_DEG  # degrees of latitude per cell; longitude cells widened by 1/cos below
        grid: dict[tuple[int, int], list[int]] = {}

        def key(la, lo):
            return int(la // cell), int(lo * max(math.cos(math.radians(la)), 0.1) // cell)

        for j, (la, lo) in enumerate(centres):
            grid.setdefault(key(la, lo), []).append(j)
        labels = np.full(len(lat), -1)
        for i in range(len(lat)):
            ky, kx = key(lat[i], lon[i])
            best, best_d = -1, radius_km
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    for j in grid.get((ky + dy, kx + dx), ()):
                        cla, clo = centres[j]
                        d = math.hypot((cla - lat[i]) * KM_PER_DEG, (clo - lon[i]) * KM_PER_DEG * cos[i])
                        if d <= best_d:
                            best, best_d = j, d
            if best < 0:
                centres.append((lat[i], lon[i]))
                best = len(centres) - 1
                grid.setdefault((ky, kx), []).append(best)
            labels[i] = best
    _, labels = np.unique(labels, return_inverse=True)
    return labels


def local_day(ts: float, tz: ZoneInfo, day_start: str = "03:00") -> str:
    h, m = (int(v) for v in day_start.split(":"))
    return (datetime.fromtimestamp(ts, tz) - timedelta(hours=h, minutes=m)).date().isoformat()


def _landings(holds: pd.DataFrame, airports: list[Airport], t100_db: Path) -> None:
    """Add land_code (airport the hold's leg ended at, or None) and land_area to holds, in place."""
    if "land_lat" in holds:
        cut = holds["land_cut"].fillna(False).to_numpy(bool) if "land_cut" in holds else np.zeros(len(holds), bool)
        codes = landing_codes(holds["land_lat"].to_numpy(float), holds["land_lon"].to_numpy(float),
                              holds["land_alt"].to_numpy(float), airports, t100_db)
        codes = [None if c else code for c, code in zip(cut, codes)]
    else:
        codes = [None] * len(holds)
    area_of = {a.code: a.area for a in airports}
    holds["land_code"] = codes
    holds["land_area"] = [area_of.get(c, c) if c else None for c in codes]


def _area_label(code: str, airports: list[Airport], t100_db: Path) -> tuple[str, str, str]:
    """(area, area name, tz) for the airport a place's aircraft land at."""
    for a in airports:
        if a.code == code:
            return a.area, a.area_name, a.tz
    info = airport_info(code, t100_db)
    return code, (info[1] or info[0]) if info else code, info[4] if info else "UTC"


ATTACH_KM = 250.0  # a holding fix belongs to a landing airport only within this distance (O'Hare's are ~170 km out)


def places(holds: pd.DataFrame, airports: list[Airport], cluster_km: float = 10.0,
           t100_db: Path = T100_DB, attach_km: float = ATTACH_KM) -> pd.DataFrame:
    """Cluster holds into places (adds holds['place_id'], 'land_code', 'land_area' in place); one row per place.
    A place belongs to the area most of its aircraft land in, counting landings within attach_km; otherwise the
    nearest major airport's (within 150 km), else it is labelled by its coordinates."""
    holds["place_id"] = -1
    _landings(holds, airports, t100_db)
    rows = []
    next_id = 0
    for region, g in holds.groupby("region", sort=True):
        g = g.sort_values("t0")
        labels = _leader_clusters(g["lat"].to_numpy(float), g["lon"].to_numpy(float), cluster_km)
        holds.loc[g.index, "place_id"] = labels + next_id
        reg_airports = [a for a in airports if a.region == region] or airports
        for k in range(labels.max() + 1):
            m = g[labels == k]
            lat, lon = float(m["lat"].mean()), float(m["lon"].mean())
            known = m[m["land_area"].notna()]
            if len(known):  # only landings near the place say whose holding fix it is
                km = np.hypot((known["land_lat"] - lat) * KM_PER_DEG,
                              (known["land_lon"] - lon) * KM_PER_DEG * math.cos(math.radians(lat)))
                known = known[km.to_numpy() <= attach_km]
            if len(known):
                area = known["land_area"].value_counts().idxmax()
                airport = known[known["land_area"] == area]["land_code"].value_counts().idxmax()
                _, area_name, tz = _area_label(airport, reg_airports, t100_db)
            else:
                ap, _ = nearest(reg_airports, lat, lon)
                if ap is None:
                    label = f"{lat:.2f},{lon:.2f}"
                    airport, area, area_name, tz = label, label, label, tz_near(lat, lon, t100_db)
                else:
                    airport, area, area_name, tz = ap.code, ap.area, ap.area_name, ap.tz
            rows.append(dict(place_id=next_id + k, region=region, lat=lat, lon=lon, airport=airport, area=area,
                             area_name=area_name, tz=tz, holds=len(m), aircraft=m["icao"].nunique(),
                             alt_min=float(m["alt_min"].min()), alt_max=float(m["alt_max"].max())))
        next_id += labels.max() + 1
    return pd.DataFrame(rows)


def _peak(intervals: list[tuple[float, float, str]], merge_gap_s: float = 300.0) -> tuple[int, float]:
    """Most distinct aircraft holding at once, and the middle of the first moment it is reached."""
    merged = []
    by_ac: dict[str, list] = {}
    for a, b, ac in intervals:
        by_ac.setdefault(ac, []).append((a, b))
    for ivs in by_ac.values():
        ivs.sort()
        cur = list(ivs[0])
        for a, b in ivs[1:]:
            if a - cur[1] <= merge_gap_s:
                cur[1] = max(cur[1], b)
            else:
                merged.append(tuple(cur))
                cur = [a, b]
        merged.append(tuple(cur))
    ev = sorted([(a, 1) for a, _ in merged] + [(b, -1) for _, b in merged], key=lambda e: (e[0], e[1]))
    best, best_t, n = 0, math.nan, 0
    for k, (tt, d) in enumerate(ev):
        n += d
        if n > best:
            best = n
            nxt = ev[k + 1][0] if k + 1 < len(ev) else tt
            best_t = (tt + nxt) / 2
    return best, best_t


def daily_peaks(holds: pd.DataFrame, places_df: pd.DataFrame, days: list[str], day_start: str = "03:00") -> pd.DataFrame:
    """Biggest stack per place and local day; every day in `days` gets a row (peak 0 when no holds).
    Also fills places_df's usual_peak, max_peak, max_peak_day and days_with_holds."""
    tzs = {r.place_id: ZoneInfo(r.tz) for r in places_df.itertuples()}
    rows = []
    for pid, g in holds.groupby("place_id"):
        tz = tzs[pid]
        dayof = g["t0"].map(lambda x: local_day(x, tz, day_start))
        found = {}
        for d, gd in g.groupby(dayof):
            found[d] = _peak(list(zip(gd["t0"], gd["t1"], gd["icao"])))
        for d in sorted(set(days) | set(found)):
            p, pt = found.get(d, (0, math.nan))
            rows.append(dict(place_id=pid, day=d, peak=p, peak_t=pt))
    pk = pd.DataFrame(rows)
    inspan = pk[pk["day"].isin(days)] if days else pk
    stats = inspan.groupby("place_id")["peak"].agg(usual_peak="median")
    best = pk.sort_values(["peak", "day"], ascending=[False, True]).drop_duplicates("place_id").set_index("place_id")
    places_df["usual_peak"] = places_df["place_id"].map(stats["usual_peak"]).fillna(0.0)
    places_df["max_peak"] = places_df["place_id"].map(best["peak"])
    places_df["max_peak_day"] = places_df["place_id"].map(best["day"])
    places_df["days_with_holds"] = places_df["place_id"].map(pk[pk.peak > 0].groupby("place_id").size()).fillna(0)
    places_df["days_with_holds"] = places_df["days_with_holds"].astype(int)
    return pk


MIN_WIDTH_KM = 250.0  # event boxes are at least this wide, so most events share a scale


def _bbox(lats, lons, pad=0.15, min_km=40.0, aspect=16 / 9, min_width_km=MIN_WIDTH_KM):
    """A box around the points, padded, at least min_km tall and min_width_km wide, widened or heightened to aspect
    (width / height)."""
    s, n, w, e = min(lats), max(lats), min(lons), max(lons)
    clat = (s + n) / 2
    kx = KM_PER_DEG * math.cos(math.radians(clat))
    wkm = (e - w) * kx * (1 + 2 * pad)
    hkm = max((n - s) * KM_PER_DEG * (1 + 2 * pad), min_km)
    wkm = max(wkm, min_width_km)
    if aspect:
        wkm, hkm = max(wkm, hkm * aspect), max(hkm, wkm / aspect)
    else:
        wkm = max(wkm, min_km)
    hw, hh = wkm / 2 / kx, hkm / 2 / KM_PER_DEG
    cx, cy = (w + e) / 2, clat
    return cx - hw, cy - hh, cx + hw, cy + hh


def area_peaks(holds: pd.DataFrame, places_df: pd.DataFrame, days: list[str], day_start: str = "03:00") -> pd.DataFrame:
    """Biggest stack per airport area and local day, counting aircraft holding anywhere in the area (several fixes
    feed one airport, and a render shows them all). Every day in `days` gets a row; peak 0 when no holds."""
    pl = places_df.set_index("place_id")
    area = holds["place_id"].map(pl["area"])
    # an area's clock: the time zone of its busiest place
    tz_of = places_df.sort_values("holds", ascending=False).drop_duplicates("area").set_index("area")["tz"]
    rows = []
    for ar, g in holds.groupby(area):
        tz = ZoneInfo(tz_of[ar])
        found = {}
        for d, gd in g.groupby(g["t0"].map(lambda x: local_day(x, tz, day_start))):
            found[d] = _peak(list(zip(gd["t0"], gd["t1"], gd["icao"])))
        for d in sorted(set(days) | set(found)):
            pk, pt = found.get(d, (0, math.nan))
            rows.append(dict(area=ar, day=d, peak=pk, peak_t=pt))
    out = pd.DataFrame(rows)
    inspan = out[out["day"].isin(days)] if days else out
    out["usual_peak"] = out["area"].map(inspan.groupby("area")["peak"].median()).fillna(0.0)
    return out


def event_window(w: pd.DataFrame, peak_t: float, airport: tuple[float, float] | None, area: str,
                 window_s: float = 7200, cap_s: float = 10800, aspect: float | None = 16 / 9) -> dict:
    """One area's event around peak_t, from w, its holds overlapping the first window_s (with land_t, land_lat,
    land_lon, land_code, land_area, land_cut). The window starts window_s/2 before the peak and runs until every
    aircraft in w has landed (at most cap_s after the peak, or the cap outright if a landing was cut at midnight);
    the box covers the holds, the airport (lat, lon) and the landings. landings and diverted: {code: aircraft} that
    landed inside and outside the area."""
    t_end = peak_t + window_s / 2
    last = w.sort_values("t1").drop_duplicates("icao", keep="last")
    if "land_t" in last:
        if last.get("land_cut", pd.Series(False, index=last.index)).fillna(False).astype(bool).any():
            t_end = peak_t + cap_s
        else:
            t_end = min(max(t_end, float(last["land_t"].max())), peak_t + cap_s)
    lats, lons = list(w["lat"]), list(w["lon"])
    if airport:
        lats.append(airport[0])
        lons.append(airport[1])
    landed = last[last["land_code"].notna()] if "land_code" in last else last.iloc[0:0]
    lats += list(landed["land_lat"]) if len(landed) else []
    lons += list(landed["land_lon"]) if len(landed) else []
    bw, bs, be, bn = _bbox(lats, lons, aspect=aspect)
    here = landed[landed["land_area"] == area]["land_code"].value_counts()
    away = landed[landed["land_area"] != area]["land_code"].value_counts()
    return dict(t_start=peak_t - window_s / 2, t_end=t_end, bbox_w=bw, bbox_s=bs, bbox_e=be, bbox_n=bn,
                landings={str(c): int(n) for c, n in here.items()}, diverted={str(c): int(n) for c, n in away.items()})


def events(places_df: pd.DataFrame, holds: pd.DataFrame, airports: list[Airport], days: list[str],
           window_s: float = 7200, top: int = 20, cap_s: float = 10800, aspect: float | None = 16 / 9,
           peaks: pd.DataFrame | None = None) -> pd.DataFrame:
    """Each area's best day, scored as the area's peak stack minus its usual (median daily peak); top per region.
    The window starts window_s/2 before the peak and runs until every aircraft holding in its first window_s has
    landed (at most cap_s after the peak); the box covers the holds, the area's airport and those landings."""
    ap = (area_peaks(holds, places_df, days) if peaks is None else peaks).copy()
    ap["score"] = ap["peak"] - ap["usual_peak"]
    above = ap[ap["peak"] > ap["usual_peak"]]
    best = ap[ap["peak"] > 0].sort_values(["score", "peak", "day"], ascending=[False, False, True]) \
        .drop_duplicates("area")
    pl = places_df.set_index("place_id")
    area_of = holds["place_id"].map(pl["area"])
    busiest = {}
    for a in airports:
        if a.area not in busiest or a.passengers > busiest[a.area].passengers:
            busiest[a.area] = a
    rows = []
    for r in best.itertuples():
        t_hold_end = r.peak_t + window_s / 2
        w = holds[(area_of == r.area) & (holds["t1"] >= r.peak_t - window_s / 2) & (holds["t0"] <= t_hold_end)]
        main_place = int(w["place_id"].value_counts().idxmax())
        p = pl.loc[main_place]
        main_code = busiest[r.area].code if r.area in busiest else p["airport"]
        info = (busiest[r.area].lat, busiest[r.area].lon) if r.area in busiest else \
            (airport_info(main_code)[2:4] if airport_info(main_code) else None)
        win = event_window(w, r.peak_t, info, r.area, window_s, cap_s, aspect)
        other = above[(above["area"] == r.area) & (above["day"] != r.day)]["day"].nunique()
        rows.append(dict(region=p["region"], area=r.area, area_name=p["area_name"], place_id=main_place, day=r.day,
                         peak_t=r.peak_t, peak=int(r.peak), usual_peak=float(r.usual_peak), score=float(r.score),
                         other_days_above=int(other), t_start=win["t_start"], t_end=win["t_end"],
                         bbox_w=win["bbox_w"], bbox_s=win["bbox_s"], bbox_e=win["bbox_e"], bbox_n=win["bbox_n"],
                         alt_min=float(w["alt_min"].min()), alt_max=float(w["alt_max"].max()),
                         airport=main_code, tz=p["tz"], lat=float(w["lat"].mean()), lon=float(w["lon"].mean()),
                         landings=" · ".join(f"{c} {n}" for c, n in win["landings"].items()),
                         diverted=" · ".join(f"{c} {n}" for c, n in win["diverted"].items())))
    ev = pd.DataFrame(rows)
    if ev.empty:
        return ev
    ev = ev.sort_values(["region", "score", "peak"], ascending=[True, False, False])
    return ev.groupby("region", sort=True).head(top).reset_index(drop=True)


def parse_days(spec: str) -> list[str]:
    a, _, b = spec.partition("..")
    d0 = date.fromisoformat(a)
    d1 = date.fromisoformat(b) if b else d0
    return [(d0 + timedelta(days=k)).isoformat() for k in range((d1 - d0).days + 1)]


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("holds", type=Path, help="holds table from find_loops.py")
    ap.add_argument("--days", required=True, help="local days the data covers, YYYY-MM-DD..YYYY-MM-DD")
    ap.add_argument("-o", "--out", type=Path, default=Path("analysis"), help="output folder (default analysis/)")
    ap.add_argument("--categories", default=",".join(AIRLINER_CATEGORIES), help="comma list or 'all' (default A3,A4,A5)")
    ap.add_argument("--cluster-km", type=float, default=10.0, help="place radius, km (default 10)")
    ap.add_argument("--window", type=float, default=120, help="event window, minutes, centred on the peak (default 120)")
    ap.add_argument("--top", type=int, default=20, help="events per region (default 20)")
    ap.add_argument("--major-n", type=int, default=100, help="major airports per region (default 100)")
    ap.add_argument("--t100-db", type=Path, default=T100_DB)
    ap.add_argument("--t-avia-db", type=Path, default=T_AVIA_DB)
    opts = ap.parse_args(argv)

    holds = pd.read_parquet(opts.holds)
    if opts.categories != "all":
        cats = [c.strip() for c in opts.categories.split(",") if c.strip()]
        holds = holds[holds["category"].isin(cats)]
    holds = holds.reset_index(drop=True)
    if holds.empty:
        sys.exit("no holds match the categories")
    airports = []
    for region in sorted(holds["region"].unique()):
        if region in REGION_BBOX:
            airports += major_airports(region, opts.t100_db, opts.t_avia_db, opts.major_n)
    days = parse_days(opts.days)
    pl = places(holds, airports, opts.cluster_km, opts.t100_db)
    pk = daily_peaks(holds, pl, days)
    opts.out.mkdir(parents=True, exist_ok=True)
    ap = area_peaks(holds, pl, days)
    ap.to_csv(opts.out / "area_peaks.csv", index=False)
    ev = events(pl, holds, airports, days, opts.window * 60, opts.top, peaks=ap)
    pl.sort_values(["region", "days_with_holds", "holds"], ascending=[True, False, False]).to_csv(
        opts.out / "places.csv", index=False)
    pk.to_csv(opts.out / "daily_peaks.csv", index=False)
    ev.to_csv(opts.out / "events.csv", index=False)
    holds.to_parquet(opts.out / "holds_placed.parquet", index=False)  # the filtered holds, with place_id
    print(f"{len(holds):,} holds, {len(pl):,} places, {len(ev)} events -> {opts.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
