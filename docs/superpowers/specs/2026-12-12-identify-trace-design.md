# Identify a trace: design

2026-12-12. Status: draft, awaiting approval.

## Why

Watching the player, you see a flight do something odd: several loops, then back the way it came. The question is
"what was that?", and today the page can't answer it, although every export already carries each flight's callsign.
Clicking a trace should name the flight and show everything it did, which is often enough to tell a training sortie
from a return to the departure airport or an ordinary hold.

## Goals

- Click or tap on or near a trail: the flight is selected, its whole path is drawn, and a card says what it is.
- Where trails are crowded, reaching the right flight takes one more click, not repeated attempts.
- Works on every day already published, with no change to the exports.

## Non-goals (this version)

- Finding a flight by callsign or flight number, and a link to a selected flight. A paused link already shares the
  moment and the view.
- Flight numbers. The data has the callsign the aircraft broadcast (`VIR19Z` for VS19); the card shows that as is.
- Saying why a flight looped, or counting its loops. The card gives facts; the reader judges.
- Labels on many planes. Registration and 24-bit address, which the exports don't carry.

## Anti-goals

- Filters or playback changing because something was clicked (pausing excepted).
- Stating more than the data knows: an unknown airport is shown as unknown.

## Measurements

2026-12-10, one moment (14 h into the local day), a 1400 x 800 window. Share of clicks placed on a visible
15-minute trail, by number of flights whose trail passes within 12 px (sampled, 400 clicks per row):

| Zoom | US: 1 flight | 2-8 | 9-20 | over 20 | Europe: 1 flight | 2-8 | 9-20 | over 20 |
|---|---|---|---|---|---|---|---|---|
| 1 | 3% | 21% | 42% | 34% | 5% | 36% | 36% | 23% |
| 4 | 17% | 65% | 12% | 6% | 19% | 66% | 14% | 1% |
| 16 | 41% | 54% | 4% | 1% | 46% | 52% | 2% | 0% |
| 64 | 61% | 38% | 2% | 0% | 72% | 28% | 0% | 0% |

Flights share routes, so zooming thins the crowd but doesn't remove it: neighbours are the normal case. A pick scans
about 120,000 vertices (US), the same kind of scan `planesInView` makes four times a second.

## Approaches

1. **Search positions on the CPU and draw the path as its own layer (chosen).** Finds every flight near the click, so
   the neighbours can be offered; the full path shows whatever the trail length; filters are untouched. The most new
   code.
2. **Select by setting a one-flight filter.** Least code, but it replaces the filter in use and shows only the
   15-minute trail, shorter than some holds (19-25 minutes among airline returns).
3. **A GPU pass that writes flight numbers and reads back the pixel.** Fast, but gives only the top flight at a pixel,
   which is weakest where it matters, and the path layer would still be needed.

For crowded spots, a "which one?" list before selecting was considered; the measurements show it would appear on most
clicks. Instead the best match is selected at once, and the others are one button away in a second view of the card.

## Behaviour

**Clicking.** A press that moves under 6 px (the existing `moved` test) and isn't part of a pinch is a click. It acts
after 250 ms unless a second click comes, since double-click already zooms back out. It finds the flights whose visible
trail (last 15 minutes, up to the plane) passes within 12 px, or 20 px for touch. Matches are ordered by distance in
CSS pixels plus a penalty of up to 8 px for the age of the nearest point, so planes and fresh trail win over old trail.
With a filter on, only flights that match it count. The candidates are fixed at the click.

- A hit selects the best match and pauses playback. Play carries on with the flight still selected.
- A click on nothing clears the selection, and leaves playback alone. So does a second click on the selected flight
  (empty map is hard to find in busy areas), or on the same spot if the flight was picked from Others here.
- With the controls hidden, a click only brings them back, as now.

**Hovering** (mouse only, not while dragging). Over a trail the cursor becomes a pointer and a small label gives the
best match's callsign, with `+3` if there are others. Checked at most ten times a second.

**The path.** Every position of the flight in the day: solid up to the current time, fainter for what is still to
come, dashed across gaps in coverage, with a ring on the plane. In single-colour mode it is light blue, so it stands
apart from the green-grey traffic and the amber of a filter; in altitude mode it takes the altitude colours. Other
traffic is dimmed to `BASE_DIM`, and in altitude mode loses its colours, as it does with a filter; a filter's flights stay amber.

**After the flight.** The selection stays: gaps are common, the whole path is most use once the flight is over, and the
slider can go back into it. But other traffic is dimmed only from the flight's first position until its trail has
faded, 15 minutes after the last, so playing on isn't spent in the dark.

**The card.** Bottom right, above the clock; full width above the clock and counter on a narrow screen. It has two
views, one at a time, so it stays small however crowded the spot. Flight:

```
DAL1421, B738                          ×
LAX → LAX
6,800 ft now, highest 38,000 ft
Seen 2:02 PM to 4:20 PM EST, 2h 18m
[Zoom to route]  [Others here]
```

Others here:

```
‹ Back                                 ×
DAL1421  LAX → LAX  B738   (selected)
SWA2458  MCO → BNA  B738
UAL1610  DEN → ?    A319
SKW3448  SEA → BLI  E75L
```

