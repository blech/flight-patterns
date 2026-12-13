# Paths that cross 03:00: design note

2026-12-12. Status: published 2026-12-13, back-filled from 2026-11-09. Written for whoever is working on cross-region flights, because both
changes alter the export and need every published day exported again. Doing them together means one back-fill.

## The problem

The player can now select a flight and draw its whole path (`2026-12-12-identify-trace-design.md`, branch
`worktree-identify-trace`). An export holds one local day, 03:00 to 03:00, so a flight in the air at 03:00 is cut: its
path stops, or starts, in mid-air, although its origin and destination are known. Before paths were drawn the cut was
invisible. (00:00 UTC is not a problem: `flights.py` joins legs there, and the path runs straight through.)

About 3% of a day's flights are affected, all near the quietest hour, so this is worth doing but not urgent.

## Proposal

Each export gets one more small file holding the parts of its flights' paths that lie before its start and after its
end. The player fetches it only when a selected flight needs it.

Measured with a prototype on 2026-12-07 (airliner categories, 250 m tolerance, gzipped), from the day's two UTC files
plus the one before:

| | Flights in the day | In the air at the start | At the end | Vertices | Size |
|---|---|---|---|---|---|
| US | 30,095 | 663 | 577 | 21,970 | 149 KB |
| Europe | 23,866 | 456 | 436 | 12,150 | 83 KB |

Counts are from the flights table, so they include a few flights in a coverage gap at 03:00. With the day before
included, every flight's start and end was reached in both regions. With only the day's own two files, 9% of Europe's
early flights lost their beginning (its 03:00 is just three hours into the UTC day). The extra work took about two
seconds a day, not counting the time to load the flights table.

### Why not join days in the player

Matching a cut flight to the next day's export by callsign and type works (511 of 522 US flights on 2026-12-09), but
it would mean fetching much of another day (up to about 6.5 MB), guessing at what the pipeline knows exactly, and
giving different paths depending on the "At day's end" setting.

## Export

`export_web.py`, when it has `--flights`:

- **Which points.** For each flight with a row in this export's flights table, the points of its legs before `start`
  or from `end` on. Same categories, projection, quantisation box and thinning as the day. Points outside the box are
  dropped, as now.
- **Input.** The UTC day before the day's own files, as well as those files. `update_web.py` already converts it for
  `flights.py` (`needed`), so only the `export_web.py` command in `export_batch` changes. Keep it apart from the main
  inputs (say `--before FOLDER`), so it doesn't affect the counter, the chunks or `meta.sources`. If it is missing,
  export what there is.
- **Joining.** Where one leg crosses the boundary, its run repeats the day's own first or last vertex, with the same
  rounded time and stored position, as chunks already do with each other. `flightPath` joins runs by that copy. If
  there is a coverage gap at 03:00, don't repeat a vertex: the player draws a gap.
- **File.** `ends-<h>.bin.gz`, named by content like the others, laid out as a chunk but with 32-bit times:

  ```
  uint32 run_start[R]    first vertex of each run
  int32  run_flight[R]   row in the flights table
  uint16 x[N], y[N]      position within meta.quant
  int32  t[N]            seconds after meta.start: negative before it
  uint8  alt[N]          altitude / 200 ft
  ```

  32 bits because a run can be more than nine hours from the day, which int16 can't hold. `t` is at offset
  `8R + 4N`, which is always a multiple of 4, so the player can view it in place.
- **`meta.json`.** `"ends": {"file", "runs", "vertices", "bytes"}`. Leave it out when there is nothing; the player treats
  a day without it as it does today, so old and new exports can be live together.
- **Partial days.** They get the part before the start. Nothing follows their end until they are exported whole.

Other places that name an export's files:

- `export_web.py` and `pull_web.py` delete old files by pattern before writing: add `ends-*`.
- `pull_web.py` downloads the files that `meta.json` names: add this one.
- `deploy_web.py` needs nothing: its completeness check counts only `chunk-*`, and it sends whole folders.

## Player

- When a selected path starts or ends at the day's boundary and `meta.ends` exists, fetch it once for that day and
  keep it as `day.ends`, shaped like a chunk (`{t0: 0, cpu}`).
- `flightPath` reads `day.ends` as well as the chunks. Nothing else should: not `candidates`, the trails, the count of
  planes in view, or the filters. The extra parts are for the selected path only.
- `ending` treats any path ending at or after the day's end as cut. It should do so only within two minutes of it.
- The card's "Seen" times then cover the whole flight, and can include the previous or next day. Add the date when
  the two ends fall on different dates.
- If the fetch fails, the path stays cut, as now.

Optional, as a second step: with "Play the next day", keep the selection when the old day is dropped. The path no
longer needs the old day, but the selection is a day and a row, so it needs the flight's row in the next export.

## Questions for the cross-region work

1. **Does it give a flight an identity that is stable across exports?** `flight_id` is only unique within one flights
   table. If you need a key to match a flight between regions, put it in `flights-<h>.json`: the player could use it
   to hand a selection on at 03:00, or between regions. Otherwise that step matches by callsign and type.
2. **Will the player draw a flight outside its region?** If so, this file could carry those parts too, as more runs.
   But positions are quantised to the region's box, widened by 25%, so anything beyond it needs another encoding.
   Decide that before the file format is fixed.
3. **Does it change `origin` and `dest` in the flights table?** The card shows them as they are, and `?` for unknown,
   so it needs no change. The same goes for the filters.

## Back-fill

On 2026-12-12 the index listed 72 exports: 33 days each for the US and Europe from 2026-11-09, and 6 for `neasia`.
Days already published whole are skipped unless `--force` is given, and the Update data workflow has no way to pass
it, so either add a `force` input to the workflow or run `update_web.py --live --days A..B --force --deploy prod` from
a laptop. A run does at most 14 days per region. Try one day as a draft deploy first. Merge the player change before or after: each works without the other.

## Tests

- **Export.** A synthetic leg crossing `start` and another crossing `end`: the file has both parts, each repeats the
  day's boundary vertex exactly, and times are right (negative before the start). A flight wholly inside the day adds
  nothing. A gap at the boundary repeats nothing. With no such flights there is no file and no `meta.ends`. The
  chunks, counter and flights table are byte for byte what they were.
- **Player** (`tests/pick.test.mjs`). `flightPath` with `day.ends` gives one unbroken piece across each boundary, and
  `candidates` ignores it.
- **By eye.** `ASA40` (SFO to JFK) on 2026-12-09 US: its path stops at 03:00 today and should reach JFK.
