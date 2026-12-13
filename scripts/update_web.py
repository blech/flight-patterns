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
  2. Which local days to export: a local day from 03:00 spans two UTC files (utc_days): D and D+1 in the US and
     Europe, D-1 and D in Japan (03:00 JST is 18:00 UTC the day before). A day of a region is exported whole to
     web/data/D-<region> once parquet/ holds both and it has no whole export yet. The local day that starts in the
     newest UTC file and runs past it is exported partial (export_web.py --partial: up to 00:00 UTC, meta.partial)
     if it has no export at all, and again whole on the run that finds the next UTC file. So the site shows the day
     up to about five hours ago, not a day and a half.
  3. flights.py over those days plus one either side (so flights cut at midnight join), in batches of at most
     --batch days to bound memory, to analysis/flights-<region>-<first>-to-<last>.parquet (reused if present).
  4. export_web.py for each day, which also refreshes web/data/index.json.
  5. With --deploy, scripts/deploy_web.py (draft, or prod): a partial deploy that keeps every published day and
     sends only what this run exported (--only), so older exports in web/data never replace published days.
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
from zoneinfo import ZoneInfo

import region_config

ROOT = Path(__file__).resolve().parent.parent
REGIONS = region_config.DAILY  # regions.json's daily regions
DAY = timedelta(days=1)
LOOKBACK = timedelta(days=7)  # --live retries unpublished days this far before the newest published one
REGION_TZ = {name: region_config.tz(name) for name in REGIONS}  # each region's local time zone
DAY_START = region_config.DAY_START  # export_web's --day-start
LINK_HOURS = 16  # a flight in the air when a local day ends can land this much later, in another region
LIVE_BATCH = 4   # --live: most local days per batch; every region's Parquet (1.1 GB a UTC day) is on disk at once


def utc_days(region: str, d: date) -> list[date]:
    """The UTC days (adsb.lol files) that local day d of a region covers, from DAY_START to DAY_START: [d, d+1]
    west of Greenwich and in the UK, [d-1, d] in Japan."""
    start, last = _utc_start(region, d).date(), (_utc_start(region, d + DAY) - timedelta(seconds=1)).date()
    return [start + k * DAY for k in range((last - start).days + 1)]


def _utc_start(region: str, d: date) -> datetime:
    return datetime.combine(d, DAY_START, tzinfo=ZoneInfo(REGION_TZ.get(region, "UTC"))).astimezone(timezone.utc)


def link_day(region: str, d: date) -> date:
    """The UTC day that has to be out before local day d's links to other regions are final: the one LINK_HOURS after
    its end falls in. It is d+1 for every region so far, which Japan's whole export (d-1 and d) comes too early for."""
    return (_utc_start(region, d + DAY) + timedelta(hours=LINK_HOURS) - timedelta(seconds=1)).date()


def dated_dirs(folder: Path, region: str, marker: str | None = None) -> set[date]:
    """Dates of the <YYYY-MM-DD>-<region> folders in folder (holding marker, if given)."""
    rx = re.compile(rf"(\d{{4}}-\d{{2}}-\d{{2}})-{re.escape(region)}$")
    if not folder.is_dir():
        return set()
    return {date.fromisoformat(m.group(1)) for p in folder.iterdir() if p.is_dir() and (m := rx.match(p.name)) and (marker is None or (p / marker).exists())}


Due = tuple[date, bool]  # a local day to export, and whether to export it partial (up to 00:00 UTC)


def due(cand: list[date], newest: date, region: str = "us") -> list[Due]:
    """cand as exports: whole where every UTC day it covers is out (newest at most), partial where it starts in
    newest and runs past it."""
    out = []
    for d in cand:
        u = utc_days(region, d)
        if u[-1] <= newest:
            out.append((d, False))
        elif u[0] <= newest:
            out.append((d, True))
    return out


def to_export(converted: set[date], complete: set[date], partial: set[date], region: str = "us",
              linked: dict[date, date] | None = None) -> list[Due]:
    """Local days to export: whole where its UTC files are converted and no whole export exists yet, or where its
    links (linked: the newest UTC day they used) stop short of link_day, now converted; partial for the day that
    starts in the newest converted UTC day, if it has no export at all. A day not in linked is left alone: exports
    from before there were links, or made without every region's data."""
    if not converted:
        return []
    newest = max(converted)
    short = {d for d, to in (linked or {}).items() if to < link_day(region, d) <= newest}
    cand = sorted({c + k * DAY for c in converted for k in (0, 1)} - (complete - short))
    out = []
    for d, p in due(cand, newest, region):
        u = utc_days(region, d)
        if all(x in converted for x in (u[:1] if p else u)) and not (p and d in partial):
            out.append((d, p))
    return out


