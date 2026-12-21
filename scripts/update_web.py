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
    uv run scripts/update_web.py --no-fetch --rebuild --days 2026-11-07..2026-12-14 --force   # redo those days
    uv run scripts/update_web.py --live --deploy prod                  # a runner that starts empty (the Action)
    uv run scripts/update_web.py --live --days 2026-11-01..2026-11-07  # back-fill those days

Steps, each a run of the existing scripts. Each runs for every region before the next, so that flights can be linked
from one region to another:
  1. traces_to_parquet.py --stream-new: every UTC day published after the newest one in parquet/ (about three
     hours after the day ends), for every region.
  2. Which local days to export: a local day from 03:00 spans two UTC files (utc_days): D and D+1 in the US and
     Europe, D-1 and D in Japan (03:00 JST is 18:00 UTC the day before). A day of a region is exported whole to
     web/data/D-<region> once parquet/ holds both and it has no whole export yet. The local day that starts in the
     newest UTC file and runs past it is exported partial (export_web.py --partial: up to 00:00 UTC, meta.partial)
     if it has no export at all, and again whole on the run that finds the next UTC file. So the site shows the day
     up to about five hours ago, not a day and a half. A whole day is exported once more if its links can now be
     final: a flight in the air at its end may land in another region in the next UTC file (link_day), which
     Japan's whole export comes before. meta.linked_to records the newest UTC day a day's links used.
  3. flights.py per region over the UTC days those need and the one before (so flights cut at midnight join), in
     batches of at most --batch local days, to analysis/flights-<region>-<first>-to-<last>.parquet (reused if
     newer than the Parquet, unless --rebuild), then link_flights.py over all the regions' tables. Each region's
     history files for the 14 days before the batch (history.py; web/data/history-<region>-<date>.csv.gz, fetched
     from the live site where missing, history_window) go to flights.py, which links stops only for operators that
     fly a schedule, and to diversions.py, which then finds each region's diversions
     (diversions-<region>-<first>-to-<last>.csv) from the batch's table and that history, and the exports get
     them (--diversions, for the /diversions pages); --no-diversions skips that. With fewer days of history (a
     region's first weeks, or days that failed) a few sparse callsigns go unjudged.
  4. export_web.py for each day, which also refreshes web/data/index.json and writes a whole day's history file.
  5. With --deploy, scripts/deploy_web.py (draft, or prod): a partial deploy that keeps every published day and
     sends only what this run exported (--only), so older exports in web/data never replace published days.
--region limits what is exported; every region is still fetched and linked. A day that fails to fetch or export is
reported at the end (exit status 1) and the rest still go ahead: without one region's data the others are exported
with the links that can be made, and no linked_to, so --live tries them again.
The holding-pattern analysis is not part of this.

--live is for a machine with nothing on it (the GitHub Action). Published days come from the live site's
index.json ("partial" lists the partial ones, "linked" how far each is linked), not web/data. Per region it
exports, from a week before the newest published day, every day not yet published whole whose next UTC day adsb.lol
has released, every whole day whose links can now be final and aren't, and the newest released UTC day partial
unless it is published already (or exactly --days A..B, by the same rule, skipping days published whole with final
links unless --force, so a back-fill cut short can be run again), earliest first and at most --max-days a run (the
next run carries on). A region with nothing published needs a back-fill with --days.
Each batch streams just the UTC days it needs, each in one pass for every region that lacks it, finds and links
flights, exports with --no-basemap (the basemaps are already live), then deletes the Parquet it streamed that the
next batch doesn't need, so the disk stays small. It deploys once, if something was exported.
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

import history
import region_config

ROOT = Path(__file__).resolve().parent.parent
REGIONS = region_config.DAILY  # regions.json's daily regions
DAY = timedelta(days=1)
LOOKBACK = timedelta(days=7)  # --live retries unpublished days this far before the newest published one
REGION_TZ = {name: region_config.tz(name) for name in REGIONS}  # each region's local time zone
DAY_START = region_config.DAY_START  # export_web's --day-start
LINK_HOURS = 16  # a flight in the air when a local day ends can land this much later, in another region
HOLDING_REGIONS = ("us", "europe")  # holding_web.HOLDING_REGIONS (this script needs no third-party packages)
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


def laptop_days(converted: set[date], complete: set[date], partial: set[date], region: str,
                linked: dict[date, date], days: tuple[date, date], force: bool) -> list[Due]:
    """--days on a laptop: the local days in that range whose UTC files are converted (whole, or partial for the one
    that starts in the newest), skipping days exported whole with final links (and a partial day already exported
    partial) unless force."""
    if not converted:
        return []
    newest = max(converted)
    first, last = days
    cand = [first + k * DAY for k in range((last - first).days + 1)]
    out = []
    for d, p in due(cand, newest, region):
        u = utc_days(region, d)
        if not all(x in converted for x in (u[:1] if p else u)):
            continue
        final = d in complete and linked.get(d, date.min) >= link_day(region, d)
        if force or not (final or (p and d in partial)):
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
              linked: dict[str, dict[date, date]] | None = None,
              holding: dict[str, set[date]] | None = None) -> dict[str, list[Due]]:
    """Local days to export per region, earliest first, at most max_days: whole where UTC day D+1 is out, partial
    for D = newest_utc. Without days: from a week before the newest published day, every day not published whole
    (a partial day is left alone until it can be completed). With days: that range, skipping days published whole
    (or partial days that would stay partial) unless force. With linked (per region, the newest UTC day each day's
    links used), a whole day linked less far than link_day, or not at all, counts as unpublished once that is out.
    With holding (per region, the days in the live holding index), a whole day of a HOLDING_REGIONS region missing
    from it counts as unpublished too, so a day whose holding failed is done again (once the region has any)."""
    out = {}
    for region in regions:
        pub = published.get(region, set())
        complete = pub - partial.get(region, set())
        if linked is not None:
            to = linked.get(region, {})
            complete = {d for d in complete
                        if link_day(region, d) > newest_utc or to.get(d, date.min) >= link_day(region, d)}
        held = (holding or {}).get(region)
        if region in HOLDING_REGIONS and held:
            complete = {d for d in complete if d in held}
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


