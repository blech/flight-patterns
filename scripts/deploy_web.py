# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Deploy the browser player to Netlify as a partial update: send the page from this checkout, keep every
published day, add or replace the days in web/data.

Usage:
    uv run scripts/deploy_web.py                  # draft deploy (preview URL)
    uv run scripts/deploy_web.py --prod           # the live site
    uv run scripts/deploy_web.py --dry-run        # say what would change, deploy nothing
    uv run scripts/deploy_web.py --prod --remove 2026-11-12-us     # take a day down (repeatable)
    # send only these local data files or days, nothing else from web/data (a new region's basemap, one day)
    uv run scripts/deploy_web.py --prod --only basemap-neasia.json.gz
    uv run scripts/deploy_web.py --prod --no-data  # the page alone; every published day as it is

How: Netlify deploys are whole-site snapshots described by a map of path -> SHA-1, and Netlify asks only for the
files it doesn't already hold. This script builds that map from
  - the page: every file in web/ outside data/ (symlinks followed; serve.py, .DS_Store, __pycache__ left out).
    Page files never come from the live list, which doesn't match what was uploaded (about.html is listed as
    /about/index.html, _headers and _redirects are missing);
  - data: the live deploy's /data/ files, overlaid by any local web/data files (local wins), minus --remove;
  - data/index.json: rebuilt from every export (folder with a meta.json) in the result, with the partial ones
    (from local meta.json files, else the live index) listed again under "partial".
A day exported here replaces the live day whole (exports name their files by content, so old ones would linger).
A local partial day that the site already has whole is left out: a stale laptop export never undoes the Action's.
So is a local day whose links to other regions ("linked" in the index, linked_to in meta.json) are older than the
site's.
It stops if a day the live index lists would vanish without --remove, so a short or failed listing can't
unpublish anything. A laptop with no data at all can deploy a page change safely. With --only, every other local
data file is ignored: a laptop's web/data can hold old exports of days the Action has since published again.
The page still comes from this checkout, so deploy from an up-to-date main.

Needs NETLIFY_AUTH_TOKEN (a personal access token) and NETLIFY_SITE_ID (else .netlify/state.json).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path

import livesite
import region_config
import update_web

ROOT = Path(__file__).resolve().parent.parent
API = "https://api.netlify.com/api/v1"
SKIP = {"serve.py", ".DS_Store", "__pycache__"}
INDEX = "/data/index.json"
DAY_RX = re.compile(r"^/data/([^/]+)/")


def local_files(web: Path) -> dict[str, Path]:
    """Deployable files under web/, keyed by site path ("/app.js"); the index is rebuilt, so it's left out."""
    out = {}
    for dirpath, dirnames, filenames in os.walk(web, followlinks=True):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP)
        for name in filenames:
            if name in SKIP:
                continue
            p = Path(dirpath) / name
            key = "/" + p.relative_to(web).as_posix()
            if key != INDEX:
                out[key] = p
    return out


def sha1(data: bytes | Path) -> str:
    return hashlib.sha1(data.read_bytes() if isinstance(data, Path) else data).hexdigest()


NOT_DAYS = {"holding"}  # folders under /data/ that are sections of the site, not a day's export


def _day(path: str) -> str | None:
    m = DAY_RX.match(path)
    return m.group(1) if m and m.group(1) not in NOT_DAYS else None


def data_name(path: str) -> str | None:
    """The first segment under /data/: an export's folder name, or a file such as basemap-us.json.gz."""
    return path.split("/")[2] if path.startswith("/data/") and path.count("/") >= 2 else None


def merge(local: dict[str, str], live: dict[str, str], remove: set[str]) -> dict[str, str]:
    """path -> sha1 of the new deploy, without the index: local page files, live data overlaid by local data,
    minus the removed days. A day exported here (it has a local meta.json) replaces the live day whole, so none of
    its old content-named files are left behind."""
    replaced = {_day(p) for p in local if p.endswith("/meta.json")} - {None}
    out = {p: s for p, s in live.items() if p.startswith("/data/") and _day(p) not in replaced}
    out.update(local)
    return {p: s for p, s in out.items() if p != INDEX and _day(p) not in remove}


def index_names(files: dict[str, str]) -> list[str]:
    """Exports in a file map: the data/<name>/ folders that have a meta.json."""
    return sorted(m.group(1) for p in files if (m := re.match(r"^/data/([^/]+)/meta\.json$", p)))


