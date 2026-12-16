# Diversions: where the work stands (handoff, 2026-12-15)

Picking this up in a new session? Read this first. It sits on the `diversions` branch; nothing below is on `main` yet.

## Branches (pushed to origin; the user merges locally, no pull requests)
- `worktree-nearest-airport-fix` (5b11ace): flights.py's airport matcher takes a small field within 2 km over a nearby major (`AT_FIELD_KM`): Boeing Field, not SEA. Chosen from 8 Dec data: within 2 km the callsign's route backed the small field 87 to 1; beyond it, always the major (CDG approaches pass Le Bourget). `airports.landing_code` (rank_holds) still has the old rule, on purpose.
- `diversions` (0c72d2d..d026b38): `scripts/diversions.py` (flag diversions from a flights table), `render_still.py --groups/--no-traffic/--title`, `scripts/diversion_renders.py` (one still per diverted flight). CLAUDE.md on this branch documents them.
- `flight-continues` (e64dbe1, from main): flights.py `next_flight`/`prev_flight` (`continuations`: same aircraft and callsign, from where it landed, within 12 h, not back to where the chain began), `export_web.py` writes `continues` into flights-<h>.json, the card shows Continued from / Continues to. Checked with an export of 2026-11-18 (1,100 flights continue). Not yet seen working in Chrome (Chrome had died of memory pressure).
- The worktree folder `.claude/worktrees/nearest-airport-fix` is now on `flight-continues`; its `web/data` holds that 2026-11-18 export for `python3 web/serve.py`.

## Data (gitignored)
- `analysis/flights-us-2026-11-07-to-2026-12-13.parquet` (with the BFI fix) and `analysis/flights-us-2026-11-30-to-2026-12-14.parquet`.
- `analysis/diversions/`: `diversions-us-2026-11-07-to-2026-12-13.csv`, `diversions-us-2026-12-10-to-2026-12-14.csv`, `renders/{sfo-2026-11-18,mco-2026-12-14,tpa-2026-12-14}/` (also in `renders/diversions/`).

## Findings
- About 30 `likely` diversions a day in the US (flew on to the usual airport under the same callsign within 12 h). Accuracy unchecked: BTS On-Time Performance (has diversions) reached Sept 2026; November should come about January 2027, and TranStats was down on 2026-12-14.
- Clusters: New York 12 Nov (the event that started the project, 88 likely); SFO 18 Nov 18:00-19:40Z (21, ten to Fresno; the user wanted this one found); the FAA ground stop 13 Nov from 21Z (mostly `possible`); San Diego 11 Dec (19, incl. a BA flight the user knew of); Orlando and Tampa 14 Dec (two waves: ~14:15Z Southwest flights turned back to origin, ~16:15-18Z diversions to CHS/ATL/BNA/SAV). 14 Dec was a partial day: rerun once 15 Dec is out.
- 29 Nov (Thanksgiving Sunday) has ~186 `possible`: schedule noise, not diversions.
- Same-callsign stops in the US per day: ~1,700 out-and-back turns (not continuations), ~750 through flights incl. diversions.
- Anchorage (outside every region box): Asia-US cargo with a same-callsign stop are already linked by link_flights.py (stop hidden); FedEx/UPS renumber at ANC and are missed (a handful a day). Proposed, not built: a link_flights rule allowing a callsign change when the gap fits a stop at ANC.

## User's decisions and preferences
- Overlay and before/after stills didn't work for them: one still per flight, no other traffic, no usual route; file name `<UTC first seen in the box>-<callsign>.png`.
- Keep legs separate and link them (continuations), don't merge them.
- adsb-geoparquet / overhead-routes: not replacing our parser (paths too thin, later); VRS routes as a fill for unknown ends is a possible later step (96.7% right, fills ~66% of unknown destinations).