def prune(streamed: set[tuple[date, str]], next_span: list[date]) -> list[tuple[date, str]]:
    """(UTC day, region) folders to delete after a batch: those this run streamed whose day the next batch doesn't
    need. Folders that were there before are not in streamed, so they stay."""
    return sorted((d, r) for d, r in streamed if d not in next_span)


def run(cmd: list[str], dry: bool) -> bool:
    print(f"{time.strftime('%H:%M:%S')} $ {' '.join(cmd)}", file=sys.stderr, flush=True)
    if dry:
        return True
    return subprocess.run(cmd, cwd=ROOT).returncode == 0


def parquet_dir(d: date, region: str) -> Path:
    return ROOT / "parquet" / f"{d}-{region}"


def stream_batch(span: list[date], opts, failed: list[str]) -> set[tuple[date, str]]:
    """Stream each UTC day of span once, for every region that has no folder for it; the (day, region) written. A
    day that fails is reported and the rest go ahead."""
    wrote: set[tuple[date, str]] = set()
    for d in span:
        missing = [r for r in REGIONS if not parquet_dir(d, r).exists()]
        if not missing:
            continue
        cmd = ["uv", "run", "scripts/traces_to_parquet.py", "--stream", str(d)]
        for r in missing:
            cmd += ["--region", r]
        if run(cmd, opts.dry_run):
            wrote |= {(d, r) for r in missing}
        else:
            failed.append(f"{d} (fetch)")
    return wrote


def flights_table(region: str, folders: list[Path], opts, extra: tuple[str, ...]) -> Path | None:
    """The region's flights over these Parquet folders (consecutive UTC days), reused if it is newer than them all;
    None if flights.py failed."""
    first, last = (p.name[:10] for p in (folders[0], folders[-1]))
    table = ROOT / "analysis" / f"flights-{region}-{first}-to-{last}.parquet"
    rebuilt = getattr(opts, "rebuilt", None)
    if rebuilt is None and getattr(opts, "rebuild", False):
        rebuilt = opts.rebuilt = set()
    fresh = table.exists() and table.stat().st_mtime >= max(p.stat().st_mtime for p in folders)
    if not opts.dry_run and fresh and (rebuilt is None or table in rebuilt):  # --rebuild: once a run
        return table
    if rebuilt is not None:
        rebuilt.add(table)
    ok = run(["uv", "run", "scripts/flights.py", *[str(p.relative_to(ROOT)) for p in folders],
              "-o", str(table.relative_to(ROOT)), *extra], opts.dry_run)
    return table if ok else None


