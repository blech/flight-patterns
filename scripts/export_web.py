# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = ["numpy", "pandas", "pyarrow>=17", "pyproj"]
# ///
"""Export one day of traces for the browser player in web/: projected, thinned, in hourly binary chunks.

Usage:
    uv run scripts/export_web.py parquet/2026-11-12-us parquet/2026-11-13-us --day 2026-11-12 \\
        --flights analysis/flights.parquet -o web/data/2026-11-12-us
    cd web && python3 -m http.server 8800 --bind 0.0.0.0     # then open http://localhost:8800/?data=2026-11-12-us

The folder above the output (web/data) gets an index.json listing every export, for the player's menu.

Points are projected into the view's equal-area projection and each leg is thinned with Douglas-Peucker
(--tolerance metres), so straight cruise collapses to a few vertices while turns and holds keep theirs.
The output folder holds:
    meta.json          view, time window, chunk list and the plane counter (distinct aircraft in the last 90 s,
                       every 30 s)
    flights.json       per flight: origin, dest, airline, type (indexes into the dictionaries beside them)
    chunk-NN.bin.gz    one per --chunk seconds, gzipped, little-endian:
                         uint32 leg_start[L]   first vertex of each leg in this chunk
                         int32  leg_flight[L]  row in flights.json, or -1
                         uint16 x[N], y[N]     position within meta.quant (0..65535)
                         int16  t[N]           seconds after the chunk's t0 (the first vertex of a leg may be the
                                               previous chunk's last, so the segment across the boundary is drawn)
                         uint8  alt[N]         altitude / 200 ft
A segment belongs to the chunk of its later vertex; meta.max_seg_s is the longest segment, so the player draws
every chunk that overlaps [T - trail, T + max_seg_s].
"""

from __future__ import annotations

import argparse
import gzip
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.compute as pc
import pyarrow.dataset as pads
from pyproj import Transformer

from flightgeo import VIEWS, extent_for, local_day_window, parse_time, view_and_tz

AIRLINER_CATEGORIES = ["A3", "A4", "A5"]
QUANT_MARGIN = 0.25   # positions are quantised over the view extent widened by this much on each side
COUNTER_STEP = 30     # seconds between plane-counter values
COUNTER_WINDOW = 90   # the counter counts aircraft reporting in this many seconds (as render_movie.py)


def load(paths: list[Path], categories, start, end) -> pd.DataFrame:
    frames = []
    for i, p in enumerate(paths):
        filt = (pc.field("t") >= start) & (pc.field("t") < end)
        if categories:
            filt &= pc.field("category").isin(categories)
        df = pads.dataset(str(p), format="parquet").to_table(
            columns=["leg_id", "icao", "t", "lon", "lat", "alt"], filter=filt).to_pandas()
        df["source"] = p.name
        df["key"] = df["leg_id"] + (i << 44)  # leg_id is only unique within one converter output
        frames.append(df)
    df = pd.concat(frames, ignore_index=True)
    return df.sort_values(["key", "t"], kind="stable").reset_index(drop=True)


def split_outside(x, y, leg, box) -> tuple[np.ndarray, np.ndarray]:
    """(keep mask, new leg numbers): points outside box are dropped and a leg resumes as a new one after them."""
    x0, y0, x1, y1 = box
    inside = (x >= x0) & (x <= x1) & (y >= y0) & (y <= y1)
    new = np.r_[True, (leg[1:] != leg[:-1]) | ~inside[:-1]]
    return inside, np.cumsum(new)


def simplify(x, y, leg, tol: float, max_rounds: int = 200) -> np.ndarray:
    """Douglas-Peucker on every leg at once (points sorted by leg, then time): mask of points to keep.
    Each round finds, for every segment between kept points, its farthest point and keeps it if over tol."""
    n = len(x)
    keep = np.zeros(n, dtype=bool)
    if n == 0:
        return keep
    brk = np.flatnonzero(leg[1:] != leg[:-1])
    keep[0] = keep[-1] = True
    keep[brk] = keep[brk + 1] = True
    idx = np.arange(n)
    for _ in range(max_rounds):
        k = np.flatnonzero(keep)
        seg = np.searchsorted(k, idx, side="right") - 1
        a, b = k[seg], k[np.minimum(seg + 1, len(k) - 1)]
        dx, dy = x[b] - x[a], y[b] - y[a]
        px, py = x - x[a], y - y[a]
        ll = dx * dx + dy * dy
        u = np.clip(np.where(ll > 0, (px * dx + py * dy) / np.where(ll > 0, ll, 1), 0.0), 0.0, 1.0)
        d = np.hypot(px - u * dx, py - u * dy)
        d[keep] = 0.0
        segmax = np.maximum.reduceat(d, k)
        add = (d > tol) & (d == segmax[seg])
        if not add.any():
            break
        keep |= add
    return keep


