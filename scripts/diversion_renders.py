# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = ["datashader>=0.16", "pandas", "pyarrow>=17", "pyproj", "pillow", "numpy", "orjson"]
# ///
"""Stills of one cluster of diversions from diversions.py: an overlay and a before/after pair.

Usage:
    uv run scripts/diversion_renders.py analysis/diversions-us-2026-11-07-to-2026-12-13.csv \
        --flights analysis/flights-us-2026-11-07-to-2026-12-13.parquet parquet/2026-11-1[78]-us \
        --day 2026-11-18 --expected SFO -o renders/diversions/

For the diversions on --day (diversions.py's local day) whose expected airport is --expected (`likely` ones, and
`possible` ones that flew on to it), writes
    <expected>-<day>-overlay.png  each diverted flight vivid, its onward hop to the expected airport, and the
                                  callsign's previous flight there (the usual route) faded, over that day's traffic
                                  in the window
    <expected>-<day>-pair.png     the window's arrivals into the expected airport the day before, beside the same
                                  clock hours on the day, with the diverted flights
The window (UTC) runs from an hour before the first `likely` diverted landing to half an hour after the last, unless
--start/--end. The box covers the expected airport and every diversion airport, at 16:9, unless --bbox. Pass the
Parquet folders for the UTC days of the day before and the day; a usual flight older than them is left out.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from PIL import Image

import airports
from flightgeo import parse_aspect, parse_time, view_and_tz
from render_still import render

DAY = 86400


def utc(s: pd.Series) -> np.ndarray:
    return ((pd.to_datetime(s, utc=True) - pd.Timestamp(0, tz="UTC")) / pd.Timedelta(seconds=1)).to_numpy()


def cluster(div: pd.DataFrame, day: str, expected: str) -> pd.DataFrame:
    d = div[(div["day"].astype(str) == day) & (div["expected"] == expected)]
    d = d[(d["level"] == "likely") | d["onward_min"].notna()].copy()
    d["t0"], d["t1"] = utc(d["t0"]) - 60, utc(d["t1"]) + 60  # the CSV's times are to the minute
    return d.reset_index(drop=True)


def overlay_groups(d: pd.DataFrame, flights: pd.DataFrame, expected: str) -> pd.DataFrame:
    """Spans for the overlay: the diverted flights, their onward flights and each callsign's usual flight."""
    rows = [dict(icao=r.icao, t0=r.t0, t1=r.t1, group="diverted", label="diverted") for r in d.itertuples()]
    by_icao = flights.sort_values("t0").groupby("icao")
    for r in d.itertuples():
        if r.icao in by_icao.groups:
            later = by_icao.get_group(r.icao)
            nxt = later[later["t0"] > r.t1 - 120].head(1)
            for n in nxt.itertuples():
                rows.append(dict(icao=n.icao, t0=n.t0 - 60, t1=n.t1 + 60, group="onward",
                                 label=f"onward to {expected}"))
        usual = flights[(flights["callsign"] == r.callsign) & (flights["origin"] == r.origin)
                        & (flights["dest"] == expected) & (flights["t1"] < r.t0)].sort_values("t0").tail(1)
        for u in usual.itertuples():
            rows.append(dict(icao=u.icao, t0=u.t0 - 60, t1=u.t1 + 60, group="usual",
                             label="usual route (its last flight there)"))
    return pd.DataFrame(rows)


def arrivals(flights: pd.DataFrame, expected: str, start: float, end: float) -> pd.DataFrame:
    a = flights[(flights["dest"] == expected) & (flights["t1"] >= start) & (flights["t1"] <= end)]
    return pd.DataFrame(dict(icao=a["icao"], t0=a["t0"] - 60, t1=a["t1"] + 60, group="arrivals",
                             label=f"landed at {expected}"))


def default_bbox(codes: list[str], pad=1.0) -> str:
    pts = [airports.airport_info(c) for c in codes]
    pts = [(p[2], p[3]) for p in pts if p]
    if not pts:
        raise SystemExit("no coordinates for these airports; pass --bbox")
    lat, lon = np.array(pts).T
    return f"{lon.min() - pad},{lat.min() - pad},{lon.max() + pad},{lat.max() + pad}"