HISTORY_MIN = 10  # fewer of the 14 days of history before a batch than this: say so


def fetch_history(region: str, name: str) -> bytes | None:
    """A history file from the live site, or None if it has none (or can't be reached)."""
    import urllib.error
    import livesite
    try:
        return livesite.fetch(f"{livesite.SITE_URL}/data/{name}")
    except (urllib.error.URLError, OSError, TimeoutError):
        return None


def history_window(region: str, first: date, opts) -> list[str]:
    """The region's history files (history.py) for the 14 days before first, from web/data, each one missing fetched
    from the live site (the Action starts with none; a laptop may have missed days the Action exported). What
    flights.py judges operators by and diversions.py usual destinations by."""
    folder = ROOT / "web" / "data"
    if not opts.dry_run:
        for k in range(history.DAYS, 0, -1):
            p = folder / history.file_name(region, first - timedelta(days=k))
            if not p.exists() and (data := fetch_history(region, p.name)) is not None:
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(data)
    paths = history.window(folder, region, first)
    if len(paths) < HISTORY_MIN:
        print(f"  {region}: only {len(paths)} of {history.DAYS} days of history before {first}: diversions are "
              "judged by fewer", file=sys.stderr)
    return [str(p.relative_to(ROOT)) for p in paths]


def find_diversions(region: str, table: Path, run_days: list[Due], opts, failed: list[str],
                    hist: list[str]) -> list[str]:
    """diversions.py for these days, from the batch's flights table and the history before it: ["--diversions",
    csv] for export_web.py, or [] if it failed (the days are exported without)."""
    first, last = run_days[0][0], run_days[-1][0]
    out = f"analysis/diversions-{region}-{first}-to-{last}.csv"
    if run(["uv", "run", "scripts/diversions.py", str(table.relative_to(ROOT)), *(["--history-files", *hist] if hist else []),
            "--days", f"{first}..{last}", "-o", out], opts.dry_run):
        return ["--diversions", out]
    failed.append(f"diversions {region}")
    return []


