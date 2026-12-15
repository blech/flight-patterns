# /holding: airports' holding, published daily

## Intent

patterns.husk.org gets a section about holding, organised by airport. It answers "what is holding normally like
at this airport, and which days were bad?", and it stays current through the daily update with no hand work. It is
the first of several such sections (`/switches`, `/lanes`), so it also sets the pattern they follow: summaries in
JSON made by the daily job, pages that draw from that JSON, still images for a quick look, and links into the
player for detail.

The existing analysis (`find_loops.py` → `rank_holds.py` → `report.py`) ranks areas by the **most aircraft holding
at once** against the area's usual. That misses long holds: on 21 November two Air Canada flights circled Ottawa for
about 105 minutes each, and Ottawa ranks nowhere. This section measures **minutes held** as well as stack size.

## Goals

- One page per airport area (JFK, LGA and EWR are one area, as now), leading with what is normal there, with its bad
  days one click away.
- A front page that ranks the latest whole day's areas against their usual and lists the regular holding areas.
- Updated by `update_web.py` (and so by the Update data workflow) for every newly whole day, US and Europe.
- A back-fill from the Parquet on the laptop, from 9 November (the player's first day, so every hold's player link
  works), so "usual" has a month behind it from the start.

## Non-goals

- A per-flight ranking page. Long holds appear inside an airport's day, not as a list of their own.
- Movies (the player does that job), Japan and Korea (coverage is too patchy for fair comparisons), the world view.
- Moving the player from `/` or designing a new home page. That waits until more sections exist.
- Changing `report.py` or the existing `renders/report/` output.

## Anti-goals

- Training circuits, calibration flights, military orbits or surveillance flights at the top of any list (in the
  raw data, a Gulfstream orbiting Hagerstown for 4½ hours and BAW1 at Prestwick lead the durations).
- A day that looks quiet only because its data is partial.
- A page that needs the player (WebGL, a 6 MB day) just to see what happened.

## Approaches

1. **JSON for figures and charts, still images for each notable day, player links for detail.** Chosen. Images
   load instantly and work as link previews; JSON keeps history, charts and the map of holding spots current
   without re-rendering; the player is there for following a single flight.
2. Images only, for charts and maps too. Rejected: every chart would be re-rendered daily, and old ones can't be
   restyled once the daily job has deleted its Parquet.
3. JSON and player links only, no images. First proposed and rejected in discussion: a day's overview should be
   visible at a glance without loading the player.

## Measures

Per **area** and **local day** (03:00 local to 03:00, the area's time zone, as now):

- `minutes`: total time held, summed over flights (a hold's `t1 − t0` from `find_loops.py`, so the circling itself,
  not the entry and exit). The main measure.
- `flights`: distinct flights that held.
- `peak`: most aircraft holding at once (`rank_holds._peak`, as now).
- `longest`: the longest single flight's minutes, with its callsign.
- `usual_minutes` (and `usual_flights`, `usual_peak`): the median over the area's previous 28 processed days, with a
  day the area had no holds counting as 0. Shown only once at least 14 days have been processed.
- `score = minutes − usual_minutes`, used for ranking.

**Which holds count.** Airliners (categories A3–A5, as now), joined to the day's flights table (`flights.py`) by
`icao` and time, keeping flights with an airline-style callsign (three letters then a digit) whose origin and
destination differ when both are known. A hold belongs to the area its flight lands in when that is known and within
`ATTACH_KM` (250 km), else to the place's area as `rank_holds.places` decides now. In a sample of 10 days this
kept 1,096 US and 1,790 European flights that held, with medians of 8.6 and 6.9 minutes. 10% of the US flights and
3% of the European ones held for 20 minutes or more.

**Holding spots.** Holds clustered into places (leader clustering, 10 km, as now) over a rolling window. Each
place has a centre, an altitude range, a share of the area's minutes, and the hours of the day it is used.

## Pages

Plain HTML and JavaScript in `web/` (no build step, like the player), sharing its heading, fonts and style. Charts
are hand-made SVG.

- `/holding`: per region, the latest whole day's areas ranked by `score`, each row with a thumbnail if it has an
  image. Then the regular areas (holds on at least 7 of the last 28 days), with typical minutes a day.
- `/holding/<region>/<code>`: one area. Leads with what is normal: a bar per day of minutes held (a line for the
  usual), the hours of the day holding happens, and a map of its holding spots. Then its notable days as
  thumbnails. `<code>` is the IATA code of the area's busiest airport, lower case (`jfk` for New York), since area
  names repeat (Portland, Maine and Portland, Oregon).
- `/holding/<region>/<code>/<date>`: one day. The still, then the day's figures against usual, the landings
  (where holders landed, inside and outside the area, as `events.csv` lists them), and the longest holds. Each hold
  links to the player: `/<region>/<date>?flight=<callsign>#<time>/<zoom>/<x>/<y>`, paused in the middle of the hold.
  A day with no image (not notable) shows the same without the still.

The map of spots draws the region's existing `web/data/basemap-<view>.json.gz` (coast and runways, already
projected and quantised in the view), cropped round the area, with spots as circles sized by minutes. Positions in
the JSON use the same quantised coordinates, so the page needs no projection code.

