# Runway flow switches Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Detect runway-direction switches at the top 10 airports per region and render before/after stills.

**Architecture:** A shared module derives runway directions from OSM; `runway_flow.py` classifies movements, finds
arrival-direction episodes and switches, and writes a CSV; `runway_report.py` renders the stills and an HTML page.

**Tech Stack:** Python 3.13 PEP 723 scripts (numpy, pandas, pyarrow, pyproj, datashader, Pillow), pytest.

**Spec:** `docs/superpowers/specs/2026-12-08-runway-flow-design.md`

## Global Constraints

- PEP 723 header on each new script; `runway_dirs.py` has none (shared module).
- Airliners only (A3–A5) by default.
- New outputs only under `analysis/runway/` and `renders/runway/` (the folders are shared with other worktrees).

## Review Focus

- An airport with no OSM runways near it (or a missing aero file): skip with a warning, not a crash.
- Hours with no data at all (a missing day file) inside a changeover: the switch must not be reported as clean.
- A runway `ref` that isn't two numbers ("H1", "09/27/xx"): ignored.
- A day boundary at 00:00 UTC splitting legs: legs are classified per part; both halves are near-identical, fine.
- Airports close together (JFK/LGA, ORD/MDW): radius keeps them apart.

---

### Task 1: Runway directions

**Files:** Create `scripts/runway_dirs.py`; Test `tests/test_runway.py`

**Interfaces:** Produces `directions(lat, lon, src=AERO_PATH, cache_dir=CACHE, radius_km=5.0) -> dict[str, float]`
(name → true heading, degrees), `reach_km(lat, lon, ...) -> float` (farthest runway end), and
`nearest(track_deg, dirs, tol=25.0) -> str | None`.

- [ ] Test: a fake geojsonseq with `10L/28R` and `10R/28L` lines at ~118°/298° and an `01/19` polygon gives
  {"10", "28", "01", "19"} with headings within 1° of the geometry; ref "H1" is ignored; `nearest(300, d) == "28"`,
  `nearest(70, d) is None`.
- [ ] Implement; run; commit.

### Task 2: Movements, episodes, switches, windows, player view

**Files:** Create `scripts/runway_flow.py`; Test `tests/test_runway.py`

**Interfaces:** `classify(df, lat, lon, elev, dirs, radius_km) -> DataFrame[t, kind, dir, icao, leg]`;
`episodes(t, dirs, bin_s=900, share=0.75, min_s=3600, min_n=8) -> list[dict(dir, t0, t1, n)]`;
`switches(movs, eps) -> list[dict]` with changeover and windows; `pattern(movs, t0, t1) -> str`;
`player_view(lat, lon, region, box_km=80) -> str`.

- [ ] Tests: synthetic legs (descending on 284°, climbing on 28°) classify as arr 28 / dep 01; a leg 20 km out is
  dropped. Arrivals 28 for 3 h, a mixed 30 min, 19 for 3 h → one switch 28→19 with the changeover at the mixed
  span; a single stray 19 arrival inside the 28 run → no switch. Windows stretch at low traffic and stop at 3 h.
  Player view x/y inverse-projects to the airport.
- [ ] Implement with CLI (`parquet dirs… --region us --top 10 -o analysis/runway/`); run on SFO and check the four
  spike switches; commit.

### Task 3: Report

**Files:** Create `scripts/runway_report.py`; Test `tests/test_runway.py`

- [ ] Test: rendering a synthetic arrivals/departures window gives orange and blue pixels on white.
- [ ] Implement stills + page; run on the real switches; look at the results; update CLAUDE.md; commit.
