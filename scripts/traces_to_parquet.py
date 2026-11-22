# /// script
# requires-python = ">=3.11"
# dependencies = ["pyarrow>=17", "orjson>=3.10"]
# ///
"""Convert adsb.lol / readsb globe_history trace files into a Parquet points table.

One row per position. Rows are grouped into legs (continuous flight segments),
so a renderer can draw each leg as a polyline.

Usage:
    uv run scripts/traces_to_parquet.py data/2026-11-12 -o parquet/2026-11-12-us --region us
    uv run scripts/traces_to_parquet.py data/2026-11-12 data/2026-11-13 -o parquet/us-2days --region us
    uv run scripts/traces_to_parquet.py data/2026-11-12 -o parquet/2026-11-12-world --region world
    # several regions in one pass
    uv run scripts/traces_to_parquet.py data/2026-11-12 -o 'parquet/2026-11-12-{region}' --region us --region europe

The output is a directory of Parquet part files, one per trace shard (traces/00..ff).
pandas, polars, duckdb and pyarrow all read the directory as a single table.

Columns:
    leg_id    int64    unique id per leg across the whole output
    icao      string   24-bit hex address ('~' prefix = non-ICAO / TIS-B)
    t         float64  absolute time, unix seconds (UTC)
    lon, lat  float32  degrees
    alt       int32    barometric altitude in feet (null if unknown)
    gs        float32  ground speed in knots (null if unknown)
    track     float32  degrees (null if unknown)
    on_ground bool     only true when --keep-ground is used
    callsign  string   most common callsign seen during the leg
    category  string   ADS-B emitter category (A1..A7, B*, C*), per leg
    type      string   ICAO aircraft type code from the database (e.g. A320)
    reg       string   registration from the database
"""

from __future__ import annotations

import argparse
import gzip
import math
import os
import sys
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

import orjson
import pyarrow as pa
import pyarrow.parquet as pq

# (west, south, east, north). Generous margins so ocean approaches and
# Canada/Mexico traffic at the edges are included, as in Koblin's original.
REGIONS: dict[str, tuple[float, float, float, float] | None] = {
    "us": (-135.0, 15.0, -55.0, 60.0),
    "europe": (-30.0, 30.0, 45.0, 72.0),
    "world": None,
}

FLAG_STALE = 1
FLAG_NEW_LEG = 2

SCHEMA = pa.schema(
    [
        ("leg_id", pa.int64()),
        ("icao", pa.string()),
        ("t", pa.float64()),
        ("lon", pa.float32()),
        ("lat", pa.float32()),
        ("alt", pa.int32()),
        ("gs", pa.float32()),
        ("track", pa.float32()),
        ("on_ground", pa.bool_()),
        ("callsign", pa.string()),
        ("category", pa.string()),
        ("type", pa.string()),
        ("reg", pa.string()),
    ]
)


