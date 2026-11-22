# Holding patterns: find, rank and render them

Date: 2026-11-21. Branch: `holding-patterns`.

## Intent

The 12 Nov 2026 Eastern-day movie shows holding patterns: aircraft flying racetrack loops, several stacked over the
same spot at once, especially around New York during that day's weather delays and diversions. Paul wants to find
these in the data and look at them. The interest is **visual**: aircraft stacked in loops, then peeling off to
land. With many days of data, the interesting ones are the **anomalies**: a stack far bigger than that place usually
has, not the Heathrow stacks that are busy every day. A second, related curiosity is **where** holds happen often,
presumably the holding fixes of the big airports (JFK, LHR, LAX…).

Two outputs, in this order:

1. **Events**: the unusual stacks, at most one per airport area (its best day), ranked by how far the stack exceeded
   that place's usual, each rendered as a zoomed-in still around its peak (the best as short movies).
2. **Places**: where loops recur across all the days we have, as a map and a ranked list. Routine stacks show up
   here, not in the events list.

Both go into one local report page. Renders come first and the report is assembled around them, because a picture of
a candidate shows at once whether it is a real stack or just vectoring.

## Goals

- Ingest more days without downloading and extracting tars: stream adsb.lol's GitHub releases straight into Parquet.
- Fill every published day after 2026-11-15 (currently 16–20 Nov) for both regions; add Europe for 12–15 Nov from
  the already-extracted `data/`. That gives about nine days for `us` and `europe`.
- Detect loops (≥ 360° of turn in a short time and small area) on every leg.
- Group loops into stack events, find each place's usual, and rank events by how far they exceed it.
- Aggregate loops across days into recurring places, labelled by nearest major airport.
- Render arbitrary zoomed boxes (stills and movies), optionally over basemap layers: land/coast, US state lines,
  runways.
- A report page tying it together.

## Non-goals

- Roads and rail. The extracts with them are on an external drive that is not mounted; add later.
- Naming published holding fixes (CAMRN, BNN…). We have no fix database; places are labelled by nearest airport.
- Explaining *why* (weather, ground stops, diversion counts). Not ranked on, not reported.
- Regions beyond `us` and `europe`.

## Anti-goals

- An events list full of routine stacks (Heathrow every day) or of the same place on several days.
- A ranking dominated by training aircraft, helicopters, survey or police orbits. Stacks are about airline traffic.
- Keeping release tars on disk, or deleting anything under `data/` without asking Paul first (disk is 97% full,
  129 GB free; `data/` holds ~26 GB that may go later, their call).
- Changing the existing renderer CLI or the output of existing `--view` renders.

## Constraints

- Scripts stay standalone `uv run` scripts with PEP 723 inline dependencies, as now.
- **Days are local days starting at 03:00 local time** wherever the event or place is (Eastern for NYC, UK time for
  LHR, Pacific for LAX), as the renderers' `--day` already does. Input files are UTC days, so analysis loads
  adjacent UTC files together.
