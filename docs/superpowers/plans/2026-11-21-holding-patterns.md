# Holding Patterns Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Stream more adsb.lol days into Parquet (US and Europe), detect holding loops, rank unusual stacks (one per
airport area, best day) and recurring places, render each candidate zoomed over a basemap, and collect it all in a
local report page.

**Architecture:** Standalone `uv run` scripts in `scripts/`, sharing small modules imported from the same folder
(`uv run scripts/x.py` puts `scripts/` on `sys.path`). The pipeline is
Parquet → `find_loops.py` (holds table) → `rank_holds.py` (places, events) → `report.py` (calls the renderers).
Renderers gain `--bbox` and `--basemap`; their existing `--view` output stays byte-identical.

**Tech Stack:** Python 3.13, numpy, pandas, pyarrow, pyproj, datashader, Pillow, orjson, sqlite3 (stdlib), curl,
ffmpeg, pytest.

**Spec:** `docs/superpowers/specs/2026-11-21-holding-patterns-design.md`

## Global Constraints

- Every script keeps a PEP 723 header and runs as `uv run scripts/<name>.py`. Shared modules (`flightgeo.py`,
  `basemap.py`, `airports.py`, `releases.py`) have no header; each script that imports one lists that module's
  dependencies in its own header.
- Tests: `uv run --python 3.13 --with pytest --with numpy --with pandas --with 'pyarrow>=17' --with pyproj --with 'datashader>=0.16' --with pillow --with orjson pytest -q tests`
  (below: **TEST**). `tests/conftest.py` puts `scripts/` on `sys.path`. Tests needing `../t100` or
  `../airportcity` files `pytest.skip` when absent.
- External data paths (defaults, each overridable by a flag): `../airportcity/build/aero.geojsonseq`,
  `../t100/static/globe/vendor/land-50m.json`, `land-110m.json`, `states-10m.json`, `../t100/t100.db`,
  `../t100/t_avia.db`. Open SQLite read-only (`file:...?mode=ro`, `uri=True`).
- New outputs go in `analysis/` (add to `.gitignore`) and `renders/report/`. Never delete under `data/`.
- Downloads: User-Agent `flightpatterns`; nothing else identifying.
- Local day = 03:00 to 03:00 local time of the place (airport `tz` from `openflights_airports`).
- Defaults pinned by the spec: loop ≥ 360° turn within ≤ 600 s inside radius ≤ 15 km; place clustering 10 km;
  event window 2 h centred on the peak; Europe area radius 60 km; top 20 events per region; top 5 get movies at
  960 px; stacks use categories A3,A4,A5; stream guard 10,000 traces; 3 attempts per day.
- Major airports: US = top 100 of `t100.db` `airport_dir_year` (year 2025) by `passengers_out + passengers_in`;
  Europe = top 100 of `t_avia.db` `pair_year` (year 2024, the last full year) by passengers summed over both `a` and
  `b`. Coordinates and `tz` from `t100.db` `openflights_airports` by `iata_code`. These are the builder's choices
  within the spec; flags `--major-n`.
- Region bboxes for airport selection: the converter's `REGIONS` (`us`: -135,15,-55,60; `europe`: -30,30,45,72).

## Review Focus

1. A day whose release is not yet published (or a 404 on one part) during `--stream-new` → skipped and reported,
   earlier missing days still processed. Test in Task 4.
2. A stream killed or cut short halfway → no `parquet/<date>-<region>` directory left, temp dir removed. Test in
   Task 4.
3. A hold crossing 03:00 local or 00:00 UTC → counted once per local day of its start, and the two halves of a
   UTC-split hold by the same aircraft count as one aircraft at the peak. Test in Task 7.
4. A `--bbox` with no basemap data inside it (open ocean, or runway file missing) → renders trails only, no crash.
   Test in Task 8.
5. A place with holds on only one day → usual peak 0, score = its peak; a place absent from the airport list
   (no major airport within 150 km) → still ranked, labelled by coordinates. Test in Task 7.

---

### Task 1: Test harness and shared geography module

**Files:**
- Create: `tests/conftest.py`, `tests/test_flightgeo.py`, `tests/fixtures.py`, `scripts/flightgeo.py`
- Modify: `scripts/render_still.py`, `scripts/render_movie.py` (import helpers instead of defining them; split
  rendering into functions), `.gitignore` (add `analysis/`)

