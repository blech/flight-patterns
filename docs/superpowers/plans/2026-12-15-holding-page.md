# /holding Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A `/holding` section on patterns.husk.org, by airport area, built daily from the holds in each whole day.

**Architecture:** A new script, `holding_web.py`, turns one region's local day of holds into JSON under
`web/data/holding/<region>/` (a running `index.json`, a day file, a places file) and renders stills of notable days.
`update_web.py` runs it for each whole day it exports in the US and Europe, and deploys the folder with the day.
Static pages in `web/holding/` draw from that JSON, with the region's existing basemap file for maps.

**Tech Stack:** Python 3.11+ scripts run with `uv run` (numpy, pandas, pyarrow, pyproj, datashader, pillow), plain
ES modules in the browser, pytest and Node's test runner.

**Spec:** `docs/superpowers/specs/2026-12-15-holding-page-design.md`

## Global Constraints

- Regions: `HOLDING_REGIONS = ("us", "europe")`. Never neasia or world.
- Areas and days: an area's local day runs 03:00 to 03:00 in the area's time zone (`rank_holds.local_day`).
- Counted holds: categories A3, A4, A5; callsign matches `^[A-Z]{3}\d`; flight origin ≠ destination when both are known.
- Area of a hold: its flight's landing area when known and within `ATTACH_KM` (250 km) of the hold, else the nearest
  major airport's area within 150 km, else the hold is dropped.
- Usual: median over the area's previous 28 processed days (0 for a processed day without holds), `null` until 14
  days have been processed. `score = minutes − usual_minutes` (with no usual, `score = minutes`).
- Regular area: holds on at least 7 of the last 28 processed days.
- Notable (gets a still): top 5 areas per region and day by `score` with `score > 0`, plus any area with
  `minutes ≥ 3 × usual_minutes` and `minutes > 60`.
- Stills: light theme, 1600×900, as `report.render_event_still`. No movies.
- Partial days are never processed.
- Positions in JSON are whole metres in the region view's projection (`flightgeo.VIEWS[region]["proj"]`), as in
  `basemap-<view>.json.gz`.
- Hashed file names: the first 8 hex digits of the SHA-1 of the content, as `export_web.py` does.

## Review Focus

1. **Player links on the wrong day or hour.** A hold at 01:00 in Los Angeles is 04:00 in New York, which is the *next*
   player day. The link's path date and `#HHMM` use the region's export time zone and its 03:00 start, never the
   area's. Test in Task 4.
2. **A laptop run dropping days the Action published.** `holding_web.py` starts from the live `index.json`, overlays
   local days the live one lacks, then adds the new day. Test in Task 4.
3. **Re-processing a day.** It replaces that day's rows and file name, never adds a second. Test in Task 3.
4. **A new or rarely-holding area.** Zero days count towards its usual, and its usual is `null` until 14 days have
   been processed in the region (not 14 days with holds). Test in Task 3.
5. **Holds cut at 00:00 UTC.** A flight's two pieces of one hold add up to one flight with both pieces' minutes, on
   the local day of the first piece. Test in Task 3.

---

### Task 1: Coastlines and runways without the sibling projects

**Files:**
- Modify: `scripts/basemap.py` (`VENDOR`, `runways`)
- Modify: `scripts/airport_snapshot.py` (new `--basemap` mode)
- Create: `ref/basemap/land-50m.json`, `land-110m.json`, `states-10m.json`, `runways-us.json`, `runways-europe.json`
- Test: `tests/test_basemap.py`

**Interfaces:**
- Produces: `basemap.VENDOR` falls back to `ROOT / "ref" / "basemap"` when `../t100/static/globe/vendor` is absent.
  `basemap.runways(bbox, src, cache_dir)` falls back, when `src` is missing, to the lines in
  `ref/basemap/runways-<region>.json` that have a vertex inside `bbox` (both files read, deduplicated).
