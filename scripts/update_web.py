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
    uv run scripts/update_web.py --live --deploy prod                  # a runner that starts empty (the Action)
    uv run scripts/update_web.py --live --days 2026-11-01..2026-11-07  # back-fill those days

Steps, each a run of the existing scripts:
  1. traces_to_parquet.py --stream-new: every UTC day published after the newest one in parquet/ (about three
     hours after the day ends), for every region.
  2. Which local days to export: a local day from 03:00 runs into the next UTC file, so a day D of a region is
     exported whole to web/data/D-<region> once parquet/ holds both D and D+1 and it has no whole export yet. The
     newest UTC day D is exported partial (export_web.py --partial: up to 00:00 UTC, meta.partial) if it has no
     export at all, and again whole on the run that finds D+1. So the site shows the day up to about five hours
     ago, not a day and a half.
  3. flights.py over those days plus one either side (so flights cut at midnight join), in batches of at most
     --batch days to bound memory, to analysis/flights-<region>-<first>-to-<last>.parquet (reused if present).
  4. export_web.py for each day, which also refreshes web/data/index.json.
  5. With --deploy, scripts/deploy_web.py (draft, or prod): a partial deploy that keeps every published day.
A day that fails to fetch or export is reported at the end (exit status 1); the rest still go ahead.
The holding-pattern analysis is not part of this.

--live is for a machine with nothing on it (the GitHub Action). Published days come from the live site's
index.json (its "partial" list says which are partial), not web/data. Per region it exports, from a week before
the newest published day, every day not yet published whole whose next UTC day adsb.lol has released, and the
newest released UTC day partial unless it is published already (or exactly --days A..B, by the same rule,
skipping days published whole unless --force), earliest first and at most --max-days a run (the next run carries
on). A region with nothing published needs a back-fill with --days.
Each batch streams just the UTC days it needs (traces_to_parquet.py --stream A..B), finds flights, exports with
--no-basemap (the basemaps are already live), then deletes the Parquet it streamed that the next batch doesn't
need, so the disk stays small. It deploys only if something was exported.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REGIONS = ["us", "europe", "neasia"]
DAY = timedelta(days=1)
LOOKBACK = timedelta(days=7)  # --live retries unpublished days this far before the newest published one


def dated_dirs(folder: Path, region: str, marker: str | None = None) -> set[date]:
    """Dates of the <YYYY-MM-DD>-<region> folders in folder (holding marker, if given)."""
    rx = re.compile(rf"(\d{{4}}-\d{{2}}-\d{{2}})-{re.escape(region)}$")
    if not folder.is_dir():
        return set()
    return {date.fromisoformat(m.group(1)) for p in folder.iterdir() if p.is_dir() and (m := rx.match(p.name)) and (marker is None or (p / marker).exists())}


Due = tuple[date, bool]  # a local day to export, and whether to export it partial (up to 00:00 UTC)


def due(cand: list[date], newest: date) -> list[Due]:
    """cand as exports: whole where the next UTC day (newest at most) is in, partial for newest itself."""
    return [(d, d == newest) for d in cand if d <= newest]


def to_export(converted: set[date], complete: set[date], partial: set[date]) -> list[Due]:
    """Local days to export: whole where both UTC files are converted and no whole export exists yet; partial for
    the newest converted day if it has no export at all."""
    if not converted:
        return []
    newest = max(converted)
    cand = [d for d in sorted(converted) if d not in complete and (d + DAY in converted or d == newest)]
    return [x for x in due(cand, newest) if not (x[1] and x[0] in partial)]


def exported_days(folder: Path, region: str) -> tuple[set[date], set[date]]:
    """(complete, partial) local days exported in folder, from each export's meta.json (written last, so a folder
    without one died part way and counts as neither)."""
    complete, partial = set(), set()
    for d in dated_dirs(folder, region, "meta.json"):
        meta = json.loads((folder / f"{d}-{region}" / "meta.json").read_text())
        (partial if meta.get("partial") else complete).add(d)
    return complete, partial


def batches(days: list[Due], converted: set[date], size: int) -> list[tuple[list[Due], list[date]]]:
    """Split export days into runs of consecutive days (at most size), each with the converted days its flights
    table needs: the run plus one day either side, where converted."""
    runs: list[list[Due]] = []
    for x in days:
        if runs and x[0] - runs[-1][-1][0] == DAY and len(runs[-1]) < size:
            runs[-1].append(x)
        else:
            runs.append([x])
    out = []
    for run in runs:
        span = [run[0][0] - DAY + k * DAY for k in range(len(run) + 2)]
        out.append((run, [d for d in span if d in converted]))
    return out


