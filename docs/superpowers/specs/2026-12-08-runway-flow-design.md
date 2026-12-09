# Runway flow switches: design

## Intent

When the wind changes, a big airport turns its operation round: SFO goes from arriving on 28L/R and departing on
01L/R (and 28) to arriving on 19 and departing on 10. Find those switches in the adsb.lol data for the busiest
airports, say which pattern each went from and to, and show the hour before against the hour after. The switch
times and places should also be usable to open the browser player (on the `site-polish` branch) at the moment.

A spike over SFO, 12–28 Nov 2026 (19,000 movements), found four switches to 19/10 and back, with mixed hours at the
change and thin traffic at night.

## Goals

- A list of switches for the top 10 airports in each region (US, Europe): airport, from and to patterns, when the
  changeover started and ended (UTC and local), and a player view for the place.
- A light-theme still of the window before and the window after each switch, side by side, on one HTML page.

Non-goals: naming individual parallel runways (28L vs 28R); wind or METAR data; movies; changes to the player.
Anti-goal: routine within-pattern variation (SFO's late-night departures on 28, 01 alone vs 01+28) reported as
switches.

## Approaches

1. **Runway direction (picked).** Each movement is matched to the nearest runway direction (all runways sharing a
   number, "28" for 28L/28R), with directions from the airportcity OSM runways (`ref` and geometry). Matches how
   switches happen; no hand tables.
2. Individual runways by centreline offset: exact names, more work, and only detail within a pattern. Later, if
   wanted.

## Design

- **Runway directions** (`scripts/runway_dirs.py`, shared module): OSM `aeroway=runway` features within 5 km of the
  airport; each feature's bearing (line end to end; polygon: longest side) gives two directions, named by matching
  `ref`'s two numbers to the bearings (number × 10 is magnetic, within ~20° of true). Directions sharing a number
  (L/C/R) are averaged. Cached per airport in `analysis/runway/`.
- **Movements** (`scripts/runway_flow.py`): every leg's points within the airport's radius (the farthest runway end
  plus 3 km, at least 6 km) and below field elevation + 1,500 ft. A leg's altitude trend (linear fit, ±2 ft/s)
  makes it an arrival or departure; its circular mean track, matched to the nearest direction within 25°, its
  direction. Others are dropped. Airliners only (A3–A5), as elsewhere.
- **Flow is decided by arrivals** (call): aircraft land into wind, and departures vary within a pattern (SFO's 28s at
  night). Arrivals go in 15-minute bins; a bin is labelled with a direction that has ≥ 75% of its arrivals (one is enough:
  at night a bin rarely holds two, and a lone stray can't make an episode). An **episode** is a run of bins with one label (unlabelled bins don't break it) lasting ≥ 60 min with ≥ 8
  arrivals. A **switch** is two consecutive episodes with different labels; the **changeover** runs from the last
  arrival of the first episode to the first arrival of the second.
- **Windows** (call): before = up to the changeover start, after = from its end; each 1 h, stretched in 15-min steps
  until it holds ≥ 20 movements, at most 3 h, and never past its own episode. The patterns before and after are the
  arrival and departure directions with their counts in those windows ("arr 28 52 · dep 01 40, 28 9").
- **Output**, one set per region: `analysis/runway/movements-<region>.parquet`, `episodes-<region>.csv`,
  `switches-<region>.csv` (region, airport, name, from/to
  arrival direction, `turn_deg` between them, changeover start/end UTC and local, `gap_s` (longest stretch
  with no movement inside the changeover: night quiet or missing data), window bounds, patterns, counts, lat/lon, `player_view` as
  `#zoom/x/y` and `player_url`).
- **Player view**: x, y = the airport in the region view's projection (`flightgeo.VIEWS`, as `export_web.py`), in km;
  zoom = region extent width ÷ 80 km (exact for a window of the region's shape). `player_url` (added after the
  first build, once the player took `?t=`) = `https://patterns.husk.org/?data=<day>-<region>&t=HHMM#zoom/x/y`, 15 min
  before the changeover so trails have built up. `t` is clock time in the export's zone (the region view's:
  New York / London, not the airport's) and `data` the export whose 03:00–03:00 day holds it, so a switch at 01:30
  Eastern links to the previous day's export.
- **Page** (added after the first build): `renders/runway/index.html` lists the airports, then an airport's switches,
  then one switch (changeover line, before/after stills, player link), the choice in the hash
  (`#SFO/2026-11-12T23:09`, airport local time; ←/→ step through an airport's switches). The report reads the
  player's `data/index.json` and greys out links to exports it doesn't list (the analysis's first UTC day starts
  the evening before the first published export).
- **Renders** (`scripts/runway_report.py`): per switch, two 1200×675 light stills (16:9, 80 km wide, centred on the
  airport): traffic below 10,000 ft above the field in grey, arrivals in orange (`#e36d2a`), departures in blue
  (`#2c4fb5`), coast, runways and IATA labels, window times and length printed on each. One page
  `renders/runway/index.html` lists switches by airport in time order. Renders keyed by content, reused unless
  `--force`.

## Found while building

- Parallel runways numbered differently after magnetic drift (ATL 08/09/10, DFW 17/18, DEN, IST) are one direction,
  named "08+09+10"; one-way runways ("18" at FRA) count.
- Switches are not all wind reversals: SFO's 28 to 19 is a 90° turn, and Schiphol changes its runway set for
  traffic peaks. Every switch is reported; `turn_deg` is information, not a filter.

## Left to the builder

Thresholds above are starting values; tune on SFO's four known switches. File and function names within the scripts.
