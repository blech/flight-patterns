# Events, stage 1: detection on local data — implementation plan

> For agentic workers: use superpowers:subagent-driven-development or superpowers:executing-plans, task by task. Steps use `- [ ]`.

**Goal:** `go_arounds.py` and `events.py` find disruption events per airport area and local day from the laptop's data (US and Europe, 9 Nov–20 Dec 2026), reviewed with the user on known cases before any thresholds are fixed.

**Architecture:** two new scripts in `scripts/` with PEP 723 headers. `go_arounds.py` reads Parquet like `find_loops.py`. `events.py` reads flights tables (via `diversions.load`), calls `diversions.find`, and reads holds and go-around tables. It builds 15-minute series per area, then episodes, then events, and writes one JSON per region and span plus a printed table. No player, export or Action changes; those are stages 2 and 3, each with its own plan.

**Tech stack:** Python 3.11–3.13, numpy, pandas, pyarrow; pytest via `tests/run.sh`.

**Spec:** `docs/superpowers/specs/2026-12-21-events-design.md` (worktree `.claude/worktrees/events`, branch `worktree-events`).

## Global constraints
- Airliners only (A3–A5), airline callsign (`^[A-Z]{3}\d`). Military excluded with a small copy of the holding branch's `military.py` rule. Training = airport back to itself and not a `diversions.py` return.
- Areas are `airports.major_airports(region)` `area`/`area_name`. Event code = the busiest airport by passengers in its busiest area; a second event the same day is `SFO-2`, numbered by start time.
- Local day from 03:00 in each airport's own `tz` (Europe spans GMT, CET and EET). An event belongs to the day it starts in.
- Thresholds are module constants, all marked as starting points: `HOLD_MIN=10` minutes, `BIN_S=900`, `GAP_S=2700`, `CAP_S=6*3600`, `MERGE_KM=150`, `RELATED_KM=800`, `RELATED_S=6*3600`, `AFFECTED_MIN=3` and `AFFECTED_FACTOR=3` (per rolling hour, against usual), `DEP_SHARE=0.5`, `DEP_MIN_USUAL=8`, `RECOVER_SHARE=0.8` for an hour; go-arounds `NEAR_KM=8`, `LOW_AGL_FT=1500`, `CLIMB_FT=1000`, `DESCENT_FT=1000`, `LAND_AFTER_S=120`.
- Usual = the 14 nearest available days, earlier first on ties, later only to make up the number. Same weekday if at least 2 of them; otherwise all 14.
- Never write README.md or web/about. CLAUDE.md may be updated.

## Review focus (each gets a test in its task)
1. An event running through 00:00 UTC and 03:00 local stays one event (Task 5).
2. A busy area's ordinary holding (JFK-like steady usual) makes no event (Task 4).
3. A day with no baseline days produces no departures-based episodes and doesn't crash (Task 3).
4. Flights with unknown destination or origin are ignored for areas, without errors (Task 2).
5. European areas use their own time zone for slots (Task 3).

---

### Task 1: worktree data and field elevations
**Files:** modify `scripts/airports.py`; test `tests/test_airports.py`.
**Produces:** `airports.field_elevations(t100_db=T100_DB) -> dict[str, float]` (public wrapper of `_elevations`, cached).
- [ ] Link the worktree to the main checkout's data: `ln -s ../../../parquet parquet`, and `mkdir analysis` with symlinks to the needed `flights-*`, `history` and holds files (outputs stay in the worktree's own `analysis/`). Also link `web/data/history-*.csv.gz` if `flights.py --history-files` is needed.
- [ ] Test `test_field_elevations_has_denver`: `field_elevations()["DEN"] > 5000`. Run it and see it fail. Implement. Run `tests/run.sh -k field_elevations` and see it pass. Commit.

