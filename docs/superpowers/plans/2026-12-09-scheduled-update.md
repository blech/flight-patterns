# Scheduled updates with GitHub Actions: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A nightly GitHub Action exports newly complete days and merge-deploys them to Netlify, with no storage besides the live site; laptops deploy partially and can pull the live data.

**Architecture:** Stdlib-only helper scripts around the existing pipeline: a committed airport snapshot replaces `../t100` on runners; `deploy_web.py` builds a Netlify file-digest deploy from local page files plus live `/data/` files; `pull_web.py` mirrors live data over HTTP; `update_web.py --live` decides days from the live index and streams only what they need, batch by batch.

**Tech Stack:** Python 3.11+ stdlib (`urllib`, `sqlite3`, `hashlib`), uv PEP 723 scripts, pytest via `tests/run.sh`, GitHub Actions, Netlify REST API.

**Spec:** `docs/superpowers/specs/2026-12-09-scheduled-update-design.md`

## Global Constraints

- No storage besides Netlify; nothing persists between Action runs.
- Every deploy is partial: page files from the deployer's checkout; `/data/` = live ∪ local (local wins) − `--remove`. Never take non-`/data/` paths from the live file list.
- A deploy never drops a published day unless `--remove NAME` names it.
- `main` is production: the Action deploys the page from `main`; a push to `main` touching `web/` or `scripts/deploy_web.py` deploys straight away.
- Live site: `https://patterns.husk.org`; token `NETLIFY_AUTH_TOKEN`; site `NETLIFY_SITE_ID`, else `.netlify/state.json` `siteId`.
- New scripts are stdlib-only, with a PEP 723 header `dependencies = []` (`tests/test_script_headers.py` checks it).
- Snapshot years follow `airports.US_YEAR` (2025) and `airports.EUROPE_YEAR` (2024).
- Defaults: `--max-days 14`, batches of at most 7 days, schedule 05:00 and 11:00 UTC, job timeout 300 min.
- Commit only when the user asks (project rule); the commit steps below are checkpoints to offer, not to run unasked.

## Review Focus

1. The live file list comes back short or fails (API error, unexpected paging): the deploy must stop, not publish a site missing days. Test in Task 2 (`test_deploy_refuses_to_drop_live_days`).
2. A DST-change day has 23 or 25 chunks: pull must take the chunk list from `meta.json`, not assume 24. Test in Task 3 (`test_pull_day_follows_meta_chunks`).
3. A region with no published days (new region) in `--live` mode without `--days`: skip it with a message, never stream from the beginning of time. Test in Task 4 (`test_plan_live_skips_a_region_with_nothing_published`).
4. adsb.lol late with day D+1: day D waits, the run exits 0 and doesn't deploy. Test in Task 4 (`test_plan_live_waits_for_the_next_utc_day`).
5. An interrupted pull or export leaves a folder without `meta.json`: it counts as missing and is redone next time. Test in Task 3 (`test_missing_days_ignores_folders_without_meta`).

---

### Task 1: Airport snapshot

**Files:**
- Create: `scripts/airport_snapshot.py`, `ref/t100-snapshot.db`, `ref/t_avia-snapshot.db` (generated)
- Modify: `scripts/airports.py:17-18` (`T100_DB`, `T_AVIA_DB`)
- Test: `tests/test_airport_snapshot.py`

**Interfaces:**
- Produces: `make_snapshot(t100_db: Path, t_avia_db: Path, out_dir: Path) -> dict[str, int]` (table name → rows written); `airports.T100_DB` / `airports.T_AVIA_DB` resolve to `../t100/*.db` if present, else `ref/*-snapshot.db`.

Tables and filters (same names and columns as the sources, so no query changes):
- from t100.db: `openflights_airports` (all rows; columns `iata_code, name, city, latitude, longitude, tz, altitude` — every column a query in `scripts/` reads; grep `openflights_airports` to confirm), `airport_dir_year` where `year = US_YEAR`, `airport_market`, `market_name`, `route_year_totals` where `year = US_YEAR and deps > 0`.
- from t_avia.db: `pair_year` where `year = EUROPE_YEAR`, `airport_info`.

- [ ] **Step 1: Write the failing tests**