def exported_days(folder: Path, region: str) -> tuple[set[date], set[date], dict[date, date]]:
    """(complete, partial, linked) local days exported in folder, from each export's meta.json (written last, so a
    folder without one died part way and counts as none of them); linked has the newest UTC day its links used."""
    complete, partial, linked = set(), set(), {}
    for d in dated_dirs(folder, region, "meta.json"):
        meta = json.loads((folder / f"{d}-{region}" / "meta.json").read_text())
        (partial if meta.get("partial") else complete).add(d)
        if meta.get("linked_to"):
            linked[d] = date.fromisoformat(meta["linked_to"])
    return complete, partial, linked


def needed(region: str, run: list[Due]) -> list[date]:
    """The UTC days a run of local days needs for its flights table: the ones they cover and the day before (so
    flights cut at midnight join), earliest first."""
    first = utc_days(region, run[0][0])[0] - DAY
    last = utc_days(region, run[-1][0])[-1]
    return [first + k * DAY for k in range((last - first).days + 1)]


def batches(days: list[Due], converted: set[date], size: int, region: str = "us") -> list[tuple[list[Due], list[date]]]:
    """Split export days into runs of consecutive days (at most size), each with the converted days its flights
    table needs: the UTC days the run covers and one either side (needed), where converted."""
    runs: list[list[Due]] = []
    for x in days:
        if runs and x[0] - runs[-1][-1][0] == DAY and len(runs[-1]) < size:
            runs[-1].append(x)
        else:
            runs.append([x])
    out = []
    for run in runs:
        out.append((run, [d for d in needed(region, run) if d in converted]))
    return out


def joint_batches(plan: dict[str, list[Due]], size: int, newest: date) -> list[tuple[dict[str, list[Due]], list[date]]]:
    """Split every region's export days into runs of consecutive dates (at most size), taken together so the regions
    can be linked, each with the UTC days it needs: from the first any region needs to the last link_day, or newest."""
    runs: list[list[date]] = []
    for d in sorted({d for todo in plan.values() for d, _ in todo}):
        if runs and d - runs[-1][-1] == DAY and len(runs[-1]) < size:
            runs[-1].append(d)
        else:
            runs.append([d])
    out = []
    for run in runs:
        todo = {r: mine for r, all_days in plan.items() if (mine := [x for x in all_days if x[0] in run])}
        first = min(needed(r, mine)[0] for r, mine in todo.items())
        last = min(newest, max(link_day(r, mine[-1][0]) for r, mine in todo.items()))
        out.append((todo, [first + k * DAY for k in range((last - first).days + 1)]))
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
              regions: list[str], days: tuple[date, date] | None, max_days: int, force: bool,
              linked: dict[str, dict[date, date]] | None = None) -> dict[str, list[Due]]:
    """Local days to export per region, earliest first, at most max_days: whole where UTC day D+1 is out, partial
    for D = newest_utc. Without days: from a week before the newest published day, every day not published whole
    (a partial day is left alone until it can be completed). With days: that range, skipping days published whole
    (or partial days that would stay partial) unless force. With linked (per region, the newest UTC day each day's
    links used), a whole day linked less far than link_day, or not at all, counts as unpublished once that is out."""
    out = {}
    for region in regions:
        pub = published.get(region, set())
        complete = pub - partial.get(region, set())
        if linked is not None:
            to = linked.get(region, {})
            complete = {d for d in complete
                        if link_day(region, d) > newest_utc or to.get(d, date.min) >= link_day(region, d)}
        if days:
            first, last = days
            cand = [first + k * DAY for k in range((last - first).days + 1)]
        elif pub:
            # from a week before the newest published day (but not before the first), so a day that failed
            # while later ones went up is tried again; up to the day after the newest UTC day, which is the
            # partial day east of Greenwich
            start = max(min(pub), max(pub) - LOOKBACK)
            cand = [start + k * DAY for k in range((newest_utc - start).days + 2)]
        else:
            cand = []
        todo = due(cand, newest_utc, region)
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
                 extra: tuple[str, ...] = (), flights_extra: tuple[str, ...] = ()) -> list[str]:
    """flights.py over span (with flights_extra), then export_web.py (with extra) for each day of run_days, a
    partial one from its own UTC day only; the names of the data written (exports, and the region's basemap if
    this batch made it)."""
    basemap = f"basemap-{region}.json.gz"
    had_basemap = (ROOT / "web" / "data" / basemap).exists()
    table = ROOT / "analysis" / f"flights-{region}-{span[0]}-to-{span[-1]}.parquet"
    if not table.exists() or opts.dry_run:
        ok = run(["uv", "run", "scripts/flights.py", *[f"parquet/{d}-{region}" for d in span],
                  "-o", str(table.relative_to(ROOT)), *flights_extra], opts.dry_run)
        if not ok:
            failed += [f"{d}-{region} (flights)" for d, _ in run_days]
            return []
    exported: list[str] = []
    for d, partial in run_days:
        u = utc_days(region, d)
        folders = [f"parquet/{x}-{region}" for x in (u[:1] if partial else u)]
        ok = run(["uv", "run", "scripts/export_web.py", *folders, "--view", region, "--day", str(d),
                  *(["--partial"] if partial else []), "--flights", str(table.relative_to(ROOT)),
                  "-o", f"web/data/{d}-{region}", *extra], opts.dry_run)
        if ok:
            exported.append(f"{d}-{region}")
        else:
            failed.append(f"{d}-{region}")
    if exported and not had_basemap and (ROOT / "web" / "data" / basemap).exists():
        exported.append(basemap)
    return exported