def check_kept(live_names: list[str], names: list[str], remove: set[str]) -> None:
    lost = sorted(set(live_names) - set(names) - remove)
    if lost:
        raise SystemExit(f"stopping: these published days would vanish (use --remove to mean it): {', '.join(lost)}")


CHUNKS = range(23, 26)  # hourly chunks in a local day: 23 or 25 when the clocks change
# a partial day stops at 00:00 UTC: 16 hours in the US (17 in summer), 21 in Europe (22 in summer); 6 in Japan
# (03:00 to 09:00 JST, no summer time), from the time zone of the region at the end of the export's name
PARTIAL_CHUNKS = range(15, 24)  # a region regions.json doesn't list


def partial_chunks(name: str) -> range:
    region = name.rsplit("-", 1)[-1]
    if region not in region_config.REGIONS:
        return PARTIAL_CHUNKS
    year = int(name[:4]) if name[:4].isdigit() else None
    return region_config.partial_hours(region, year)
DIVERSIONS_RX = re.compile(r"^/data/([^/]+)/diversions-[0-9a-f]+\.json$")
CHUNK_RX = re.compile(r"^/data/([^/]+)/chunk-\d+(?:-[0-9a-f]+)?\.bin\.gz$")


def check_complete(files: dict[str, str], names: list[str], partial: set[str]) -> None:
    """Every export has a full set of chunks (a partial day the hours to 00:00 UTC), so a short live listing
    can't publish a day with files missing."""
    counts = dict.fromkeys(names, 0)
    for p in files:
        if (m := CHUNK_RX.match(p)) and m.group(1) in counts:
            counts[m.group(1)] += 1
    short = [f"{n} ({c} chunks)" for n, c in sorted(counts.items())
             if c not in (partial_chunks(n) if n in partial else CHUNKS)]
    if short:
        raise SystemExit(f"stopping: these exports are incomplete: {', '.join(short)}")


def local_linked(paths: dict[str, Path]) -> dict[str, str]:
    """Local exports' linked_to: the newest UTC day their links to other regions used."""
    metas = {_day(p): json.loads(f.read_text() or "{}") for p, f in paths.items() if p.endswith("/meta.json") and _day(p)}
    return {n: m["linked_to"] for n, m in metas.items() if m.get("linked_to")}


def local_partial(paths: dict[str, Path]) -> set[str]:
    """Local exports whose meta.json says they are partial."""
    out = set()
    for p, f in paths.items():
        if p.endswith("/meta.json") and _day(p) and json.loads(f.read_text() or "{}").get("partial"):
            out.add(_day(p))
    return out


def merge_live_holding(web: Path, fetch, site: str) -> None:
    """Merge each live holding index into the local one before it is sent (local days win, live-only days are kept),
    so a laptop's index made before the Action published another day doesn't drop that day."""
    from holding_index import merge_index
    for path in sorted((web / "data" / "holding").glob("*/index.json")):
        url = f"{site}/data/holding/{path.parent.name}/index.json"
        try:
            live = json.loads(fetch(url))
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
            continue
        merged = merge_index(json.loads(path.read_text()), live)
        path.write_text(json.dumps(merged, separators=(",", ":")))


DATED = re.compile(r"^\d{4}-\d\d-\d\d-[a-z]+$")  # an export's name, <date>-<region>


def links_needed(name: str, live: str) -> str:
    """How far a local day must be linked to replace the site's copy, linked to live: as far, or to link_day, after
    which its links can't change (a later date only says which days were linked in one batch)."""
    if not DATED.match(name) or name[11:] not in region_config.REGIONS:
        return live
    return min(live, update_web.link_day(name[11:], date.fromisoformat(name[:10])).isoformat())


