# Scheduled updates with GitHub Actions: design

2026-12-09. Status: approved.

## Why

New days reach patterns.husk.org only when someone runs `scripts/update_web.py` on a laptop and deploys. The aim is
for the site to keep itself up to date every night without a laptop, while laptops stay useful for development:
trying a new region, back-filling, changing the page.

The hard part is state. The pipeline today assumes one machine holds everything: Parquet in `parquet/`, every export
in `web/data/`, the airport databases in `../t100/`, and `deploy_web.sh` uploads that whole folder as the complete
site. A runner that starts empty each night has none of it.

## Goals

- A nightly GitHub Actions run that exports every local day that has become complete since the last run, for each
  region, and publishes it to the live site.
- No storage besides Netlify. The live site is the record of what has been published.
- Deploys from anywhere (the Action or any laptop) are partial: they add or replace what they send and keep
  everything else live. A laptop with no data at all can deploy a page change safely.
- A way to bring the live data back to a laptop for development.
- Back-filling a range of days through the same Action, started by hand.

## Non-goals

- Keeping Parquet. Runners throw it away; laptops stream their own when they need it for stills, movies or the
  holding-pattern analysis.
- Building basemaps in the Action. They change rarely, need Natural Earth and the runway file, and stay a laptop job
  deployed by a partial deploy.
- Adding a region to the Action automatically. A new region is a code change (views, regions) plus a basemap built
  on a laptop; once merged, the Action picks the region up.
- A cloud bucket. `huskorg-data` (GCS) was considered and isn't needed; see Approaches.
- Running the tests in CI (worth doing, separate).

## Anti-goals

- A deploy that silently removes published days. Removal must be explicit.
- A pipeline whose correctness depends on a cache or bucket being warm.

## Constraints and measurements

- One update run on the laptop (10 cores, 16 GB), 2 new UTC days, 4 exports: 590 s. Streaming ~85-105 s per UTC day
  (both regions, ~6 cores busy, 2.6 GB); `flights.py` 124 s for 4 US days (4.0 GB with workers), 23 s for Europe;
  `export_web.py` 46-80 s per day (3.7 GB, one core). Peak single process 4.4 GB.
- Parquet: ~1.1 GB per UTC day (US 0.8, Europe 0.3). An export: ~12 MB per day for both regions, 26 files per region
  (`meta.json`, `flights.json`, `chunk-00..23.bin.gz`).
- GitHub-hosted runner (public repo, free): 4 vCPU, 16 GB RAM, ~14 GB free disk, 6 h per job. Scheduled workflows
  in a public repo are disabled after 60 days without repository activity (GitHub emails first).
- adsb.lol publishes a UTC day about three hours after it ends. A local day D (03:00 local to 03:00 next day) needs
  UTC days D and D+1; its flights table wants D-1 to D+1.
- The live site serves data publicly; `.gz` chunks come back as `application/gzip` with no `Content-Encoding`.
  `flight-patterns.netlify.app` 301s to `patterns.husk.org`.
- `flights.py` reads `../t100/t100.db` (4.3 GB) and `../t100/t_avia.db` (200 MB) through `airports.py`, but only
  small parts: `openflights_airports` (7,698 rows), `airport_dir_year` for 2025 (2,055), `airport_market` (4,360),
  `market_name` (3,835), `route_year_totals` for 2025 with deps > 0 (41,269; only for the printed summary), and from
  t_avia `pair_year` for 2024 (9,069) and `airport_info` (1,757).

## Approaches

1. **Stateless runner with a merge deploy (chosen).** Each run reads the live `index.json`, streams only the UTC
   days the new local days need, exports them, and deploys through Netlify's file-digest API, starting from the live
   deploy's file list so only the new files are sent. Nothing persists between runs.
2. **Keep Parquet in the Actions cache** to avoid re-streaming the day before. Saves ~1.5 min a run, but the cache
   is evicted after 7 days unused and capped at 10 GB, so approach 1's path is needed anyway. Dropped.
3. **A bucket (`huskorg-data`) as working storage** for Parquet and/or exports. Reading it back to GitHub's runners
   is charged as internet egress, it is shared with unrelated projects and has public access blocked, and Netlify
   already holds every published file. Dropped. (As a cold archive of Parquet it would cost ~$10/month per year of
   data in Standard, under $1 in Archive; not needed since Parquet can be re-streamed.)
4. **Pi or self-hosted runner.** Works, but is hardware to keep up, and the hosted runner is free and big enough.
   Dropped.

Partial deploys were chosen for laptops too (the user's call): a CLI full deploy from a laptop lacking the Action's
days would delete them from the live site.

## Design

### 1. Airport snapshot (user approved publishing it in the repo)

- A script `scripts/airport_snapshot.py` copies the rows above out of `../t100/t100.db` and `../t100/t_avia.db`
  into two small SQLite files with the same table and column names, committed under `ref/` (e.g.
  `ref/t100-snapshot.db`, `ref/t_avia-snapshot.db`; a few MB together). Same schema means the queries in
  `airports.py` and `flights.py` don't change.
- `airports.T100_DB` / `T_AVIA_DB` use `../t100/…` when present, else the snapshots. Re-run the script when the
  years in `airports.py` (`US_YEAR`, `EUROPE_YEAR`) move on.
- Tests that skip without `../t100` may now run against the snapshot; check they still pass on a machine with only
  the snapshot.

### 2. Merge deploy: `scripts/deploy_web.py` (replaces `deploy_web.sh`)

Uses the Netlify API directly (token from `NETLIFY_AUTH_TOKEN`; site from `NETLIFY_SITE_ID`, else
`.netlify/state.json`):

1. List the live deploy's files with their SHA-1 (`GET /api/v1/sites/{site}/files`: a JSON list of
   `{path, sha, ...}`; 1,363 entries came back in one response, but follow a `Link: rel="next"` header if present).
   Only paths under `/data/` are taken from it. The rest of the list doesn't match what was uploaded (checked
   2026-12-09: `about.html` is listed as `/about/index.html`, the font's name is lowercased, `_headers` and
   `_redirects` are missing and a generated `/netlify.toml` appears), so page files never come from the live list.