def laptop_run(opts, regions: list[str], failed: list[str]) -> list[str]:
    parquet, data = ROOT / "parquet", ROOT / "web/data"
    if not opts.no_fetch:
        cmd = ["uv", "run", "scripts/traces_to_parquet.py", "--stream-new"]
        for r in regions:
            cmd += ["--region", r]
        if not run(cmd, opts.dry_run):
            failed.append("fetch (see above)")
    exported: list[str] = []
    for region in regions:
        converted = dated_dirs(parquet, region)
        complete, partial, linked = exported_days(data, region)
        days = to_export(converted, complete, partial, region, linked)
        if not days:
            newest = max(converted, default=None)
            print(f"{region}: nothing to export (converted up to {newest}, exported partial until the next)",
                  file=sys.stderr)
            continue
        print(f"{region}: exporting {describe(days)}", file=sys.stderr)
        for run_days, span in batches(days, converted, opts.batch, region):
            exported += export_batch(region, run_days, span, opts, failed)
    return exported


def live_run(opts, regions: list[str], failed: list[str]) -> list[str]:
    import livesite
    import releases
    names, partial_names = livesite.live_listing()
    published, partial = published_by_region(names), published_by_region(sorted(partial_names))
    newest = releases.newest_published(datetime.now(timezone.utc).date())
    if newest is None:
        failed.append("no adsb.lol release found")
        return []
    days_range = None
    if opts.days:
        listed = releases.parse_days(opts.days)
        days_range = (min(listed), max(listed))
    plan = plan_live(published, partial, newest, regions, days_range, opts.max_days, opts.force)
    parquet = ROOT / "parquet"
    exported: list[str] = []
    for region, days in plan.items():
        if not days:
            why = ("nothing published yet; back-fill with --days" if region not in published and not days_range
                   else f"nothing to export (adsb.lol is out to {newest}, published partial until the next)")
            print(f"{region}: {why}", file=sys.stderr)
            continue
        print(f"{region}: exporting {describe(days)}", file=sys.stderr)
        # the UTC days each batch needs: the ones its days cover and one either side, all released by now
        want = {x for d in days for x in needed(region, [d])}
        bs = batches(days, {d for d in want if d <= newest}, opts.batch, region)
        for i, (run_days, span) in enumerate(bs):
            existed = {d for d in span if (parquet / f"{d}-{region}").exists()}
            if not run(["uv", "run", "scripts/traces_to_parquet.py", "--stream", f"{span[0]}..{span[-1]}",
                        "--region", region], opts.dry_run):
                failed += [f"{d}-{region} (fetch)" for d, _ in run_days]
                continue
            # one day at a time: flights.py holds a whole US day at once (~10 GB in Linux), so its default of
            # reading four at once overflows the runner's 16 GB, which then shuts down
            exported += export_batch(region, run_days, span, opts, failed, ("--no-basemap",), ("-j", "1"))
            for d in prune(span, bs[i + 1][1] if i + 1 < len(bs) else [], existed):
                print(f"  removing parquet/{d}-{region}", file=sys.stderr)
                if not opts.dry_run:
                    shutil.rmtree(parquet / f"{d}-{region}", ignore_errors=True)
    return exported


def deploy_cmd(target: str, exported: list[str]) -> list[str]:
    """deploy_web.py sending this run's exports and nothing else from web/data (the page alone if there are none)."""
    only = [a for name in exported for a in ("--only", name)] or ["--no-data"]
    return ["uv", "run", "scripts/deploy_web.py", *(["--prod"] if target == "prod" else []), *only]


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
    exported = (live_run if opts.live else laptop_run)(opts, regions, failed)

    # a laptop run deploys unless everything failed (one with nothing new still picks up page changes);
    # a live run only when it exported something (page changes deploy on their own). Either sends only this
    # run's exports: a laptop's web/data can hold old exports of days the Action has since published again.
    if opts.deploy and (exported or (not opts.live and not failed)):
        if not run(deploy_cmd(opts.deploy, exported), opts.dry_run):
            failed.append("deploy")
    if failed:
        print(f"FAILED: {', '.join(failed)}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