def build(web: Path, live: dict[str, str], live_names: list[str], live_partial: set[str], remove: set[str],
          only: set[str] | None = None, live_linked: dict[str, str] | None = None):
    """The deploy's file map, the bytes or files Netlify may ask for, and the export names in its index.
    only: send just these local data files or export folders (by their name under data/); None sends all."""
    paths = local_files(web) if web.exists() else {}
    if only is not None:
        found = {data_name(p) for p in paths} & only
        if found != only:
            raise SystemExit(f"stopping: no local web/data/{', '.join(sorted(only - found))}")
        paths = {p: f for p, f in paths.items() if data_name(p) is None or data_name(p) in only}
    # a local export folder counts only once export_web.py has written its meta.json (last)
    paths = {p: f for p, f in paths.items() if _day(p) is None or f"/data/{_day(p)}/meta.json" in paths}
    mine = local_partial(paths)
    # never replace a day published whole with a partial export of it (a laptop's, made before the next UTC day)
    stale = {n for n in mine if n in live_names and n not in live_partial}
    for n in sorted(stale):
        print(f"  leaving out local {n}: it is partial, and the site has it whole", file=sys.stderr)
    live_linked, linked = live_linked or {}, local_linked(paths)
    older = {n for n in {_day(p) for p in paths} - {None} - stale - live_partial
             if n in live_names and linked.get(n, "") < links_needed(n, live_linked.get(n, ""))}
    for n in sorted(older):
        print(f"  leaving out local {n}: the site's copy has newer links to other regions", file=sys.stderr)
    stale |= older
    # the site's coverage starts on a chosen day (a Monday) per region; a local export from before it stays local
    # unless --only names it
    first = {}
    for n in live_names:
        if DATED.match(n):
            first[n[11:]] = min(first.get(n[11:], n[:10]), n[:10])
    early = {n for n in {_day(p) for p in paths} - {None} - stale
             if DATED.match(n) and n[:10] < first.get(n[11:], "") and not (only and n in only)}
    for n in sorted(early):
        print(f"  leaving out local {n}: it is before the site's first day ({first[n[11:]]}); --only {n} sends it",
              file=sys.stderr)
    stale |= early
    paths = {p: f for p, f in paths.items() if _day(p) not in stale}
    local_days = {_day(p) for p in paths} - {None}
    files = merge({p: sha1(f) for p, f in paths.items()}, live, remove)
    names = index_names(files)
    partial = {n for n in names if n in (mine - stale if n in local_days else live_partial)}
    check_kept(live_names, names, remove)
    check_complete(files, names, partial)
    linked = {n: to for n in names if (to := (linked if n in local_days else live_linked).get(n))}
    # the days with a diversions file, from the deploy's own files: a day re-exported without one drops out
    div = sorted({m.group(1) for p in files if (m := DIVERSIONS_RX.match(p))} & set(names))
    index = json.dumps({"datasets": names, "partial": sorted(partial)} | ({"linked": linked} if linked else {})
                       | ({"diversions": div} if div else {})).encode()
    files[INDEX] = sha1(index)
    blobs: dict[str, bytes | Path] = {p: f for p, f in paths.items() if p in files}
    blobs[INDEX] = index
    return files, blobs, names


class Netlify:
    """The few Netlify API calls a digest deploy needs."""

    def __init__(self, token: str, site_id: str):
        self.token, self.site_id = token, site_id

    def _call(self, method: str, url: str, body: bytes | None = None, ctype: str = "application/json"):
        req = urllib.request.Request(url if url.startswith("http") else API + url, data=body, method=method,
                                     headers={"Authorization": f"Bearer {self.token}", "Content-Type": ctype,
                                              "User-Agent": livesite.USER_AGENT})
        for attempt in range(4):
            try:
                with urllib.request.urlopen(req, timeout=300) as r:
                    data = r.read()
                    return (json.loads(data) if data else None), r.headers
            except urllib.error.HTTPError as e:
                if e.code < 500 and e.code != 429 or attempt == 3:
                    raise SystemExit(f"Netlify {method} {url}: {e.code} {e.read()[:300]!r}")
            except urllib.error.URLError as e:
                if attempt == 3:
                    raise SystemExit(f"Netlify {method} {url}: {e}")
            time.sleep(2 ** attempt * 5)

    def live_files(self) -> dict[str, str]:
        out, url = {}, f"/sites/{self.site_id}/files"
        while url:
            data, headers = self._call("GET", url)
            out.update({f["path"]: f["sha"] for f in data})
            m = re.search(r'<([^>]+)>;\s*rel="next"', headers.get("Link", "") or "")
            url = m.group(1) if m else None
        return out

    def create_deploy(self, files: dict[str, str], draft: bool) -> dict:
        body = json.dumps({"files": files, "draft": draft, "async": True}).encode()
        dep, _ = self._call("POST", f"/sites/{self.site_id}/deploys", body)
        end = time.time() + 600
        # an async deploy works out what it needs first; its required list is final once it is prepared
        while dep.get("state") not in ("prepared", "uploading", "ready", "error"):
            if time.time() > end:
                raise SystemExit(f"Netlify deploy {dep['id']} still {dep.get('state')} after 10 minutes")
            time.sleep(2)
            dep, _ = self._call("GET", f"/deploys/{dep['id']}")
        if dep.get("state") == "error":
            raise SystemExit(f"Netlify deploy {dep['id']} failed: {dep.get('error_message')}")
        dep["required"] = dep.get("required") or []
        return dep

    def upload(self, deploy_id: str, path: str, data: bytes) -> None:
        self._call("PUT", f"/deploys/{deploy_id}/files{urllib.parse.quote(path)}", data, "application/octet-stream")

    def wait(self, deploy_id: str, timeout: float = 1200) -> dict:
        end = time.time() + timeout
        while True:
            dep, _ = self._call("GET", f"/deploys/{deploy_id}")
            if dep["state"] == "ready":
                return dep
            if dep["state"] == "error" or time.time() > end:
                raise SystemExit(f"Netlify deploy {deploy_id}: {dep['state']} {dep.get('error_message') or ''}")
            time.sleep(3)