### Task 2: go-around detector
**Files:** create `scripts/go_arounds.py`; test `tests/test_go_arounds.py`.
**Consumes:** `airports.major_airports`, `field_elevations`.
**Produces:** `find_go_arounds(t, lat, lon, alt, fields) -> list[dict]` with `fields` an array of (code, lat, lon, elev_ft) and dicts `t, airport, min_agl_ft, lat, lon`. Also `go_arounds_in_dir(path: str, index: int, region: str) -> pd.DataFrame` with columns `icao, callsign, category, type, t, airport, min_agl_ft, lat, lon, region, source`. CLI: `uv run scripts/go_arounds.py parquet/<day>-us … -o analysis/go-arounds-<day>-<region>.parquet [-j N]`, one output per folder when given `--out-dir`.
- Rule: within `NEAR_KM` of a field, the lowest point is at most `LOW_AGL_FT` above it. Before it (within 10 min) the aircraft was at least `DESCENT_FT` higher, which excludes departures. After it, it climbs `CLIMB_FT` or more while still airborne, and the leg doesn't end within `LAND_AFTER_S` of the minimum, which excludes landings. Two separate lowest points make two go-arounds. Prefilter points below 6,000 ft before the per-leg work. Target: one US UTC day in under 3 minutes.
- [ ] Tests (synthetic rows through `tests/fixtures.write_parquet`):
  - `test_one_go_around`: descent 5,000 → 400 ft AGL near a field, then climb to 3,000 ft; gives one row with that airport.
  - `test_double_go_around` gives 2 rows.
  - `test_landing_is_not`: the leg ends at 300 ft.
  - `test_departure_is_not`: starts low and climbs.
  - `test_low_pass_far_from_field_is_not`: 30 km away.
  - `test_no_dest_or_unknown_rows_ok`: NaN altitudes are skipped without error.
- [ ] Run and see them fail. Implement. Run `tests/run.sh -k go_around` and see them pass. Commit.

### Task 3: per-flight outcomes, departures and the usual
**Files:** create `scripts/events.py` (loading, outcomes, series); test `tests/test_events.py`.
**Consumes:** `diversions.load`, `diversions.find(..., holds=...)`, `airports.major_airports`, holds tables (`icao, t0, t1`), go-around tables.
**Produces:**
- `area_map(region) -> pd.DataFrame` indexed by code, with `area, area_name, tz, lat, lon, rank`.
- `flight_outcomes(f, div, holds, gas, areas) -> pd.DataFrame`, one row per affected flight: `icao, callsign, t0, t1, origin, dest, area, origin_area, outcome` (one of `diverted`, `turned back`, `go-around`, `held`, in that priority), `first_t`, `symptoms` (list of `(t, kind, detail)`), `onward_t1` (from `next_flight`, else NaN). Holds count when they total at least `HOLD_MIN` within the flight.
- `slot_counts(f, areas) -> pd.DataFrame[day, area, slot, n_to, n_from]`: departures to and from each area per 15-minute slot from 03:00 local. Stage 3 stores this in history.
- `baseline_days(day, available) -> list[date]` and `usual(counts, day) -> pd.DataFrame[area, slot, to, from]`, the medians.
- [ ] Tests:
  - `test_outcome_priority`: a flight with a go-around and a diversion is one row, `diverted`.
  - `test_short_hold_not_counted`: 8 minutes.
  - `test_return_kept_training_dropped`.
  - `test_unknown_dest_ignored`.
  - `test_baseline_nearest_earlier_first`: for 9 Nov with data 7 Nov–20 Dec, returns 7–8 Nov and then later days, 14 in all.
  - `test_baseline_same_weekday`.
  - `test_no_baseline_days`: empty usual, no exception.
  - `test_europe_slots_own_tz`: a 06:00Z departure is slot 12 at LHR and slot 8 at CDG in winter.
- [ ] Run and see them fail. Implement. Run and see them pass. Commit.

### Task 4: episodes
**Files:** modify `scripts/events.py`; test `tests/test_events.py`.
**Produces:** `series(outcomes, counts, usual, day, areas) -> pd.DataFrame[area, bin_t, affected, usual_affected, dep_to, usual_to, dep_from, usual_from]` over the local day plus 6 h either side, and `episodes(series, region_short) -> list[Episode]`. `Episode` is a dataclass with `area, start, end, departures_only: bool`. Also `region_short(series) -> pd.Series[bool]` per bin, true when the whole region's departures over a rolling hour are under `DEP_SHARE` of usual.
- A bin is abnormal if, over the rolling hour, affected ≥ `AFFECTED_MIN` and ≥ `AFFECTED_FACTOR` × usual affected; or departures to the area ≤ `DEP_SHARE` × usual with usual ≥ `DEP_MIN_USUAL`. Gaps under `GAP_S` don't split. Departures-only episodes are dropped while `region_short`.
- [ ] Tests:
  - `test_spike_makes_episode`.
  - `test_steady_busy_area_no_episode`: usual 4 an hour affected, today 5.
  - `test_departures_only_episode`.
  - `test_departures_only_suppressed_region_wide`.
  - `test_short_gap_does_not_split`: 30 minutes.
  - `test_long_gap_splits`: 90 minutes.