- Produces: `airport_snapshot.py --basemap` copies the three TopoJSON files and writes each region's runway file:
  every runway line within 10 km of the region's top 100 airports (`airports.major_airports`), coordinates rounded
  to 5 decimals.

- [ ] **Step 1: Write failing tests** `test_runways_fall_back_to_the_snapshot(tmp_path)`: with `src` a missing path
  and a snapshot file holding two lines, one inside the bbox, `runways(bbox, src=missing, cache_dir=tmp_path)`
  returns exactly the inside one. `test_vendor_falls_back_to_ref(monkeypatch)`: with the sibling folder missing,
  re-importing `basemap` gives `VENDOR == ROOT / "ref" / "basemap"`.
- [ ] **Step 2: Run** `tests/run.sh -k "fall_back"`. Expected: both FAIL.
- [ ] **Step 3: Implement** the fallbacks and `--basemap`, then run `uv run scripts/airport_snapshot.py --basemap`.
- [ ] **Step 4: Run** `tests/run.sh -k basemap` (PASS) and check `du -sh ref/basemap` is under 5 MB.
- [ ] **Step 5: Commit** "Basemap: committed coastlines and runways for machines without ../t100 and ../airportcity".

### Task 2: An event's window and box, for one area

**Files:**
- Modify: `scripts/rank_holds.py` (factor out of `events`)
- Test: `tests/test_rank_holds.py`

**Interfaces:**
- Produces: `rank_holds.event_window(w: pd.DataFrame, peak_t: float, airport: tuple[float, float] | None,
  area: str, window_s: float = 7200, cap_s: float = 10800, aspect: float | None = 16/9) -> dict` with keys
  `t_start, t_end, bbox_w, bbox_s, bbox_e, bbox_n, landings, diverted`. `w` is the area's holds overlapping
  `[peak_t − window_s/2, peak_t + window_s/2]` with `land_t, land_lat, land_lon, land_code, land_area, land_cut`.
  `landings`/`diverted` are `{code: count}` dicts. `events()` calls it and keeps its present output.

- [ ] **Step 1: Write a failing test** `test_event_window_follows_holders_to_landing`: three holds at 18:00 landing
  by 19:10. `t_start == peak_t − 3600` and `t_end ==` the latest `land_t`. The box contains the airport and every
  landing. `landings == {"JFK": 3}`.
- [ ] **Step 2: Run** `tests/run.sh -k event_window`. Expected: FAIL (no such function).
- [ ] **Step 3: Implement** by moving the window, box and landings code out of `events()`.
- [ ] **Step 4: Run** `tests/run.sh -k rank_holds`. Expected: all PASS, the existing event tests included.
- [ ] **Step 5: Commit** "rank_holds: event_window, one area's window and box".

### Task 3: Measures for one local day

**Files:**
- Create: `scripts/holding.py` (shared module, no script header)
- Test: `tests/test_holding.py`