```python
def test_snapshot_keeps_only_the_years_used(tmp_path):
    # build tiny t100/t_avia dbs with 2024+2025 rows in airport_dir_year / route_year_totals / pair_year
    counts = make_snapshot(t100, t_avia, tmp_path)
    assert counts["airport_dir_year"] == rows_for(US_YEAR)
    assert counts["pair_year"] == rows_for(EUROPE_YEAR)
    assert counts["route_year_totals"] == rows_with_deps(US_YEAR)

def test_snapshot_answers_like_the_full_databases():
    # skip unless ../t100 exists; build into tmp_path
    for region in ("us", "europe"):
        assert codes(airports.major_airports(region, snap_t100, snap_t_avia)) == codes(airports.major_airports(region))
    assert flights.t100_routes(snap_t100) == flights.t100_routes()
```

- [ ] **Step 2: Run them to see them fail** — `tests/run.sh -k snapshot`: FAIL, no module `airport_snapshot`.
- [ ] **Step 3: Implement `make_snapshot`** with `ATTACH ... AS src` and `CREATE TABLE x AS SELECT ...`, then `VACUUM`; `main()` writes to `ref/` from the default `../t100` paths and prints the counts. Then change `T100_DB`/`T_AVIA_DB` to the fallback rule.
- [ ] **Step 4: Run the tests and the full suite** — `tests/run.sh`: all pass.
- [ ] **Step 5: Generate** — `uv run scripts/airport_snapshot.py`; check `ls -la ref/` (expect a few MB together) and run `tests/run.sh -k snapshot` again against the generated files.
- [ ] **Step 6: Commit checkpoint** — `scripts/airport_snapshot.py scripts/airports.py ref/ tests/test_airport_snapshot.py`.

### Task 2: Merge deploy

**Files:**
- Create: `scripts/livesite.py`, `scripts/deploy_web.py`
- Delete: `scripts/deploy_web.sh`
- Modify: `scripts/update_web.py` (deploy step calls `uv run scripts/deploy_web.py [--prod]`)
- Test: `tests/test_deploy_web.py`

**Interfaces:**
- Produces in `livesite.py`: `SITE_URL = "https://patterns.husk.org"`; `fetch(url: str) -> bytes` (urllib, raises on non-200); `live_index(base: str = SITE_URL) -> list[str]`.
- Produces in `deploy_web.py`:
  - `local_files(web: Path) -> dict[str, Path]` — keys like `/app.js`, `/data/2026-12-06-us/meta.json`; symlinks followed; skips `serve.py`, `.DS_Store`, `__pycache__`, and `/data/index.json`.
  - `merge(local: dict[str, str], live: dict[str, str], remove: set[str]) -> dict[str, str]` — path → sha1, per Global Constraints; excludes `/data/index.json` from both inputs.
  - `index_names(files: dict[str, str]) -> list[str]` — sorted names of `/data/<name>/meta.json`.
  - `check_kept(live_names: list[str], names: list[str], remove: set[str]) -> None` — raises `SystemExit` naming any live day that would vanish.
  - `class Netlify(token: str, site_id: str)` with `live_files() -> dict[str, str]`, `create_deploy(files: dict[str, str], draft: bool) -> dict`, `upload(deploy_id: str, path: str, data: bytes) -> None`, `wait(deploy_id: str) -> dict`.
  - `deploy(client, files: dict[str, str], blobs: dict[str, bytes | Path], draft: bool) -> dict` — uploads each sha in `required` once (from any path with that sha), waits, returns the deploy.
  - CLI: `--prod`, `--remove NAME` (repeatable), `--dry-run`. Token: `NETLIFY_AUTH_TOKEN`, else the Netlify CLI's stored token (macOS `~/Library/Preferences/netlify/config.json`, `users.<id>.auth.token`). Prints files total, to upload, removed, index change, and the deploy URL.

API: `GET /api/v1/sites/{site}/files` (list of `{path, sha}`; follow `Link: rel="next"` if present); `POST /api/v1/sites/{site}/deploys` JSON `{"files": {...}, "draft": bool}`; `PUT /api/v1/deploys/{id}/files/{quoted path}` body `application/octet-stream`; `GET /api/v1/deploys/{id}` until `state` is `ready` (fail on `error`). Base `https://api.netlify.com`.

- [ ] **Step 1: Write the failing tests**

