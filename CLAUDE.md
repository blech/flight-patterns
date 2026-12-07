# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A reimplementation of Aaron Koblin's "Flight Patterns" visualisation, built daily from adsb.lol `globe_history` trace data, plus an analysis that finds holding patterns and renders the unusual stacks. No package or build step: standalone scripts in `scripts/`, each declaring its own dependencies inline (PEP 723 `# /// script` header) and run with `uv run`. Shared modules in `scripts/` (`flightgeo.py`, `basemap.py`, `airports.py`) have no header; scripts import them because `uv run scripts/x.py` puts `scripts/` on `sys.path`, so a script that imports one must list that module's dependencies in its own header. Rendering movies needs `ffmpeg` on PATH.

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

Flights (routes):
parquet/*-us …   (consecutive days, so legs cut at midnight join)
   │  uv run scripts/flights.py parquet/2026-11-*-us -o analysis/flights.parquet
   ▼
analysis/flights.parquet, flights_legs.parquet
   │  uv run scripts/render_still.py parquet/2026-11-1[23]-us -o renders/x.png --day 2026-11-12 \
   │      --flights analysis/flights.parquet --route JFK-SFO     (or --from / --into ATL / --airline JBU / --type A388)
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
- `report.py`: renders event stills (1600×900) and movies for the top `--movies` (960×540, 5-minute tails), a map per region of hold spans only, and `renders/report/index.html`; existing renders are reused unless `--force`.
- **Themes (`--theme light|dark`, `style.py`).** The t100.husk.org look: theme background, grey traffic as alpha from line density (`style.density_alpha` / `style.over` compositing instead of datashader shading), aircraft that hold coloured by altitude from hold to landing (`style.alt_colours`: `fr24` re-spread for stack heights on dark, `orange_blue` on light), coastline and state lines with no land fill, runways only near the region's top airports (`--top-airports`, default 100, via `airports.airports_for_view`), IATA labels in B612 Mono (`fonts/`, OFL) placed without overlaps with a background-coloured halo (`basemap.draw_labels`), and an altitude legend. The report renders stills light and movies dark; its file names include `report.LOOK`, so bump it when the look changes. Without `--theme` the classic Koblin-style output (below) is unchanged and pinned by the goldens.
- **Highlighting (classic look).** `--holds TABLE` on either renderer (or `holds=` in code) draws an aircraft in amber while inside one of its holds and in gold from the hold to `land_t`, other traffic dimmed (`BASE_DIM`). The still's highlight palettes (`HIGHLIGHT`) start at mid-brightness because log shading puts a once-crossed pixel at the first colour. `--aspect 16:9` (with `--bbox`) widens the frame to an exact shape (`flightgeo.extent_for`).

## Flights

- `flights.py` classifies each end of each leg: `airport` (within 10 km and no more than 2,000 ft above the field, majors first, then any openflights airport), `cut` (00:00 UTC), `edge` (within 50 km of the region box), `low`, or `air` (coverage gap). It joins consecutive legs of one aircraft into a flight unless an `airport` end is between them, the callsign changes, the gap is over 2 h, or the implied speed is over 1,100 km/h (or under 150 km/h for gaps over 30 min: an unseen landing). `--naive` skips joining. It prints a summary for airliners, including the share of US routes with 2025 T-100 service (Canadian and Mexican domestic routes fail that check because T-100 doesn't cover them). For 10 US days: both ends known for 72% of airliner flights (41% naive, before the elevation fix).
- `flights_legs.parquet` maps (`source` folder name, converter `leg_id`) to `flight_id`, so it joins to points without the per-folder `i << 44` offsets. `airline` is the callsign's ICAO prefix: the operating carrier (SkyWest is SKW whoever it flies for). `type` and `reg` come from readsb's aircraft database.
- `render_still.py --flights TABLE` with `--route A-B` (both directions), `--from`, `--into`, `--airline`, `--type` (ICAO type designator such as B738; each a comma list; `flights.select_flights`) highlights the chosen flights in amber through the `--holds` path.

## Browser player (`web/`)

- `export_web.py` writes one local day to `web/data/<name>/` (gitignored) and refreshes `web/data/index.json`: positions projected into the view and quantised to uint16 over the extent widened by 25%, each leg thinned with Douglas-Peucker (`simplify`, all legs at once in numpy rounds; 250 m default: one US day goes from 22M points to ~0.9M vertices, 6.5 MB gzipped), hourly `chunk-NN.bin.gz` (layout in the docstring), `flights.json` (dictionary-coded origin/dest/airline/type, from `--flights`) and the plane counter. A segment belongs to the chunk of its later vertex (the earlier one is copied in), so the player draws chunks overlapping `[T − trail, T + max_seg_s]`.
- `web/app.js` (no build step; serve `web/` with `python3 web/serve.py`, which sends `Cache-Control: no-store` so edits show on reload and listens on IPv4 and IPv6; plain `http.server` lets the browser keep a stale `app.js`): WebGL2 line strips with primitive restart, additive into an RGBA16F target (R other traffic, G selected), then render_movie.py's `1 − exp(−v·exposure)` tone map and palettes; exposure scales with the view's pixel width / 960 and √zoom. Filters (route/from/into/airline/type, same rules as `flights.select_flights`) build a per-flight R8UI lookup texture, so they never touch vertex data; they are mirrored in the URL query. Needs `EXT_color_buffer_float`. Colour chooser: single colour (Koblin palette, selection in amber) or altitude (`?colour=altitude`): B accumulates weight × altitude in thousands of feet (half-float range), and each pixel takes Flightradar24's trail colour (`FR24` in app.js, from their support article's table, interpolated between bands) for the weighted mean altitude; with a filter only the selection is coloured and the rest is dimmed (`BASE_DIM`).
- Basemap: the first export of a view also writes `web/data/basemap-<view>.json.gz`, shared by every day (`--basemap-only` rewrites it): Natural Earth 50m coastline and US state lines (cut to the quantisation box, thinned at 100 m), runways within 6 km of the top `--airports` (50) airports by passengers or, in the US, by freight (`basemap_airports`, so cargo hubs such as MEM, SDF and CVG count; `airports.major_airports(by="freight")`), and those airports' IATA codes with a rank. The player draws coast and states over the tone-mapped trails with `MAX` blending (as `basemap.py`'s `np.maximum`), runways fading in around `RUNWAY_ZOOM`, and labels on a 2D canvas in B612 Mono (`web/fonts` is a symlink to `fonts/`) from `LABEL_ZOOM`, placed busiest first like `basemap.draw_labels`. The Map checkbox (`?map=0`) hides all of it.
- Page: `index.html` (title bar with About and Hide; playback bar with region and date menus built from `data/index.json` names `<date>-<region>`; Filters and Display panels), `about.html` (what it shows, how routes are inferred, controls, data credits and the ODbL notice: keep it in step with the method), `favicon.svg`. `H` hides the controls (a tap on the map shows them on touch screens); while playing they fade after `IDLE_MS` without input, except while typing in a filter. Two-finger pinch zooms. `?` (or the ? button) opens the shortcuts `<dialog>`; `F` and `D` toggle the panels. Choices are in the query (`writeQuery` keeps the hash); the view is in the hash as `#zoom/x/y` (centre in km in the region's projection, left off when zoomed right out), read from the link on the first load; another date of the same region keeps the view, a new region resets it. The time slider is styled (`--p` is the played fraction). `fetchGz` gunzips only if the gzip signature is still there, so a host that serves the `.gz` chunks with `Content-Encoding: gzip` works too.
- Updating: `scripts/update_web.py` streams new days (`traces_to_parquet.py --stream-new`), exports every local day of each region that has both UTC days in `parquet/` and no `web/data/<day>-<region>/meta.json` (so the newest UTC day waits for the next), running `flights.py` first over each run of at most `--batch` (7) such days plus a day either side into `analysis/flights-<region>-<first>-to-<last>.parquet` (reused if present), and with `--deploy [prod]` ends with the deploy script. `--dry-run` prints the commands.
- Deploy: `scripts/deploy_web.sh` checks every export in `index.json` exists, copies `web/` to `build/web` (gitignored; symlinks resolved, `serve.py` left out) and runs `netlify deploy` (a draft preview by default, `--prod` for the live site, `--build` to only build). `web/_headers` sets Netlify's caching: exports for a day, `index.json` re-checked.
- Days: app.js keeps each loaded export as a day object (meta, flights, chunks, its own selection texture, since flight dictionaries differ per export) and draws every loaded day at the current time in its own clock. Continuous mode (`?continuous=1`) preloads the next date's export of the same region (`nextName`: the name with the date moved on one day, if `data/index.json` lists it) `PRELOAD_S` before the end, moves onto it at the end and drops the previous day after one trail length, so trails run across the join; at the last export it stops (play again restarts that day).

## Renderer specifics

- `render_still.py`: `render()` counts lines per pixel (`ds.count()`) and shades with datashader's `tf.shade` (`--how log|eq_hist|cbrt|linear`).
- `render_movie.py`: `frames()` sorts data globally by time so each frame's trail window (`--trail` minutes) is a contiguous `searchsorted` slice, then regroups by leg. Points are weighted by age (`--fade` exponent) and summed; brightness uses a fixed exponential tone map (`1 - exp(-v * exposure)`), identical across frames so busy and quiet hours are comparable. `write_movie()` pipes raw RGB frames to an `ffmpeg` subprocess (libx264).
- The movie's plane counter counts distinct aircraft (`icao`) reporting in the previous 90 s, not legs alive at the frame instant, because legs all end and restart at UTC day-file boundaries.