def counter(icao: np.ndarray, t: np.ndarray, start: float, end: float) -> list[int]:
    """Distinct aircraft reporting in the COUNTER_WINDOW seconds before each COUNTER_STEP tick from start."""
    nbins = int(np.ceil((end - start) / COUNTER_STEP)) + 1
    ac = pd.factorize(icao)[0].astype(np.int64)
    b = np.floor((t - start) / COUNTER_STEP).astype(np.int64)
    pairs = np.unique(ac * nbins + b)
    ac_u, b_u = pairs // nbins, pairs % nbins
    span = COUNTER_WINDOW // COUNTER_STEP
    # a report in bin b counts at ticks b+1 .. b+span (a tick at k*STEP looks back over the previous bins)
    ticks = np.unique(np.concatenate([ac_u * (nbins + span + 1) + b_u + s for s in range(1, span + 1)]))
    counts = np.bincount(ticks % (nbins + span + 1), minlength=nbins + span + 1)[:nbins]
    return counts.astype(int).tolist()


def flight_table(flights: pd.DataFrame) -> dict:
    """Columns as indexes into sorted dictionaries (-1 for unknown)."""
    out = {"n": len(flights), "columns": {}, "dicts": {}}
    airports = sorted(set(flights["origin"].dropna()) | set(flights["dest"].dropna()))
    for name, values, cols in (("airports", airports, ("origin", "dest")),
                               ("airlines", sorted(flights["airline"].dropna().unique()), ("airline",)),
                               ("types", sorted(flights["type"].dropna().unique()), ("type",))):
        pos = {v: i for i, v in enumerate(values)}
        out["dicts"][name] = list(values)
        for c in cols:
            out["columns"][c] = [pos.get(v, -1) if isinstance(v, str) else -1 for v in flights[c]]
    out["columns"]["callsign"] = [v if isinstance(v, str) else "" for v in flights["callsign"]]
    return out


def chunks(tq, xq, yq, alt, leg, flight, start, chunk_s) -> list[dict]:
    """Split vertices (sorted by leg, then time) into time chunks; each leg's run in a chunk starts with the
    leg's previous vertex, if any, so the segment crossing into the chunk belongs to it."""
    c = np.floor((tq - start) / chunk_s).astype(np.int64)
    first = np.r_[True, leg[1:] != leg[:-1]]
    run_start = ~first & np.r_[False, c[1:] != c[:-1]]
    prev = np.flatnonzero(run_start) - 1          # vertices copied into the next chunk
    rows = np.r_[np.arange(len(tq)), prev]
    chunk_of = np.r_[c, c[prev + 1]]
    order = np.lexsort((tq[rows], leg[rows], chunk_of))
    rows, chunk_of = rows[order], chunk_of[order]
    out = []
    for k in np.unique(chunk_of):
        r = rows[chunk_of == k]
        t0 = start + k * chunk_s
        lg = leg[r]
        ls = np.flatnonzero(np.r_[True, lg[1:] != lg[:-1]])
        rel = np.round(tq[r] - t0)
        assert rel.min() >= -32768 and rel.max() <= 32767, "segment too long for int16 times"
        body = b"".join([ls.astype("<u4").tobytes(), flight[r[ls]].astype("<i4").tobytes(),
                         xq[r].astype("<u2").tobytes(), yq[r].astype("<u2").tobytes(),
                         rel.astype("<i2").tobytes(), alt[r].astype("u1").tobytes()])
        out.append(dict(index=int(k), t0=float(t0), legs=len(ls), vertices=len(r), body=body))
    return out


