# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Bring the browser player up to date: fetch new adsb.lol days, find their flights, export them, deploy.

Usage:
    uv run scripts/update_web.py                    # fetch, flights, export; then deploy by hand
    uv run scripts/update_web.py --dry-run          # say what would run
    uv run scripts/update_web.py --deploy           # ... then a Netlify draft (preview URL)
    uv run scripts/update_web.py --deploy prod      # ... then the live site
    uv run scripts/update_web.py --no-fetch         # only export days already in parquet/

Steps, each a run of the existing scripts:
  1. traces_to_parquet.py --stream-new: every UTC day published after the newest one in parquet/ (about three
     hours after the day ends), for every region.
  2. Which local days to export: a day D of a region is exported to web/data/D-<region> if that folder is missing
     and parquet/ holds both D and D+1 (a local day from 03:00 runs into the next UTC file). So the newest UTC day
     waits for the next one, and the site runs about a day and a half behind adsb.lol.
  3. flights.py over those days plus one either side (so flights cut at midnight join), in batches of at most
     --batch days to bound memory, to analysis/flights-<region>-<first>-to-<last>.parquet (reused if present).
  4. export_web.py for each day, which also refreshes web/data/index.json.
  5. With --deploy, scripts/deploy_web.sh (draft, or prod).
A day that fails to fetch or export is reported at the end (exit status 1); the rest still go ahead.
The holding-pattern analysis is not part of this.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import time
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REGIONS = ["us", "europe"]
DAY = timedelta(days=1)


def dated_dirs(folder: Path, region: str, marker: str | None = None) -> set[date]:
    """Dates of the <YYYY-MM-DD>-<region> folders in folder (holding marker, if given)."""
    rx = re.compile(rf"(\d{{4}}-\d{{2}}-\d{{2}})-{re.escape(region)}$")
    if not folder.is_dir():
        return set()
    return {date.fromisoformat(m.group(1)) for p in folder.iterdir() if p.is_dir() and (m := rx.match(p.name)) and (marker is None or (p / marker).exists())}


def to_export(converted: set[date], exported: set[date]) -> list[date]:
    """Local days with both UTC files converted and no export yet."""
    return sorted(d for d in converted if d + DAY in converted and d not in exported)


def batches(days: list[date], converted: set[date], size: int) -> list[tuple[list[date], list[date]]]:
    """Split export days into runs of consecutive days (at most size), each with the converted days its flights
    table needs: the run plus one day either side, where converted."""
    runs: list[list[date]] = []
    for d in days:
        if runs and d - runs[-1][-1] == DAY and len(runs[-1]) < size:
            runs[-1].append(d)
        else:
            runs.append([d])
    out = []
    for run in runs:
        span = [run[0] - DAY + k * DAY for k in range(len(run) + 2)]
        out.append((run, [d for d in span if d in converted]))
    return out


def run(cmd: list[str], dry: bool) -> bool:
    print(f"{time.strftime('%H:%M:%S')} $ {' '.join(cmd)}", file=sys.stderr, flush=True)
    if dry:
        return True
    return subprocess.run(cmd, cwd=ROOT).returncode == 0


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--region", choices=REGIONS, action="append", help="region to update (default: all); repeat")
    ap.add_argument("--no-fetch", action="store_true", help="don't stream new days from GitHub")
    ap.add_argument("--batch", type=int, default=7, help="most local days per flights.py run (default 7)")
    ap.add_argument("--deploy", nargs="?", const="draft", choices=["draft", "prod"],
                    help="deploy to Netlify afterwards: a draft (the default) or prod")
    ap.add_argument("--dry-run", action="store_true", help="print the commands instead of running them")
    opts = ap.parse_args(argv)
    regions = opts.region or REGIONS
    parquet, data, analysis = ROOT / "parquet", ROOT / "web/data", ROOT / "analysis"
    failed: list[str] = []

    if not opts.no_fetch:
        cmd = ["uv", "run", "scripts/traces_to_parquet.py", "--stream-new"]
        for r in regions:
            cmd += ["--region", r]
        if not run(cmd, opts.dry_run):
            failed.append("fetch (see above)")

    exported_any = False
    for region in regions:
        converted = dated_dirs(parquet, region)
        # export_web.py writes meta.json last, so a folder without it is an export that died part way
        days = to_export(converted, dated_dirs(data, region, "meta.json"))
        if not days:
            newest = max(converted, default=None)
            print(f"{region}: nothing to export (converted up to {newest}; the newest day waits for the next)",
                  file=sys.stderr)
            continue
        print(f"{region}: exporting {', '.join(map(str, days))}", file=sys.stderr)
        for run_days, span in batches(days, converted, opts.batch):
            table = analysis / f"flights-{region}-{span[0]}-to-{span[-1]}.parquet"
            if not table.exists() or opts.dry_run:
                ok = run(["uv", "run", "scripts/flights.py", *[f"parquet/{d}-{region}" for d in span],
                          "-o", str(table.relative_to(ROOT))], opts.dry_run)
                if not ok:
                    failed += [f"{d}-{region} (flights)" for d in run_days]
                    continue
            for d in run_days:
                ok = run(["uv", "run", "scripts/export_web.py", f"parquet/{d}-{region}", f"parquet/{d + DAY}-{region}",
                          "--view", region, "--day", str(d), "--flights", str(table.relative_to(ROOT)),
                          "-o", f"web/data/{d}-{region}"], opts.dry_run)
                if ok:
                    exported_any = True
                else:
                    failed.append(f"{d}-{region}")

    # deploy unless everything failed (a run with nothing new still deploys, picking up page changes)
    if opts.deploy and (exported_any or not failed):
        if not run(["scripts/deploy_web.sh"] + (["--prod"] if opts.deploy == "prod" else []), opts.dry_run):
            failed.append("deploy")
    if failed:
        print(f"FAILED: {', '.join(failed)}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