- Data sources on disk, referenced by path (not copied into this repo), with flags to override:
  - Runways: `../airportcity/build/aero.geojsonseq` (GeoJSON sequence, worldwide, features with
    `properties.aeroway == "runway"`, mostly LineStrings; ~285 MB, so stream it and filter by bbox).
  - Airports for labels: `../airportcity/build/airports.geojsonseq` (points with `iata` and `name`; ~8,650, includes
    many small fields and FAA-style codes).
  - Land: `../t100/static/globe/vendor/land-50m.json` (world-atlas TopoJSON, object `land`); `land-110m.json` beside
    it for continental views.
  - US states: `../t100/static/globe/vendor/states-10m.json` (us-atlas TopoJSON, objects `states`, `nation`;
    quantized, has a `transform`).
  - Airport traffic, areas and time zones, read-only from `../t100/` (Paul's suggestion; best guesses are fine
    where these don't reach):
    - `t100.db`: `airport_market` (US airport code → BTS city market id; JFK, LGA, EWR, HPN, ISP are all market
      31703 "New York, NY"), `market_name`, `airport_dir_year` (yearly departures/passengers per US airport, latest
      2025), and `openflights_airports` (worldwide `iata_code`, `latitude`, `longitude`, and `tz` as an Olson name,
      e.g. `Europe/London`).
    - `t_avia.db`: Eurostat/CAA passenger figures per European airport (`airport_info`, `pair_year`), for which
      European airports are busy.
  - Natural Earth 50m coast is good to a few km: fine at NY-approach scale, rough at single-airport scale. Accept it.
- Network etiquette for GitHub downloads: generic User-Agent (`flightpatterns`), no personal details; retries with
  growing pauses.
- Downloads: ~3–4 GB per day per release, ~16 GB for the five new days, streamed, nothing stored. Stored Parquet:
  US is 0.5–0.8 GB/day; expect similar for Europe; ~8–9 GB total added.

## Approaches considered

**Loop detection** (Paul picked 1):

1. **Accumulated turn per leg.** Unwrap the heading along each leg and find spans where it changes by ≥ 360° within a
   few minutes in a small area. Holds are exactly this; cheap; each loop gets a time, centre and altitude, so stacks
   are easy to count. Chosen.
2. Geometric self-intersection of each track. Catches figure-eights and odd shapes, but slower and fooled by
   tight turns onto final.
3. Revisit density (same aircraft through the same cell within an hour). Gives the "where" map directly but no
   events to rank.

**Ingest**: port the release discovery and streaming approach from `../plane-view/planeview/sources/archive.py`
(see below) rather than its route library, whose legs are simplified to ~0.3 km and split by different rules.

**Stack ranking** (Paul's choice): by visual stacking, i.e. aircraft looping together, not by disruption size
(total holding minutes, diversions).

**Events list** (Paul picked 2 of 3):

1. One event per stack per day over its whole span. Simple, but routine stacks (Heathrow: ~4 stacks × 9 days) fill
   the list, and many-hour windows render as a smear.
2. **A peak window per event, best day per place.** Chosen, with ranking by excess over the place's usual, since
   with every day available the anomalies are the interest.
3. Peak windows with repeats allowed. Good for comparing one stack across days, but brings repeats back.

## Design

### 1. Streaming ingest (`scripts/traces_to_parquet.py`)

- New input mode: `--stream DAYS`, where DAYS is `YYYY-MM-DD` or an inclusive range `A..B`; and `--stream-new`,
  which fills every published day after the newest one already in the output folder (`parquet/`): it works backwards
  from yesterday (UTC) to find the newest published release, then streams each missing day up to it. Releases appear
  about three hours after the UTC day ends, so day D is normally available from D+1 03:00 UTC; an unpublished day is
  just not there yet, not an error. Existing directory input is unchanged.
- Release discovery as in plane-view's `release()`: probe download URLs directly with HEAD (following redirects), no
  GitHub API except as fallback. Tags `v{YYYY.MM.DD}-planes-readsb-{prod,staging}-0`, assets `{tag}.tar.aa`, `.ab`, …
  (or a single `.tar`), in repo `adsblol/globe_history_{year}`. Take `staging` only when clearly bigger than `prod`
  (> 1.15×), as plane-view does. 404 means absent; other failures retry, then error.
- Stream: `curl -sSfL` all parts in order into `tarfile.open(fileobj=…, mode="r|")`; take members whose path contains
  `/traces/` and `trace_full`; hand batches to a process pool running the existing `split_legs`.
- **Several regions in one pass**: `--region` becomes repeatable (and `-o` takes a pattern, e.g.
  `-o 'parquet/{date}-{region}'`), so one stream writes both `us` and `europe`. A leg is split per region exactly as
  today (leaving a region's bbox ends the leg there). The directory mode gains the same repeatable `--region`.
- Output stays a directory of Parquet part files, same schema, `leg_id` unique within one output directory.
  Part-file grouping is the builder's call (tar order is not guaranteed to be shard by shard).
- Whole or nothing: write into a temporary sibling directory and rename into place only when the stream ended
  cleanly. Treat fewer than 10,000 traces as a cut-short stream (plane-view's guard). Retry a day up to three times.
- One output directory per UTC day per region, named `parquet/<date>-<region>` as now.

### 2. Loop detection (`scripts/find_loops.py`, new)

- Input: Parquet directories (any number). Output: a holds table (Parquet or CSV; builder's call) under `analysis/`
  (new, gitignored).
- Per leg, in time order: heading from `track` (present on ~99.5% of points); where missing, bearing between
  successive positions. Unwrap to a cumulative turn.
- A **loop** is a span whose cumulative turn changes by ≥ 360° within ≤ ~10 min, while the aircraft is airborne,
  with the span's positions inside a circle of ≤ ~15 km radius. Consecutive loops by the same aircraft at the same
  place are merged into one **hold** with a turn count. Thresholds are flags; starting values are the builder's,
  tuned against the 12 Nov NYC evening and LHR (standard holds: 4-minute circuits below 14,000 ft, 6 minutes above).
- A leg ends at each UTC file boundary (00:00 UTC, about 19:00 in New York, mid-evening rush). Holds are not joined
  across it; a loop cut in two may be missed, and events tolerate the short gap (below). Paul's call: build it this
  way and revisit only if the renders show it.
- Each hold records: `leg_id`, `icao`, `callsign`, `category`, `type`, region, start and end time, number of turns,
  centre (lat/lon), radius, min/max/mean altitude, turn direction (left/right).
- Detection runs on all categories and keeps `category`; **events and places use airliners only (A3–A5) by default**
  (same default as the renderers), with a flag to change it. This keeps training circuits and helicopter orbits
  out of the ranking.

### 3. Places (recurring), computed first

- Cluster all holds across all days by centre (~10 km). Each place gets a nearest major airport, and that airport's
  time zone (`openflights_airports.tz`).
- "Major airport": busy by yearly traffic, from `t100.db` `airport_dir_year` for the US and `t_avia.db` for Europe
  (builder's call on the cut-off, roughly the top 50–100 per region); coordinates and time zone from
  `openflights_airports`. The label should say JFK, EWR, LHR, not a nearby strip. If a region's figures are missing,
  fall back to counting legs that end low near each airport in our own data.
- Per place and local day (03:00–03:00 local): **daily peak**, the largest number of distinct aircraft holding there
  at the same moment that day (0 on days with none).
- Per place: holds, distinct aircraft, days with holds, the **usual peak** (median daily peak over all days we have),
  the biggest peak and its day, nearest airport, altitude range.
- A map per region (`us`, `europe` views): hold tracks only (the loop segments, not whole flights), drawn the same
  Koblin way, over the basemap. Plus a ranked table (by number of days with holds, then holds).

### 4. Events (unusual stacks)

- An event is a place on one local day, at the moment of its daily peak.
- Its **window** is 2 hours centred on the peak (a flag), so a still shows the stack and a movie shows the loops and
  the landings that follow.
- **Score: excess over usual** = that day's peak − the place's usual peak. Heathrow's everyday stacks score near 0;
  a stack that only forms in bad weather, or a normally light stack that fills up, scores high.
- **Best day per area**: an area is the set of places whose nearest major airport is in the same city. In the US
  that is the BTS city market (`airport_market`), so JFK, LGA and EWR places are one "New York" area. In Europe,
  where there are no markets, major airports within ~60 km of each other form one area (London: LHR, LGW, STN, LTN,
  LCY), named after the busiest. Each area appears once, at its highest-scoring place-day; the entry notes how many
  other days had a stack there above usual.
- Each event records: area, place, local day, peak time and size, usual peak, score, the bounding box of the holds in
  its window, altitude range, nearest airport.
- Ranked lists per region (US, Europe), top 20 each by default.

### 5. Zoomed renders (`render_still.py`, `render_movie.py`)

- New `--bbox W,S,E,N` (alternative to `--view`). Projection for a bbox: a local equal-area or azimuthal projection
  centred on the box (e.g. LAEA at the box centre). Builder's call.
- Clock time zone for a bbox: from `--tz`, else the time zone of the `openflights_airports` airport nearest the box
  centre, so a LAX candidate does not show Eastern time. The same rule sets `--day` for a bbox.
- **Movie exposure for `--bbox` scales with ground resolution.** Zooming in shrinks metres per pixel and every
  pixel sees fewer reports, so a zoomed movie would come out dark. For `--bbox` only, scale exposure by ground metres
  per pixel relative to the `us` view at 960 px, so a given `--exposure` looks alike at any zoom. Existing `--view`
  renders keep today's `width/960` rule unchanged. (The still's `log`/`eq_hist` shading normalises itself.)
- `--basemap` with a comma list of layers: `land`, `states`, `runways` (default none, so existing renders are
  unchanged). Land as a faint fill with a slightly brighter coast; state lines faint; runways light grey. Drawn under
  the trails, which stay additive light on top. Colours are the builder's call; they must stay quieter than the
  faintest trails.
- Basemap loading lives in a new shared module, `scripts/basemap.py` (importable because `uv run scripts/x.py` puts
  `scripts/` on `sys.path`), including a small TopoJSON decoder (handle quantized `transform` and delta-encoded
  arcs). Runways are read by streaming `aero.geojsonseq` and keeping features inside the bbox; cache the filtered
  result under `analysis/` keyed by bbox so repeated renders do not rescan 285 MB.
- Existing duplicated helpers (`VIEWS`, `local_day_window`, `view_extent`, `parse_time`) may move into the shared
  module while touching them; update CLAUDE.md accordingly.

### 6. Report (`scripts/report.py`, new)

- Writes `renders/report/index.html` (local, gitignored), plain HTML, images and videos relative to it.
- Sections: US events, Europe events, places (per-region map and table).
- Each event: a zoomed still of its bounding box (with a margin) over its window, basemap `land,states,runways`
  (`states` for US only), plus area, local day and peak time, peak vs usual, other days above usual, nearest
  airport, altitude range. Top 5 per region also get a movie of the window at 960 px (~8 s at the default step).
- The report script calls the renderers (or their functions) for each candidate and skips renders that already
  exist, so re-runs are cheap.

## Checks that it works

- The 12 Nov NYC evening is at or near the top of the US events.
- Heathrow's four stacks (Bovingdon, Biggin, Lambourne, Ockham) appear as separate top places in Europe, and
  Heathrow does not top the Europe events unless one day really was unusual.
- No area appears twice in an events list.
- Eyeballing stills: the top events visibly show stacked loops, not approach vectoring.
- Re-running a stream for an existing day is refused or replaces atomically; a killed stream leaves no partial
  Parquet directory. `--stream-new` with nothing new published does nothing and says so.

## Left to the builder

- Exact thresholds and clustering parameters (all exposed as flags).
- Part-file layout of streamed output; holds table format.
- Projection for bboxes; basemap colours and line widths.
- Cut-off for "major airport"; the European area grouping radius.
- Whether the report embeds movies or links them.

## Run order

1. Europe for 12–15 Nov from `data/` (directory mode, `--region europe`).
2. `--stream-new --region us --region europe` (fills 16–20 Nov as of today).
3. `find_loops.py` over all Parquet directories.
4. `report.py`.

## Addendum (2026-11-21): making holds stand out

After the US prototype, Paul found holds hard to tell apart from level traffic above and climbing or descending
traffic around them. Agreed approach (option 1 + 3 of three; altitude colouring set aside for now because stacks
and the arrivals around them share altitudes):

- **Holding aircraft in a warm colour.** While an aircraft is inside one of its holds (`icao`, `t0`–`t1` from the
  holds table), its track is drawn in an amber palette; all other traffic keeps the cool palette, dimmed. Both
  renderers take the holds as an option (`--holds analysis/holds_placed.parquet` on the command line; a DataFrame
  from `report.py`). Without it, output is unchanged.
- **Shorter tails in report movies**: 5 minutes, about one holding circuit, so overflights become short dashes.
- **Fix over-exposed zoomed movies**: the `--bbox` exposure rule (linear in ground resolution) multiplied brightness
  ~20× for the NYC box and saturated everything white. Scale by the square root of that ratio instead, checked by
  eye on the NYC peak.

## Addendum 2 (2026-11-21): through to landing, attribution by landing, 16:9

Paul wants every holding aircraft followed to its landing (PHL 12 Nov: about half of the late holders diverted to
BWI, IAD, MDT, RIC, PIT, BOS; GRR 13 Nov was really O'Hare arrivals holding over Michigan). Agreed:

1. Each hold records its leg's end (time, position, altitude). A landing is the nearest airport within 10 km of the
   end, below 2,000 ft (any openflights airport). Legs cut at 00:00 UTC have an unknown landing.
2. A place's area is the area of the airport most of its holds' aircraft land at (all days); no known landings →
   nearest major airport, as before.
3. Events as before on those areas; each lists where its holders landed, with landings outside the area as
   diversions.
4. Window: from 1 h before the peak until the last landing of aircraft holding in the first 2 h, capped at peak + 3 h.
5. One box: holds, the area's main airport and every holder's landing, padded, then exactly 16:9 (4:3 also allowed);
   stills match the movie frame (1600×900, 960×540).
6. Amber while holding, pale gold from leaving the hold to landing, other traffic dimmed.

## Addendum 3 (2026-11-22): t100 look, altitude colour, top-100 airports, labels

Paul isn't wedded to the Koblin look; renders should match t100.husk.org and the airportcity print posters (black on
white preferred; dark mode for animation). Agreed:

- Themes from t100: light (`#ffffff` bg, `#09090b` ink, `#71717a` muted, `#d3d3d3` line) default for stills and
  places maps; dark (`#09090b`, `#fafafa`, `#a1a1aa`, `#343436`) default for movies; `--theme light|dark`. Without
  `--theme`, preset renders are unchanged. Light mode draws traffic as grey ink that darkens with density.
- Land: no fill; coastline and US state lines as thin lines.
- Holding aircraft coloured by altitude from hold to landing (replacing amber/gold); other traffic grey. Dark: FR24's
  33-swatch scale (sampled from its published legend) re-spread for resolution at stack height (yellow near the
  ground, green–aqua–cyan at 3,000–20,000 ft, blue above, purple at cruise). Light: orange→magenta→purple→deep blue.
  A small altitude legend in B612 Mono.
- Runways only for the top 100 airports per region by passengers. IATA codes in B612 Mono for those airports in frame
  plus every airport a holder landed at; sized to the frame, no overlaps, haloed in the background colour.
- Event boxes at least 250 km wide; large boxes stay large.
