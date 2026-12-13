# Flights that cross regions: design

2026-12-12. Status: published 2026-12-13, back-filled from 2026-11-09. Includes the export and player work of
`2026-12-12-path-ends-design.md` (the "path-ends note"), so that one back-fill covers both.
Plan: `../plans/2026-12-12-cross-region-flights.md`.

## Goal

A flight seen leaving one region and arriving in another gets both airports in both regions' exports: VIR19Z is
LHR–SFO on the Europe map and on the US map. A selected flight's path runs through 03:00 instead of stopping there.
Each map still draws only its own part of a flight.

## What was measured

Existing flights tables, airliners, 6 to 8 December 2026 (UTC), joined on aircraft address, callsign, gap and speed:

- 5,862 links; 4,146 (71%) end with both airports known. The join takes 0.1 s: it reads flights, not positions.
- Both ends known: US 72% to 77%, Europe 50% to 55%, Japan & Korea 16% to 22%.
- Without the callsign there are 198 more, many of them an outbound flight joined to its return (IBE0263, IBE0264).
- VIR19Z (LHR–SFO), JAL1 (SFO–HND) and GEC8382 (FRA–NRT; Lufthansa Cargo, whose prefix is GEC, not DLH) have both
  halves in the tables.
- A few flights cross three regions (BOX704: MXP, over Japan & Korea, CVG). KLM787 flies from AMS to the Caribbean and
  back under one callsign, landing unseen, and would come out as AMS–AMS.
- Aircraft addresses add 28 KB gzipped to a US day's flights file, the link rows at most 12 KB.

## Linking

A new script, `link_flights.py`, reads every daily region's flights table (and its `_legs` table, for positions) for
the same UTC days, and writes one links table. The flights tables are not changed, so they can still be reused, and
links are worked out afresh each run.

Sort all flights by aircraft and start time. A flight links to the one before it when all of these hold:

- same `icao`, and the same callsign, not missing;
- different regions;
- the earlier one's end and the later one's start are not at an airport;
- the gap is over 0 and at most 16 h (`MAX_GAP_H`);
- the great-circle speed across the gap is 450 to 1,150 km/h (`MIN_KMH`, `MAX_KMH`).

Linked flights form a chain. Every flight in it takes its origin from the first and its destination from the last. A
chain whose two ends are the same airport is dropped: it is a return trip with an unseen landing.

## When a day's links are final

A flight in the air at the end of a local day can land up to 16 h later, so the links need the UTC day holding the
local day's end plus 16 h (`link_day`). For local day D that is D+1 in all three regions. The US and Europe are
exported whole when D+1 is out, so they have it. Japan & Korea's D is exported whole when D is out, so it must be
exported again a day later: on the day checked, 115 of its 419 onward flights landed after its own files ended.

So each export records `linked_to`, the newest UTC day its links used, in `meta.json`, and `index.json` gets
`"linked": {name: date}`. It is written only if every daily region had every UTC day of the batch. `update_web.py
--live` exports a whole day again when `link_day` is out and `linked_to` is missing or older. In a normal run that
reaches back a week, as now. With `--days` it makes a back-fill resumable without `--force`. On a laptop without
`--live`, a day with no `linked_to` is left alone, or the next run would redo every old export.

## update_web.py

Steps run across all regions, not region by region:

```
for each batch of days:
  stream         one pass per UTC day, writing every daily region that lacks it
  flights table  each region in turn (one at a time: a US day peaks near 10 GB)
  link           all regions together
  export         each region's days
  delete         Parquet this run streamed that the next batch doesn't need
deploy once
```

- A release is downloaded once instead of once per region.
- All daily regions are streamed and linked even if only some are exported (`--region`).
- A nightly run needs four UTC days, one more than now, for Japan & Korea's second export.
- All regions' Parquet is on disk together, about 1.1 GB per UTC day, so `--live` batches are 4 local days, not 7.
- Failures stay contained: a UTC day that won't stream fails only the exports that need it; a region whose flights
  table fails loses its own exports, and the others go ahead with the links they can make and no `linked_to`.

## Export

`flights-<h>.json` gains:

- `columns.icao`: the aircraft address. With the callsign and time it identifies a flight in another day's or region's
  export, which `flight_id` can't. Nothing uses it yet; adding it later would cost another back-fill.
- `links`: `{"regions": ["us"], "origin": [[row, region, t], ...], "dest": [[row, region, t], ...]}`. A row is listed
  under `dest` if the flight carries on into another region: `region` indexes `regions`, and `t` is its last position
  there, in whole UTC seconds. `origin` is the same for the start. The airport itself is in `columns.dest` or
  `columns.origin`, as for any flight, and may still be unknown (-1).

`origin` and `dest` hold the linked airports, so the filters need no change.

The ends file (`ends-<h>.bin.gz`, `meta.ends`, `--before`) is as in the path-ends note. Its questions are answered:

1. Identity across exports: `icao`, above. Keeping a selection at 03:00 is not part of this work.
2. Flights outside the region are not drawn, so its file format stands.
3. `origin` and `dest` do change, and so must the card (below).

Two details. The part after the end needs no extra folder, in Japan & Korea either: no flight on the day checked ran
past the day's own files. And the player's `ending()` needs no change for path ends, as the time shown doesn't pass
the end of such a path while its day is the current one.

## Player

- **Card wording: being done separately**, by whoever is working on the flight card. `ending()` says "Landed" when
  the destination is known, so VIR19Z would "land" over the Atlantic on the Europe map. `links.dest` above gives the
  region (labelled from `regions.json`) and the landing time. **That must be live before any linked day is published.**
- Path ends: fetch `meta.ends` when a selected path touches the day's start or end, and join it in `flightPath`.
- "Seen" times show dates when a path starts and ends on different ones.

## Not included

- Drawing the ocean crossing, or following a flight from one map to another.
- Links for flights that change callsign, or that land unseen.
- Joining fragments of one flight inside a region (`flights.py`'s job).