**Interfaces:**
- Produces, in `flightgeo.py`:
  - `VIEWS: dict[str, dict]` (moved verbatim from the renderers).
  - `parse_time(s: str | None) -> float | None`, `local_day_window(day: str, day_start: str, tz: ZoneInfo) -> tuple[float, float]`,
    `view_extent(bbox, transformer) -> tuple[float, float, float, float]` (moved verbatim).
  - `bbox_view(bbox: tuple[float, float, float, float]) -> dict`: same keys as a `VIEWS` entry; `proj` is a LAEA
    proj string centred on the box centre (`+proj=laea +lat_0=<c> +lon_0=<c> +datum=WGS84 +units=m`); `tz` None.
  - `metres_per_pixel(view: dict, width: int) -> float`: projected extent width / width.
  - `parse_bbox(s: str) -> tuple[float, float, float, float]` ("W,S,E,N"; raises `ValueError` unless 4 numbers with W<E, S<N).
- Produces, in the renderers: `render_still.render(paths, view, width, categories, start, end, palette, how, line_width) -> np.ndarray`
  (H×W×3 uint8); `render_movie.frames(...)` generator yielding H×W×3 uint8 arrays, with `main()` piping them to ffmpeg.
- Produces, in `tests/fixtures.py`: `write_parquet(dirpath, rows: list[dict])` writing the converter's `SCHEMA`;
  `racetrack(t0, lat, lon, alt, circuits, period_s=240, step_s=4, leg_id=..., icao=...) -> list[dict]` (a standard
  hold: two straight legs and two 180° turns per circuit, ~7 km long), `straight(...)`.

- [ ] **Step 1: Write golden tests before refactoring.** `tests/test_flightgeo.py::test_still_view_output_unchanged`
  and `::test_movie_frame_unchanged`: build a fixture Parquet (two racetracks near JFK plus a straight NYC→BOS leg),
  render a still with `--view us --width 400` and frame 3 of a movie (`--width 320 --step 60`) through the current
  scripts' code path, and compare to `tests/golden/still_us.npy` / `movie_us_f3.npy`. Generate the goldens once by
  running the unmodified scripts' logic (save with `np.save`), commit them.
- [ ] **Step 2: Tests for new helpers.** `test_local_day_window_dst` (2026-11-01 New York, 03:00 → 03:00 is 25 h,
  i.e. `end - start == 90000`); `test_bbox_view_centre` (bbox -75,40,-73,41 → proj contains `+lat_0=40.5 +lon_0=-74`);
  `test_parse_bbox_rejects` (`"1,2,3"` and `"5,0,1,1"` raise); `test_metres_per_pixel_us` (us view at 960 px is
  between 4,500 and 6,000 m).
- [ ] **Step 3: Run TEST** — new-helper tests fail (no module), goldens pass against unmodified code.
- [ ] **Step 4: Create `flightgeo.py`, move helpers, split renderers into `render`/`frames` + `main`.**
- [ ] **Step 5: Run TEST** — all pass, goldens identical.
- [ ] **Step 6: Commit** `git add tests scripts .gitignore && git commit -m "Share geography helpers; add tests"`

### Task 2: Multi-region conversion (directory mode)

**Files:**
- Modify: `scripts/traces_to_parquet.py`
- Test: `tests/test_convert.py`

**Interfaces:**
- Produces: `--region` repeatable (default `us`), `--bbox` still exclusive with it and makes one region named
  `custom`; `-o` accepts `{region}` and `{date}` placeholders (`{date}` only meaningful in stream mode; error if a
  pattern without `{region}` is given more than one region).
- Produces: `split_legs(doc, opts, bbox) -> list[list[tuple]]` (bbox now a parameter, not `opts.bbox`);
  `class RegionWriter(out_dir: Path, shard_index: int)` with `add(doc) -> None` (calls `split_legs`, appends columns)
  and `close() -> tuple[int, int]` (writes `part-<xx>.parquet`, returns legs, rows). Reused by Task 4.

- [ ] **Step 1: Test** `test_two_regions_one_pass`: a fixture `traces/` tree (gzip JSON in readsb trace format) with
  one aircraft over New York and one over London; run `main(["day", "-o", f"{tmp}/{{region}}", "--region", "us", "--region", "europe"])`;
  assert `us/` has only the New York aircraft's icao and `europe/` only London's; `test_single_region_unchanged`:
  `--region us -o out` gives the same rows as before (compare to running with the old default).