- [ ] Run and see them fail. Implement. Run and see them pass. Commit.

### Task 5: events: merge, end, codes, related, moments
**Files:** modify `scripts/events.py`; test `tests/test_events.py`.
**Produces:** `build_events(episodes, outcomes, series, areas, region) -> list[dict]`. Each event has `code, day, region, areas, airports, start, end, box, arrivals{total, diverted, turned_back, go_around, held}, departures{to_short, to_usual, from_short, from_usual}, flights[{icao, callsign, t0, outcome, symptoms}], moments[[t, subject, kind, text, key]], related[{code, day, start}]`. Also `turn_away(t, lat, lon, target, not_before) -> float`.
- Start = the earliest of the first symptom and the first shortfall bin. End = the later of the last affected landing (including the onward flight) and departures back at `RECOVER_SHARE` of usual for an hour, capped at `CAP_S` after the last symptom.
- Merge episodes that overlap in time and either share a flight (`area` ≠ `origin_area` across them, or a hold near the other area) or are within `MERGE_KM`. Related events are within `RELATED_KM` and start within `RELATED_S` of each other. A turned-back flight moves to its origin area if that area has an episode then and the expected area doesn't.
- Moments, as `kind`, text and key:
  - `first`: the first anomaly. Key.
  - `go-around`: "UAL1534 goes around". The first one is key.
  - `hold`: "… holds". The first one is key.
  - `turn-away`: "… turns away for FAT". The first one is key.
  - `turn-back`: "… turns back to LAX". The first one is key.
  - `dep-stop`: "departures from MIA stop". Key.
  - `dep-low`: "departures for SFO fall below half". Key.
  - `dep-resume`. Key.
  - `peak`. Key.
  - `recovered`. Key.
- `turn_away` reads the diverted flights' points from Parquet by `icao` and time window.
- [ ] Tests:
  - `test_merge_overlapping_shared_flight`.
  - `test_no_merge_hours_apart_but_related`.
  - `test_turned_back_to_disrupted_origin`.
  - `test_event_across_utc_midnight_is_one`: an episode from 23:00Z to 02:00Z.
  - `test_code_busiest_and_suffix`.
  - `test_end_waits_for_onward_flight`.
  - `test_end_capped`.
  - `test_moments_first_of_kind_key_rest_not`.
  - `test_turn_away_closest_point_before_climbout`.
- [ ] Run and see them fail. Implement. Run and see them pass. Commit.

### Task 6: CLI, then a run on local data, reviewed with the user
**Files:** modify `scripts/events.py` (`main`); modify `CLAUDE.md` (pipeline block and an "Events" section); test `tests/test_events.py::test_main_writes_json` (synthetic inputs in `tmp_path`).
- CLI: `uv run scripts/events.py --region us --flights analysis/flights-us-*.parquet --holds analysis/holds-*-us.parquet --go-arounds analysis/go-arounds-*-us.parquet --parquet parquet/*-us --days 2026-11-09..2026-12-19 -o analysis/events-us-2026-11-09-to-2026-12-19.json`. It prints the landing table's columns: date, area, airports, span, hours, arrivals, departures. Pass flights tables newest first, so `diversions.load` keeps the newest copy.
- [ ] Write the test, run it and see it fail, implement `main`, then run it and see it pass.
- [ ] Build the inputs. Run `find_loops.py` per UTC folder into `analysis/holds-<date>-<region>.parquet` and `go_arounds.py` per folder, with `-j 1`.
- [ ] Run `events.py` for the US and Europe.
- [ ] **Checkpoint with the user.** Show the printed tables and these cases:
  - SFO 18 Nov: the double go-around found, and its turn-away moment.
  - New York 12 Nov.
  - Miami 15 or 16 Dec, as a departures event.
  - Orlando and Tampa 14 Dec: two waves, related or merged.
  - 13 Nov: departures-only events held back.
  - Plus counts per day, and five random events from ordinary days, to check for false positives.
  - Tune the constants with them. Write the agreed values into the spec.
- [ ] Update CLAUDE.md for both scripts. Run the full `tests/run.sh` and see it pass. Commit and push `worktree-events`.
