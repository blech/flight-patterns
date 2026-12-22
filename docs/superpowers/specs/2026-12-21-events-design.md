# /events: disruptions as events, told in the player

## Intent

Diversions, long holds, go-arounds and missing departures usually come from one cause at one place: weather at SFO, a
ground stop at Miami, a radar failure in New York. Today each symptom is found and shown separately (`find_loops.py`
and `/holding`, `diversions.py` and `/diversions`; go-arounds not at all). This section finds the **disruption** as
one event, counts the flights it affected, and tells its story in the player, in time order. SFO on 18 November is
the model: one of the first flights to divert, and one of the first not to land on schedule, was a double go-around
before it went to Fresno.

The user's words for the units: an **airport area** is the fixed grouping airports already have (BTS city markets in
the US, so JFK/LGA/EWR, FLL/MIA, SFO/OAK/SJC are one each; airports within 60 km in Europe). An **event** is one
disruption, at one or more airport areas. **Related events** are separate events that follow on from each other
(a front moving across the country). "Cluster" is not used: it already means two other things in the code.

## Goals

- `/events`: a landing page that is **not** the player: a sortable table of events.
- `/events/<region>/<date>/<code>`: one event in the player, as the diversions pages work now, showing only the
  affected flights from shortly before the first sign of trouble until the area has recovered, with a guided
  playback that pauses at key moments and labels them ("14:12, UAL1534 goes around").
- A go-around detector, as a new symptom alongside holds and diversions.
- Built in three stages (below): rules settled on local data first, then a prototype deployed from local data, then the
  nightly update.

## Non-goals

- Inferring causes. ADS-B shows effects; weather (METARs) may be shown as context later, never as a finding.
- Estimated delays or cancellations of individual flights (a usual callsign not seen, or seen late). They don't show
  on the map, and they would be guesses.
- Countrywide events (the 13 November ground stop) as a first-class kind. Rare; leave room for a region-wide check
  later (see Later).
- Japan and Korea: in two November days only 13% of airliner flights had both ends known. US and Europe only.
- Replacing `/diversions` or `/holding`. Both stay as they are.
- Rendered stills or movies.

## Anti-goals

- **The `/holding` branch's page style.** No page-level navigation in the h1, no static pages of stills. The h1 is
  only site and section ("patterns.husk.org / events"). Moving between days is the player's calendar and ‹ ›, and
  between a day's events a panel in place of Filters, as the diversions pages do.
- An event that merges two airports hours apart into one frame spanning several states, which claims a shared cause
  we can't see.
- Training circuits, military orbits, calibration or surveillance flights counted as affected (the holding branch's
  experience: a Gulfstream orbiting Hagerstown for 4½ hours led its raw durations).
- A day that looks calm because its data is partial.

## Approaches

1. **A new `events.py` that combines the separate detectors, and the player's diversions mode widened into a shared
   section mode.** Chosen. Each detector stays testable on its own; events read their outputs. Diversions and events
   share the route, calendar, panel, "only these flights" drawing, framing and stopping, so a later section
   (`/switches`) costs little.
2. Grow `diversions.py` and the diversions pages into events. Rejected: least new code, but it reworks a section that
   has just gone live, and one script would both find diversions and find events.
3. Approach 1 run only on the laptop. Taken as the **order of building**, not the end state: rules are tuned over the
   back-fill on the laptop, then published from there, then moved into the nightly run.

## Stages

1. **Detection on local data.** `go_arounds.py`, `events.py`, and the history change (hourly departures), run over the
   laptop's Parquet and flights tables from 9 November. Output reviewed with the user (SFO 18 Nov, New York 12 Nov,
   Miami 15/16 Dec, Orlando/Tampa 14 Dec, the 13 Nov ground stop as a check of the departure count) until the rules
   are settled.
2. **Prototype from local data.** The landing page and the player's events mode, with events exported by
   `export_web.py --events` from the laptop and published with `deploy_web.py --only`.