```python
def test_merge_takes_page_files_only_from_local():
    live = {"/about/index.html": "a", "/netlify.toml": "b", "/data/2026-12-01-us/meta.json": "m1"}
    local = {"/about.html": "x", "/_headers": "h"}
    assert merge(local, live, set()) == {"/about.html": "x", "/_headers": "h", "/data/2026-12-01-us/meta.json": "m1"}

def test_merge_local_data_wins_and_remove_drops_a_day():
    live = {"/data/d1-us/meta.json": "old", "/data/d2-us/meta.json": "m2", "/data/d2-us/chunk-00.bin.gz": "c2"}
    local = {"/data/d1-us/meta.json": "new"}
    out = merge(local, live, {"d2-us"})
    assert out == {"/data/d1-us/meta.json": "new"}

def test_index_names_need_meta():
    assert index_names({"/data/a-us/meta.json": "1", "/data/b-us/chunk-00.bin.gz": "2"}) == ["a-us"]

def test_deploy_refuses_to_drop_live_days():
    with pytest.raises(SystemExit, match="d2-us"):
        check_kept(["d1-us", "d2-us"], ["d1-us"], set())
    check_kept(["d1-us", "d2-us"], ["d1-us"], {"d2-us"})  # removed on purpose: fine

def test_deploy_uploads_each_required_sha_once(tmp_path):
    # fake client records calls; create_deploy returns {"id": "D", "required": ["s1"]}
    # files {"/a": "s1", "/b": "s1", "/c": "s2"} -> exactly one upload, of "s1"; wait("D") called
```

- [ ] **Step 2: Run them to see them fail** — `tests/run.sh -k deploy`: FAIL, no module `deploy_web`.
- [ ] **Step 3: Implement `livesite.py` and `deploy_web.py`**; `/data/index.json` is generated in memory as `{"datasets": names}` and added to the file map. Delete `deploy_web.sh`; point `update_web.py`'s deploy step at the new script.
- [ ] **Step 4: Run the tests and the full suite** — `tests/run.sh`: all pass.
- [ ] **Step 5: Dry run against the live site (read-only)** — `uv run scripts/deploy_web.py --dry-run` from the main checkout (which has `web/data`): expect 0 days removed, the 52+ live days kept, uploads limited to page files that differ from live.
- [ ] **Step 6: Draft deploy — ask the user first** (it publishes a preview URL). Then check on the preview: `curl -sI <preview>/data/index.json` shows `cache-control: no-cache`; a chunk shows `public,max-age=86400`; the player loads.
- [ ] **Step 7: Commit checkpoint.**

### Task 3: Pull

**Files:**
- Create: `scripts/pull_web.py`
- Test: `tests/test_pull_web.py`

