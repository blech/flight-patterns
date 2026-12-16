# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = ["numpy", "pandas", "pyarrow>=17"]
# ///
"""Find holding loops (360° or more of turn in a short time and a small area) in converted Parquet.

Usage:
    uv run scripts/find_loops.py parquet/*-us parquet/*-europe -o analysis/holds.parquet

Each row of the output is one hold: one or more consecutive loops by the same aircraft at the same place.
The region of each input is taken from its directory name (…-us, …-europe).
"""

from __future__ import annotations

import argparse
import math
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.dataset as pads

KM_PER_DEG = 111.32
LAND_CUT_S = 120  # a leg ending this close to 00:00 UTC was cut by the day file, not ended by a landing
COLUMNS = ["leg_id", "icao", "t", "lon", "lat", "track", "alt", "callsign", "category", "type"]


def _bearing(lat, lon):
    """Bearing in degrees from each point to the next (last repeats); nan where the aircraft did not move."""
    la = np.radians(lat)
    dlon = np.radians(np.diff(lon))
    y = np.sin(dlon) * np.cos(la[1:])
    x = np.cos(la[:-1]) * np.sin(la[1:]) - np.sin(la[:-1]) * np.cos(la[1:]) * np.cos(dlon)
    b = np.degrees(np.arctan2(y, x))
    b[(x == 0) & (y == 0)] = np.nan
    return np.append(b, b[-1:]) if len(b) else np.full(len(lat), np.nan)


def headings(lat, lon, track):
    h = np.asarray(track, dtype=float).copy()
    miss = ~np.isfinite(h)
    if miss.any():
        h[miss] = _bearing(lat, lon)[miss]
    # carry the last known heading over points that have none
    s = pd.Series(h).ffill().bfill()
    return s.to_numpy()


def _wrap180(d):
    return (d + 180.0) % 360.0 - 180.0


def find_holds(t, lon, lat, track, alt, *, min_turn=360.0, max_loop_s=600.0, max_radius_km=15.0,
               min_radius_km=1.0, merge_gap_s=300.0, max_step_s=60.0, max_climb_ft=3000.0) -> list[dict]:
    """Holds on one leg (arrays in time order). A loop is flown roughly level: a turn that climbs or descends
    more than max_climb_ft is a departure or approach turn, not a hold."""
    t = np.asarray(t, dtype=float)
    n = len(t)
    if n < 3:
        return []
    lat = np.asarray(lat, dtype=float)
    lon = np.asarray(lon, dtype=float)
    alt = np.asarray(alt, dtype=float)
    h = headings(lat, lon, track)
    if not np.isfinite(h).any():
        return []
    dh = _wrap180(np.diff(h))
    dh[~np.isfinite(dh)] = 0.0
    cos0 = math.cos(math.radians(float(np.median(lat))))
    x = lon * KM_PER_DEG * cos0
    y = lat * KM_PER_DEG

    loops = []  # (i, j, sign)
    seg_starts = np.r_[0, np.flatnonzero(np.diff(t) > max_step_s) + 1]
    seg_ends = np.r_[seg_starts[1:], n]
    for a, b in zip(seg_starts, seg_ends):
        if b - a < 3:
            continue
        cum = np.r_[0.0, np.cumsum(dh[a:b - 1])]
        ts = t[a:b]
        absc = np.r_[0.0, np.cumsum(np.abs(dh[a:b - 1]))]
        jend = np.searchsorted(ts, ts + max_loop_s, side="right")
        # necessary condition: enough absolute turning inside the window
        cand = (absc[jend - 1] - absc) >= min_turn
        i = 0
        m = b - a
        while i < m:
            if not cand[i]:
                i += 1
                continue
            w = np.abs(cum[i + 1:jend[i]] - cum[i]) >= min_turn
            if w.any():
                j = i + 1 + int(np.argmax(w))
                xs, ys = x[a + i:a + j + 1], y[a + i:a + j + 1]
                cx, cy = xs.mean(), ys.mean()
                rad = np.max(np.hypot(xs - cx, ys - cy))
                al = alt[a + i:a + j + 1]
                al = al[np.isfinite(al)]
                level = len(al) == 0 or al.max() - al.min() <= max_climb_ft
                if level and min_radius_km <= rad <= max_radius_km:
                    loops.append((a + i, a + j, 1 if cum[j] > cum[i] else -1))
                    i = j
                    continue
            i += 1

    # merge consecutive loops at the same place into holds
    groups: list[list[tuple]] = []
    for lp in loops:
        if groups:
            prev = groups[-1][-1]
            gi = groups[-1][0][0]
            if t[lp[0]] - t[prev[1]] <= merge_gap_s:
                xs = np.r_[x[gi:prev[1] + 1].mean(), x[lp[0]:lp[1] + 1].mean()]
                ys = np.r_[y[gi:prev[1] + 1].mean(), y[lp[0]:lp[1] + 1].mean()]
                if math.hypot(xs[1] - xs[0], ys[1] - ys[0]) <= max_radius_km:
                    groups[-1].append(lp)
                    continue
        groups.append([lp])

    out = []
    for g in groups:
        i, j = g[0][0], g[-1][1]
        xs, ys = x[i:j + 1], y[i:j + 1]
        cx, cy = xs.mean(), ys.mean()
        al = alt[i:j + 1]
        fin = np.isfinite(al)
        sign = sum(s for _, _, s in g)
        out.append(dict(
            t0=float(t[i]), t1=float(t[j]), turns=len(g),
            lat=float(cy / KM_PER_DEG), lon=float(cx / (KM_PER_DEG * cos0)),
            radius_km=float(np.max(np.hypot(xs - cx, ys - cy))),
            alt_min=float(al[fin].min()) if fin.any() else np.nan,
            alt_max=float(al[fin].max()) if fin.any() else np.nan,
            alt_mean=float(al[fin].mean()) if fin.any() else np.nan,
            direction="R" if sign >= 0 else "L",
        ))
    return out