3. **Nightly.** `update_web.py --live` runs the detectors and `events.py` and publishes the history with its new
   column, so the Action's 15 days of history files carry the baselines.

## Detectors (symptoms)

Each writes its own table; `events.py` reads them. All count airliners (A3–A5) with an airline-style callsign
(three letters then a digit), leaving out training (a flight from an airport back to it that `diversions.py` did not
flag as a return; its returns are kept) and military (the holding branch's `military.py`, if it is merged first;
otherwise a small copy of its rule).

- **Holds**: `find_loops.py` as now. A flight counts as held if its holds during the flight total **10 minutes or
  more**. Assigned to the area it was trying to land in (below).
- **Go-arounds** (new, `go_arounds.py`, one row per go-around: `icao`, flight, time, airport, lowest altitude above
  the field, and lat/lon of the lowest point): a leg that descends to within ~1,500 ft of a field's elevation within
  ~8 km of that airport (openflights elevation, as `airports.landing_code` uses), then climbs at least ~1,000 ft while
  still airborne, and lands later (at that airport or elsewhere) or carries on out of view. The Parquet has `alt`,
  `gs`, `track` but no vertical rate, so this is from the altitude profile. Runway alignment (from `../airportcity`
  runways) is a refinement if the simple rule finds low passes or departures that aren't go-arounds; thresholds are
  settled on SFO 18 Nov (where at least one double go-around is known) and checked on a few ordinary days for
  false positives.
- **Diversions and returns**: `diversions.py` as now (`likely`, and `possible` that flew on). A turned-back flight
  counts under Arrivals, as agreed, at whichever area was disrupted at the time: its origin's area (a MIA departure
  that comes back during a Miami event) or its intended destination's (Southwest's MCO-bound flights turned back to
  their origins on 14 December count at Orlando); if both or neither, the intended destination. (Builder's-check
  call.)
- **Turn-away time** (for moments, not detection): for a diverted flight, the last point where its distance to the
  intended airport stops falling before it heads for good to where it landed, or the end of its last hold or
  go-around if later.
- **Departures against usual**: flights that left other airports for the area (known destination), per 15 minutes,
  against the usual for that weekday and time. Also departures from the area, for the panel and moments.

**The intended area.** A flight's area is its destination's area if it landed there; for a diversion or return, the
expected airport from `diversions.py`; for holds of a flight that landed elsewhere, as the holding branch decides
(`ATTACH_KM`, 250 km).

## Baselines ("usual")

The 14 nearest processed local days, earlier ones first, days after only to make up the number (as `flights.py`'s
operator check, `history.nearest`, does). Same weekday where there are at least 2; otherwise all 14 days. For the
first days of the data (from 9 November) this uses later days; once the data is long enough it is always the past.
Hourly or finer departures need a time of day in the history, which it lacks: `history.py` gains a column, the 15-minute
slot of departure in local time, so counts become per callsign, route, day and slot (the file grows; measure it; if
it more than doubles, write a separate per-area slot count instead).

## Events

1. **Series.** Per airport area, 15-minute bins over the local day (and the hours either side, so an event can run
   through 03:00): affected arrivals (each flight in the bin of its first symptom), go-arounds, departures to the area
   and their usual.
2. **Episodes.** A run of bins where the area is clearly abnormal: affected arrivals well above that area's usual
   (holds and go-arounds have a small usual at busy airports), or departures to it well below usual. A departure
   shortfall alone makes an event (agreed: that is how a ground stop shows, often with little in the air), except
   when the whole region is short at the same time (13 November): then the areas' departures-only episodes are held
   back for the later region-wide check, while those with affected arrivals stay. Thresholds are stage 1's main job. Quiet bins shorter than ~45 minutes inside an episode don't split it.
3. **Start.** The first anomaly: the first affected flight's first symptom, or the first bin of the departure
   shortfall, whichever is earlier.