def side_by_side(left: np.ndarray, right: np.ndarray, gap: int = 6, colour=(255, 255, 255)) -> np.ndarray:
    h = max(left.shape[0], right.shape[0])
    out = np.full((h, left.shape[1] + gap + right.shape[1], 3), colour, dtype=np.uint8)
    out[: left.shape[0], : left.shape[1]] = left
    out[: right.shape[0], left.shape[1] + gap:] = right
    return out


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("diversions", type=Path, help="CSV from diversions.py")
    ap.add_argument("parquet", type=Path, nargs="+", help="Parquet folders of the UTC days needed")
    ap.add_argument("--flights", type=Path, required=True, help="the flights table diversions.py read")
    ap.add_argument("--day", required=True, help="local day of the diversions (YYYY-MM-DD)")
    ap.add_argument("--expected", required=True, help="the airport they were bound for, e.g. SFO")
    ap.add_argument("--bbox", help="W,S,E,N (default: around the expected and diversion airports); write --bbox=W,...")
    ap.add_argument("--start", help="UTC start of the window, ISO (default: an hour before the first diversion lands)")
    ap.add_argument("--end", help="UTC end of the window, ISO (default: half an hour after the last)")
    ap.add_argument("--theme", choices=["light", "dark"], default="light")
    ap.add_argument("--width", type=int, default=1600, help="width of each image in pixels (default 1600)")
    ap.add_argument("-o", "--out", type=Path, default=Path("renders/diversions"), help="output folder")
    opts = ap.parse_args(argv)

    div = pd.read_csv(opts.diversions, dtype={"icao": str})
    d = cluster(div, opts.day, opts.expected)
    if d.empty:
        sys.exit(f"no likely diversions from {opts.expected} on {opts.day}")
    flights = pd.read_parquet(opts.flights, columns=["icao", "callsign", "origin", "dest", "t0", "t1"])
    core = d[d["level"] == "likely"] if (d["level"] == "likely").any() else d  # stragglers don't stretch it
    start = parse_time(opts.start) if opts.start else float(np.floor((core["t1"].min() - 3600) / 900) * 900)
    end = parse_time(opts.end) if opts.end else float(np.ceil((core["t1"].max() + 1800) / 900) * 900)
    bbox = opts.bbox or default_bbox([opts.expected, *d["dest"].unique()])
    view, tz = view_and_tz(None, bbox, None, None)
    view = dict(view, aspect=parse_aspect("16:9"))
    clock = lambda t: pd.Timestamp(t, unit="s", tz="UTC").tz_convert(tz)  # noqa: E731
    span = f"{clock(start):%H:%M}–{clock(end):%H:%M %Z}"
    when = f"{clock(start):%-d %b %Y}"
    log = lambda m: print(m, file=sys.stderr)  # noqa: E731
    opts.out.mkdir(parents=True, exist_ok=True)
    stem = opts.out / f"{opts.expected}-{opts.day}"
    print(f"{len(d)} diversions from {opts.expected}, window {span}, box {bbox}", file=sys.stderr)

    groups = overlay_groups(d, flights, opts.expected)
    img = render(opts.parquet, view, opts.width, ["A3", "A4", "A5"], start, end, theme=opts.theme, log=log,
                 basemap=["land", "states"], groups=groups,
                 title=f"{len(d)} flights for {opts.expected} diverted, {when}, {span}",
                 labels=_labels([opts.expected, *d["dest"].unique()]))
    Image.fromarray(img).save(f"{stem}-overlay.png")
    log(f"wrote {stem}-overlay.png")

    panels = []
    for shift, extra, name in ((DAY, None, "the day before"), (0, d, "the day")):
        a, b = start - shift, end - shift
        g = arrivals(flights, opts.expected, a, b)
        if extra is not None:
            g = pd.concat([g, pd.DataFrame(dict(icao=extra["icao"], t0=extra["t0"], t1=extra["t1"],
                                                group="diverted", label="diverted"))], ignore_index=True)
        panels.append(render(opts.parquet, view, opts.width, ["A3", "A4", "A5"], a, b, theme=opts.theme, log=log,
                             basemap=["land", "states"], groups=g,
                             title=f"{name}: {clock(a):%-d %b}, {span}", labels=_labels([opts.expected])))
    pair = side_by_side(*panels)
    Image.fromarray(pair).save(f"{stem}-pair.png")
    log(f"wrote {stem}-pair.png")


def _labels(codes: list[str]) -> list[tuple]:
    out = []
    for c in dict.fromkeys(codes):
        info = airports.airport_info(c)
        if info:
            out.append((c, info[2], info[3]))
    return out


if __name__ == "__main__":
    main()