- [ ] **Step 2: Run TEST**, expect failure.
- [ ] **Step 3: Implement** (worker processes one shard and feeds each doc to one `RegionWriter` per region).
- [ ] **Step 4: Run TEST**, pass.
- [ ] **Step 5: Commit** "Convert several regions in one pass"

### Task 3: Release discovery and tar streaming (`scripts/releases.py`)

**Files:**
- Create: `scripts/releases.py`
- Test: `tests/test_releases.py`

**Interfaces:**
- Produces:
  - `UA = "flightpatterns"`.
  - `probe(url: str) -> int` (bytes, 0 for 404; retries 3× with 3 s, 6 s, 9 s pauses; raises `ConnectionError`).
  - `release(day: date, probe=probe) -> tuple[str, list[str], int] | None` (tag, part URLs, size; `None` when neither
    prod nor staging exists). Same logic as plane-view `release()`: parts `aa`..`af` then bare `.tar`; staging wins
    only if > 1.15× prod. No GitHub API fallback (YAGNI; plane-view only needs it when probing is rate-limited).
  - `newest_published(today: date, probe=probe, back: int = 7) -> date | None`: first day from `today - 1` going back
    with a release.
  - `parse_days(spec: str) -> list[date]` (`YYYY-MM-DD` or `A..B` inclusive).
  - `stream_traces(urls: list[str]) -> Iterator[tuple[str, bytes]]`: `curl -sSfL -A UA <urls…>` piped into
    `tarfile.open(mode="r|")`; yields `(member name, raw bytes)` for files whose path contains `/traces/` and
    `trace_full`; kills curl on exit; raises `RuntimeError` if curl exits non-zero.

- [ ] **Step 1: Tests** with a fake `probe` (dict of url→size): `test_release_prod`, `test_release_staging_bigger`
  (staging 1.2× → staging tag), `test_release_missing` → None, `test_newest_published_skips_today_and_gaps`
  (today 2026-11-21, releases for ≤ 11-19 → 11-19), `test_parse_days_range` (3 days). `test_stream_local_tar`:
  build a tar split into two parts with `split`-style byte slicing in `tmp_path`, pass `file://` URLs, assert names
  of the yielded trace members and that a non-trace member is skipped; `test_stream_truncated_raises`.
- [ ] **Step 2: Run TEST**, fail. **Step 3: Implement.** **Step 4: Run TEST**, pass.
- [ ] **Step 5: Commit** "Discover and stream adsb.lol releases"

### Task 4: Stream mode in the converter

**Files:**
- Modify: `scripts/traces_to_parquet.py`
- Test: `tests/test_convert.py`

**Interfaces:**
- Consumes: Task 2 `RegionWriter`, Task 3 `release`, `newest_published`, `parse_days`, `stream_traces`.
- Produces: `--stream DAYS`, `--stream-new`, `--force`, `--min-traces N` (default 10000), with `-o` default
  `parquet/{date}-{region}` in stream modes. Batches of 300 traces go to the process pool; each worker returns
  column dicts per region; the parent appends them to part files `part-<nnnn>.parquet` (one per ~200 batches),
  `leg_id = (part_index << 32) | counter` so it stays unique.
- Per day: if every target dir exists and not `--force` → print "already converted" and skip. Write into
  `<target>.tmp-<pid>`; on success rename (with `--force`, remove old dir only after the new one is complete);
  on any exception remove temp dirs, retry (3 attempts, 30 s pause; `--retry-pause` flag for tests), then report
  the day failed and continue to the next. Exit code 1 if any day failed.
- `--stream-new`: newest day `D` where all target dirs exist (scan `parquet/` names `YYYY-MM-DD-<region>`); error if
  none ("use --stream DAYS first"). Stream each day from `D+1` to `newest_published(today)`; nothing to do → print
  "nothing new published" and exit 0.

- [ ] **Step 1: Tests** (monkeypatch `releases.release` and `releases.stream_traces` to serve fixture traces):
  `test_stream_writes_both_regions`; `test_stream_cut_short_leaves_nothing` (stream raises after 5 traces → no
  target dir, no `.tmp-*` dir, exit code 1); `test_min_traces_guard`; `test_stream_new_skips_unpublished`
  (existing `2026-11-15-us` and `-europe`; published up to 11-17; 11-16 and 11-17 converted, nothing for 11-18+);
  `test_existing_day_skipped_without_force`.