**Interfaces:**
- Consumes: `rank_holds._peak`, `rank_holds.local_day`, `airports.Airport`, `airports.landing_codes`.
- Produces:
  - `counted(holds: pd.DataFrame, flights: pd.DataFrame) -> pd.DataFrame`: holds joined to the flight containing
    them (same `icao`, `flights.t0 ≤ hold.t0`, `flights.t1 ≥ hold.t1`), filtered as in Global Constraints. Adds
    `flight_id, origin, dest, fcallsign, ftype`.
  - `assign_areas(holds, airports: list[Airport]) -> pd.DataFrame`: adds `land_code, area, code` (the IATA code of
    the area's busiest airport, lower case) and drops holds without an area.
  - `day_rows(holds, day: str) -> dict[str, dict]`: per `code`, for holds whose `local_day(t0, area tz) == day`:
    `{name, tz, minutes, flights, peak, peak_t, longest: {callsign, minutes}}`. Minutes are summed per flight,
    then over flights, rounded to 0.1.
  - `usual(history: dict[str, list], days: list[str], day: str) -> dict | None`: `history` is the area's
    `{date: [minutes, flights, peak, longest]}`. Over the up to 28 processed `days` before `day`, the median of each
    of minutes, flights and peak, with absent days counting as 0. `None` if fewer than 14.
  - `notable(rows: dict[str, dict]) -> set[str]`: codes per the Global Constraints rule (`rows` carry `score` and `usual`).

- [ ] **Step 1: Write failing tests** with `tests/fixtures.py` holds (the `hold()` helper in `test_rank_holds.py`
  moved to fixtures):
  - `test_counted_drops_training_military_and_ga`: holds on a flight from PIK to PIK, a category `A1`
    flight, an `N123AB` callsign and an airline flight from LGW to PIK. Only the last remains.
  - `test_minutes_sum_per_flight_across_midnight_utc`: one flight, holds 23:50–00:00Z and 00:00–00:12Z. Gives
    `flights == 1`, `minutes == 22.0`, on the local day of the first piece.
  - `test_peak_and_longest`: three aircraft overlapping. `peak == 3`, with the longest's callsign.
  - `test_usual_counts_empty_days_and_waits_for_14`: 13 processed days give `None`. 20 processed days, 5 with 40
    minutes, give `usual["minutes"] == 0`.
  - `test_notable_rule`: scores `[50, 40, 30, 20, 10, 5]` give the top 5. A sixth with minutes 90 and usual 25 is
    added. Score ≤ 0 is never notable.
  - `test_area_from_landing_else_nearest`: a hold 200 km from its landing airport takes that area. One 300 km away
    falls back to the nearest major airport. One 400 km from everything is dropped.
- [ ] **Step 2: Run** `tests/run.sh -k test_holding`. Expected: FAIL (no module).
- [ ] **Step 3: Implement** `scripts/holding.py`.
- [ ] **Step 4: Run** `tests/run.sh -k "holding or rank_holds"`. Expected: PASS.
- [ ] **Step 5: Commit** "holding.py: one local day's holding per area".

### Task 4: `holding_web.py`: JSON for a day, and its stills

**Files:**
- Create: `scripts/holding_web.py` (PEP 723 header with every dependency of `holding`, `rank_holds`, `find_loops`,
  `render_still`, `report`)
- Modify: `scripts/find_loops.py` (`holds_for_dir`)
- Test: `tests/test_holding_web.py`

**Interfaces:**
- Consumes: Task 2's `event_window`, Task 3's functions, `report.render_event_still`, `report.top_airports`,
  `report.event_labels`, `livesite.fetch`, `update_web.utc_days`.
- Produces: `find_loops.holds_for_dir(path: Path) -> pd.DataFrame` (the default parameters), cached by
  `holding_web` as `analysis/holds-<folder name>.parquet`, reused when newer than the folder.
- Produces: the CLI
  `holding_web.py --region R --day D [--days A..B] --flights TABLE --parquet DIR... [-o web/data/holding]
  [--site URL | --offline] [--no-stills]`, and these files (the spec's Data section):
  - `<region>/index.json`: `{"version": 1, "region", "tz" (export tz), "extent" (the view's, metres),
    "days": [sorted processed dates], "files": {date: "days/<date>-<h>.json"}, "places": "places-<h>.json",
    "areas": {code: {"name", "tz", "x", "y", "days": {date: [minutes, flights, peak, longest]}}}}`.
  - `<region>/days/<date>-<h>.json`: `{"date", "areas": {code: {minutes, flights, peak, peak_t, longest, usual,
    score, landings, diverted, image, top, holds}}}`. `top` is the 10 longest flights `{callsign, icao, type,
    origin, dest, minutes, turns, alt_min, alt_max, t0, t1, player}`. `holds` is every counted hold as
    `[x, y, alt_min, alt_max, minutes, local hour]`.
  - `<region>/places-<h>.json`: `{"from", "to", "areas": {code: [[x, y, share of minutes, alt_min, alt_max,
    [24 hourly minutes]]]}}`, from the holds of the last 28 day files, clustered at 10 km
    (`rank_holds._leader_clusters` on inverse-projected positions).
  - `<region>/img/<date>-<code>-<h>.png` for notable areas.
- Produces: `player_link(region: str, callsign: str, icao: str, t0: float, t1: float, x: float, y: float) -> str`:
  `/<region>/<player day>?flight=<callsign>-<icao>-<HHMM of t0, UTC>Z#<HHMM of the hold's middle, export tz>/
  <zoom>/<x km>/<y km>`. The player day is `local_day(mid, export tz)`. The zoom is the view extent's width / 200 km,
  to 2 decimals.

- [ ] **Step 1: Write failing tests** (stills replaced by a fake renderer through a `render=` parameter of
  `process_day`):
  - `test_player_link_uses_the_region_clock`: a hold at 01:00 PST on 2026-11-20 links to `/us/2026-11-20` with
    `#0400/…`. One at 23:30 PST links to `/us/2026-11-21` with `#0230/…`.
  - `test_reprocessing_a_day_replaces_it`: running a day twice leaves one entry in `days`, one in `files` (the
    second name), and one row per area.
  - `test_starts_from_the_live_index`: the live index has days 1 to 5, the local index days 1 to 3 and 6, and the
    run adds day 7. The result has days 1 to 7, with live winning for days 1 to 3.
  - `test_places_from_the_last_28_days`: 30 day files, with holds at one spot only in the first two. That spot is
    absent.
  - `test_only_notable_areas_get_images`.
  - `test_partial_day_is_refused`: `--day` naming a day whose second UTC folder is missing exits with an error.
- [ ] **Step 2: Run** `tests/run.sh -k holding_web`. Expected: FAIL.
- [ ] **Step 3: Implement** `holds_for_dir` and `holding_web.py`. `--days A..B` processes each day in order, oldest
  first, through one in-memory index, and fetches day files missing locally from `--site` (default
  `livesite.SITE_URL`). `--offline` skips the site.
- [ ] **Step 4: Run** `tests/run.sh -k "holding or find_loops"` (PASS). Then check by hand:
  `uv run scripts/holding_web.py --region us --day 2026-12-01 --flights analysis/flights-us-2026-11-12-to-2026-12-09.parquet
  --parquet parquet/2026-12-01-us parquet/2026-12-02-us --offline`. Expected: five or more PNGs, and a day file
  under 300 KB.
- [ ] **Step 5: Commit** "holding_web.py: a day's holding as JSON and stills".

### Task 5: The daily job and the deploy

**Files:**
- Modify: `scripts/update_web.py` (`run_batch`), `web/_headers`
- Test: `tests/test_update_web.py`, `tests/test_deploy_web.py`

**Interfaces:**
- Consumes: Task 4's CLI.
- Produces: `run_batch` runs `holding_web.py --region r --day d --flights <table> --parquet <utc folders>` after a
  successful whole export of `d` in `HOLDING_REGIONS`. On failure it appends `f"{d}-{r} (holding)"` to `failed`.
  If any day ran, it appends `"holding"` to the returned list, so `deploy_cmd` adds `--only holding`.

- [ ] **Step 1: Write failing tests**:
  - `test_run_batch_runs_holding_for_whole_days_only` (dry run). Commands for a whole US day and a whole Europe day
    include `holding_web.py`. A partial day and a neasia day get none. The returned list ends with `"holding"`.
  - `test_deploy_keeps_live_holding_files`: `merge` keeps a live `/data/holding/us/days/x.json` when deploying
    `--only 2026-12-01-us`. `_day` returns `None` for holding paths.
- [ ] **Step 2: Run** `tests/run.sh -k "holding_for_whole or live_holding"`. Expected: the first FAILS. The second
  documents the present behaviour and may already PASS.
- [ ] **Step 3: Implement**. In `web/_headers`, add `/data/holding/*/index.json` with `Cache-Control: no-cache`.
- [ ] **Step 4: Run** `tests/run.sh` (full suite). Expected: PASS.
- [ ] **Step 5: Commit** "update_web: holding for every whole US and Europe day".

### Task 6: The pages

**Files:**
- Create: `web/holding/index.html`, `web/holding.js` (page), `web/holding-lib.js` (no DOM),
  `tests/holding.test.mjs`
- Modify: `web/_redirects`, `web/serve.py`, `web/about/index.html`, `tests/test_regions.py` if it pins
  `_redirects` lines

**Interfaces:**
- Consumes: Task 4's JSON. `/data/basemap-<region>.json.gz` (`layers.coast.{starts, xy}`,
  `layers.states`, `layers.runways`, `airports: [[code, x, y, rank]]`, in metres).
- Produces, in `web/holding-lib.js`:
  - `route(pathname) -> {region, code, date}`: each `null` when absent. Unknown shapes give all `null`.
  - `regular(area, days) -> boolean`.
  - `typical(area, days) -> number`: median daily minutes over the last 28 processed days.
  - `rank(index, dayFile) -> [{code, name, minutes, usual, score, image}]`, sorted by score.
  - `bars(area, days, width, height) -> [{date, x, w, h}]` and `crop(points, padFrac) -> [x0, y0, x1, y1]`.

- [ ] **Step 1: Write failing tests** in `tests/holding.test.mjs`. `route("/holding/us/jfk/2026-11-12")`;
  `route("/holding")` gives all `null`; `route("/holding/us/JFK")` lower-cases. `regular` at exactly 7 of 28.
  `rank` order with `usual: null` (score = minutes). `bars` heights are proportional, with zero days at height 0.
- [ ] **Step 2: Run** `node --test tests/holding.test.mjs`. Expected: FAIL.
- [ ] **Step 3: Implement** the three views as in the spec's Pages section, in the player's heading, fonts and
  `style.css` variables:
  - The front page: per region, the latest day's ranked areas with thumbnails, then the regular areas.
  - An area: an SVG bar chart of daily minutes with a usual line, 24 hourly bars, a spots map (basemap cropped to
    the area's spots, with circles sized by share), and a notable-day thumbnail strip.
  - A day: the still, figures against usual, landings and diverted, and the top flights, each linking to `player`.
  Fetch `index.json` with `cache: "no-cache"`. In `web/_redirects`, add `/holding /holding/index.html 200` and
  `/holding/* /holding/index.html 200`, and match `/holding` in `serve.py`'s `ROUTE`. Link About ↔ `/holding`.
- [ ] **Step 4: Run** `tests/run.sh -k "web_js or regions"` (PASS). Then `python3 web/serve.py` with Task 4's
  output in `web/data/holding`, and check `/holding`, `/holding/us/jfk` and one day page in a browser, on desktop
  and at 375 px wide, in light and dark.
- [ ] **Step 5: Commit** "Pages: /holding, by airport area".

### Task 7: Back-fill and documentation

**Files:**
- Modify: `CLAUDE.md` (a "Holding pages" section and the pipeline diagram)

- [ ] **Step 1: Back-fill** `uv run scripts/holding_web.py --region us --days 2026-11-09..<newest whole day>
  --flights <tables covering the span> --parquet parquet/*-us --offline`, and the same for Europe. Expected: every
  day is processed, the US day files are under 300 KB, and the images come to about 10 a day. If there are far
  more or fewer, report the counts and stop for a decision on the notable rule.
- [ ] **Step 2: Deploy a draft** `uv run scripts/deploy_web.py --only holding` and check the draft URL's pages.
- [ ] **Step 3: Document** in `CLAUDE.md`, then run `tests/run.sh`. Expected: PASS.
- [ ] **Step 4: Commit** "Docs: holding pages". Ask before the production deploy (`--prod --only holding`).