def update_index(root: Path) -> None:
    """root/index.json lists every export in root (folders with a meta.json), for the player's menu."""
    names = sorted(p.parent.name for p in root.glob("*/meta.json"))
    (root / "index.json").write_text(json.dumps({"datasets": names}))


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("parquet", type=Path, nargs="+", help="Parquet directories from traces_to_parquet.py")
    ap.add_argument("-o", "--out", type=Path, required=True, help="output folder, e.g. web/data/2026-11-12-us")
    ap.add_argument("--view", choices=sorted(VIEWS), default="us", help="preset area (default us)")
    ap.add_argument("--flights", type=Path, help="flights table from flights.py (its _legs table must be beside it)")
    ap.add_argument("--day", help="local date (YYYY-MM-DD), from --day-start to the same time next day")
    ap.add_argument("--day-start", default="03:00", help="local start time for --day (default 03:00)")
    ap.add_argument("--start", help="UTC start time, ISO format; ignored with --day")
    ap.add_argument("--end", help="UTC end time, ISO format; ignored with --day")
    ap.add_argument("--categories", default=",".join(AIRLINER_CATEGORIES),
                    help="comma-separated ADS-B categories, or 'all' (default A3,A4,A5)")
    ap.add_argument("--tolerance", type=float, default=250.0,
                    help="Douglas-Peucker tolerance, metres (default 250: about 1/10 px of the whole-US view)")
    ap.add_argument("--chunk", type=int, default=3600, help="seconds per chunk file (default 3600)")
    opts = ap.parse_args(argv)

    view, tz = view_and_tz(opts.view, None, None)
    if opts.day:
        start, end = local_day_window(opts.day, opts.day_start, tz)
    elif opts.start and opts.end:
        start, end = parse_time(opts.start), parse_time(opts.end)
    else:
        ap.error("pass --day, or --start and --end")
    categories = None if opts.categories == "all" else [c.strip() for c in opts.categories.split(",") if c.strip()]
    t0 = time.time()

    def log(msg):
        print(f"{msg}  ({time.time() - t0:.0f}s)", file=sys.stderr)

    df = load(opts.parquet, categories, start, end)
    if df.empty:
        sys.exit("no points match the filters")
    log(f"loaded {len(df):,} points, {df['key'].nunique():,} legs")
    counts = counter(df["icao"].to_numpy(), df["t"].to_numpy(), start, end)

    transformer = Transformer.from_crs("EPSG:4326", view["proj"], always_xy=True)
    x, y = transformer.transform(df["lon"].to_numpy(np.float64), df["lat"].to_numpy(np.float64))
    x, y = np.asarray(x), np.asarray(y)
    extent = extent_for(view, transformer)
    w, h = extent[2] - extent[0], extent[3] - extent[1]
    quant = (extent[0] - QUANT_MARGIN * w, extent[1] - QUANT_MARGIN * h,
             extent[2] + QUANT_MARGIN * w, extent[3] + QUANT_MARGIN * h)
    inside, leg = split_outside(x, y, df["key"].to_numpy(), quant)
    keep = np.zeros(len(x), dtype=bool)
    keep[inside] = simplify(x[inside], y[inside], leg[inside], opts.tolerance)
    log(f"thinned to {keep.sum():,} vertices ({keep.sum() / len(x):.1%})")

    # flight row per point: (source, converter leg_id) -> flight_id -> row in the exported table
    flight = np.full(len(df), -1, dtype=np.int64)
    flights = None
    if opts.flights:
        legs_map = pd.read_parquet(opts.flights.with_name(opts.flights.stem + "_legs.parquet"),
                                   columns=["source", "leg_id", "flight_id"])
        pts = df[["source", "leg_id"]].merge(legs_map, on=["source", "leg_id"], how="left")
        fid = pts["flight_id"].to_numpy(np.float64, na_value=np.nan)
        used = np.unique(fid[keep & np.isfinite(fid)]).astype(np.int64)
        allf = pd.read_parquet(opts.flights, columns=["flight_id", "origin", "dest", "airline", "type", "callsign"])
        flights = allf.set_index("flight_id").loc[used].reset_index()
        row = pd.Series(np.arange(len(used)), index=used)
        ok = np.isfinite(fid)
        flight[ok] = row.reindex(fid[ok].astype(np.int64)).fillna(-1).to_numpy(np.int64)
        log(f"{len(flights):,} flights; {(flight[keep] >= 0).mean():.1%} of vertices belong to one")

    sel = keep
    tq, lg = df["t"].to_numpy()[sel], leg[sel]
    xq = np.round((x[sel] - quant[0]) / (quant[2] - quant[0]) * 65535).astype(np.int64)
    yq = np.round((y[sel] - quant[1]) / (quant[3] - quant[1]) * 65535).astype(np.int64)
    alt = np.clip(np.nan_to_num(df["alt"].to_numpy(np.float64, na_value=np.nan)[sel], nan=0.0) / 200, 0, 255)
    same = lg[1:] == lg[:-1]
    max_seg = float(np.max(np.diff(tq)[same])) if same.any() else 0.0

    out = opts.out
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("chunk-*.bin.gz"):
        old.unlink()
    parts = chunks(tq, xq, yq, alt.astype(np.int64), lg, flight[sel], start, opts.chunk)
    chunk_meta, total = [], 0
    for p in parts:
        name = f"chunk-{p['index']:02d}.bin.gz"
        data = gzip.compress(p["body"], 6)
        (out / name).write_bytes(data)
        total += len(data)
        chunk_meta.append(dict(file=name, t0=p["t0"], legs=p["legs"], vertices=p["vertices"], bytes=len(data)))
    if flights is not None:
        (out / "flights.json").write_text(json.dumps(flight_table(flights), separators=(",", ":")))
    meta = dict(version=1, view=opts.view, proj=view["proj"], extent=extent, quant=quant, tz=str(tz),
                start=start, end=end, chunk_s=opts.chunk, max_seg_s=max_seg, tolerance_m=opts.tolerance,
                categories=categories, chunks=chunk_meta, flights="flights.json" if flights is not None else None,
                counter=dict(t0=start, step=COUNTER_STEP, window=COUNTER_WINDOW, counts=counts),
                sources=[p.name for p in opts.parquet])
    (out / "meta.json").write_text(json.dumps(meta, separators=(",", ":")))
    update_index(out.parent)
    log(f"wrote {len(parts)} chunks, {total / 1e6:.1f} MB, to {out}")


if __name__ == "__main__":
    main()
