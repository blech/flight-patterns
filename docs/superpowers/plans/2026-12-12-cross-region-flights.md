# Cross-region flights and path ends: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Flights that cross regions show both airports in each region's export, and a selected flight's path runs through 03:00.

**Architecture:** A new script links the regions' flights tables and writes a links table. `export_web.py` reads it, and also writes a small file of path ends. `update_web.py` runs each step across all regions instead of region by region, and redoes a day once its links can be final.

**Tech Stack:** Python 3.11+ (numpy, pandas, pyarrow), `uv run` scripts with inline dependencies, plain JavaScript modules, pytest and Node's test runner.

**Spec:** `docs/superpowers/specs/2026-12-12-cross-region-flights-design.md`, and for the ends file and its player side `docs/superpowers/specs/2026-12-12-path-ends-design.md`.

## Global Constraints

- Every script in `scripts/` run directly has a PEP 723 header listing its dependencies and those of the shared modules it imports. `update_web.py`, `livesite.py`, `deploy_web.py` and `pull_web.py` stay standard library only.
- `MAX_GAP_H = 16`, `MIN_KMH = 450`, `MAX_KMH = 1150`.
- Old exports (no `links`, `icao`, `ends` or `linked_to`) keep working in the player, deploy and pull scripts.
- An export without `--links` and `--before` writes the same chunk files as today, byte for byte.
- `flights.py` is not changed. It runs for one region at a time, with `-j 1` under `--live`.
- The card's "Landed" wording (`ending()` and `altText()` in `web/card.js`) belongs to another agent: don't change either.
- Tests: `tests/run.sh`, or `tests/run.sh -k name`. Work on a branch; don't push to `main`.

## Review Focus

1. A region's flights table fails or is missing: the others still export, with the links they can make, and no day claims final links (Task 5).
2. Parquet already on disk for some regions only: just the missing ones are streamed, and folders that were there are never deleted (Task 5).
3. A flight out and back under one callsign (KLM787) must not become AMS–AMS (Task 1).
4. A laptop's older, unlinked copy of a day must not replace a linked one on the site (Task 3).
5. The ends file fails to load, or the export has none: the path stops at 03:00 as it does now, with no error shown (Task 6).

## Files

| File | Change |
|---|---|
| `scripts/link_flights.py` | new: links table from the regions' flights tables |
| `scripts/export_web.py` | `--links`, `--linked-to`, `--before`; `icao`, `links`, the ends file |
| `scripts/livesite.py`, `deploy_web.py`, `pull_web.py` | `linked` in the index; the ends file |
| `scripts/update_web.py` | planning by link day, joint batches, steps across regions |
| `web/pick.js`, `web/card.js`, `web/app.js` | path ends, dated "Seen" |
| `CLAUDE.md`, `web/about/index.html` | method and data notes |

---

### Task 1: Link flights between regions

**Files:** Create `scripts/link_flights.py`, `tests/test_link_flights.py`

**Interfaces:**
- Consumes: `flights._km(lat1, lon1, lat2, lon2)`; flights tables and their `_legs.parquet` siblings.
- Produces:
  - `read_flights(path: Path) -> pd.DataFrame`: a flights table plus `lat0, lon0` (its first leg's start) and `lat1, lon1` (its last leg's end), legs ordered by `t0`.
  - `link(flights: pd.DataFrame) -> pd.DataFrame`: takes rows from all regions together; returns one row per flight in a kept chain, with columns `region, flight_id, origin, origin_region, origin_t, dest, dest_region, dest_t`.
  - CLI: `uv run scripts/link_flights.py TABLE... -o analysis/links-<A>-to-<B>.parquet`.

`origin` and `dest` are the chain's, for every row in it (None if unknown). `origin_region` and `origin_t` are the first flight's region and `t0`, and are null on that flight itself. `dest_region` and `dest_t` are the last flight's region and `t1`, and are null on that one.

- [ ] **Step 1: Write the failing tests.** Build rows directly with this helper:

```python
LHR, SFO = (51.47, -0.45), (37.62, -122.38)
H = 3600.0

def fl(region, fid, t0, t1, frm, to, origin=None, dest=None, icao="406b49", callsign="VIR19Z", **kw):
    return dict(region=region, flight_id=fid, icao=icao, callsign=callsign, t0=t0, t1=t1, lat0=frm[0], lon0=frm[1],
                lat1=to[0], lon1=to[1], origin=origin, dest=dest,
                start_kind="airport" if origin else "air", end_kind="airport" if dest else "air") | kw

EU = fl("europe", 1, 0, 2.5 * H, LHR, (62.0, -25.0), origin="LHR")
US = fl("us", 1, 7.4 * H, 10.4 * H, (58.0, -100.0), SFO, dest="SFO")
```

  - `test_links_both_ways`: `link(pd.DataFrame([EU, US]))` has 2 rows, each with origin LHR and dest SFO. Europe's row: `dest_region == "us"`, `dest_t == 10.4 * H`, `origin_region` null. The US row: `origin_region == "europe"`, `origin_t == 0`, `dest_region` null.
  - `test_no_link` (parametrised; each case gives an empty frame that still has all eight columns): a different callsign; both callsigns None; a different `icao`; the same region; Europe's `end_kind="airport"`; the US flight starting 0.5 h after Europe's ends (too fast) or 12 h after (too slow); Europe's flight alone.
  - `test_gap_limit`: move the US flight's start far enough east or west that 16.1 h is about 600 km/h: no link; at 15.9 h: a link.
  - `test_chain_of_three`: Europe (MXP origin) to neasia (no airports) to us (CVG dest), each gap at about 850 km/h. All three rows say MXP and CVG, and the middle one has both `origin_region == "europe"` and `dest_region == "us"`.
  - `test_out_and_back_is_dropped`: europe (origin AMS), us (no airports), europe (dest AMS), one callsign, each gap at about 850 km/h: empty.
  - `test_unknown_far_airport_still_links`: the US flight has no dest: Europe's row has `dest` null and `dest_region == "us"`.
  - `test_read_flights_takes_outer_positions`: a flight with two legs, written to Parquet in reverse time order, gets the first leg's start and the last leg's end.
- [ ] **Step 2:** `tests/run.sh -k link_flights`. Expected: FAIL, no module `link_flights`.
- [ ] **Step 3: Implement.** Stable sort by `icao, t0`, compare each row with the one before, number chains with `cumsum(~linked)`, take the first and last of each. Copy the header of `flights.py`. `main` prints the number of links and how many have both airports known to stderr.
- [ ] **Step 4:** `tests/run.sh -k "link_flights or script_headers"`. Expected: PASS.
- [ ] **Step 5: Check on real data**, from a checkout with `analysis/`: link the tables `flights-us-2026-12-05-to-2026-12-08`, `flights-europe-2026-12-05-to-2026-12-08` and `flights-neasia-2026-12-06-to-2026-12-09`. Expected: VIR19Z on 7 December is LHR–SFO in both regions, GEC8382 is FRA–NRT, and there are over 8,000 links (8,070 in a trial before chains with the same airport at both ends were dropped).
- [ ] **Step 6: Commit** "link_flights.py: join flights that cross regions".

### Task 2: Put links and aircraft addresses in the export

**Files:** Modify `scripts/export_web.py` (`flight_table`, `main`, docstring); test `tests/test_export_web.py`

**Interfaces:**
- Consumes: Task 1's links table.
- Produces:
  - `apply_links(flights: pd.DataFrame, links: pd.DataFrame, view: str) -> pd.DataFrame`: fills `origin` and `dest` where null and adds `origin_region, origin_t, dest_region, dest_t`. Only links rows with `region == view` apply.
  - `flights-<h>.json`: `columns.icao` (`""` where the table has none), and `links` as in the spec, present whenever `--links` was given. `links.regions` is sorted.
  - Options `--links FILE` (needs `--flights`) and `--linked-to YYYY-MM-DD` (written to `meta.json` as `linked_to`; left out when not given).

