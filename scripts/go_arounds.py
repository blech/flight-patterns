# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = ["numpy", "pandas", "pyarrow>=17"]
# ///
"""Find go-arounds (an approach that gets low near a major airport, then climbs away without landing) in converted
Parquet.

Usage:
    uv run scripts/go_arounds.py parquet/2026-11-18-us -o analysis/go-arounds-2026-11-18-us.parquet
    uv run scripts/go_arounds.py parquet/*-us --out-dir analysis -j 2     # one go-arounds-<folder>.parquet each

One row per go-around: icao, callsign, category, type, t (UTC seconds of the lowest point), airport (IATA), min_agl_ft
(how low it got above the field), lat/lon of the lowest point, region and source folder. Only the region's major
airports (airports.major_airports) are fields. The Parquet has no vertical rate, so this is from the altitude profile:
within NEAR_KM of a field the aircraft is at most LOW_AGL_FT above it, having been DESCENT_FT higher in the
DESCENT_S before (so not a departure); after the lowest point it climbs CLIMB_FT or more within CLIMB_S, before it next gets low,
and its leg doesn't end within LAND_AFTER_S (ground points are dropped, so a landing ends the leg low). A landing at
the end of the leg, a touch-and-go (readsb starts a new leg) and a departure are not go-arounds.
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

from find_loops import region_of

NEAR_KM = 8.0        # how close to the field the low point must be
LOW_AGL_FT = 1500.0  # how low above the field
DESCENT_FT = 1000.0  # how much higher it was before the low point
DESCENT_S = 600.0    # within this long before it
CLIMB_FT = 1000.0    # how far it climbs after the low point, before it next gets low
CLIMB_S = 300.0      # and within this long (a landing without the ground flag, then a departure on the same leg, is
                     # not a go-around)
LAND_AFTER_S = 120.0  # a leg ending this soon after the low point landed
PREFILTER_MARGIN_FT = 1000.0  # only points below the highest field's elevation plus LOW_AGL_FT and this are looked at


def _prefilter_ft(fields) -> float:
    return max((f[3] for f in fields), default=0.0) + LOW_AGL_FT + PREFILTER_MARGIN_FT
KM_PER_DEG = 111.32
COLUMNS = ["leg_id", "icao", "t", "lon", "lat", "alt", "callsign", "category", "type"]


def _km(lat1, lon1, lat2, lon2):
    x = (lon2 - lon1) * KM_PER_DEG * np.cos(np.radians((lat1 + lat2) / 2))
    y = (lat2 - lat1) * KM_PER_DEG
    return np.hypot(x, y)


def _nearest_field(lat, lon, fields):
    """Index into fields of the nearest one within NEAR_KM of each point, else -1."""
    best = np.full(len(lat), -1)
    dist = np.full(len(lat), np.inf)
    for i, (_, flat, flon, _) in enumerate(fields):
        d = _km(lat, lon, flat, flon)
        closer = (d < dist) & (d <= NEAR_KM)
        best[closer], dist[closer] = i, d[closer]
    return best


def find_go_arounds(t, lat, lon, alt, fields) -> list[dict]:
    """Go-arounds in one leg (arrays in time order). fields: (code, lat, lon, elevation_ft) tuples."""
    t, lat, lon, alt = (np.asarray(a, dtype=np.float64) for a in (t, lat, lon, alt))
    ok = np.isfinite(alt)
    t, lat, lon, alt = t[ok], lat[ok], lon[ok], alt[ok]
    if len(t) < 3:
        return []
    near = np.full(len(t), -1)
    cand = alt < _prefilter_ft(fields)
    if not cand.any():
        return []
    near[cand] = _nearest_field(lat[cand], lon[cand], fields)
    elev = np.array([f[3] for f in fields])
    agl = np.where(near >= 0, alt - elev[np.maximum(near, 0)], np.inf)
    low = agl <= LOW_AGL_FT
    if not low.any():
        return []
    # runs of consecutive low points, each with its lowest point
    edges = np.flatnonzero(np.diff(np.r_[0, low.astype(int), 0]))
    runs = list(zip(edges[::2], edges[1::2]))
    out = []
    for k, (a, b) in enumerate(runs):
        m = a + int(np.argmin(agl[a:b]))
        if t[-1] - t[m] <= LAND_AFTER_S:
            continue  # landed (or lost while low): not a go-around
        before = (t >= t[m] - DESCENT_S) & (np.arange(len(t)) < m)
        if not before.any() or alt[before].max() < alt[m] + DESCENT_FT:
            continue  # it didn't come down to it: a departure or a low cruise
        nxt = runs[k + 1][0] if k + 1 < len(runs) else len(t)
        soon = np.arange(m, nxt)[t[m:nxt] <= t[m] + CLIMB_S]
        if alt[soon].max() < alt[m] + CLIMB_FT:
            continue  # it didn't climb away before it got low again: one approach, not two
        f = fields[near[m]]
        out.append(dict(t=float(t[m]), airport=f[0], min_agl_ft=float(agl[m]), lat=float(lat[m]),
                        lon=float(lon[m])))
    return out


def region_fields(region: str) -> list[tuple]:
    """The region's major airports as (code, lat, lon, elevation_ft)."""
    import airports
    elev = airports.field_elevations()
    return [(a.code, a.lat, a.lon, elev.get(a.code, 0.0)) for a in airports.major_airports(region)]