- [ ] **Step 2: Run TEST**, fail. **Step 3: Implement.** **Step 4: Run TEST**, pass.
- [ ] **Step 5: Commit** "Stream days straight into Parquet"

### Task 5: Hold detection (`scripts/find_loops.py`)

**Files:**
- Create: `scripts/find_loops.py`
- Test: `tests/test_find_loops.py`

**Interfaces:**
- Produces:
  - `find_holds(t, lon, lat, track, alt, *, min_turn=360.0, max_loop_s=600.0, max_radius_km=15.0, merge_gap_s=300.0, max_step_s=60.0) -> list[dict]`
    for one leg (numpy arrays in time order). Each dict: `t0, t1, turns (int ≥ 1), lat, lon, radius_km,
    alt_min, alt_max, alt_mean, direction ("L"|"R")`.
  - CLI: `find_loops.py PARQUET... -o analysis/holds.parquet [--min-turn …]`. Region of each input taken from the
    directory name suffix (`-us`, `-europe`). Output columns: the dict's keys plus `leg_id, icao, callsign,
    category, type, region` (`leg_id` offset `i << 44` per input dir, as the renderers do). Process input dirs
    in parallel (one process per dir).
- Algorithm (not determined by the tests, so pinned here):

```python
# heading: track where present, else bearing from the previous point
dh = wrap180(diff(heading))           # (-180, 180]
dh[diff(t) > max_step_s] = nan        # a gap breaks the turn
segments split at nan; cum = cumsum(dh) per segment (prepend 0)
i = 0
while i < n:
    # first j > i with |cum[j] - cum[i]| >= min_turn and t[j] - t[i] <= max_loop_s
    j = scan forward from i, stop when t[j] - t[i] > max_loop_s
    if found and max(dist(points[i:j+1], centroid)) <= max_radius_km:
        loops.append((i, j)); i = j
    else:
        i += 1
