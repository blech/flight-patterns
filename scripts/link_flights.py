# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = ["numpy", "pandas", "pyarrow>=17"]
# ///
"""Link flights that leave one region and arrive in another, so each region's part gets both airports.

Usage:
    uv run scripts/link_flights.py analysis/flights-us-A-to-B.parquet analysis/flights-europe-A-to-B.parquet \\
        analysis/flights-neasia-A-to-B.parquet -o analysis/links-A-to-B.parquet

Reads flights.py's tables (and the _legs table beside each, for positions), one per region and all for the same UTC
days. A flight links to the same aircraft's previous one if they are in different regions with the same callsign,
neither end between them is at an airport, the gap is at most MAX_GAP_H hours, and the great-circle speed across it
is between MIN_KMH and MAX_KMH (slower: it landed somewhere unseen). Linked flights make a chain, usually of two. A
chain that ends at the airport it began at is dropped: out and back under one callsign, the landing between unseen.

Writes one row per flight in a chain, keyed by region and flight_id (only unique within a region's table):
    origin, dest                  the chain's airports, for every flight in it (null if unknown)
    origin_region, origin_t       where and when (UTC seconds) the chain began; null for its first flight
    dest_region, dest_t           where and when it was last seen; null for its last flight
export_web.py --links reads it. The flights tables are not changed.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from flights import _km

MAX_GAP_H = 16.0   # the longest crossing between regions, from coverage lost to coverage found
MIN_KMH = 450.0
MAX_KMH = 1150.0
COLUMNS = ["region", "flight_id", "origin", "origin_region", "origin_t", "dest", "dest_region", "dest_t"]
FLIGHT_COLUMNS = ["flight_id", "region", "icao", "callsign", "origin", "start_kind", "dest", "end_kind", "t0", "t1"]


def read_flights(path: Path) -> pd.DataFrame:
    """A flights table with where each flight was first and last seen (lat0, lon0, lat1, lon1), from its legs."""
    path = Path(path)
    flights = pd.read_parquet(path, columns=FLIGHT_COLUMNS)
    legs = pd.read_parquet(path.with_name(path.stem + "_legs.parquet"),
                           columns=["flight_id", "t0", "lat0", "lon0", "lat1", "lon1"]).sort_values("t0", kind="stable")
    by = legs.groupby("flight_id")
    return flights.join(by[["lat0", "lon0"]].first(), on="flight_id").join(by[["lat1", "lon1"]].last(), on="flight_id")


def link(flights: pd.DataFrame) -> pd.DataFrame:
    """One row (COLUMNS) per flight in a chain of linked flights, from the flights of every region together."""
    f = flights.sort_values(["icao", "t0"], kind="stable").reset_index(drop=True)
    p = f.shift(1)

    def same(c):
        return (f[c].notna() & (f[c] == p[c]).fillna(False)).to_numpy(bool)

    hours = (f["t0"].to_numpy(float) - p["t1"].to_numpy(float)) / 3600
    km = _km(*(d[c].to_numpy(float) for d, c in ((p, "lat1"), (p, "lon1"), (f, "lat0"), (f, "lon0"))))
    kmh = km / np.where(hours > 0, hours, np.nan)
    linked = (same("icao") & same("callsign") & ~same("region")
              & (p["end_kind"] != "airport").to_numpy(bool) & (f["start_kind"] != "airport").to_numpy(bool)
              & (hours > 0) & (hours <= MAX_GAP_H) & (kmh >= MIN_KMH) & (kmh <= MAX_KMH))
    chain = pd.Series(np.cumsum(~linked), index=f.index)
    many = chain.map(chain.value_counts()) > 1
    f, chain = f[many], chain[many]
    is_first, is_last = ~chain.duplicated(), ~chain.duplicated(keep="last")
    first, last = (f[k].set_index(chain[k]) for k in (is_first, is_last))
    out = pd.DataFrame(dict(
        region=f["region"], flight_id=f["flight_id"],
        origin=chain.map(first["origin"]), origin_region=chain.map(first["region"]).mask(is_first),
        origin_t=chain.map(first["t0"]).astype(float).mask(is_first),
        dest=chain.map(last["dest"]), dest_region=chain.map(last["region"]).mask(is_last),
        dest_t=chain.map(last["t1"]).astype(float).mask(is_last)), columns=COLUMNS)
    back = (out["origin"].notna() & (out["origin"] == out["dest"]).fillna(False)).astype(bool)
    return out[~back].reset_index(drop=True)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("flights", type=Path, nargs="+", help="flights tables from flights.py, one per region")
    ap.add_argument("-o", "--out", type=Path, required=True, help="output links table (.parquet)")
    opts = ap.parse_args(argv)
    out = link(pd.concat([read_flights(p) for p in opts.flights], ignore_index=True))
    opts.out.parent.mkdir(parents=True, exist_ok=True)
    out.to_parquet(opts.out, index=False)
    chains = out[out["origin_region"].isna()]
    both = int((chains["origin"].notna() & chains["dest"].notna()).sum())
    print(f"linked {len(chains):,} flights across regions, {both:,} with both airports known -> {opts.out}",
          file=sys.stderr)


if __name__ == "__main__":
    main()