**Interfaces:**
- Consumes: `livesite.fetch`, `livesite.live_index`, `livesite.SITE_URL`; `export_web.update_index` is not importable without its deps, so rewrite `index.json` with the same rule (sorted folders with `meta.json`, `{"datasets": [...]}`).
- Produces: `missing_days(names: list[str], data: Path) -> list[str]`; `pull_day(base: str, name: str, data: Path, fetch=livesite.fetch) -> int` (bytes written; files from `meta.json`'s `chunks[].file` plus its `flights`, `meta.json` written last); CLI `--region`, `--since DATE`, `--force-basemap`, `--data DIR` (default `web/data`), `--dry-run`.

- [ ] **Step 1: Write the failing tests**

```python
def test_missing_days_ignores_folders_without_meta(tmp_path):
    (tmp_path / "a-us").mkdir(); (tmp_path / "a-us" / "meta.json").write_text("{}")
    (tmp_path / "b-us").mkdir()                      # interrupted earlier
    assert missing_days(["a-us", "b-us", "c-us"], tmp_path) == ["b-us", "c-us"]

def test_pull_day_follows_meta_chunks(tmp_path):
    meta = {"chunks": [{"file": f"chunk-{i:02d}.bin.gz"} for i in range(25)], "flights": "flights.json"}
    # fake fetch serves meta + 25 chunks + flights; after pull_day, 27 files exist and meta.json matches
```

- [ ] **Step 2: Run them to see them fail** — `tests/run.sh -k pull`.
- [ ] **Step 3: Implement**; basemaps `basemap-<view>.json.gz` for each region in the index fetched only when missing (or `--force-basemap`).
- [ ] **Step 4: Run the tests and the full suite.**
- [ ] **Step 5: Real pull into a temporary folder** — `uv run scripts/pull_web.py --since 2026-12-06 --dry-run`, then without it into a temporary `--data` folder: files byte-identical to the main checkout's (`cmp`).
- [ ] **Step 6: Commit checkpoint.**

### Task 4: `update_web.py --live`

**Files:**
- Modify: `scripts/update_web.py`
- Test: `tests/test_update_web.py`

**Interfaces:**
- Consumes: `livesite.live_index`; `releases.newest_published(today)`; existing `batches`.
- Produces: `plan_live(published: dict[str, set[date]], newest_utc: date, regions: list[str], days: tuple[date, date] | None, max_days: int, force: bool) -> dict[str, list[date]]`. CLI adds `--live`, `--days A..B` (parsed with `releases.parse_days`), `--max-days 14`, `--force`.

Rules: a local day D needs UTC D+1 published (D + 1 ≤ `newest_utc`). Without `--days`: days after the region's newest published day; a region with none published gets nothing and a message ("needs a back-fill with --days"). With `--days`: that range, minus published days unless `--force`. Earliest first, at most `max_days` per region.

Run loop in `--live`: per region, per `batches(days, span_days, 7)` batch: `traces_to_parquet.py --stream <first>..<last> --region <r>` for the batch's span (D-1..D+1 of the run); `flights.py`; `export_web.py ... --no-basemap` per day; then delete that batch's `parquet/<d>-<r>` folders not in the next batch's span. Deploy at the end only if something was exported.

- [ ] **Step 1: Write the failing tests**

```python
def test_plan_live_nightly():
    p = plan_live({"us": days("2026-11-12", "2026-12-07")}, date(2026, 12, 9), ["us"], None, 14, False)
    assert p == {"us": [date(2026, 12, 8)]}

def test_plan_live_waits_for_the_next_utc_day():
    p = plan_live({"us": days("2026-11-12", "2026-12-08")}, date(2026, 12, 9), ["us"], None, 14, False)
    assert p == {"us": []}

def test_plan_live_skips_a_region_with_nothing_published():
    assert plan_live({}, date(2026, 12, 9), ["asia"], None, 14, False) == {"asia": []}

def test_plan_live_backfill_skips_published_unless_forced():
    pub = {"us": {date(2026, 11, 3)}}
    rng = (date(2026, 11, 1), date(2026, 11, 4))
    assert plan_live(pub, date(2026, 12, 9), ["us"], rng, 14, False)["us"] == [date(2026, 11, 1), date(2026, 11, 2), date(2026, 11, 4)]
    assert len(plan_live(pub, date(2026, 12, 9), ["us"], rng, 14, True)["us"]) == 4

def test_plan_live_caps_days():
    p = plan_live({"us": {date(2026, 10, 1)}}, date(2026, 12, 9), ["us"], None, 14, False)
    assert p["us"][0] == date(2026, 10, 2) and len(p["us"]) == 14
```

- [ ] **Step 2: Run them to see them fail** — `tests/run.sh -k plan_live`.
- [ ] **Step 3: Implement `plan_live` and the `--live` loop**; `--dry-run` prints the stream/flights/export/delete/deploy commands.
- [ ] **Step 4: Run the tests and the full suite.**
- [ ] **Step 5: Dry run against the live site** — `uv run scripts/update_web.py --live --dry-run`: plans only days after the newest live one, per region.
- [ ] **Step 6: Commit checkpoint.**

### Task 5: Workflow and docs

**Files:**
- Create: `.github/workflows/update.yml`
- Modify: `CLAUDE.md` (Updating and Deploy paragraphs, snapshot note under `airports.py`), `README.md` (deploy and update commands)
- Test: `tests/test_workflow.py` (YAML parses; has `schedule`, `push`, `workflow_dispatch`; every `run:` names a script that exists)

Workflow: `on.push.branches: [main]` with `paths: [web/**, scripts/deploy_web.py, scripts/livesite.py]`; `on.schedule` crons `0 5 * * *` and `0 11 * * *`; `on.workflow_dispatch.inputs`: `days` (optional, `A..B`), `regions` (optional, space-separated). `concurrency: {group: update-web, cancel-in-progress: false}`. One job, `ubuntu-latest`, `timeout-minutes: 300`; steps `actions/checkout@v4`, `astral-sh/setup-uv` (current major), then: push → `uv run scripts/deploy_web.py --prod`; otherwise `uv run scripts/update_web.py --live --deploy prod` plus `--days`/`--region` from inputs. Env from secrets `NETLIFY_AUTH_TOKEN`, `NETLIFY_SITE_ID`. YAML parsing in the test needs `--with pyyaml` in `tests/run.sh`.

- [ ] **Step 1: Write the failing test** (`test_workflow_triggers_and_scripts`).
- [ ] **Step 2: Run it to see it fail.**
- [ ] **Step 3: Write the workflow and the doc changes.**
- [ ] **Step 4: Run the full suite.**
- [ ] **Step 5: Commit checkpoint.** After merge and push (user's call): the user adds the two secrets, then runs the workflow by hand once with no inputs and checks the log and the live index.