merge consecutive loops with gap <= merge_gap_s and centres within max_radius_km into a hold;
turns = floor(|cum[end] - cum[start]| / 360); direction = "R" if cum increases else "L"
```

  Skip legs whose total `sum(|dh|)` < `min_turn` before scanning (most legs). Distances: equirectangular km around
  the leg's median latitude.
- [ ] **Step 1: Tests:** `test_racetrack_three_circuits` → one hold, `turns == 3`, centre within 2 km of the fixture
  centre, `direction == "R"`; `test_left_hand_hold` → `"L"`; `test_straight_none`; `test_270_turn_none`;
  `test_wide_arc_none` (360° over a 40 km radius circle in 9 min); `test_slow_orbit_none` (360° taking 15 min);
  `test_track_missing_uses_bearing` (racetrack with `track` all null → one hold); `test_gap_breaks_turn`
  (circuit with a 120 s gap mid-turn → no hold); `test_two_holds_separate_places` (same leg, holds 50 km apart → 2).
- [ ] **Step 2: Run TEST**, fail. **Step 3: Implement.** **Step 4: Run TEST**, pass.
- [ ] **Step 5: Run on real data** `uv run scripts/find_loops.py parquet/2026-11-12-us -o analysis/holds-test.parquet`;
  expected: finishes in minutes; prints hold count; the 12 Nov evening (22:00–02:00 UTC) has holds clustered within
  ~100 km of JFK. Look at 3 of them with a still (`--start/--end` around one hold) to tune thresholds if needed.
- [ ] **Step 6: Commit** "Detect holding loops"

### Task 6: Airports, areas and time zones (`scripts/airports.py`)

**Files:**
- Create: `scripts/airports.py`
- Test: `tests/test_airports.py`

**Interfaces:**
- Produces:
  - `@dataclass Airport(code: str, name: str, lat: float, lon: float, tz: str, area: str, area_name: str, region: str, passengers: int)`.
  - `major_airports(region: str, t100_db: Path, t_avia_db: Path, n: int = 100) -> list[Airport]` (rules in Global
    Constraints; airports without openflights coordinates/tz are dropped with a warning). `area`: US = BTS
    `market_id` from `airport_market`, `area_name` from `market_name` (e.g. "New York, NY"); Europe = single-linkage
    groups of airports within 60 km, `area` = busiest member's code, `area_name` = its city from
    `openflights_airports.city`.
  - `nearest(airports: list[Airport], lat: float, lon: float, max_km: float = 150) -> tuple[Airport | None, float]`.
  - `tz_near(lat: float, lon: float, t100_db: Path) -> str` (tz of nearest `openflights_airports` row with a tz;
    used by renderers for `--bbox`).
- [ ] **Step 1: Tests** (skip if dbs absent): `test_nyc_one_area` (JFK, LGA, EWR same `area`, `area_name` "New York, NY");
  `test_london_one_area` (LHR, LGW, STN same area, named after LHR's city "London"); `test_paris_not_london`;
  `test_tz` (LHR `Europe/London`, LAX `America/Los_Angeles`); `test_nearest_jfk` (40.64,-73.78 → JFK);
  `test_nearest_none_far` (mid-Atlantic → None); `test_tz_near_bbox_centre` (-118.4,33.9 → `America/Los_Angeles`).
- [ ] **Step 2: Run TEST**, fail. **Step 3: Implement.** **Step 4: Run TEST**, pass.
- [ ] **Step 5: Commit** "Look up major airports, areas and time zones"

### Task 7: Places and events (`scripts/rank_holds.py`)

**Files:**
- Create: `scripts/rank_holds.py`
- Test: `tests/test_rank_holds.py`

**Interfaces:**
- Consumes: holds table (Task 5 columns), `airports.major_airports`, `airports.nearest`.
- Produces:
  - `places(holds: pd.DataFrame, airports: list[Airport], cluster_km=10.0) -> pd.DataFrame` (adds `place_id` to
    holds in place; one row per place: `place_id, region, lat, lon, airport, area, area_name, tz, holds, aircraft,
    days_with_holds, usual_peak, max_peak, max_peak_day, alt_min, alt_max`). Places with no airport within 150 km:
    `airport`/`area` = `"%.2f,%.2f" % (lat, lon)`, tz from `airports.tz_near`.
  - `daily_peaks(holds, places, day_start="03:00") -> pd.DataFrame` (`place_id, day, peak, peak_t`): local day of
    each hold's `t0` in the place's tz; per place-day, merge each aircraft's (`icao`) hold intervals that touch or are
    ≤ 300 s apart, then sweep starts/ends for the maximum number of distinct aircraft at once; `peak_t` = midpoint of
    the first interval reaching the maximum. Days in the data span with no holds count as `peak = 0` for the
    median; the data span is passed in as the list of local days covered by the inputs.
  - `events(places, peaks, holds, airports, window_s=7200, top=20) -> pd.DataFrame` (`region, area, area_name,
    place_id, day, peak_t, peak, usual_peak, score, other_days_above, t_start, t_end, bbox_w, bbox_s, bbox_e,
    bbox_n, alt_min, alt_max, airport, tz`): `score = peak − usual_peak`; best row per `area`; ranked by score, then
    peak; top `top` per region. `other_days_above` = other place-days in the area with `peak > usual_peak` of that
    place. `bbox` = holds of the area overlapping the window plus the area's busiest airport, padded by 25% and at
    least 40 km square.
  - CLI: `rank_holds.py analysis/holds.parquet --days 2026-11-12..2026-11-20 -o analysis/` writing `places.csv`,
    `events.csv`, `daily_peaks.csv`; `--categories` default `A3,A4,A5`.
- [ ] **Step 1: Tests** (synthetic holds DataFrames, hand-made airports): `test_peak_counts_distinct_aircraft`
  (3 aircraft overlapping, one of them in two holds → 3); `test_utc_split_hold_counts_once` (one aircraft, holds
  23:50–00:00 and 00:00–00:10 UTC → peak 1 with a second aircraft absent); `test_local_day_boundary_0300`
  (New York holds at 02:50 and 03:10 local → different days); `test_usual_peak_median_with_zero_days` (peaks 5 on
  one of 9 days → usual 0, score 5); `test_routine_place_scores_low` (peak 10 every day, 14 on one → best score 4);
  `test_one_event_per_area` (two places in one area both high → one event); `test_place_without_airport`
  (holds mid-ocean → labelled by coordinates, still in places); `test_window_two_hours_centred`
  (`t_end − t_start == 7200`, centred on `peak_t`).
- [ ] **Step 2: Run TEST**, fail. **Step 3: Implement.** **Step 4: Run TEST**, pass.
- [ ] **Step 5: Commit** "Rank unusual stacks and recurring places"

### Task 8: Basemap layers (`scripts/basemap.py`)

**Files:**
- Create: `scripts/basemap.py`
- Test: `tests/test_basemap.py`

**Interfaces:**
- Produces:
  - `topo_features(path: Path, obj: str) -> list[list[list[tuple[float, float]]]]` (polygons as rings / lines as
    arcs, lon/lat), handling `transform` (quantized, delta-encoded arcs) and negative arc indices (reversed `~i`).
  - `state_lines(path) -> list[list[tuple]]`: interior state borders (arcs shared by two `states` geometries).
  - `runways(bbox, src=AERO_PATH, cache_dir=Path("analysis/runways")) -> list[list[tuple]]`: streams the
    GeoJSON sequence (strip a leading `\x1e` record separator if present), keeps `aeroway == "runway"` features with
    any vertex in bbox (Polygon outer rings drawn as lines); caches as JSON named by the rounded bbox; missing source
    → `[]` with a warning.
  - `draw(layers: list[str], bbox, transformer, extent, width, height) -> np.ndarray` (H×W×3 uint8): `land` fill
    `#080a09` with coast `#1c2420`; `states` `#1a1f1d`, 1 px; `runways` `#6a6a6a`, 2 px at ≥ 2 px per 100 m else 1 px.
    Use PIL `ImageDraw` in projected pixel coordinates (y flipped). Land uses `land-50m` when the bbox is narrower
    than 20° of longitude, else `land-110m`.
  - The renderers composite trails over the basemap with `np.maximum(base, trails)` (trails are light on black, so
    this keeps them additive-looking and leaves black areas showing the map).