- Clauses are joined with commas, never a middle dot. Callsigns and airport codes are in B612 Mono (the B612 cut the
  page already loads); everything else, the type code included, is in the page's default face.
- The route is just the two codes, also when they are the same. An unknown airport is `?`, with the title "Not seen:
  outside the region, or out of coverage". The exports don't say which. An empty callsign is "No callsign".
- "Seen", not "flew": the path stops at the region's edge and at the day's ends.
- Times are map time, the same zone as the on-screen clock, not the airports' own, and follow the Dates setting:
  `Seen 2:02 PM to 4:20 PM EST, 2h 18m`, or in ISO `Seen 19:02Z to 21:20Z, 2h 18m`, written as the clock writes them.
  They share the clock's formatting code.
- Altitudes are to the nearest 200 ft, from thinned points; 0 means unknown or on the ground and is ignored. Before
  the flight the "now" part is left out. After its last position it becomes "Landed", or, if the destination is
  unknown, "Last seen at 12,200 ft". A flight cut off by the end of the day's data gets neither: it was still flying. While chunks are still loading the
  card says so, and fills in as they arrive.
- A flight that carries on into another region didn't land on this map, so the card says where and when it did:
  "Landed in US at 6:52 PM GMT+0" (the region as the menu names it, map time), or "Last seen in US at" if its
  destination is unknown. This needs `links` in the flights file (`2026-12-12-cross-region-flights-design.md`).
- "Others here" appears only when the click had other matches. Its view lists every match in pick order, the selected
  one marked, scrolling past about eight rows. Pointing at or focusing a row previews its path; choosing one selects
  it and returns to the flight view. The list stays as it was at the click until the next click on the map, so you
  can go back and try another.
- `×` or Escape clears (Escape's present job, showing hidden controls, comes after). `H` hides the card but keeps the
  path, for a clean picture.

**Sharing.** The address names the selected flight, `?flight=VIR19Z`: in the query, with the other choices, as the hash
is the moment and the view. A callsign used again the same day adds when the flight was first seen, in UTC, for all but
the first (`BOE405-1423Z`). An aircraft's hex address would need a time too and means nothing to read; the flights
table's row changes when a day is exported again. A link with a time and view opens as it was; one with only the flight
pauses halfway along it and zooms to the route. Flights with no callsign (about 20 a day) can't be shared.

**Airport links.** The codes on the card link to the airport's page on t100.husk.org, in the same tab, as the address
brings you back to the flight. `web/airport-pages.json` lists the codes that have one, about 99.8% of the known ends of
flights; others, and `?`, stay plain. The codes in "Others here" are inside buttons, so they aren't links.

**Zoom to route.** Shows the whole path at the largest size that fits beside or above the card, clear of the controls.
Double-click zooms back out. This replaced Follow, which kept the plane centred: in a holding pattern the whole map
swung round it, which was unpleasant to watch.

**Changing day.** Choosing another day or region clears the selection. Playing on into the next day keeps it until the
old day is dropped (one trail length), as flight rows mean nothing in another export.

## Building it

- `web/pick.js`, new: the parts with no page or WebGL in them. Find candidates near a point; gather one flight's path
  (its legs across all chunks, without the vertices copied over chunk boundaries); position at a time; summary for the
  card. `app.js` imports it. `uploadChunk` also keeps `legFlight` and `alt` on the CPU (views on the same buffer,
  no extra memory).
- A new 2D canvas, `#path`, between `#map` and `#labels`, redrawn when the selection, time or view changes. Canvas
  gives 2 px lines, dashes and per-segment colour, which WebGL lines don't.
- A selection is a day object plus a row in its flights table. `draw()` dims other traffic when there is one; the tone
  shader takes its filtered branch, so other traffic is in the single colour in altitude mode too.
- Exports without a flights table, and legs that belong to no flight, aren't clickable.
- Shortcuts dialog and About page: add clicking a trace. About also says callsign, not flight number, and that the
  shown aircraft include military transports (the filter is a weight class). `CLAUDE.md`: a line on the feature.

## Cross-region flights

Separate work is under way to match aircraft across regions (early estimate: it improves about 5% of flights). The
card reads `origin` and `dest` from the export's flights table, so if that work fills those columns the card shows the
new airports with no change here. Days already published need exporting again to gain them. "Seen" times and the path
still cover only the region on screen. Airports may then lie outside the region; nothing here assumes otherwise.

The card links to those other parts (Earlier in US, Later in Japan), from the export's `links`: the region, and when the
flight was first or last seen there, which gives the local day. A day that isn't published gets no link.

## Testing

- `tests/pick.test.mjs` with Node's built-in runner, called from a pytest wrapper that skips without `node`: distance
  to a segment cut by the trail window, age ordering, filter respected, one entry per flight across legs and chunks,
  path without duplicate vertices, gaps, altitude 0 ignored.
- In a browser, on 2026-12-10 US and Europe: click, double-click, drag, "Others here", zoom to route, altitude mode,
  both Dates settings, a filter
  on, hidden controls, a narrow screen, and the join into the next day. Playback should stay smooth while hovering.

## Left to the builder

Exact blue, line weights, card spacing, and the pick radius if 12 px feels wrong in use.