## Diversions pages (started 2026-12-15, branch `worktree-diversions-page`)
Built from `main` with `flight-continues`, `worktree-nearest-airport-fix` and `diversions` merged in (merging it brings all three). `export_web.py --diversions`, `web/diversions.js`, the `/diversions/...` routes and the player's diversions mode are in, with tests; CLAUDE.md (Browser player) describes them. Checked: unit tests, and an export of 18 Nov (`analysis/flights-us-2026-11-17-to-2026-11-19.parquet` in that worktree, rebuilt with continuations; `web/data/2026-11-18-us` there: 76 candidates at 35 airports, SFO 21 likely + 6 possible, box about 650 x 820 km). **Not yet seen running in a browser**: Chrome couldn't reach the dev server from that session. Open `python3 web/serve.py` in the worktree, then `/diversions/us/2026-11-18/SFO`.
Still to do: look at it in Chrome and tune (framing, speed, list layout); an onward flight on the next local day (`next` is -1, the list says "flew on later"); update_web.py/the Action producing the CSV (needs ~2 weeks of flights tables); maybe a link from the ordinary card ("Diverted: see all of SFO's").

## Data, and merging with other work on the exports (2026-12-15)
- `export_web.py` rewrites a day's whole folder: it deletes the old `meta.json`, chunks, flights, ends and `diversions-*.json` and writes a `meta.json` listing only its own files. So two branches that each add a file to every export can't be combined by copying day folders: whichever is copied last drops the other's file and its `meta.json` key.
- Plan agreed with the user's direction: merge the code branches into `main` first (expect overlaps in `export_web.py`, `update_web.py`, `web/app.js`, `web/route.js`, `web/_redirects`, CLAUDE.md), then re-export once from the main checkout, where `../t100` and `../airportcity` are visible: `uv run scripts/update_web.py --no-fetch --rebuild --days 2026-11-07..2026-12-14 --force` (2.5-3 h; it now also finds diversions). Worktree `web/data` folders are previews, not the source of truth.
- This worktree (`worktree-diversions-page`) after the back-fill started 2026-12-15 (log `analysis/backfill-2026-12-15.log`): US and Europe 7 Nov-14 Dec (14 Dec partial), Japan/Korea 8 Nov-14 Dec, each with links, `continues` and `diversions-<h>.json` (`meta.diversions`), from the `ref/` airport snapshots; `parquet/` is a symlink to the main checkout's. Its `analysis/` flights tables have `next_flight`/`prev_flight` and the Boeing Field fix and can replace the main checkout's same-named ones; the diversions CSVs (`analysis/diversions-<region>-<first>-to-<last>.csv`, and `analysis/diversions/` for the London 3 Dec table) exist only here.
- Main checkout `web/data` (as of 2026-12-15): US and Europe 7 Nov-14 Dec, Japan/Korea 8 Nov-15 Dec, with links, without `continues` or diversions.
- Nightly diversions in the Action (not built): a per-region counts file (callsign, origin or "?", dest, local day, n; about 2 MB for 15 US days) published beside `index.json` and updated each run, read by `diversions.py --history`.

## Next (agreed direction; first part now built, above)
- Animate diversions with the player's own code on a separate address, `/diversions/<region>/<date>/<airport>`: same index.html/app.js; `web/_redirects`, `serve.py` and `route.js` learn the path; only the cluster's flights and their continuations drawn (filter lookup texture, others hidden not dimmed), framed on the cluster, starting an hour before the first diversion; a list of its flights instead of Filters. Data: a small diversions-<h>.json per export from diversions.py's CSV. Needs `flight-continues` merged first.
- Perhaps later: Natural Earth 10m coastline when zoomed in (all zoomed views, separate change); render_movie.py with --groups for MP4s.

## Practical notes
- 16 GB Mac: run flights.py with `-j 1`; Chrome has died of memory pressure during long runs.
- Scripts run from a worktree can't see `../t100` or `../airportcity` (two levels deeper): airports fall back to `ref/` snapshots and the basemap is missing. Run renders from the main checkout, or from a scratch copy laid out as `<dir>/root/scripts` with `<dir>/t100` and `<dir>/airportcity` linked.
- `tests/test_rank_holds.py::test_places_scale_to_many_holds` (20 s limit) fails when the machine is loaded, on main too.