def haversine_nm(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 3440.065 * 2 * math.asin(min(1.0, math.sqrt(a)))


def load_trace(path: Path) -> dict:
    raw = path.read_bytes()
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    return orjson.loads(raw)


def split_legs(doc: dict, opts: argparse.Namespace, bbox) -> list[list[tuple]]:
    """Return legs inside bbox (or anywhere, if None) as lists of
    (t, lon, lat, alt, gs, track, on_ground, callsign, category)."""
    base = float(doc["timestamp"])
    legs: list[list[tuple]] = []
    cur: list[tuple] = []
    last = None  # last accepted point: (t, lat, lon)
    rejects = 0

    def close():
        nonlocal cur
        if len(cur) >= opts.min_points:
            legs.append(cur)
        cur = []

    for row in doc.get("trace", ()):
        t = base + row[0]
        lat, lon = row[1], row[2]
        if lat is None or lon is None:
            continue
        alt_raw = row[3]
        flags = row[6] or 0
        details = row[8] if len(row) > 8 else None
        callsign = category = None
        if details:
            fl = details.get("flight")
            if fl:
                callsign = fl.strip() or None
            category = details.get("category")

        on_ground = alt_raw == "ground"
        if on_ground and not opts.keep_ground:
            # Landing ends a leg even if readsb hasn't flagged it yet.
            close()
            last = None
            continue
        if bbox is not None and not (bbox[0] <= lon <= bbox[2] and bbox[1] <= lat <= bbox[3]):
            # Leaving the region ends the leg; re-entry starts a new one.
            close()
            last = None
            continue

        new_leg = bool(flags & FLAG_NEW_LEG)
        if last is not None and not new_leg:
            dt = t - last[0]
            if dt > opts.max_gap:
                new_leg = True
            elif abs(lon - last[2]) > 180:
                new_leg = True  # antimeridian crossing
            elif dt > 0:
                kts = haversine_nm(last[1], last[2], lat, lon) / (dt / 3600)
                if kts > opts.max_speed:
                    rejects += 1
                    # A run of rejects means the previous point was the bad one,
                    # or the aircraft genuinely jumped: start fresh here.
                    if rejects < 3:
                        continue
                    new_leg = True
        if new_leg:
            close()
        rejects = 0

        alt = None if on_ground or alt_raw is None else int(alt_raw)
        cur.append((t, lon, lat, alt, row[4], row[5], on_ground, callsign, category))
        last = (t, lat, lon)

    close()
    return legs


def most_common(values) -> str | None:
    c = Counter(v for v in values if v)
    return c.most_common(1)[0][0] if c else None


class RegionWriter:
    """Collects one region's legs as columns; leg_id = (shard_index << 32) | counter."""

    def __init__(self, shard_index: int, bbox):
        self.shard_index, self.bbox = shard_index, bbox
        self.cols: dict[str, list] = {name: [] for name in SCHEMA.names}
        self.legs = 0

    def add(self, doc: dict, opts: argparse.Namespace) -> None:
        icao, reg, typ = doc.get("icao"), doc.get("r"), doc.get("t")
        cols = self.cols
        for leg in split_legs(doc, opts, self.bbox):
            leg_id = (self.shard_index << 32) | self.legs
            self.legs += 1
            callsign = most_common(p[7] for p in leg)
            category = most_common(p[8] for p in leg)
            for t, lon, lat, alt, gs, track, on_ground, _, _ in leg:
                cols["leg_id"].append(leg_id)
                cols["icao"].append(icao)
                cols["t"].append(t)
                cols["lon"].append(lon)
                cols["lat"].append(lat)
                cols["alt"].append(alt)
                cols["gs"].append(gs)
                cols["track"].append(track)
                cols["on_ground"].append(on_ground)
                cols["callsign"].append(callsign)
                cols["category"].append(category)
                cols["type"].append(typ)
                cols["reg"].append(reg)

    def table(self) -> pa.Table:
        return pa.Table.from_pydict(self.cols, schema=SCHEMA)


WRITE_OPTS = dict(compression="zstd", use_dictionary=["icao", "callsign", "category", "type", "reg"])


def process_shard(shard_dir: str, shard_index: int, targets: list[tuple[str, tuple | None, str]],
                  opts: argparse.Namespace) -> tuple[int, int, int, int]:
    """Convert one traces/xx directory (possibly from several days) into one Parquet file per target region.
    targets: (region name, bbox, output file)."""
    writers = [RegionWriter(shard_index, bbox) for _, bbox, _ in targets]
    files = errors = 0
    for path in sorted(Path(p) for d in shard_dir.split(os.pathsep) for p in Path(d).glob("trace_full_*.json")):
        files += 1
        try:
            doc = load_trace(path)
        except Exception as e:  # corrupt / truncated file
            errors += 1
            print(f"warning: {path}: {e}", file=sys.stderr)
            continue
        for w in writers:
            w.add(doc, opts)
    rows = 0
    for w, (_, _, out_path) in zip(writers, targets):
        table = w.table()
        rows += table.num_rows
        pq.write_table(table, out_path, **WRITE_OPTS)
    return files, sum(w.legs for w in writers), rows, errors


def resolve_targets(ap, opts) -> list[tuple[str, tuple | None]]:
    """(region name, bbox) for each --region, or one 'custom' --bbox."""
    if opts.bbox:
        bbox = tuple(float(x) for x in opts.bbox.split(","))
        if len(bbox) != 4:
            ap.error("--bbox needs four numbers: west,south,east,north")
        return [("custom", bbox)]
    regions = list(dict.fromkeys(opts.region or ["us"]))
    if len(regions) > 1 and "{region}" not in str(opts.out):
        ap.error("several --region values need {region} in -o, e.g. -o 'parquet/2026-11-12-{region}'")
    return [(r, REGIONS[r]) for r in regions]


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("days", nargs="+", type=Path, help="extracted day directories (each containing traces/)")
    ap.add_argument("-o", "--out", type=Path, required=True,
                    help="output directory for Parquet part files; with several --region, include {region}")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--region", choices=sorted(REGIONS), action="append",
                   help="preset bounding box (default: us); repeat to write several regions in one pass")
    g.add_argument("--bbox", type=str, help="custom bounding box: west,south,east,north")
    ap.add_argument("--keep-ground", action="store_true", help="keep on-ground positions (taxiing etc.)")
    ap.add_argument("--max-gap", type=float, default=600, help="seconds without a position that splits a leg (default 600)")
    ap.add_argument("--max-speed", type=float, default=900, help="implied knots above which a point is dropped as bad (default 900)")
    ap.add_argument("--min-points", type=int, default=5, help="discard legs with fewer points (default 5)")
    ap.add_argument("-j", "--jobs", type=int, default=os.cpu_count(), help="worker processes (default: all cores)")
    opts = ap.parse_args(argv)
    targets = resolve_targets(ap, opts)

    # Group the same shard (traces/xx) from every day so each worker writes one file.
    shards: dict[str, list[str]] = {}
    for day in opts.days:
        tdir = day / "traces"
        if not tdir.is_dir():
            ap.error(f"{tdir} not found")
        for sub in sorted(p for p in tdir.iterdir() if p.is_dir()):
            shards.setdefault(sub.name, []).append(str(sub))
    if not shards:
        ap.error("no trace shards found")

    outs = {name: Path(str(opts.out).replace("{region}", name)) for name, _ in targets}
    for d in outs.values():
        d.mkdir(parents=True, exist_ok=True)
    print(f"{len(shards)} shards from {len(opts.days)} day(s), regions={', '.join(outs)}, jobs={opts.jobs}",
          file=sys.stderr)

    start = time.time()
    totals = [0, 0, 0, 0]
    with ProcessPoolExecutor(max_workers=opts.jobs) as pool:
        futures = {
            pool.submit(process_shard, os.pathsep.join(dirs), int(name, 16),
                        [(r, bbox, str(outs[r] / f"part-{name}.parquet")) for r, bbox in targets], opts): name
            for name, dirs in sorted(shards.items())
        }
        for done, fut in enumerate(as_completed(futures), 1):
            result = fut.result()
            totals = [a + b for a, b in zip(totals, result)]
            el = time.time() - start
            print(
                f"\r[{done}/{len(shards)}] {totals[0]:,} files, {totals[1]:,} legs, {totals[2]:,} points  {el:.0f}s",
                end="",
                file=sys.stderr,
            )
    print(file=sys.stderr)
    if totals[3]:
        print(f"{totals[3]} file(s) could not be read; see warnings above", file=sys.stderr)
    for d in outs.values():
        print(f"wrote {d}/part-*.parquet", file=sys.stderr)


if __name__ == "__main__":
    main()