- [ ] **Step 1: Write the failing tests.**
  - `test_export_links`: extend `_one_flight` with an `icao` column, export with dest unknown and a links row for `("us", 1)` with `dest="LHR"`, `dest_region="europe"`, `dest_t=DAY_13 + 30000.4`, plus a decoy for `("europe", 1)` with dest CDG. Then `dicts.airports == ["JFK", "LHR"]`, `columns.icao == ["a00001"]`, `links == {"regions": ["europe"], "origin": [], "dest": [[0, 0, 1794558000]]}`, and `meta["linked_to"]` is the date passed.
  - `test_links_never_replace_a_known_airport`: the table says dest ORD and the links say LHR: ORD stays.
  - `test_links_leave_the_chunks_alone`: chunk names are the same with and without `--links`, and without it there is no `links` key and no `linked_to`.
- [ ] **Step 2:** `tests/run.sh -k export_web`. Expected: the new tests FAIL on the unknown option.
- [ ] **Step 3: Implement.** Read `icao` from the flights table only if its schema has it, since some tables in the tests don't.
- [ ] **Step 4:** `tests/run.sh -k export_web`. Expected: PASS.
- [ ] **Step 5: Commit** "export_web: airports from other regions, aircraft addresses".

### Task 3: Write path ends, and carry the new data through index, pull and deploy

**Files:** Modify `scripts/export_web.py`, `scripts/livesite.py`, `scripts/pull_web.py`, `scripts/deploy_web.py`; tests `tests/test_export_web.py`, `tests/test_pull_web.py`, `tests/test_deploy_web.py`, and a new `tests/test_livesite.py`

**Interfaces:**
- Produces:
  - `export_web.py --before FOLDER`: used only for the ends file. `meta.ends = {"file", "runs", "vertices", "bytes"}` and `ends-<h>.bin.gz`, laid out as in the path-ends note. Both are written whenever `--flights` is given and some exported flight has points outside the day, with or without `--before`.
  - `livesite.live_doc(base=SITE_URL) -> dict` with keys `datasets` (list), `partial` (set) and `linked` (dict of name to ISO date). `live_listing` and `live_index` keep their signatures and use it.
  - `index_doc` adds `"linked"`, only if some export has `linked_to`.
  - `deploy_web.build(..., live_linked: dict[str, str] | None = None)`, a new last parameter.

How to gather the ends: the `_legs` table has `t0` and `t1`, so take the legs of exported flights with `t0 < start` or `t1 >= end`, and read just those `leg_id`s from each folder with a filter. That keeps memory flat. For a leg that also has points in the day, add its nearest raw in-window point, then run `split_outside` and `simplify` as for the day. Both always keep a leg's end points, so that vertex comes out identical to the day's. Drop runs of one vertex. Times are `round(t - start)`.

- [ ] **Step 1: Write the failing export tests**, with `--start`/`--end` windows and one folder unless stated:
  - `test_ends_hold_both_sides`: one leg from 2 h before the start to 2 h after the end. `meta["ends"]["runs"] == 2`. Decode the file: the first run's `t` starts near -7200 and its last vertex has the same `t`, `x`, `y` as the day's first; the second run starts with the day's last vertex. `run_flight == [0, 0]`.
  - `test_ends_gap_at_the_boundary`: two legs of one flight with a gap across the start: the run's last vertex is the first leg's own last point, not one of the day's.
  - `test_no_ends_inside_the_day`: a flight wholly inside: no `ends` key and no `ends-*` file.
  - `test_before_folder_only_feeds_ends`: the flight's first leg is in a second folder passed with `--before`. The ends file has it, while the chunk names, `counter` and `sources` match an export without `--before`.
  - `test_ends_beyond_int16`: a run starting 10 h before the day decodes to about -36000.
  - Extend `test_reexport_removes_the_old_files` with `ends-0123456789.bin.gz`.
- [ ] **Step 2: Write the failing index, pull and deploy tests.**
  - `index_doc` on exports with and without `linked_to` gives `"linked": {"2026-12-08-us": "2026-12-09"}` for the first only. The existing exact-match test on an unlinked export still passes.
  - `live_doc` reads an index with no `linked` as `{}`.
  - `pull_day` downloads the file in `meta.ends` and deletes an old `ends-*`.
  - `build` with one local linked day and one live linked day lists both under `linked`.
  - `test_build_keeps_a_linked_day_over_an_older_copy`: a local whole day with no `linked_to`, or an older one, is left out with a message when the site's copy has a newer one; a local day linked as far or further replaces it.