def run_batch(todo: dict[str, list[Due]], span: list[date], opts, failed: list[str],
              extra: tuple[str, ...] = (), flights_extra: tuple[str, ...] = ()) -> list[str]:
    """One batch, each step for every region before the next: flights.py over span (with flights_extra),
    link_flights.py over all the tables, then export_web.py (with extra) for each day in todo, and holding_web.py
    after each whole day in HOLDING_REGIONS. Every region is read and linked, whichever are exported. Returns the
    names of the data written (exports, any basemap this batch made, and "holding" if a holding day was written)."""
    def have(d: date, region: str) -> bool:
        return opts.dry_run or parquet_dir(d, region).exists()

    tables: dict[str, Path] = {}
    hist: dict[str, list[str]] = {}
    for region in REGIONS:
        folders = [parquet_dir(d, region) for d in span if have(d, region)]
        near: list[str] = []
        if folders:
            first = min((d for d, _ in todo.get(region, [])), default=span[0])
            hist[region] = history_window(region, first, opts)  # the days before: diversions
            # operators don't change with the date: the nearest days score them, so a back-fill's first days have some
            near = [str(p.relative_to(ROOT)) for p in history.nearest(ROOT / "web" / "data", region, first)]
        extra_h = ("--history-files", *near) if near else ()
        if folders and (table := flights_table(region, folders, opts, (*flights_extra, *extra_h))):
            tables[region] = table
        elif folders:
            failed += [f"{d}-{region} (flights)" for d, _ in todo.get(region, [])] or \
                [f"{region} flights {span[0]} to {span[-1]} (for links)"]
    links: list[str] = []
    if len(tables) > 1:
        out = f"analysis/links-{span[0]}-to-{span[-1]}.parquet"  # always rebuilt: the tables may have changed
        if run(["uv", "run", "scripts/link_flights.py", *[str(t.relative_to(ROOT)) for t in tables.values()],
                "-o", out], opts.dry_run):
            links = ["--links", out]
            # only links made from every region's every day can be called final (link_day)
            if len(tables) == len(REGIONS) and all(have(d, r) for d in span for r in REGIONS):
                links += ["--linked-to", str(span[-1])]
        else:
            failed.append(f"links {span[0]} to {span[-1]}")

    # each region's diversions, judged by the history before the batch
    diversions: dict[str, list[str]] = {}
    if getattr(opts, "diversions", False):
        for region, run_days in todo.items():
            if run_days and region in tables:
                diversions[region] = find_diversions(region, tables[region], run_days, opts, failed,
                                                     hist.get(region, []))

    exported: list[str] = []
    holding = False
    for region, run_days in todo.items():
        basemap = f"basemap-{region}.json.gz"
        had_basemap = (ROOT / "web" / "data" / basemap).exists()
        wrote = False
        for d, partial in run_days:
            u = utc_days(region, d)
            u = u[:1] if partial else u
            if not all(have(x, region) for x in u):
                failed.append(f"{d}-{region} (no data)")
                continue
            if region not in tables:
                continue  # reported above
            before = ["--before", f"parquet/{u[0] - DAY}-{region}"] if have(u[0] - DAY, region) else []
            ok = run(["uv", "run", "scripts/export_web.py", *[f"parquet/{x}-{region}" for x in u], "--view", region,
                      "--day", str(d), *(["--partial"] if partial else []), *before,
                      "--flights", str(tables[region].relative_to(ROOT)), *links, *diversions.get(region, []),
                      "-o", f"web/data/{d}-{region}", *extra], opts.dry_run)
            if ok:
                exported.append(f"{d}-{region}")
                wrote = True
                if not partial and (ROOT / "web" / "data" / history.file_name(region, d)).exists():
                    exported.append(history.file_name(region, d))  # export_web.py writes it for a whole day
            else:
                failed.append(f"{d}-{region}")
                continue
            if not partial and region in HOLDING_REGIONS:
                if run(["uv", "run", "scripts/holding_web.py", "--region", region, "--day", str(d),
                        "--flights", str(tables[region].relative_to(ROOT)),
                        "--parquet", *[f"parquet/{x}-{region}" for x in u]], opts.dry_run):
                    holding = True
                else:
                    failed.append(f"{d}-{region} (holding)")
        if wrote and not had_basemap and (ROOT / "web" / "data" / basemap).exists():
            exported.append(basemap)
    if holding:
        exported.append("holding")
    return exported


def laptop_run(opts, regions: list[str], failed: list[str]) -> list[str]:
    parquet, data = ROOT / "parquet", ROOT / "web/data"
    if not opts.no_fetch:
        cmd = ["uv", "run", "scripts/traces_to_parquet.py", "--stream-new"]
        for r in REGIONS:  # every region, for the links
            cmd += ["--region", r]
        if not run(cmd, opts.dry_run):
            failed.append("fetch (see above)")
    plan: dict[str, list[Due]] = {}
    newest = date.min
    days_range = None
    if opts.days:
        import releases
        listed = releases.parse_days(opts.days)
        days_range = (min(listed), max(listed))
    for region in regions:
        converted = dated_dirs(parquet, region)
        complete, partial, linked = exported_days(data, region)
        plan[region] = (laptop_days(converted, complete, partial, region, linked, days_range, opts.force)
                        if days_range else to_export(converted, complete, partial, region, linked))
        newest = max(newest, *converted) if converted else newest
        if plan[region]:
            print(f"{region}: exporting {describe(plan[region])}", file=sys.stderr)
        else:
            print(f"{region}: nothing to export (converted up to {max(converted, default=None)}, exported partial "
                  f"until the next)", file=sys.stderr)
    exported: list[str] = []
    for todo, span in joint_batches(plan, opts.batch or 7, newest):
        # one UTC day at a time: a 16 GB laptop can't hold several US days at once
        exported += run_batch(todo, span, opts, failed, flights_extra=("-j", "1"))
    return exported


