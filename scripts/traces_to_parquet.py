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
    # stream days straight from adsb.lol's GitHub releases (~3.5 GB each, nothing stored but the Parquet)
    uv run scripts/traces_to_parquet.py --stream 2026-11-16..2026-11-18 --region us --region europe
    # every published day after the newest one already in parquet/
    uv run scripts/traces_to_parquet.py --stream-new --region us --region europe

In stream mode -o is a pattern with {date} and {region} (default parquet/{date}-{region}). A day is written to a
temporary folder and renamed into place only when its whole archive arrived; a day already converted is skipped
unless --force. Releases appear about three hours after the UTC day ends.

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
import contextlib
import gzip
import math
import os
import re
import shutil
import signal
from datetime import date, datetime, timedelta, timezone
import sys
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

import orjson
import pyarrow as pa
import pyarrow.parquet as pq

import region_config
import releases

# (west, south, east, north), each region's clip box in regions.json: generous margins so ocean approaches and
# Canada/Mexico traffic at the edges are included, as in Koblin's original. None: keep everything (world).
REGIONS: dict[str, tuple[float, float, float, float] | None] = {
    name: r.get("clip") for name, r in region_config.REGIONS.items()}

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


# ------------------------------------------------------------------ stream mode
BATCH = 300            # traces per worker task
BATCHES_PER_PART = 200  # batches per Parquet part file
DEFAULT_PATTERN = "parquet/{date}-{region}"


def convert_batch(items: list[tuple[str, bytes]], batch_index: int, bboxes: list, opts) -> tuple[list[pa.Table], int, int]:
    """Worker: one batch of raw trace files -> one table per region (leg_id from batch_index), traces, unreadable."""
    writers = [RegionWriter(batch_index, bbox) for bbox in bboxes]
    bad = 0
    for name, raw in items:
        try:
            doc = orjson.loads(gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw)
        except Exception:
            bad += 1
            continue
        for w in writers:
            w.add(doc, opts)
    return [w.table() for w in writers], len(items), bad


def day_dirs(pattern: str, day: date, targets) -> dict[str, Path]:
    return {name: Path(pattern.replace("{date}", day.isoformat()).replace("{region}", name)) for name, _ in targets}


@contextlib.contextmanager
def exit_on_signal():
    """Turn SIGTERM and SIGHUP into SystemExit while streaming, so temp folders are cleaned up on the way out."""
    def handler(signum, frame):
        raise SystemExit(f"stopped by signal {signum}")
    old = {sig: signal.signal(sig, handler) for sig in (signal.SIGTERM, signal.SIGHUP)}
    try:
        yield
    finally:
        for sig, h in old.items():
            signal.signal(sig, h)


def remove_stale(final: Path) -> None:
    """Remove <final>.tmp-* / .old-* folders left by an earlier run that was killed outright."""
    for p in final.parent.glob(f"{final.name}.tmp-*"):
        shutil.rmtree(p, ignore_errors=True)
    for p in final.parent.glob(f"{final.name}.old-*"):
        shutil.rmtree(p, ignore_errors=True)


def stream_day(day: date, targets, pattern: str, opts, log) -> None:
    """Convert one published day into its region folders, whole or not at all. Raises on failure."""
    rel = releases.release(day, allow_small=getattr(opts, "allow_small", False))
    if rel is None:
        raise LookupError(f"{day}: not published, or far smaller than usual (scripts/release_sizes.py)")
    tag, urls, size = rel
    log(f"{day}: {tag}, {size / 2**30:.2f} GiB in {len(urls)} part(s)")
    finals = day_dirs(pattern, day, targets)
    temps = {r: d.with_name(f"{d.name}.tmp-{os.getpid()}") for r, d in finals.items()}
    writers: dict[str, pq.ParquetWriter] = {}
    parts: dict[str, int] = {}
    counts = dict(traces=0, bad=0, rows=0)
    start = time.time()

    def write(tables, batch_index):
        part = batch_index // BATCHES_PER_PART
        for (r, _), table in zip(targets, tables):
            if parts.get(r) != part:
                if r in writers:
                    writers[r].close()
                writers[r] = pq.ParquetWriter(temps[r] / f"part-{part:04d}.parquet", SCHEMA, **WRITE_OPTS)
                parts[r] = part
            if table.num_rows:
                writers[r].write_table(table)
                counts["rows"] += table.num_rows

    try:
        for final, t in zip(finals.values(), temps.values()):
            if final.parent.is_dir():
                remove_stale(final)
            t.mkdir(parents=True)
        bboxes = [b for _, b in targets]
        with ProcessPoolExecutor(max_workers=opts.jobs) as pool:
            pending: dict = {}
            next_write = 0
            done: dict[int, tuple] = {}
            batch, index = [], 0

            def collect(block: bool):
                nonlocal next_write
                ready = [f for f in pending if f.done()] if not block else [next(as_completed(pending))]
                for f in ready:
                    done[pending.pop(f)] = f.result()
                # write in batch order so part files fill in sequence
                while next_write in done:
                    tables, n, bad = done.pop(next_write)
                    counts["traces"] += n
                    counts["bad"] += bad
                    write(tables, next_write)
                    next_write += 1

            for item in releases.stream_traces(urls, expected_size=size):
                batch.append(item)
                if len(batch) >= BATCH:
                    pending[pool.submit(convert_batch, batch, index, bboxes, opts)] = index
                    batch, index = [], index + 1
                    while len(pending) >= opts.jobs * 3:
                        collect(True)
                    collect(False)
                    if index % 50 == 0:
                        log(f"  {day}: {counts['traces']:,} traces, {counts['rows']:,} points, "
                            f"{time.time() - start:.0f}s")
            if batch:
                pending[pool.submit(convert_batch, batch, index, bboxes, opts)] = index
            while pending:
                collect(True)
        for w in writers.values():
            w.close()
        writers.clear()
        if counts["traces"] < opts.min_traces:
            raise RuntimeError(f"{day}: only {counts['traces']:,} traces - stream cut short?")
        for r, final in finals.items():
            old = final.with_name(f"{final.name}.old-{os.getpid()}")
            if final.exists():
                final.rename(old)
            temps[r].rename(final)
            if old.exists():
                shutil.rmtree(old)
        log(f"{day}: {counts['traces']:,} traces ({counts['bad']} unreadable) -> {counts['rows']:,} points in "
            f"{len(finals)} region(s), {time.time() - start:.0f}s")
    except BaseException:
        for w in writers.values():
            try:
                w.close()
            except Exception:
                pass
        for t in temps.values():
            if t.exists():
                shutil.rmtree(t)
        raise