2. Build the local set from `web/` as `deploy_web.sh` does now (symlinks resolved; `serve.py`, `.DS_Store`,
   `__pycache__` left out), hashing each file. Page files (everything outside `data/`) always come from here.
3. Result = local page files + live `/data/` files overlaid by local `data/` files (local wins for any path both
   have), minus anything under `data/<name>/` for each `--remove NAME`.
4. `data/index.json` is rebuilt (the live one read over HTTP from the site): live names ∪ local names (folders with `meta.json`) − removed, sorted, in the
   existing `{"datasets": [...]}` form. Every name it lists must have a `meta.json` in the result, else stop.
5. `POST /api/v1/sites/{site}/deploys` with the `{path: sha1}` map (draft unless `--prod`); upload each file in
   the response's `required` list (`PUT /api/v1/deploys/{id}/files/{path}`); wait for the deploy to be ready;
   print its URL.
6. `--dry-run` prints what would be uploaded and removed, and the index change, without deploying.
7. `_headers` and `_redirects` come from the local `web/` with the other page files; confirm after the first
   deploy that the caching headers and the redirect still apply.

`deploy_web.sh` goes, and README/CLAUDE.md change to the new command. `--build` (copy to `build/web` only) is no
longer needed.

### 3. Pull: `scripts/pull_web.py`

For laptops: fetch `https://patterns.husk.org/data/index.json`; for each listed day without a local `meta.json`,
download its 26 files (`meta.json` last, so a broken pull looks unexported, as `update_web.py` already assumes);
fetch `basemap-<view>.json.gz` only if missing locally (or with `--force`, since a laptop may hold a newer one);
then rewrite the local `index.json` from the folders (`export_web.update_index`). Plain HTTP, no token. Options:
`--region`, `--since DATE`, `--dry-run`.

### 4. `update_web.py` learns a stateless mode

A flag (e.g. `--live`) for runners, alongside today's laptop behaviour:

- Published days come from the live `index.json` instead of `web/data/`.
- Candidate local days: per region, every day after the newest published one whose UTC day D+1 is published by
  adsb.lol; or exactly `--days A..B` for a back-fill (skipping days already live unless `--force`). Capped by
  `--max-days` (default 14) so a long gap or back-fill fits the 6 h job; the next run continues.
- Work in batches of consecutive days (the existing `batches`, at most 7): stream exactly that batch's UTC days with
  `traces_to_parquet.py --stream A..B` (D-1 to D+1 of the batch), run `flights.py`, export each day with
  `--no-basemap`, then delete that batch's Parquet before the next, so disk stays within the runner's ~14 GB.
- End with `deploy_web.py --prod` (the Action) when anything was exported. The page goes up from the runner's
  checkout of `main` along with the data.
- Laptop mode keeps working as now, with its deploy step calling `deploy_web.py`.

### 5. The workflow: `.github/workflows/update.yml`

- Triggers: `push` to `main` (touching `web/` or the deploy script), which only deploys the page
  (`deploy_web.py --prod`, no update); `schedule` daily at 05:00 UTC (after adsb.lol's ~03:00 release) plus a second run around 11:00 UTC to
  catch a late release (runs are idempotent); `workflow_dispatch` with optional `days` (A..B) and `regions` inputs
  for back-fills.
- `concurrency: update-web` so runs don't overlap.
- Steps: checkout; `astral-sh/setup-uv`; for schedule and dispatch, `uv run scripts/update_web.py --live --deploy
  prod` (with dispatch inputs passed through); for a push, `uv run scripts/deploy_web.py --prod`; on failure the
  run fails visibly.
- Secrets: `NETLIFY_AUTH_TOKEN` (a Netlify personal access token; Netlify has no per-site tokens, so it can touch
  the whole account) and `NETLIFY_SITE_ID`. The user creates both.
- Timeout well under 6 h (e.g. 300 min).

## Risks and open items for the builder

- Netlify API details to verify while building: the exact upload path encoding, and that a digest deploy applies
  `_headers` / `_redirects`.
- File count: 52 files per day (both regions) is ~19,000 a year. Check Netlify's limits on files per deploy; if they
  bite in a year or two, a day could be packed into fewer files.
- Two deploys at once (the Action and a laptop) can race: each starts from the live list, so the later one can drop
  the earlier one's new days. Rare; avoid deploying from a laptop during the nightly window, or re-run.
- The 60-day inactivity rule for scheduled workflows.
- The runner's memory and time per day are extrapolated from the laptop, not measured; the first runs will tell.

## Decided

- No bucket; Netlify is the store. Partial deploys everywhere, removal only with `--remove`.
- The airport snapshot is committed to the public repo.
- `main` is production: every deploy sends the page from its own checkout, the Action's from `main`, and a push to
  `main` deploys the page straight away. Laptops make draft previews from branches as now.
- New regions and basemaps stay laptop work; back-fills can run in the Action.