4. **End (recovery).** Departures to the area back near usual for an hour, and every affected flight landed,
   including the flight on after a diversion (`next_flight`). Capped (to be set in stage 1, ~6 h after the last
   symptom) so a gap in coverage can't hold an event open.
5. **Merging.** Two areas' episodes that overlap in time are one event if they share affected flights (diverted from
   one to the other, or one's arrivals holding near the other) or their airports are within ~150 km (PBI and Miami).
   Episodes that don't overlap are never merged, however close.
6. **Related events.** Events within ~800 km that start within ~6 h of each other, in either order. Listed in the
   panel ("Earlier: ORD 14:10", "Later: CLE 18:40"). Not shown in the landing table.
7. **The event's code.** The IATA code of the busiest airport by passengers (the airports ranking, not the affected
   count, so tuning doesn't rename it) of its busiest area (`/events/us/2026-11-18/SFO`). One event per code per
   day; a second event at the same area the same day gets a suffix (`SFO-2`), numbered by start time.
8. **Its day.** An event belongs to the local day it starts in. A day's events are final once the next UTC day is
   whole (as links are, `update_web.link_day`), and are recomputed when the day is re-exported; partial days are never
   processed. Links are not promised stable until stage 2 publishes. (Builder's-check call.)

Numbers with `~` are starting points for stage 1, to be tuned against the known cases.

**Settled in stage 1 (22 December 2026, with the user):** at least 10 affected arrivals per event (20 lost real
mid-sized events such as Orlando's second wave), or 30 fewer departures for a departures-only event; flights that only
held judged against holding's own usual, 5× in an hour and on a day with 1.5× a usual day's total (the median of whole
days, over all 14 days, not the same weekday); departures judged against the region's own shortfall that day
(holidays), and departures-only held back 12 h after a region-wide shortfall (recovery from 13 November); merging within
150 km, or 400 km when flights of one landed in the other, never because a flight merely started there. Miami's event
is 17 December. Go-arounds also need the climb within 5 minutes of the low point.

## What an event records

- Areas and airport codes; start and end (UTC); the frame (a box round the affected flights' last hour near the
  areas and where they landed, as diversions' `BOX_REACH_M` does).
- **Arrivals**: the affected flights, each counted once by its final outcome (diverted, turned back, landed after a
  go-around, landed after holding 10+ min), with every symptom it had, in order.
- **Departures**: the shortfall of departures to the area over the event (`−85`), and the usual (`140`). The shortfall
  of departures from the area too.
- **Moments**: the event's script, each `[UTC seconds, flight row or airport code, kind, text]`. Key moments pause playback:
  the first anomaly, the first of each kind (go-around, hold, diversion, turn back), departures to the area stopping or
  falling below half of usual, the peak, recovery. The rest are listed, not paused at.
- Related events.

## Pages

### `/events` (not the player)

```
patterns.husk.org / events
Month [Dec 2026 ▾]   Airport [ FLL      ]   Region [US ▾]

 Date ▾        Area      Airports   Time span       Hours   Arrivals   Departures
 16 Dec 2026   Miami     FLL MIA    13:40 – 19:20    5.7       43          −85
```

- Newest first by default. Sortable by date, hours and arrivals (departures too); filtered by month and by airport
  (matches an area's name or any of its codes); a region menu. Rows link to the event's player page.
- Header tooltips: Arrivals "Flights to this area that diverted, turned back, went around or held for 10 minutes or
  more"; Departures "Fewer flights left for this area than usually do at this time of day", showing `−85` and the
  usual in the tooltip; Time span and Hours "From the first sign of disruption to recovery, local time". Touch
  screens have no hover: a short key under the table or a "?" by each header, whichever is less cluttered.
- Same heading, fonts and style as the player. No map, no charts, no stills.

### `/events/<region>/<date>/<code>` (the player, events mode)

- As the diversions pages: same `index.html` and `app.js`; `web/_redirects` and `serve.py` route the paths;
  `/events/<region>/<date>` is a day's events, listed in the panel.
- Only the event's affected flights and their onward flights drawn (`u_only`); for an event whose departures fell
  short, also the flights to and from the area that did fly during its span, so the stream visibly thins and
  returns (for a departures-only event, these are all that is drawn). The area's airport is marked (a ring) with a
  label at the departures moments ("16:10, departures from MIA stop", "17:45, departures resume"); framed on the event, playing from a
  little before the start (scaled to playback speed, as diversions' `ENTER_S` at 5 min/s) to the end.
- Calendar and ‹ › offer only days with events. The **Events panel** (F, in place of Filters) lists the day's events,
  or for one event: its counts by outcome, the departure shortfall to and from the area, the moments with their times
  (click to go there and select the flight), and related events.
- **Guided playback**: at each key moment, playback pauses and a label shows by the aircraft (or by the marked
  airport for a departures moment), using the card's look; play carries on. A control turns guidance off (plain playback).
- A tally in place of the plane counter, as diversions has (`divCounts`), for the event's outcomes.

## Data

- `go_arounds.py` and `events.py` outputs under `analysis/` (per region and batch of days, as the flights tables).
- Per export: `events-<h>.json` (`meta.events`), from `export_web.py --events`, with each event's rows in that export's
  flights table, as `diversions-<h>.json` does.
- `web/data/events/<region>/index.json`: the table's rows, every event so far (small: one row per event). `index.json`
  lists the days with events, as it does diversions days.
- History files gain the slot column (stage 3 publishes them).

## Relation to the holding branch

Events build on `main` and don't wait for `/holding` (`worktree-holding-page`, unmerged). Its rule that a diverted
flight's holds count where it was going is this design's intended-area rule, applied in `events.py`. Stage 3 needs
`find_loops.py` in the nightly run, which that branch adds to `update_web.py`: whichever merges second reuses the
other's step. (Builder's-check call.)

## Player code

The diversions mode becomes a shared section mode: route parsing (`routeName`, `dayPath`/`pathFor`), the days offered
(`diversionDays`), drawing only some rows, framing (`frameDiversions`), stopping (`divStopT`), the tally and the panel
take a section (diversions or events) as configuration, in page-free modules tested with Node as `web/diversions.js`
is. `/diversions` must behave exactly as before. Moments and guided playback are new and belong to events.

## Tests

- Go-arounds: synthetic legs (`tests/fixtures.py`): descent to 500 ft near a field then climb is one; a departure, a
  low pass over an airport en route, a normal landing, and a touch-and-go split into two legs are judged as decided in
  stage 1.
- Events: synthetic symptoms for one area make one event with the right start and end; two areas overlapping with
  shared flights merge; the same two hours apart don't, and are related; a quiet 30-minute gap doesn't split; a
  partial day is never processed; a flight with several symptoms counts once by its final outcome; a departures-only
  shortfall makes an event, unless the whole region is short at once; a return is kept and training is not; a
  turned-back flight counts at the disrupted area.
- Baselines: the nearest-14 rule, earlier first, later to make up.
- Player modules: section-mode routing for both sections, the landing table's sort and filter, moments ordering and
  which pause.
- The existing diversions tests pass unchanged.

## Later

- A region-wide event when departures across the whole region fall far below usual (13 November).
- METARs (Iowa Environmental Mesonet ASOS archive) as context on an event: ceiling, wind, a wind shift beside a runway
  switch.
- Runway switches (`runway-flow` branch) as a symptom or a moment.
- An impact band (Severe, High, Medium) from the back-fill's distribution, if the counts alone don't rank well.
- Weighting by the area's usual traffic, so 20 flights at PBI counts for more than at ATL.

## Left to the builder

- Thresholds marked `~`, settled in stage 1 against the known cases, and shown to the user before they are fixed.
- Field names in the JSON; whether `events.py` imports from `rank_holds.py`/`diversions.py` or shared code moves to a
  module.
- The landing page's layout within the site's look; whether the tooltip key is a line under the table or "?" buttons.
- Exactly how guided labels are placed and dismissed.