- [ ] **Step 3:** `tests/run.sh -k "export_web or livesite or pull_web or deploy_web"`. Expected: the new tests FAIL.
- [ ] **Step 4: Implement.**
- [ ] **Step 5:** the same command. Expected: PASS.
- [ ] **Step 6: Check on real data:** export 2026-12-07 for the US and Europe with `--before` the UTC day before. Expected: ends files of about 149 KB and 83 KB.
- [ ] **Step 7: Commit** "export_web: path ends; linked days in the index".

### Task 4: Plan days by their links, batch regions together

**Files:** Modify `scripts/update_web.py`; test `tests/test_update_web.py`

**Interfaces:**
- Produces:
  - `LINK_HOURS = 16`, `LIVE_BATCH = 4`.
  - `link_day(region: str, d: date) -> date`: the UTC date of local day d's end plus `LINK_HOURS`, less a second.
  - `plan_live(..., linked: dict[str, dict[date, date]] | None = None)`, last parameter. None: links are not considered (today's behaviour). Otherwise a day published whole is also planned, as `(d, False)`, when `link_day(region, d) <= newest_utc` and its `linked` date is missing or earlier than `link_day`.
  - `to_export(..., linked: dict[date, date] | None = None)`: the same, but a missing date counts as final.
  - `exported_days` returns a third value, `linked: dict[date, date]`, from each `meta.json`.
  - `joint_batches(plan: dict[str, list[Due]], size: int, newest: date) -> list[tuple[dict[str, list[Due]], list[date]]]`: runs of consecutive local dates across all regions, at most `size` dates each, with the UTC days they share: from the earliest `needed(...)` day to the latest `link_day`, no later than `newest`. Regions with nothing in a batch are left out of its dict.

- [ ] **Step 1: Write the failing tests.**

```python
def test_link_day_is_the_next_utc_day_everywhere():
    for region in ("us", "europe", "neasia"):
        for d in (date(2026, 12, 8), date(2026, 7, 8)):
            assert link_day(region, d) == d + timedelta(days=1)

def test_plan_live_redoes_japan_once_its_links_can_be_final():
    pub = days("2026-12-07", "2026-12-10")
    linked = {"neasia": {d: d + timedelta(days=1) for d in days("2026-12-07", "2026-12-08")}
              | {date(2026, 12, 9): date(2026, 12, 9)}}
    p = plan_live({"neasia": pub}, {"neasia": {date(2026, 12, 10)}}, date(2026, 12, 10), ["neasia"], None, 14,
                  False, linked)
    assert p["neasia"] == [(date(2026, 12, 9), False), (date(2026, 12, 10), False), (date(2026, 12, 11), True)]

def test_joint_batches_nightly():
    n = date(2026, 12, 10)
    plan = {"us": [(date(2026, 12, 9), False), (n, True)],
            "neasia": [(date(2026, 12, 9), False), (n, False), (date(2026, 12, 11), True)]}
    assert joint_batches(plan, 4, n) == [(plan, sorted(days("2026-12-07", "2026-12-10")))]
```

  - `test_plan_live_unlinked_days`: with `linked={}`, a normal run plans every whole day of the last week again, and `--days` over old days plans them without `force`. With each whole day linked to its `link_day` and the newest partial published, both plan nothing.
  - `test_to_export_leaves_unmarked_days_alone`, and one that redoes a neasia day marked a day short.
  - `test_joint_batches_cap_and_split`: 10 consecutive days in two regions at size 4 make runs of 4, 4 and 2; a date gap splits a run; a region with nothing in a run is not in its dict.
- [ ] **Step 2:** `tests/run.sh -k update_web`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement**, updating `test_exported_days_reads_partial_from_meta` and `laptop_run` for the third value. Leave `batches` until Task 5.
- [ ] **Step 4:** the same command. Expected: PASS.
- [ ] **Step 5: Commit** "update_web: plan days by when their links are final".

### Task 5: Run each step across all regions

**Files:** Modify `scripts/update_web.py` (`export_batch`, `laptop_run`, `live_run`, docstring); test `tests/test_update_web.py`

**Interfaces:**
- Consumes: `link_flights.py` (Task 1), the export options (Tasks 2 and 3), Task 4's functions, `livesite.live_doc`.
- Produces:
  - `stream_batch(span: list[date], opts, failed: list[str]) -> set[tuple[date, str]]`: per UTC day, one `traces_to_parquet.py --stream D` naming every region in `REGIONS` whose folder is missing, or no command if none is. Returns the (day, region) pairs it wrote.
  - `run_batch(todo: dict[str, list[Due]], span: list[date], opts, failed, extra=(), flights_extra=()) -> list[str]`: flights tables for every region in `REGIONS`, links, then exports. Replaces `export_batch` and returns the same kind of list.

Rules:
- `--region` limits what is exported. Streaming, flights tables and links always cover all of `REGIONS`, including `laptop_run`'s `--stream-new`.
- A region's flights table uses the span's folders that exist, and is named by the first and last of them, as now. In a dry run every folder counts as there.
- Links go to `analysis/links-<first>-to-<last>.parquet`, always rebuilt, from whichever tables exist. With only one table, or if `link_flights.py` fails, exports run without `--links`; a failure is added to `failed`.
- `--linked-to <last day of span>` is passed only when the link step worked and every region had a table and a folder for every day of the span.
- A day whose own UTC folders are missing is added to `failed` and skipped. The others go ahead.
- `--before` is the folder for the UTC day before the export's first, if it exists, for partial days too.
- Deletion waits for the last export of the batch. Delete only pairs `stream_batch` returned, and only days the next batch doesn't need.
- `laptop_run` deletes nothing and uses `--batch` (default 7). `live_run` defaults to `LIVE_BATCH`. Give `--batch` a default of None and document both.

- [ ] **Step 1: Write the failing tests**, replacing the `export_batch` and `batches` ones and recording commands through a patched `run` as `_cmds` does. Use a temporary `ROOT` with made folders where existence matters.
  - `test_run_batch_order`: the script names in order are flights ×3, link ×1, then every export.
  - `test_run_batch_one_failed_table`: flights.py fails for Europe: its days are in `failed`, the US and neasia exports run with `--links`, and none has `--linked-to`.
  - `test_run_batch_failed_link`: exports run with neither option, and `failed` mentions the links.
  - `test_run_batch_linked_to_needs_every_folder`: one missing neasia folder in the middle of the span removes `--linked-to`; all present, it is the span's last day.
  - `test_stream_batch_only_missing_regions`: with the US folder there for one day, that day's command names only `europe` and `neasia`; a day with all three has no command.
  - `test_run_batch_region_filter`: `todo` with only the US still builds three flights tables.
  - `test_live_run_keeps_folders_that_were_there`: after two batches, folders present at the start remain, and streamed ones the second batch needs outlive the first.
  - Port the existing checks: a partial day reads one folder, Japan's folders, `-j 1`, and the returned names leave out a failed export. Add that `--before` is the day before in each.
- [ ] **Step 2:** `tests/run.sh -k update_web`. Expected: FAIL.
- [ ] **Step 3: Implement.** Delete `export_batch` and `batches`. Pass `live_doc()["linked"]`, grouped by region, to `plan_live`.
- [ ] **Step 4:** `tests/run.sh`. Expected: everything passes, including `test_workflow.py`: the workflow's command line doesn't change.
- [ ] **Step 5: Read a dry run:** `uv run scripts/update_web.py --live --dry-run --days 2026-12-08..2026-12-09`. Expected: one stream command per missing UTC day, three flights commands, one link command, then the exports with `--links`, `--linked-to` and `--before`.
- [ ] **Step 6: Commit** "update_web: each step across all regions, so flights can be linked".

### Task 6: Draw the whole path in the player

Land this after the card-wording change, to avoid conflicts in `web/card.js` and `web/app.js`.

**Files:** Modify `web/pick.js` (`flightPath`), `web/card.js` (`seenText` only), `web/app.js` (`loadDay`, `drawPath`); tests `tests/pick.test.mjs`, `tests/card.test.mjs`

**Interfaces:**
- Consumes: `meta.ends` (Task 3).
- Produces: `day.ends`, null or `{t0: 0, cpu}` with the arrays of a chunk (`t` is an `Int32Array`); `needsEnds(path, span) -> boolean` in `pick.js`, true if the path starts in the first 2 h of the day or ends in its last 2 h (flights.py's longest join; first built as 120 s, which missed flights in a coverage gap at 03:00).

- [ ] **Step 1: Write the failing tests.**
  - `flightPath` with a chunk run from 0 to 3600 and `ends` runs from -5000 to 0 and 3600 to 9000, sharing vertices: one piece, `start` -5000, `end` 9000.
  - `flightPath` with `ends` undefined or null: as today.
  - `candidates` ignores `ends`, even with a click right on one.
  - `needsEnds`: true at start 60 and 7,000, true at end `span - 60` and `span - 7000`, false for 7,400 to `span - 7400`.
  - `seenText` across local midnight: `Seen Dec 10, 11:02 PM to Dec 11, 1:20 AM EST, 2h 18m`; in ISO across 00:00Z, `Seen 2026-12-10 23:02Z to 2026-12-11 01:20Z, 2h 18m`. On one date, the present output.
- [ ] **Step 2:** `tests/run.sh -k web_js`. Expected: FAIL.
- [ ] **Step 3: Implement.** In `app.js`, once a day has settled and the selected path `needsEnds`, fetch `meta.ends.file` once per day with `fetchGz`, set `day.ends`, and add 1 to `day.have`, which makes `drawPath` gather the path again. On failure, `console.warn` and don't retry. Nothing but `flightPath` reads `day.ends`.
- [ ] **Step 4:** `tests/run.sh -k web_js`. Expected: PASS.
- [ ] **Step 5: Look at it** with `python3 web/serve.py` and 2026-12-09 US exported by this branch: `ASA40` (SFO to JFK) reaches JFK past 03:00. An old export without `ends` behaves as before. With the ends file deleted from disk, the path stops at 03:00 and nothing else breaks.
- [ ] **Step 6: Commit** "Player: a selected flight's path runs through 03:00".

### Task 7: Document it

**Files:** Modify `CLAUDE.md`, `web/about/index.html`, and the Status line of both specs

- [ ] **Step 1:** In `CLAUDE.md`: `link_flights.py` and its rule under Flights; the new files and fields under `export_web.py`; the new order, `linked_to` and Japan & Korea's second export under Updating; `linked` under Deploy.
- [ ] **Step 2:** On the About page, under "Routes, airlines and types": a flight seen in two of the regions shows both airports, matched by aircraft, callsign and timing; the map shows only the part inside the region.
- [ ] **Step 3:** `tests/run.sh`. Expected: PASS.
- [ ] **Step 4: Commit** "Document cross-region flights".

### Task 8: Publish and back-fill

This pushes to `main` and changes the live site: get the user's go-ahead for each step.

- [ ] **Step 1: Check the card wording is in.** On a local export of 2026-12-07 Europe from this branch, VIR19Z must not simply say "Landed" after 14:52Z. If it does, stop.
- [ ] **Step 2: Try one day as a draft.** `uv run scripts/update_web.py --live --days 2026-12-07..2026-12-07 --deploy`. On the preview URL: filter `LHR-SFO` finds VIR19Z on both the US and Europe maps, `SFO-HND` finds JAL1 on the US map, and the index has three `linked` entries.
- [ ] **Step 3: Merge and push**, after that day's Update data run has finished. This comes before the back-fill because the old `deploy_web.py` would rebuild the index without `linked`. Wait for the Deploy page run to finish.
- [ ] **Step 4: Back-fill from the laptop**, outside 00:00 to 13:00 UTC and with no workflow running: a laptop deploy doesn't wait in the Action's queue, and two at once lose files. From a checkout with `parquet/`, run `uv run scripts/update_web.py --live --days A..B --deploy prod` for `2026-11-09..2026-11-22`, then `2026-11-23..2026-12-06`, then from `2026-12-07` to the newest whole day. Each run deploys at its end, and days already deployed with final links are skipped if it is run again. UTC day 2026-11-08 is not in `parquet/` and will be streamed, as will any other gap. Without `--region` this also publishes Japan & Korea's days before 2026-12-07 for the first time; use `--region us --region europe` to leave them out. Finish before the next scheduled run, or it will redo the last week itself.
- [ ] **Step 5: Watch the next scheduled run.** It should stream each UTC day once, export Japan & Korea's previous day again, and finish well inside the workflow's 300 minutes with disk to spare.
