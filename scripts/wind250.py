# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = ["numpy", "pandas", "pyarrow>=17"]
# ///
"""Fetch hourly 250 hPa (about FL340) wind along meridians from Open-Meteo, for lanes.py.

Usage:
    uv run scripts/wind250.py --start 2026-11-12 --end 2026-12-09 -o analysis/lanes/wind250.parquet
    uv run scripts/wind250.py --start 2026-11-12 --end 2026-12-09 --lons=-100,-95,-90 --lats 25..52 -o wind.parquet

Open-Meteo's historical forecast API (no key; https://open-meteo.com, CC BY 4.0) at 1° steps along each meridian.
Writes one row per hour and point: t (unix s), lat, lon, ws and wd (knots, direction the wind blows from),
u (eastward, the westerly component) and v (northward), all in knots.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np
import pandas as pd

API = "https://historical-forecast-api.open-meteo.com/v1/forecast"


def parse_range(s: str) -> list[int]:
    """'25..52' or '25,30,35' -> list of ints."""
    if ".." in s:
        a, b = (int(v) for v in s.split(".."))
        return list(range(a, b + 1))
    return [int(v) for v in s.split(",")]


def url(lats: list[float], lons: list[float], start: str, end: str) -> str:
    q = {"latitude": ",".join(str(v) for v in lats), "longitude": ",".join(str(v) for v in lons),
         "hourly": "wind_speed_250hPa,wind_direction_250hPa", "wind_speed_unit": "kn",
         "start_date": start, "end_date": end, "timezone": "UTC"}
    return API + "?" + urllib.parse.urlencode(q, safe=",")


def to_table(doc, lats: list[float], lons: list[float]) -> pd.DataFrame:
    """Open-Meteo's answer (a list for several points, a dict for one) as the long table. lats/lons are the points
    asked for, in order: the API snaps to its grid, so its own coordinates are a little off."""
    docs = doc if isinstance(doc, list) else [doc]
    parts = []
    for p, la, lo in zip(docs, lats, lons):
        h = p["hourly"]
        t = (pd.to_datetime(h["time"], utc=True) - pd.Timestamp(0, tz="UTC")) / pd.Timedelta(seconds=1)
        ws = np.array(h["wind_speed_250hPa"], dtype=float)
        wd = np.array(h["wind_direction_250hPa"], dtype=float)
        rad = np.radians(wd)
        parts.append(pd.DataFrame(dict(t=t.to_numpy(np.float64), lat=float(la), lon=float(lo), ws=ws, wd=wd,
                                       u=-ws * np.sin(rad), v=-ws * np.cos(rad))))
    return pd.concat(parts, ignore_index=True)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--start", required=True, help="first UTC date, YYYY-MM-DD")
    ap.add_argument("--end", required=True, help="last UTC date, YYYY-MM-DD")
    ap.add_argument("--lons", default="-100,-95,-90", help="meridians, comma list (write --lons=-100,... ; default "
                                                            "-100,-95,-90)")
    ap.add_argument("--lats", default="25..52", help="latitudes: A..B (1° steps) or a comma list (default 25..52)")
    ap.add_argument("-o", "--out", type=Path, required=True, help="output table (.parquet)")
    opts = ap.parse_args()
    pts = [(la, lo) for lo in parse_range(opts.lons) for la in parse_range(opts.lats)]
    lats, lons = [p[0] for p in pts], [p[1] for p in pts]
    with urllib.request.urlopen(url(lats, lons, opts.start, opts.end), timeout=120) as r:
        doc = json.load(r)
    if isinstance(doc, dict) and doc.get("error"):
        sys.exit(f"Open-Meteo: {doc.get('reason')}")
    df = to_table(doc, lats, lons)
    opts.out.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(opts.out, index=False)
    print(f"{len(pts)} points x {df['t'].nunique()} hours -> {opts.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