def live_run(opts, regions: list[str], failed: list[str]) -> list[str]:
    import livesite
    import releases
    doc = livesite.live_doc()
    published, partial = published_by_region(doc["datasets"]), published_by_region(sorted(doc["partial"]))
    linked: dict[str, dict[date, date]] = {}
    for name, to in doc["linked"].items():
        if m := NAME_RX.match(name):
            linked.setdefault(m.group(2), {})[date.fromisoformat(m.group(1))] = date.fromisoformat(to)
    newest = releases.newest_published(datetime.now(timezone.utc).date())
    if newest is None:
        failed.append("no adsb.lol release found")
        return []
    days_range = None
    if opts.days:
        listed = releases.parse_days(opts.days)
        days_range = (min(listed), max(listed))
    holding = {r: livesite.holding_days(r) for r in regions if r in HOLDING_REGIONS}
    plan = plan_live(published, partial, newest, regions, days_range, opts.max_days, opts.force, linked, holding)
    for region, days in plan.items():
        if days:
            print(f"{region}: exporting {describe(days)}", file=sys.stderr)
        else:
            why = ("nothing published yet; back-fill with --days" if region not in published and not days_range
                   else f"nothing to export (adsb.lol is out to {newest}, published partial until the next)")
            print(f"{region}: {why}", file=sys.stderr)
    exported: list[str] = []
    streamed: set[tuple[date, str]] = set()
    batches = joint_batches(plan, opts.batch or LIVE_BATCH, newest)
    for i, (todo, span) in enumerate(batches):
        streamed |= stream_batch(span, opts, failed)
        # one day at a time: flights.py holds a whole US day at once (~10 GB in Linux), so its default of
        # reading four at once overflows the runner's 16 GB, which then shuts down
        exported += run_batch(todo, span, opts, failed, ("--no-basemap",), ("-j", "1"))
        for d, region in prune(streamed, batches[i + 1][1] if i + 1 < len(batches) else []):
            print(f"  removing parquet/{d}-{region}", file=sys.stderr)
            streamed.discard((d, region))
            if not opts.dry_run:
                shutil.rmtree(parquet_dir(d, region), ignore_errors=True)
    return exported


def deploy_cmd(target: str, exported: list[str]) -> list[str]:
    """deploy_web.py sending this run's exports and nothing else from web/data (the page alone if there are none)."""
    only = [a for name in dict.fromkeys(exported) for a in ("--only", name)] or ["--no-data"]
    return ["uv", "run", "scripts/deploy_web.py", *(["--prod"] if target == "prod" else []), *only]


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--region", choices=REGIONS, action="append", help="region to export (default: all); repeat")
    ap.add_argument("--no-fetch", action="store_true", help="don't stream new days from GitHub")
    ap.add_argument("--batch", type=int,
                    help=f"most local days per batch, all regions together (default 7, with --live {LIVE_BATCH})")
    ap.add_argument("--deploy", nargs="?", const="draft", choices=["draft", "prod"],
                    help="deploy to Netlify afterwards: a draft (the default) or prod")
    ap.add_argument("--dry-run", action="store_true", help="print the commands instead of running them")
    live = ap.add_argument_group("on a machine that starts empty (the GitHub Action)")
    live.add_argument("--live", action="store_true", help="decide from the live site's index; stream only what's needed")
    ap.add_argument("--rebuild", action="store_true",
                    help="rebuild the flights tables (once a run) instead of reusing them: after flights.py changes")
    ap.add_argument("--no-diversions", dest="diversions", action="store_false",
                    help="don't find diversions (diversions.py, judged by the history files before each batch) and "
                         "export them for the /diversions pages")
    live.add_argument("--days", metavar="A..B", help="export exactly these local days (a back-fill); with --live, "
                      "of those the site has, otherwise of those in parquet/")
    live.add_argument("--max-days", type=int, default=14, help="with --live: most days per region per run (default 14)")
    live.add_argument("--force", action="store_true", help="with --days: redo days already published (--live) or "
                      "exported whole with final links")
    opts = ap.parse_args(argv)
    if opts.force and not opts.days:
        ap.error("--force goes with --days")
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