`web/_redirects` rewrites `/holding` and `/holding/*` to `/holding/index.html` (200), as the player's day addresses
are now; `web/serve.py` does the same locally. The player's About page and the holding pages link to each other.

## Data

Under `web/data/holding/<region>/`:

- `index.json`: the record. The processed local days (and any partial ones skipped), and per area: code, name,
  time zone, centre, and one row per processed day `[date, minutes, flights, peak, longest]` (zeros left out).
  This is what "usual" and the front page are computed from. Small: hundreds of areas × days of numbers.
- `days/<date>-<h>.json`: one day. Per area with holds: the measures above, usual, landings, the longest holds
  (callsign, type, origin, destination, minutes, turns, altitude range, start and end in UTC, player link
  position), and the image name if there is one. Also every counted hold in compact form (centre, altitude range,
  minutes, start hour), because the daily job has only the current day: the holding spots are rebuilt from the last
  28 day files, not from Parquet. `<h>` is a content hash, as in the player's exports.
- `places-<h>.json`: the holding spots over the last 28 days, per area.
- `img/<date>-<code>-<h>.png`: stills of notable days.

`index.json` lists the current day and places file names, so only it needs re-checking (`web/_headers`: re-check
`index.json`, cache the rest). Old hashed files are left in place, like the player's.

## Stills

`render_still.render` with the light theme, as `report.py` renders event stills now: 1600×900, the window and
box from `rank_holds.events` (an hour before the peak until the holders in its first two hours have landed, capped,
box covering the holds, the airport and the landings, at least 250 km wide). About 170 KB each.

Rendered only for notable days. To start: a region's top 5 areas by `score` each day, plus any area whose
`minutes` is at least three times its usual and over 60. Revisit both once the back-fill shows how many images that
gives (at five a day per region it is about 1.7 MB a day). A still needs coastlines and runways, which the daily job
doesn't have (`../t100`, `../airportcity`). Commit a snapshot of what the stills read for US and Europe, as `ref/`
already does for airports, so `basemap.py` works without the sibling projects: the Natural Earth files (1.5 MB) and
the runways near each region's top airports, not the whole 272 MB OSM extract.

## Pipeline

A new script, `holding_web.py`, per region and local day:

1. reads the day's holds (`find_loops.py` output for the day's UTC Parquet folders, cached per folder as
   `analysis/holds-<date>-<region>.parquet`), the flights table, and the existing `index.json`;
2. filters and assigns holds to areas, computes the measures and usual, and appends the day to `index.json`;
3. writes the day file, rebuilds the places file from the last 28 day files (fetched from the live site if not
   local), and renders the notable stills from the same Parquet.

`update_web.py` runs it in `run_batch` after the flights tables, for each **whole** day it exports (never partial),
in US and Europe. On a machine that starts empty (`--live`), it first downloads the live `holding/<region>/index.json`,
as it does the player's index. It includes `holding` in what it deploys (`deploy_web.py --only holding`, which the
existing `data_name` rule already allows for a folder). The deploy keeps the live holding files and adds the new
ones, as it does now for data that isn't a day.

Cost in the daily job: `find_loops.py` takes about 80 s and 2.2 GB for a US UTC day and 13 s for Europe (measured on
1 December, on the laptop), well under the runner's limits; stills add a render each.

**Back-fill**: `holding_web.py --days A..B` from the laptop over the Parquet on disk, oldest first, so each day's
usual comes from the ones before it, then `deploy_web.py --prod --only holding`.

## Tests

- Measures: synthetic holds (`tests/fixtures.py` racetracks) for minutes, flights and peak per area and local day,
  and usual over a gap of days.
- Filters: training (origin = destination), a non-airline callsign, a non-airliner category are left out.
- Partial days are never processed. Re-processing a day replaces its row rather than adding a second.
- Page JS: the pure parts (ranking, usual, chart scales, route parsing) in a module tested with Node, as
  `web/route.js` is.

## Left to the builder

- Layout and styling of the three pages within the site's look.
- Whether `holding_web.py` shares code with `rank_holds.py` by import or by moving functions into a module.
- The image format if PNG proves heavy (WebP is an option).
- The exact JSON field names.
