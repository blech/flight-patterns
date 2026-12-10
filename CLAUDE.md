# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A reimplementation of Aaron Koblin's "Flight Patterns" visualisation, built daily from adsb.lol `globe_history` trace data, plus an analysis that finds holding patterns and renders the unusual stacks. No package or build step: standalone scripts in `scripts/`, each declaring its own dependencies inline (PEP 723 `# /// script` header) and run with `uv run`. Shared modules in `scripts/` (`flightgeo.py`, `basemap.py`, `airports.py`, `style.py`, `runway_dirs.py`, `pages.py`) have no header; scripts import them because `uv run scripts/x.py` puts `scripts/` on `sys.path`, so a script that imports one must list that module's dependencies in its own header. Rendering movies needs `ffmpeg` on PATH.

## Tests

Streaming checks every byte against the release size (a failed middle part otherwise looks like a clean end of archive). `tests/run.sh` runs the pytest suite with the scripts' dependencies (`tests/run.sh -k name` for one test). `tests/fixtures.py` builds synthetic Parquet (racetrack holds, straight legs). `tests/golden/*.npy` pin the existing `--view` render output: a change that alters them changes every preset render, so only regenerate them (delete and re-run) on purpose. Tests that need `../t100` or `../airportcity` data skip when it is absent.

## Pipeline

```
data/<date>/traces/xx/trace_full_*.json   (adsb.lol release, extracted from the split .tar.aa/.tar.ab parts)
   │  uv run scripts/traces_to_parquet.py data/2026-11-12 -o parquet/2026-11-12-us --region us
   ▼
parquet/<date>-<region>/part-xx.parquet   (one points table, one row per position)
   │  uv run scripts/render_still.py parquet/2026-11-12-us parquet/2026-11-13-us -o renders/x.png --day 2026-11-12
   │  uv run scripts/render_movie.py parquet/2026-11-12-us parquet/2026-11-13-us -o renders/x.mp4 --day 2026-11-12
   ▼
renders/*.png, *.mp4

Holding patterns:
parquet/*-us …
   │  uv run scripts/find_loops.py parquet/2026-11-1[2345]-us -o analysis/holds.parquet
   ▼
analysis/holds.parquet                    (one row per hold, all aircraft categories)
   │  uv run scripts/rank_holds.py analysis/holds.parquet --days 2026-11-12..2026-11-15 -o analysis/
   ▼
analysis/places.csv, events.csv, …        (airliners only by default)
   │  uv run scripts/report.py
   ▼
renders/report/index.html
```