def deploy(client, files: dict[str, str], blobs: dict[str, bytes | Path], draft: bool) -> dict:
    """Create the deploy, upload each file Netlify asks for (once per SHA-1), wait until it's live."""
    dep = client.create_deploy(files, draft)
    by_sha = {}
    for path, s in files.items():
        if path in blobs:
            by_sha.setdefault(s, path)
    missing = [s for s in dep["required"] if s not in by_sha]
    if missing:
        raise SystemExit(f"Netlify asked for files this checkout doesn't have: {', '.join(missing[:5])}")
    for i, s in enumerate(dep["required"], 1):
        path = by_sha[s]
        blob = blobs[path]
        client.upload(dep["id"], path, blob.read_bytes() if isinstance(blob, Path) else blob)
        print(f"\r  uploaded {i}/{len(dep['required'])}", end="", file=sys.stderr, flush=True)
    if dep["required"]:
        print(file=sys.stderr)
    return client.wait(dep["id"])


def credentials() -> tuple[str, str]:
    token = os.environ.get("NETLIFY_AUTH_TOKEN")
    site = os.environ.get("NETLIFY_SITE_ID")
    state = ROOT / ".netlify/state.json"
    if not site and state.exists():
        site = json.loads(state.read_text()).get("siteId")
    if not token or not site:
        sys.exit("needs NETLIFY_AUTH_TOKEN (a personal access token: Netlify > User settings > Applications) and "
                 "NETLIFY_SITE_ID (or .netlify/state.json from `netlify link`)")
    return token, site


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--prod", action="store_true", help="deploy to the live site (default: a draft preview)")
    ap.add_argument("--remove", action="append", default=[], metavar="NAME", help="take this export down; repeatable")
    ap.add_argument("--only", action="append", metavar="NAME",
                    help="send only this local data file or export (e.g. basemap-neasia.json.gz, 2026-12-01-us); "
                         "repeatable; the rest of web/data is ignored")
    ap.add_argument("--no-data", action="store_true", help="send the page alone: ignore all of web/data")
    ap.add_argument("--dry-run", action="store_true", help="say what would change, deploy nothing")
    ap.add_argument("--web", type=Path, default=ROOT / "web", help="the folder to deploy (default web/)")
    opts = ap.parse_args(argv)
    if opts.no_data and opts.only:
        ap.error("--no-data and --only don't go together")
    remove = set(opts.remove)
    if not opts.no_data and (not opts.only or "holding" in opts.only):
        merge_live_holding(opts.web, livesite.fetch, livesite.SITE_URL)
    client = Netlify(*credentials())
    live = client.live_files()
    doc = livesite.live_doc()
    live_names = doc["datasets"]
    files, blobs, names = build(opts.web, live, live_names, doc["partial"], remove,
                                set() if opts.no_data else set(opts.only) if opts.only else None, doc["linked"])
    have = set(live.values())
    new = sorted(set(names) - set(live_names))
    gone = sorted(set(live_names) - set(names))
    upload = {s for p, s in files.items() if s not in have}
    print(f"{len(files):,} files, {len(upload):,} to upload; {len(names)} exports"
          f"{'; adding ' + ', '.join(new) if new else ''}{'; removing ' + ', '.join(gone) if gone else ''}",
          file=sys.stderr)
    if opts.dry_run:
        for p in sorted(p for p, s in files.items() if s in upload and not _day(p)):
            print(f"  {p}", file=sys.stderr)
        return
    dep = deploy(client, files, blobs, draft=not opts.prod)
    print(dep.get("ssl_url") if opts.prod else dep.get("deploy_ssl_url") or dep.get("deploy_url"))


if __name__ == "__main__":
    main()