def go_arounds_in_dir(path: str, index: int, fields: list[tuple] | None = None) -> pd.DataFrame:
    p = Path(path)
    fields = fields if fields is not None else region_fields(region_of(p))
    df = pads.dataset(str(p), format="parquet").to_table(columns=COLUMNS).to_pandas()
    alt = df["alt"].to_numpy(np.float64, na_value=np.nan)
    # legs that have any point low near some field: the only ones worth the per-leg work
    low = np.flatnonzero(alt < _prefilter_ft(fields))
    if len(low):
        sub = df.iloc[low]
        near = _nearest_field(sub["lat"].to_numpy(np.float64), sub["lon"].to_numpy(np.float64), fields)
        elev = np.array([f[3] for f in fields])
        agl = np.where(near >= 0, alt[low] - elev[np.maximum(near, 0)], np.inf)
        legs = np.unique(sub["leg_id"].to_numpy()[agl <= LOW_AGL_FT])
    else:
        legs = np.array([], dtype=np.int64)
    df = df[df["leg_id"].isin(legs)].sort_values(["leg_id", "t"], kind="stable").reset_index(drop=True)
    rows = []
    for _, g in df.groupby("leg_id", sort=False):
        for ga in find_go_arounds(g["t"], g["lat"], g["lon"], g["alt"].to_numpy(np.float64, na_value=np.nan), fields):
            first = g.iloc[0]
            ga.update(icao=first["icao"], callsign=first["callsign"], category=first["category"], type=first["type"],
                      region=region_of(p), source=p.name)
            rows.append(ga)
    cols = ["icao", "callsign", "category", "type", "t", "airport", "min_agl_ft", "lat", "lon", "region", "source"]
    return pd.DataFrame(rows, columns=cols)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("parquet", type=Path, nargs="+", help="Parquet directories from traces_to_parquet.py")
    out = ap.add_mutually_exclusive_group(required=True)
    out.add_argument("-o", "--out", type=Path, help="one output table for all inputs (.parquet)")
    out.add_argument("--out-dir", type=Path, help="one go-arounds-<folder>.parquet per input, here")
    ap.add_argument("-j", "--jobs", type=int, default=2, help="input directories processed at once (default 2)")
    opts = ap.parse_args(argv)
    t0 = time.time()
    parts = []
    with ProcessPoolExecutor(max_workers=max(1, min(opts.jobs, len(opts.parquet)))) as pool:
        futs = [pool.submit(go_arounds_in_dir, str(p), i) for i, p in enumerate(opts.parquet)]
        for p, f in zip(opts.parquet, futs):
            df = f.result()
            print(f"{p.name}: {len(df):,} go-arounds  ({time.time() - t0:.0f}s)", file=sys.stderr)
            if opts.out_dir:
                opts.out_dir.mkdir(parents=True, exist_ok=True)
                df.to_parquet(opts.out_dir / f"go-arounds-{p.name}.parquet", index=False)
            parts.append(df)
    if opts.out:
        df = pd.concat(parts, ignore_index=True)
        opts.out.parent.mkdir(parents=True, exist_ok=True)
        df.to_parquet(opts.out, index=False)
        print(f"wrote {len(df):,} go-arounds to {opts.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