NAME_RX = re.compile(r"^(\d{4}-\d{2}-\d{2})-(.+)$")


def published_by_region(names: list[str]) -> dict[str, set[date]]:
    """Export names (<date>-<region>) grouped into published dates per region."""
    out: dict[str, set[date]] = {}
    for n in names:
        if m := NAME_RX.match(n):
            out.setdefault(m.group(2), set()).add(date.fromisoformat(m.group(1)))
    return out


def plan_live(published: dict[str, set[date]], partial: dict[str, set[date]], newest_utc: date,
              regions: list[str], days: tuple[date, date] | None, max_days: int, force: bool) -> dict[str, list[Due]]:
    """Local days to export per region, earliest first, at most max_days: whole where UTC day D+1 is out, partial
    for D = newest_utc. Without days: from a week before the newest published day, every day not published whole
    (a partial day is left alone until it can be completed). With days: that range, skipping days published whole
    (or partial days that would stay partial) unless force."""
    out = {}
    for region in regions:
        pub = published.get(region, set())
        complete = pub - partial.get(region, set())
        if days:
            first, last = days
            cand = [first + k * DAY for k in range((last - first).days + 1)]
        elif pub:
            # from a week before the newest published day (but not before the first), so a day that failed
            # while later ones went up is tried again
            start = max(min(pub), max(pub) - LOOKBACK)
            cand = [start + k * DAY for k in range((newest_utc - start).days + 1)]
        else:
            cand = []
        todo = due(cand, newest_utc)
        if not force:
            todo = [(d, p) for d, p in todo if d not in complete and not (p and d in pub)]
        out[region] = todo[:max_days]
    return out


def describe(days: list[Due]) -> str:
    return ", ".join(f"{d}{' (partial)' if p else ''}" for d, p in days)


def prune(span: list[date], next_span: list[date], existed: set[date]) -> list[date]:
    """Parquet days to delete after a batch: the ones this run streamed that the next batch doesn't need."""
    return [d for d in span if d not in next_span and d not in existed]


def run(cmd: list[str], dry: bool) -> bool:
    print(f"{time.strftime('%H:%M:%S')} $ {' '.join(cmd)}", file=sys.stderr, flush=True)
    if dry:
        return True
    return subprocess.run(cmd, cwd=ROOT).returncode == 0


def export_batch(region: str, run_days: list[Due], span: list[date], opts, failed: list[str],
                 extra: tuple[str, ...] = (), flights_extra: tuple[str, ...] = ()) -> bool:
    """flights.py over span (with flights_extra), then export_web.py (with extra) for each day of run_days, a
    partial one from its own UTC day only; True if any day was exported."""
    table = ROOT / "analysis" / f"flights-{region}-{span[0]}-to-{span[-1]}.parquet"
    if not table.exists() or opts.dry_run:
        ok = run(["uv", "run", "scripts/flights.py", *[f"parquet/{d}-{region}" for d in span],
                  "-o", str(table.relative_to(ROOT)), *flights_extra], opts.dry_run)
        if not ok:
            failed += [f"{d}-{region} (flights)" for d, _ in run_days]
            return False
    exported = False
    for d, partial in run_days:
        folders = [f"parquet/{d}-{region}"] + ([] if partial else [f"parquet/{d + DAY}-{region}"])
        ok = run(["uv", "run", "scripts/export_web.py", *folders, "--view", region, "--day", str(d),
                  *(["--partial"] if partial else []), "--flights", str(table.relative_to(ROOT)),
                  "-o", f"web/data/{d}-{region}", *extra], opts.dry_run)
        if ok:
            exported = True
        else:
            failed.append(f"{d}-{region}")
    return exported


def laptop_run(opts, regions: list[str], failed: list[str]) -> bool:
    parquet, data = ROOT / "parquet", ROOT / "web/data"
    if not opts.no_fetch:
        cmd = ["uv", "run", "scripts/traces_to_parquet.py", "--stream-new"]
        for r in regions:
            cmd += ["--region", r]
        if not run(cmd, opts.dry_run):
            failed.append("fetch (see above)")
    exported_any = False
    for region in regions:
        converted = dated_dirs(parquet, region)
        days = to_export(converted, *exported_days(data, region))
        if not days:
            newest = max(converted, default=None)
            print(f"{region}: nothing to export (converted up to {newest}, exported partial until the next)",
                  file=sys.stderr)
            continue
        print(f"{region}: exporting {describe(days)}", file=sys.stderr)
        for run_days, span in batches(days, converted, opts.batch):
            exported_any |= export_batch(region, run_days, span, opts, failed)
    return exported_any


