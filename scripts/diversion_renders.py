# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = ["datashader>=0.16", "pandas", "pyarrow>=17", "pyproj", "pillow", "numpy", "orjson"]
# ///
"""One still per diverted flight of a cluster from diversions.py: the flight to where it landed, and its onward
flight to the airport it was bound for, with no other traffic.

Usage:
    uv run scripts/diversion_renders.py analysis/diversions-us-2026-11-07-to-2026-12-13.csv \
        --flights analysis/flights-us-2026-11-07-to-2026-12-13.parquet parquet/2026-11-1[78]-us \
        --day 2026-11-18 --expected SFO

For the diversions on --day (diversions.py's local day) whose expected airport is --expected (`likely` ones, and
`possible` ones that flew on to it), writes <out>/<expected>-<day>/<time>-<callsign>.png, <time> being when the
aircraft was first seen in the box, in UTC (2026-11-18T1734Z), so the files sort in the order the flights arrived.
Every image frames the same box: the expected airport and every diversion airport, at 16:9, unless --bbox. Pass
the Parquet folders of the UTC days the flights and their onward flights fall in.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from PIL import Image

import airports
from flightgeo import parse_aspect, view_and_tz
from render_still import load, render


def utc(s: pd.Series) -> np.ndarray:
    return ((pd.to_datetime(s, utc=True) - pd.Timestamp(0, tz="UTC")) / pd.Timedelta(seconds=1)).to_numpy()


def cluster(div: pd.DataFrame, day: str, expected: str) -> pd.DataFrame:
    d = div[(div["day"].astype(str) == day) & (div["expected"] == expected)]
    d = d[(d["level"] == "likely") | d["onward_min"].notna()].copy()
    d["t0"], d["t1"] = utc(d["t0"]) - 60, utc(d["t1"]) + 60  # the CSV's times are to the minute
    return d.reset_index(drop=True)


def flight_groups(r, flights: pd.DataFrame, expected: str) -> pd.DataFrame:
    """Spans for one diverted flight: the flight itself, and its onward flight if it had one."""
    rows = [dict(icao=r.icao, t0=r.t0, t1=r.t1, group="diverted", label=f"{r.origin} to {r.dest}")]
    if pd.notna(r.onward_min):
        later = flights[(flights["icao"] == r.icao) & (flights["t0"] > r.t1 - 120)].sort_values("t0").head(1)
        for n in later.itertuples():
            rows.append(dict(icao=n.icao, t0=n.t0 - 60, t1=n.t1 + 60, group="onward",
                             label=f"{n.origin or r.dest} to {n.dest or expected}"))
    return pd.DataFrame(rows)


def first_seen(paths: list[Path], spans: pd.DataFrame, bbox: tuple) -> float | None:
    """When the aircraft was first seen inside the box, during its spans."""
    pts = load(paths, None, float(spans["t0"].min()), float(spans["t1"].max()), bbox, spans)
    return float(pts["t"].min()) if len(pts) else None


def default_bbox(codes: list[str], pad=1.0) -> str:
    pts = [airports.airport_info(c) for c in codes]
    pts = [(p[2], p[3]) for p in pts if p]
    if not pts:
        raise SystemExit("no coordinates for these airports; pass --bbox")
    lat, lon = np.array(pts).T
    return f"{lon.min() - pad},{lat.min() - pad},{lon.max() + pad},{lat.max() + pad}"


def _labels(codes: list[str]) -> list[tuple]:
    out = []
    for c in dict.fromkeys(c for c in codes if isinstance(c, str)):
        info = airports.airport_info(c)
        if info:
            out.append((c, info[2], info[3]))
    return out


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("diversions", type=Path, help="CSV from diversions.py")
    ap.add_argument("parquet", type=Path, nargs="+", help="Parquet folders of the UTC days needed")
    ap.add_argument("--flights", type=Path, required=True, help="the flights table diversions.py read")
    ap.add_argument("--day", required=True, help="local day of the diversions (YYYY-MM-DD)")
    ap.add_argument("--expected", required=True, help="the airport they were bound for, e.g. SFO")
    ap.add_argument("--bbox", help="W,S,E,N (default: around the expected and diversion airports); write --bbox=W,...")
    ap.add_argument("--theme", choices=["light", "dark"], default="light")
    ap.add_argument("--width", type=int, default=1600, help="image width in pixels (default 1600)")
    ap.add_argument("-o", "--out", type=Path, default=Path("renders/diversions"),
                    help="folder for the cluster's folder (default renders/diversions)")
    opts = ap.parse_args(argv)

    d = cluster(pd.read_csv(opts.diversions, dtype={"icao": str}), opts.day, opts.expected)
    if d.empty:
        sys.exit(f"no likely diversions from {opts.expected} on {opts.day}")
    flights = pd.read_parquet(opts.flights, columns=["icao", "callsign", "origin", "dest", "t0", "t1"])
    bbox = opts.bbox or default_bbox([opts.expected, *d["dest"].unique()])
    view, tz = view_and_tz(None, bbox, None, None)
    view = dict(view, aspect=parse_aspect("16:9"))
    clock = lambda t: pd.Timestamp(t, unit="s", tz="UTC").tz_convert(tz)  # noqa: E731
    folder = opts.out / f"{opts.expected.lower()}-{opts.day}"
    folder.mkdir(parents=True, exist_ok=True)
    print(f"{len(d)} diversions from {opts.expected}, box {bbox}, into {folder}", file=sys.stderr)

    for r in d.itertuples():
        groups = flight_groups(r, flights, opts.expected)
        seen = first_seen(opts.parquet, groups, view["bbox"])
        if seen is None:
            print(f"  {r.callsign}: never in the box, skipped", file=sys.stderr)
            continue
        title = f"{r.callsign} {r.origin} to {opts.expected}, landed at {r.dest} {clock(r.t1 - 60):%H:%M %Z}"
        on = groups[groups["group"] == "onward"]
        if len(on):
            title += f", at {opts.expected} {clock(on['t1'].iloc[0] - 60):%H:%M}"
        img = render(opts.parquet, view, opts.width, None, None, None, theme=opts.theme, basemap=["land", "states"],
                     groups=groups, traffic=False, title=title, group_width=2.5,
                     labels=_labels([opts.expected, r.dest, r.origin]))
        path = folder / f"{pd.Timestamp(seen, unit='s', tz='UTC'):%Y-%m-%dT%H%MZ}-{r.callsign}.png"
        Image.fromarray(img).save(path)
        print(f"  wrote {path.name}", file=sys.stderr)


if __name__ == "__main__":
    main()