`data/`, `parquet/`, `renders/`, `analysis/` and `inspiration/` (reference video/screenshot of Koblin's original) are gitignored. For a quick movie test, use a short `--start/--end` window and `--width 960`. Each script's docstring has more usage examples; `--help` lists all options. Design and plan for the holding-pattern work: `docs/superpowers/specs/2026-11-21-holding-patterns-design.md`, `docs/superpowers/plans/2026-11-21-holding-patterns.md`.

## Key concepts that span scripts

- **Legs.** `traces_to_parquet.py` splits each aircraft's trace into continuous legs: a new leg starts on readsb's new-leg flag, a gap over `--max-gap`, an antimeridian crossing, landing (ground points dropped unless `--keep-ground`), or leaving/re-entering the region bbox. Points implying speeds over `--max-speed` are dropped as glitches. Renderers draw each leg as a separate polyline by inserting NaN breaks between legs before calling datashader's `canvas.line`.
- **`leg_id` is only unique within one converter output** (`shard_index << 32 | counter`). When renderers or `find_loops.py` load several Parquet folders, they add `i << 44` per folder to keep IDs apart, so a `leg_id` in `holds.parquet` does not match a renderer's; join holds to points by `icao` and time instead (`render_still.render(spans=…)` does).
- **Days are UTC files, but renders and rankings use local days.** adsb.lol files cover a UTC day, so one local day (`--day`, starting at `--day-start`, default 03:00 local) spans two Parquet folders; pass both. The window is computed from local wall-clock time so it survives DST. Passing several folders without `--day/--start/--end` renders their whole span (the scripts warn). `--start/--end` are UTC. Legs, and so holds, are cut at 00:00 UTC; holds are not joined across it.
- **Views, boxes and regions.** The converter's `REGIONS` are generous clipping boxes; `flightgeo.VIEWS` are tighter framing boxes, each with an equal-area projection and a default time zone (`us` → EPSG:5070 / America/New_York, `europe` → EPSG:3035, `world` → EPSG:8857). `--bbox=W,S,E,N` frames any box in a LAEA projection centred on it, loads only nearby points, and takes its time zone from the nearest airport (`airports.tz_near`). Write `--bbox=` with `=` because US longitudes start with `-`.
- **Category filter.** Renderers and `rank_holds.py` default to ADS-B categories A3–A5 (airliners); `--categories all` disables it. `find_loops.py` keeps every category.
- **Exposure.** The movie scales `--exposure` by `width / 960` for preset views and by ground metres per pixel relative to the `us` view at 960 px for `--bbox` (`flightgeo.exposure_scale`), so zoomed movies aren't dark.

## Holding-pattern analysis

- `find_loops.py`: per leg, unwraps heading (`track`, else bearing between points) and finds spans that turn ≥ 360° within 10 min, inside a 1–15 km radius, changing altitude by no more than 3,000 ft (departure and approach spirals are rejected). A gap over 60 s breaks the turn. Consecutive loops at one place merge into a hold. A cheap whole-table prefilter (absolute turning within the window) skips most legs.
- `find_loops.py` also records where each hold's leg ends (`land_t/lat/lon/alt`); `land_cut` marks legs that end at 00:00 UTC (cut by the day file, landing unknown).
- `rank_holds.py`: places = holds clustered by centre (leader clustering, 10 km, so a busy area doesn't chain into one place). A place belongs to the area of the airport most of its aircraft **land** at (`airports.landing_code`: nearest airport within 10 km of the leg end, no more than 2,000 ft above its field elevation (openflights `altitude`, so Denver and Aspen landings count); O'Hare's holds sit over Michigan, nearer Grand Rapids); with no known landings, the nearest major airport. Events are scored per **airport area**, not per place: the most distinct aircraft holding anywhere in the area at once (each aircraft's holds merged if ≤ 5 min apart), per local day; usual = median over the `--days` span (days with none count as 0); score = peak − usual; each area appears once, on its best day. Landings farther than 250 km from a place (`ATTACH_KM`) don't decide its area, so cruise-level loops aren't credited to a far-off destination. The window runs from 1 h before the peak until every aircraft holding in the first 2 h has landed (cap: peak + 3 h, or the cap outright if a landing was cut at midnight); the box covers the holds, the area's airport and those landings, at least 250 km wide (`MIN_WIDTH_KM`), at 16:9. `landings`/`diverted` list where holders landed inside and outside the area.
- `airports.py`: major airports (top 100 per region by passengers) and areas come from the sibling T-100 project: `../t100/t100.db` (`airport_dir_year` 2025, BTS city markets in `airport_market`, so JFK/LGA/EWR are one "New York, NY" area; `openflights_airports` for coordinates and Olson `tz`) and `../t100/t_avia.db` (`pair_year` 2024 passengers, reporting airports only; European areas are airports within 60 km). IST and BER are missing from openflights and fall back to `airport_info` coordinates.
- `basemap.py`: land/coast from Natural Earth TopoJSON in `../t100/static/globe/vendor/` (50m for boxes under 20° wide, else 110m), US state borders (arcs shared by two states) from `states-10m.json`, runways from `../airportcity/build/aero.geojsonseq` (scanned per box, cached in `analysis/runways/`). Composited under trails with `np.maximum`.
- **Pages.** Both reports' HTML comes from Jinja templates in `scripts/templates/` (`holding.html.j2`, `runway.html.j2`) via `pages.render` (autoescaped, strict undefined); CSS and the runway page's script are separate files there, included inline so each page is one file. Python builds plain dicts of display strings (`report.event_view`, `runway_report.event`); the templates only lay them out.
- `report.py`: renders event stills (1600×900) and movies for the top `--movies` (960×540, 5-minute tails), a map per region of hold spans only, and `renders/report/index.html`; existing renders are reused unless `--force`.
- **Themes (`--theme light|dark`, `style.py`).** The t100.husk.org look: theme background, grey traffic as alpha from line density (`style.density_alpha` / `style.over` compositing instead of datashader shading), aircraft that hold coloured by altitude from hold to landing (`style.alt_colours`: `fr24` re-spread for stack heights on dark, `orange_blue` on light), coastline and state lines with no land fill, runways only near the region's top airports (`--top-airports`, default 100, via `airports.airports_for_view`), IATA labels in B612 Mono (`fonts/`, OFL) placed without overlaps with a background-coloured halo (`basemap.draw_labels`), and an altitude legend. The report renders stills light and movies dark; its file names include `report.LOOK`, so bump it when the look changes. Without `--theme` the classic Koblin-style output (below) is unchanged and pinned by the goldens.
- **Highlighting (classic look).** `--holds TABLE` on either renderer (or `holds=` in code) draws an aircraft in amber while inside one of its holds and in gold from the hold to `land_t`, other traffic dimmed (`BASE_DIM`). The still's highlight palettes (`HIGHLIGHT`) start at mid-brightness because log shading puts a once-crossed pixel at the first colour. `--aspect 16:9` (with `--bbox`) widens the frame to an exact shape (`flightgeo.extent_for`).

## Runway switches

`uv run scripts/runway_flow.py parquet/2026-11-*-us --region us -o analysis/runway/` then `uv run scripts/runway_report.py` (→ `renders/runway/index.html`). Design: `docs/superpowers/specs/2026-12-08-runway-flow-design.md`.

- `runway_dirs.py`: runway directions per airport from OSM `aeroway=runway` features (`ref` + geometry) in `../airportcity/build/aero.geojsonseq`, read once per process, cached per airport in `analysis/runway/dirs/`. Numbers within 10° are one direction (`MERGE_DEG`): renumbered parallels such as ATL's 08/09/10 become `08+09+10`.
- `runway_flow.py`: a movement is a leg's points within the farthest runway end + 3 km and below field elevation + 1,500 ft; descending = arrival, climbing = departure, matched to a direction within 25°. **Flow is decided by arrivals only** (departures vary within a pattern: SFO departs 28 at night). 15-minute bins labelled by a ≥ 75% direction; a run of one label for ≥ 1 h and ≥ 8 arrivals is an episode; consecutive episodes with different directions are a switch. Windows: 1 h each side of the changeover, stretched to 20 movements, at most 3 h. Not every switch is a wind reversal (Schiphol reconfigures for peaks; `turn_deg` is information only); Denver flips north/south about twice a day.
- Leg ids depend on the Parquet folders and their order, so `runway_flow.py` writes `sources-<region>.json` and `runway_report.py` reloads exactly those folders to colour legs by `movements-<region>.parquet`.
- Stills show runways and labels but no coastline: Natural Earth 1:50m is too coarse at 80 km. `player_url` in `switches-<region>.csv` links to the browser player (`?data=` export, `?t=` clock time, `#zoom/x/y` in km in the region view's projection) 15 min before the changeover; `?t=` and `?data=` follow the export's zone and 03:00 day start, not the airport's. The page goes airports → an airport's switches → one switch (hash `#SFO/2026-11-12T23:09`), and greys out links to exports missing from the player's `data/index.json` (`--site`, `--no-check`).
- `runway_clusters.py` compares airports' switches and episodes (from a `runway_flow.py --airports …` run) within hand-picked clusters (`--cluster SFO,OAK,SJC`): for each pair, switches matched within 1/2/3 h against B shifted by random offsets of at least 8 h, the median lag, and the share of quarter-hours in each combination of directions (`pairs-`/`joint-<region>.csv`). `--near KM` instead tests every pair within KM and joins pairs that beat chance both ways into clusters (`near-<region>.csv`); it misses pairs coupled by direction but not by switch timing (CDG/ORY: CDG west always means ORY 25, but ORY's east flow alternates 02 and 07), which the joint table shows. It also draws timeline strips coloured by the quadrant arrivals land toward (`strips-<region>.png`, matplotlib, `--zoom` for a week). SFO's southeast flow (19) only happens while OAK lands on 12, and OAK often changes first; SJC changes independently. Europe (top 100, 120 km): LHR/LGW/STN/LTN and EDI/GLA found; DUS/EIN and GVA/LYS agree on direction but 100 km apart that may be shared wind, not coordination.

## Renderer specifics

- `render_still.py`: `render()` counts lines per pixel (`ds.count()`) and shades with datashader's `tf.shade` (`--how log|eq_hist|cbrt|linear`).
- `render_movie.py`: `frames()` sorts data globally by time so each frame's trail window (`--trail` minutes) is a contiguous `searchsorted` slice, then regroups by leg. Points are weighted by age (`--fade` exponent) and summed; brightness uses a fixed exponential tone map (`1 - exp(-v * exposure)`), identical across frames so busy and quiet hours are comparable. `write_movie()` pipes raw RGB frames to an `ffmpeg` subprocess (libx264).
- The movie's plane counter counts distinct aircraft (`icao`) reporting in the previous 90 s, not legs alive at the frame instant, because legs all end and restart at UTC day-file boundaries.
