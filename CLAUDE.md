# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A reimplementation of Aaron Koblin's "Flight Patterns" visualisation, built daily from adsb.lol `globe_history` trace data. There is no package, build step, linter or test suite: just three standalone scripts in `scripts/`, each declaring its own dependencies inline (PEP 723 `# /// script` header) and run with `uv run`. Rendering movies also needs `ffmpeg` on PATH.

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
```

`data/`, `parquet/`, `renders/` and `inspiration/` (reference video/screenshot of Koblin's original) are gitignored. For a quick movie test, use a short `--start/--end` window and `--width 960`. Each script's docstring has more usage examples; `--help` lists all options.

## Key concepts that span scripts

- **Legs.** `traces_to_parquet.py` splits each aircraft's trace into continuous legs: a new leg starts on readsb's new-leg flag, a gap over `--max-gap`, an antimeridian crossing, landing (ground points dropped unless `--keep-ground`), or leaving/re-entering the region bbox. Points implying speeds over `--max-speed` are dropped as glitches. Renderers draw each leg as a separate polyline by inserting NaN breaks between legs before calling datashader's `canvas.line`.
- **`leg_id` is only unique within one converter output** (`shard_index << 32 | counter`). When renderers load several Parquet folders, they add `i << 44` per folder to keep IDs apart. Preserve this if touching loading code.
- **Days are UTC files, but renders use local days.** adsb.lol files cover a UTC day, so one local day (`--day`, starting at `--day-start`, default 03:00 local) spans two Parquet folders; pass both. The window is computed from local wall-clock time so it survives DST. Passing several folders without `--day/--start/--end` renders their whole span (the scripts warn). `--start/--end` are UTC.
- **Views vs regions.** The converter's `REGIONS` are generous clipping boxes; the renderers' `VIEWS` are tighter framing boxes, each with an equal-area projection and a default time zone (`us` → EPSG:5070 / America/New_York, `europe` → EPSG:3035, `world` → EPSG:8857). The view's bbox is projected (densified edges) to get the canvas extent and aspect ratio.
- **Category filter.** Renderers default to ADS-B categories A3–A5 (airliners); `--categories all` disables it.
- **Duplicated helpers.** Because each script is self-contained, `VIEWS`, `parse_time`, `local_day_window` and `view_extent` are copied between `render_still.py` and `render_movie.py`. Change both together.

## Renderer specifics

- `render_still.py`: counts lines per pixel (`ds.count()`) and shades with datashader's `tf.shade` (`--how log|eq_hist|cbrt|linear`).
- `render_movie.py`: data is sorted globally by time so each frame's trail window (`--trail` minutes) is a contiguous `searchsorted` slice, then regrouped by leg. Points are weighted by age (`--fade` exponent) and summed; brightness uses a fixed exponential tone map (`1 - exp(-v * exposure)`), identical across frames so busy and quiet hours are comparable. Exposure is scaled by `width / 960` so a given `--exposure` looks the same at any resolution. Raw RGB frames are piped to an `ffmpeg` subprocess (libx264).
- The movie's plane counter counts distinct aircraft (`icao`) reporting in the previous 90 s, not legs alive at the frame instant, because legs all end and restart at UTC day-file boundaries.