- [ ] **Step 1: Tests:** `test_topo_quantized_delta` (hand-written 2-arc topology with `transform` scale 0.5 and a
  reversed arc → exact expected coordinates); `test_real_land_has_britain` (skip if absent: a ring contains
  (-1.5, 52.5)); `test_state_lines_interior_only` (NY–PA border present, Atlantic coast arcs absent: no arc vertex
  east of -66.9 in Maine); `test_runways_jfk` (skip if absent: bbox around JFK → ≥ 4 runways; second call reads the
  cache file); `test_draw_ocean_bbox` (bbox in mid-Atlantic, all layers → all-black image, no error);
  `test_draw_missing_runway_file` (→ no exception, warning).
- [ ] **Step 2: Run TEST**, fail. **Step 3: Implement.** **Step 4: Run TEST**, pass.
- [ ] **Step 5: Commit** "Add basemap layers"

### Task 9: Zoomed renders

**Files:**
- Modify: `scripts/render_still.py`, `scripts/render_movie.py`
- Test: `tests/test_render_bbox.py`

**Interfaces:**
- Consumes: `flightgeo.bbox_view`, `parse_bbox`, `metres_per_pixel`; `basemap.draw`; `airports.tz_near`.
- Produces: `--bbox W,S,E,N` (mutually exclusive with `--view`), `--basemap land,states,runways`, `--t100-db`,
  `--aero` flags in both renderers. With `--bbox`, tz = `--tz` or `tz_near(centre)` (also used for `--day`).
  Movie exposure with `--bbox`: `opts.exposure * metres_per_pixel(VIEWS["us"], 960) / metres_per_pixel(view, width)`;
  `--view` keeps `opts.exposure * width / 960`. Still and movie add `--basemap` only when given.
- Produces: `render_still.render(..., basemap: list[str] | None = None, spans: pd.DataFrame | None = None)`; `spans`
  has columns `icao, t0, t1` and keeps only points of that aircraft inside a span (used for the places map; keyed on
  `icao` and time because `leg_id` offsets differ between the holds table and the renderer).
- [ ] **Step 1: Tests:** `test_view_goldens_still_pass` (re-run Task 1 goldens); `test_bbox_still_shows_hold`
  (fixture racetrack at JFK, bbox ±0.5° → bright pixels near image centre, none at corners);
  `test_bbox_movie_exposure_matches_us` (same racetrack, frame mean brightness of the hold's pixels at bbox ±0.5°
  and at `--view us` scaled up are within a factor 3 — i.e. the zoomed frame is not near-black);
  `test_bbox_tz_los_angeles` (bbox at LAX, clock label tz is PST); `test_basemap_under_trails` (pixel on a runway
  with no trail equals runway grey; pixel on a trail ≥ trail value); `test_spans_filter` (fixture with a racetrack
  and a straight leg, spans covering only the racetrack → no lit pixels along the straight leg).
