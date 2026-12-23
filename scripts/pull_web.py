# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Bring the published exports down from the live site into web/data, for working on a laptop.

Usage:
    uv run scripts/pull_web.py                        # every published day not already here
    uv run scripts/pull_web.py --since 2026-12-01 --region us
    uv run scripts/pull_web.py --dry-run              # list what would be fetched

Plain HTTP from https://patterns.husk.org, no token. A day counts as here when its folder has a meta.json, which
is written last, so an interrupted pull is redone next time (the same rule update_web.py uses). The chunk list
comes from each day's meta.json (days when the clocks change have 23 or 25). A basemap is fetched only when
missing, since a laptop may hold a newer one (--force-basemap to replace it). index.json is then rewritten from
the folders, as export_web.py does.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import livesite

ROOT = Path(__file__).resolve().parent.parent


def missing_days(names: list[str], data: Path, partial: set[str] = frozenset()) -> list[str]:
    """Published days not here, or here partial while the site (whose partial days are partial) has them whole."""
    def stale(n):
        meta = data / n / "meta.json"
        return not meta.exists() or (n not in partial and json.loads(meta.read_text() or "{}").get("partial"))
    return [n for n in names if stale(n)]


def pull_day(base: str, name: str, data: Path, fetch=livesite.fetch) -> int:
    """Download one export into data/name; meta.json is written last. Returns bytes written."""
    url = f"{base}/data/{name}"
    meta_bytes = fetch(f"{url}/meta.json")
    meta = json.loads(meta_bytes)
    day = data / name
    day.mkdir(parents=True, exist_ok=True)
    # an older copy (a partial day pulled before it was completed): meta.json first, so a pull cut short is redone
    for old in [day / "meta.json", *day.glob("chunk-*.bin.gz"), *day.glob("flights*.json"),
                *day.glob("ends-*.bin.gz"), *day.glob("diversions-*.json"), *day.glob("events-*.json")]:
        old.unlink(missing_ok=True)
    total = 0
    for file in [c["file"] for c in meta["chunks"]] + [meta["flights"]] + (
            [meta["ends"]["file"]] if meta.get("ends") else []) + (
            [meta["diversions"]] if meta.get("diversions") else []) + (
            [meta["events"]] if meta.get("events") else []):
        body = fetch(f"{url}/{file}")
        (day / file).write_bytes(body)
        total += len(body)
    (day / "meta.json").write_bytes(meta_bytes)
    return total + len(meta_bytes)


def write_index(data: Path) -> None:
    """data/index.json lists every export folder with a meta.json, and the partial ones (export_web's rule)."""
    (data / "index.json").write_text(json.dumps(livesite.index_doc(data)))


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--region", action="append", help="only this region (e.g. us); repeatable")
    ap.add_argument("--since", metavar="DATE", help="only days from this date (YYYY-MM-DD)")
    ap.add_argument("--force-basemap", action="store_true", help="replace local basemaps with the live ones")
    ap.add_argument("--data", type=Path, default=ROOT / "web" / "data", help="where exports go (default web/data)")
    ap.add_argument("--site", default=livesite.SITE_URL, help=f"site to pull from (default {livesite.SITE_URL})")
    ap.add_argument("--dry-run", action="store_true", help="list what would be fetched")
    opts = ap.parse_args(argv)

    names, partial = livesite.live_listing(opts.site)
    if opts.region:
        names = [n for n in names if n.split("-", 3)[-1] in opts.region]
    if opts.since:
        names = [n for n in names if n[:10] >= opts.since]
    todo = missing_days(names, opts.data, partial)
    regions = sorted({n.split("-", 3)[-1] for n in names})
    basemaps = [f"basemap-{r}.json.gz" for r in regions
                if opts.force_basemap or not (opts.data / f"basemap-{r}.json.gz").exists()]
    print(f"{len(names)} published, {len(todo)} to fetch{'; basemaps ' + ', '.join(basemaps) if basemaps else ''}",
          file=sys.stderr)
    if opts.dry_run:
        for n in todo:
            print(f"  {n}", file=sys.stderr)
        return
    opts.data.mkdir(parents=True, exist_ok=True)
    for b in basemaps:
        (opts.data / b).write_bytes(livesite.fetch(f"{opts.site}/data/{b}"))
    for i, n in enumerate(todo, 1):
        size = pull_day(opts.site, n, opts.data)
        print(f"  {i}/{len(todo)} {n} {size / 1e6:.1f} MB", file=sys.stderr)
    write_index(opts.data)


if __name__ == "__main__":
    main()