def live_run(opts, regions: list[str], failed: list[str]) -> bool:
    import livesite
    import releases
    names, partial_names = livesite.live_listing()
    published, partial = published_by_region(names), published_by_region(sorted(partial_names))
    newest = releases.newest_published(datetime.now(timezone.utc).date())
    if newest is None:
        failed.append("no adsb.lol release found")
        return False
    days_range = None
    if opts.days:
        listed = releases.parse_days(opts.days)
        days_range = (min(listed), max(listed))
    plan = plan_live(published, partial, newest, regions, days_range, opts.max_days, opts.force)
    parquet = ROOT / "parquet"
    exported_any = False
    for region, days in plan.items():
        if not days:
            why = ("nothing published yet; back-fill with --days" if region not in published and not days_range
                   else f"nothing to export (adsb.lol is out to {newest}, published partial until the next)")
            print(f"{region}: {why}", file=sys.stderr)
            continue
        print(f"{region}: exporting {describe(days)}", file=sys.stderr)
        # the UTC days each batch needs: its days and one either side, all released by now
        needed = {d + k * DAY for d, _ in days for k in (-1, 0, 1)}
        bs = batches(days, {d for d in needed if d <= newest}, opts.batch)
        for i, (run_days, span) in enumerate(bs):
            existed = {d for d in span if (parquet / f"{d}-{region}").exists()}
            if not run(["uv", "run", "scripts/traces_to_parquet.py", "--stream", f"{span[0]}..{span[-1]}",
                        "--region", region], opts.dry_run):
                failed += [f"{d}-{region} (fetch)" for d, _ in run_days]
                continue
            # one day at a time: flights.py holds a whole US day at once (~10 GB in Linux), so its default of
            # reading four at once overflows the runner's 16 GB, which then shuts down
            exported_any |= export_batch(region, run_days, span, opts, failed, ("--no-basemap",), ("-j", "1"))
            for d in prune(span, bs[i + 1][1] if i + 1 < len(bs) else [], existed):
                print(f"  removing parquet/{d}-{region}", file=sys.stderr)
                if not opts.dry_run:
                    shutil.rmtree(parquet / f"{d}-{region}", ignore_errors=True)
    return exported_any


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--region", choices=REGIONS, action="append", help="region to update (default: all); repeat")
    ap.add_argument("--no-fetch", action="store_true", help="don't stream new days from GitHub")
    ap.add_argument("--batch", type=int, default=7, help="most local days per flights.py run (default 7)")
    ap.add_argument("--deploy", nargs="?", const="draft", choices=["draft", "prod"],
                    help="deploy to Netlify afterwards: a draft (the default) or prod")
    ap.add_argument("--dry-run", action="store_true", help="print the commands instead of running them")
    live = ap.add_argument_group("on a machine that starts empty (the GitHub Action)")
    live.add_argument("--live", action="store_true", help="decide from the live site's index; stream only what's needed")
    live.add_argument("--days", metavar="A..B", help="with --live: export exactly these local days (a back-fill)")
    live.add_argument("--max-days", type=int, default=14, help="with --live: most days per region per run (default 14)")
    live.add_argument("--force", action="store_true", help="with --live --days: redo days already published")
    opts = ap.parse_args(argv)
    if (opts.days or opts.force) and not opts.live:
        ap.error("--days and --force go with --live")
    regions = opts.region or REGIONS
    failed: list[str] = []
    exported_any = (live_run if opts.live else laptop_run)(opts, regions, failed)

    # a laptop run deploys unless everything failed (one with nothing new still picks up page changes);
    # a live run only when it exported something (page changes deploy on their own)
    if opts.deploy and (exported_any or (not opts.live and not failed)):
        if not run(["uv", "run", "scripts/deploy_web.py"] + (["--prod"] if opts.deploy == "prod" else []), opts.dry_run):
            failed.append("deploy")
    if failed:
        print(f"FAILED: {', '.join(failed)}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