- [ ] **Step 2: Run TEST**, fail. **Step 3: Implement.** **Step 4: Run TEST**, pass.
- [ ] **Step 5: Look at one real render:** `uv run scripts/render_still.py parquet/2026-11-12-us parquet/2026-11-13-us -o renders/test-nyc.png --bbox=-75.2,39.8,-72.4,41.6 --start 2026-11-12T22:00 --end 2026-11-13T02:00 --basemap land,states,runways --width 1600`
  and check (Read the PNG) that runways, coast and loops are visible and the map stays quieter than the trails.
- [ ] **Step 6: Commit** "Render zoomed boxes over a basemap"

### Task 10: Report, data run, docs

**Files:**
- Create: `scripts/report.py`
- Modify: `CLAUDE.md`
- Test: `tests/test_report.py`

**Interfaces:**
- Consumes: `analysis/events.csv`, `places.csv`, `holds.parquet`; renderers' `render`/`frames` functions (call in
  process, not via subprocess, so data loads once per candidate).
- Produces: `report.py --analysis analysis --parquet parquet -o renders/report [--movies 5]` writing
  `index.html`, `events/<region>-<n>.png` (1600 px), `events/<region>-<n>.mp4` for the top `--movies` per region
  (960 px), `places/<region>.png` (hold segments only: the holds' time spans of their legs, `--view` of the region,
  basemap `land` plus `states` for US). Each candidate render loads only the Parquet dirs whose UTC days overlap its
  window. Existing output files are skipped unless `--force`. HTML: plain, dark background, sections "US events",
  "Europe events", "Places"; each event shows area name, local day and peak time (in its tz), "peak N aircraft
  (usual M)", other days above usual, altitude range, image (and `<video controls>` when present); places table:
  top 30 per region by days with holds.
- [ ] **Step 1: Test** `test_report_html` with a 2-event, 2-place fixture analysis folder and a fixture Parquet:
  `index.html` contains both area names, "peak 6 aircraft (usual 1)", `<img src="events/us-1.png">`, and a second
  run without `--force` does not rewrite the PNG (mtime unchanged).
- [ ] **Step 2: Run TEST**, fail. **Step 3: Implement.** **Step 4: Run TEST**, pass.
- [ ] **Step 5: Data run** (long; run in background, check progress):
  1. `for d in 12 13 14 15; do uv run scripts/traces_to_parquet.py data/2026-11-$d -o parquet/2026-11-$d-europe --region europe; done`
  2. `uv run scripts/traces_to_parquet.py --stream-new --region us --region europe` (expect 16–20 Nov, ~16 GB
     streamed; check `df -h` first: stop if under 30 GB free).
  3. `uv run scripts/find_loops.py parquet/*-us parquet/*-europe -o analysis/holds.parquet`
  4. `uv run scripts/rank_holds.py analysis/holds.parquet --days 2026-11-12..2026-11-20 -o analysis/`
  5. `uv run scripts/report.py`
- [ ] **Step 6: Check against the spec:** NYC 12 Nov at or near the top of US events; four separate Heathrow
  places (near 51.72,-0.55 Bovingdon; 51.33,0.03 Biggin; 51.65,0.15 Lambourne; 51.30,-0.45 Ockham) in Europe
  places; no area twice in an events list; look at the top 5 stills per region (Read the PNGs) for stacked loops.
  Record any threshold changes made.
- [ ] **Step 7: Update CLAUDE.md** (new scripts, pipeline, test command, data sources, `analysis/`), commit
  "Add holding-pattern report" (no data or renders committed).

### Task 11: Highlight holds; shorter tails; zoomed exposure (spec addendum)

**Files:** Modify `scripts/render_still.py`, `scripts/render_movie.py`, `scripts/flightgeo.py`, `scripts/report.py`;
Test: `tests/test_highlight.py`

**Interfaces:**
- `render_still.render(..., holds: pd.DataFrame | None = None)`; `render_movie.frames(..., holds=None)`; columns
  `icao, t0, t1`. Points of an aircraft inside one of its holds are drawn with the `"amber"` palette; all other points
  with the chosen palette scaled by `BASE_DIM = 0.6`; combined with `np.maximum`. `holds=None` → identical output
  (goldens).