def newest_converted(pattern: str, targets) -> date | None:
    """Newest day whose folders exist for every target region."""
    parent = Path(pattern).parent
    if not parent.is_dir():
        return None
    found: dict[str, set] = {r: set() for r, _ in targets}
    for r, _ in targets:
        rx = re.compile(re.escape(Path(pattern).name).replace(re.escape("{date}"), r"(\d{4}-\d{2}-\d{2})")
                        .replace(re.escape("{region}"), re.escape(r)) + "$")
        for p in parent.iterdir():
            m = rx.match(p.name)
            if m and p.is_dir():
                found[r].add(date.fromisoformat(m.group(1)))
    common = set.intersection(*found.values()) if found else set()
    return max(common) if common else None


def stream_main(ap, opts, targets) -> None:
    pattern = str(opts.out) if opts.out else DEFAULT_PATTERN
    if "{date}" not in pattern:
        ap.error("in stream mode -o must contain {date}, e.g. 'parquet/{date}-{region}'")
    if len(targets) > 1 and "{region}" not in pattern:
        ap.error("several --region values need {region} in -o")

    def log(msg):
        print(f"{time.strftime('%H:%M:%S')} {msg}", file=sys.stderr, flush=True)

    if opts.stream_new:
        last = newest_converted(pattern, targets)
        if last is None:
            ap.error(f"no converted days match {pattern}; use --stream DAYS first")
        today = datetime.now(timezone.utc).date()
        newest = releases.newest_published(today)
        days = [last + timedelta(days=k) for k in range(1, (newest - last).days + 1)] if newest and newest > last else []
        if not days:
            log(f"nothing new published after {last}")
            return
        log(f"converted up to {last}; published up to {newest}: {len(days)} day(s) to stream")
    else:
        days = releases.parse_days(opts.stream)
    failed = []
    with exit_on_signal():
        _stream_days(days, targets, pattern, opts, log, failed)
    if failed:
        log(f"FAILED: {' '.join(d.isoformat() for d in failed)}")
        sys.exit(1)


def _stream_days(days, targets, pattern, opts, log, failed: list) -> None:
    for day in days:
        if all(d.exists() for d in day_dirs(pattern, day, targets).values()) and not opts.force:
            log(f"{day}: already converted (use --force to redo)")
            continue
        for attempt in range(3):
            try:
                stream_day(day, targets, pattern, opts, log)
                break
            except LookupError as e:
                log(str(e))
                failed.append(day)
                break
            except Exception as e:
                log(f"{day}: attempt {attempt + 1} failed: {e}")
                if attempt == 2:
                    failed.append(day)
                else:
                    time.sleep(opts.retry_pause)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("days", nargs="*", type=Path, help="extracted day directories (each containing traces/)")
    ap.add_argument("-o", "--out", type=Path,
                    help="output directory for Parquet part files; with several --region, include {region}; "
                         f"in stream mode a pattern with {{date}} (default {DEFAULT_PATTERN})")
    s_ = ap.add_mutually_exclusive_group()
    s_.add_argument("--stream", metavar="DAYS", help="stream these UTC days from GitHub: YYYY-MM-DD or A..B")
    s_.add_argument("--stream-new", action="store_true",
                    help="stream every published day after the newest one already converted")
    ap.add_argument("--force", action="store_true", help="stream mode: redo days already converted")
    ap.add_argument("--min-traces", type=int, default=10000,
                    help="stream mode: fewer traces than this means the archive was cut short (default 10000)")
    ap.add_argument("--retry-pause", type=float, default=30, help="stream mode: seconds between attempts (default 30)")
    ap.add_argument("--allow-small", action="store_true",
                    help="stream mode: take a release even if it is far smaller than the usual prod size "
                         "(releases.MIN_SHARE; see scripts/release_sizes.py)")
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
    if opts.stream or opts.stream_new:
        if opts.days:
            ap.error("give day folders or --stream/--stream-new, not both")
        if opts.out is None:
            opts.out = Path(DEFAULT_PATTERN)
        stream_main(ap, opts, resolve_targets(ap, opts))
        return
    if not opts.days or opts.out is None:
        ap.error("give day folders and -o (or use --stream / --stream-new)")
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