def region_of(path: Path) -> str:
    name = path.name
    return name.rsplit("-", 1)[-1] if "-" in name else name


def holds_in_dir(path: str, index: int, params: dict) -> pd.DataFrame:
    p = Path(path)
    df = pads.dataset(str(p), format="parquet").to_table(columns=COLUMNS).to_pandas()
    df = df.sort_values(["leg_id", "t"], kind="stable").reset_index(drop=True)
    leg = df["leg_id"].to_numpy()
    starts = np.r_[0, np.flatnonzero(leg[1:] != leg[:-1]) + 1]
    ends = np.r_[starts[1:], len(leg)]
    t = df["t"].to_numpy()
    lon = df["lon"].to_numpy(np.float64)
    lat = df["lat"].to_numpy(np.float64)
    track = df["track"].to_numpy(np.float64, na_value=np.nan)
    alt = df["alt"].to_numpy(np.float64, na_value=np.nan)

    # cheap whole-table filter: legs with at least min_turn of absolute heading change within max_loop_s
    h = np.where(np.isfinite(track), track, 0.0)
    dh = np.abs(_wrap180(np.diff(h)))
    dh[leg[1:] != leg[:-1]] = 0.0
    dh[np.diff(t) > params["max_step_s"]] = 0.0
    dh[~(np.isfinite(track[1:]) & np.isfinite(track[:-1]))] = 0.0
    absc = np.r_[0.0, np.cumsum(dh)]
    rank = np.repeat(np.arange(len(starts)), ends - starts).astype(np.float64)
    key = rank * 1e7 + (t - t.min())
    jend = np.searchsorted(key, key + params["max_loop_s"], side="right")
    win = absc[jend - 1] - absc
    cand_legs = np.unique(rank[win >= params["min_turn"]]).astype(int)
    # legs with missing tracks can't be prefiltered by track; check them in full
    no_track = np.unique(rank[~np.isfinite(track)]).astype(int)
    cand_legs = np.union1d(cand_legs, no_track)

    rows = []
    for k in cand_legs:
        a, b = starts[k], ends[k]
        for hold in find_holds(t[a:b], lon[a:b], lat[a:b], track[a:b], alt[a:b], **params):
            hold.update(leg_id=int(leg[a]) + (index << 44), icao=df.at[a, "icao"], callsign=df.at[a, "callsign"],
                        category=df.at[a, "category"], type=df.at[a, "type"], region=region_of(p),
                        source=p.name,
                        # where the leg ends: a landing, or the end of the UTC day's file (land_cut)
                        land_t=float(t[b - 1]), land_lat=float(lat[b - 1]), land_lon=float(lon[b - 1]),
                        land_alt=float(alt[b - 1]),
                        land_cut=bool(t[b - 1] >= (t[b - 1] // 86400 + 1) * 86400 - LAND_CUT_S))
            rows.append(hold)
    return pd.DataFrame(rows)


DEFAULTS = dict(min_turn=360.0, max_loop_s=600.0, max_radius_km=15.0, min_radius_km=1.0, merge_gap_s=300.0,
                max_step_s=60.0, max_climb_ft=3000.0)  # find_holds' defaults, as the command line has them


def holds_for_dir(path: Path) -> pd.DataFrame:
    """One converter output's holds with the default parameters."""
    return holds_in_dir(str(path), 0, DEFAULTS)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("parquet", type=Path, nargs="+", help="Parquet directories from traces_to_parquet.py")
    ap.add_argument("-o", "--out", type=Path, required=True, help="output holds table (.parquet)")
    ap.add_argument("--min-turn", type=float, default=360.0, help="degrees of turn that make a loop (default 360)")
    ap.add_argument("--max-loop", type=float, default=600.0, help="longest time for one loop, seconds (default 600)")
    ap.add_argument("--max-radius", type=float, default=15.0, help="largest loop radius, km (default 15)")
    ap.add_argument("--min-radius", type=float, default=1.0,
                    help="smallest loop radius, km; rejects GPS jitter and turns on the ground (default 1)")
    ap.add_argument("--max-climb", type=float, default=3000.0,
                    help="most altitude change within one loop, ft; rejects climbing or descending turns (default 3000)")
    ap.add_argument("--merge-gap", type=float, default=300.0,
                    help="loops this close in time (s) and place merge into one hold (default 300)")
    ap.add_argument("--max-step", type=float, default=60.0, help="a gap longer than this (s) breaks a turn (default 60)")
    ap.add_argument("-j", "--jobs", type=int, default=4, help="input directories processed at once (default 4)")
    opts = ap.parse_args(argv)
    params = dict(min_turn=opts.min_turn, max_loop_s=opts.max_loop, max_radius_km=opts.max_radius,
                  min_radius_km=opts.min_radius, merge_gap_s=opts.merge_gap, max_step_s=opts.max_step,
                  max_climb_ft=opts.max_climb)

    t0 = time.time()
    parts = []
    with ProcessPoolExecutor(max_workers=min(opts.jobs, len(opts.parquet))) as pool:
        futs = [pool.submit(holds_in_dir, str(p), i, params) for i, p in enumerate(opts.parquet)]
        for p, f in zip(opts.parquet, futs):
            df = f.result()
            print(f"{p.name}: {len(df):,} holds  ({time.time() - t0:.0f}s)", file=sys.stderr)
            parts.append(df)
    df = pd.concat([d for d in parts if len(d)], ignore_index=True) if any(len(d) for d in parts) else pd.DataFrame()
    opts.out.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(opts.out, index=False)
    print(f"wrote {len(df):,} holds to {opts.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