- `hold_mask(icao: np.ndarray, t: np.ndarray, holds) -> np.ndarray[bool]` in `flightgeo.py` (pure numpy/pandas).
- CLI `--holds PATH` (Parquet with `icao, t0, t1`) on both renderers.
- `flightgeo.exposure_scale(view, width, True)` = `sqrt(metres_per_pixel(us, 960) / metres_per_pixel(view, width))`.
- `report.py`: event stills and movies pass the area's holds; movies `trail_min=5`.

- [ ] Tests: `test_hold_mask` (points inside/outside spans, other aircraft never masked); `test_still_holds_amber`
  (racetrack aircraft held → its pixels have R > B; straight leg pixels B ≥ R); `test_movie_holds_amber` (same for a
  frame); `test_no_holds_unchanged` (goldens still pass); `test_bbox_exposure_sqrt` (±0.5° box at 960 px: scale equals
  the square root of the ground-resolution ratio).
- [ ] Run, fail; implement; run, pass; look at the NYC peak frame and still; commit.

### Task 12: Through to landing; attribution by landing; 16:9 frames (spec addendum 2)

**Interfaces:**
- `find_loops`: holds gain `land_t, land_lat, land_lon, land_alt` (last point of the leg) and `land_cut` (leg ends
  within 120 s of the end of its UTC day).
- `airports.landing_code(lat, lon, alt, airports, t100_db, max_km=10, max_alt=2000) -> str | None` (major airports
  first, then every openflights airport).
- `rank_holds.places`: adds holds `land_code, land_area`; place `area` = majority `land_area`, else nearest major.
- `rank_holds.events`: `t_start = peak − 3600`; `t_end = min(max(peak + 3600, last land_t of holders), peak + 10800)`
  (cap if any holder's landing is cut); bbox includes holders' landings and is 16:9 in km; new columns
  `landings` ("PHL 7 · EWR 5"), `diverted` ("BWI 4 · IAD 3").
- `flightgeo.bbox_view(bbox, aspect=None)`, `flightgeo.extent_for(view, transformer)` (extent widened to `aspect`);
  renderers use `extent_for`; `--aspect 16:9|4:3` on both CLIs.
- `flightgeo.span_mask(icao, t, starts, ends)`; renderers draw `t1 < t ≤ land_t` in a `"gold"` palette when the holds
  table has `land_t`.
- `report.py`: passes `land_t`, aspect 16/9; event text shows landings and diversions.

- [ ] Tests (fail first): landing recorded and `land_cut`; `landing_code` near JFK / too high / too far; place
  attributed to ORD area though nearest major is GRR; window runs to last landing and caps; bbox 16:9 and covers
  landings; `extent_for` gives exact 16:9 frames (960 → 540); after-hold pixels gold, holding pixels amber.
- [ ] Implement, pass, rerun detection + ranking + report on US data, look at us-2 and us-3; commit.

### Task 13: Themes, altitude colour, top-100 runways, labels, 250 km boxes (spec addendum 3)

**Interfaces:**
- `scripts/style.py` (new, numpy only): `THEMES = {"light": {...}, "dark": {...}}` (bg, ink, muted, line as RGB);
  `alt_colours(alt_ft: np.ndarray, scale: "fr24" | "orange_blue") -> np.ndarray[N,3] uint8`; `FONT` = repo
  `fonts/B612Mono-Regular.ttf` (copied with its OFL licence).
- `render_still.render(..., theme=None, airports=None, labels=None)` and `render_movie.frames(...)` same: with a
  theme, composite `bg → basemap lines → grey traffic (alpha from density) → holders by altitude (alpha from density)
  → labels → legend`; without, unchanged (goldens).
- `basemap.draw(..., theme=None, airports=None)`: themed colours, no land fill, runways only near `airports`.
- `basemap.draw_labels(img, labels, transformer, extent, theme, size)`: right of each point, tries four offsets,
  skips if all collide; halo via PIL stroke.
- `rank_holds._bbox(..., min_width_km=250)`.
- `report.py`: stills light, movies dark; airports = top 100 of the region; labels = those + holders' landing airports.

- [ ] Tests first: scales (FR24 1,000 ft yellowish, 12,000 ft green-cyan, 38,000 ft purple; orange_blue low orange,
  high blue); light still has white background, grey neutral traffic darker than bg, holder pixels match the scale;
  dark movie background `#09090b`; runways away from listed airports not drawn; labels drawn and non-overlapping;
  min box width 250 km; goldens unchanged.
- [ ] Implement, pass, rebuild the report, look at a still and a movie frame; commit.
