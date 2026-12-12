# Identify a Trace Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Clicking a trail in the web player selects that flight, draws its whole path and says what it is in a card.

**Architecture:** Two new modules hold everything that needs no page: `web/pick.js` (find flights near a point, gather one flight's path) and `web/card.js` (the card's words). `web/app.js` holds the selection, draws the path on a new 2D canvas between the map and the labels, and runs the card, hover and follow. Exports don't change.

**Tech Stack:** Plain ES modules with no build step, WebGL2, Canvas 2D, Node's built-in test runner (`node --test`), pytest wrapper.

**Spec:** `docs/superpowers/specs/2026-12-12-identify-trace-design.md`

## Global Constraints

- No change to the export format, the filters or the URL's query. No new dependency or build step.
- Card text joins clauses with commas, never `·`. Callsigns and airport codes in B612 Mono; all other card text, the aircraft type included, in the page's default face.
- Times are in the map's time zone (`meta.tz`), like the clock, and follow `state.dates`: `2:02 PM` / `19:02Z`.
- A click moves under 6 px. Pick radius 12 CSS px for a mouse, 20 for touch. Age penalty up to 8 px. Double-click wait 250 ms. Hover at most every 100 ms.
- Callsigns, airports and types come from broadcast data: put them in the page with `textContent`, never `innerHTML`.
- Page assets use absolute paths in the HTML (`/app.js`), since the page is served at `/<region>/<date>`; modules import each other relatively (`./pick.js`).
- "T" below is seconds after a day's `meta.start`, in that day's own clock. Positions are projected metres.

## Review Focus

1. Clicking while playing at 30 min/s: 250 ms is 7.5 minutes of data, so the flight must be the one under the pointer at the click, with the map stopped at that moment (Task 3).
2. Clicking while chunks are still loading: no error, and the path fills in (Task 1 test, Task 3).
3. Repeated timestamps and single-vertex legs: no NaN positions (Task 1 test).
4. The current time moving outside the selected flight (slider, loop): no "now" altitude, no ring, follow rests at the nearest end (Task 1 test, Task 5).
5. Blank callsign, unknown airport or type (index -1): readable text, never `undefined` (Task 2 test).

## Files

| File | Change |
|---|---|
| `web/pick.js` | new: `candidates`, `flightPath`, `positionAt` |
| `web/card.js` | new: `flightInfo`, `timeText`, `seenText`, `durationText`, `altText` |
| `web/app.js` | CPU arrays, selection, clicks, path layer, card, hover, follow |
| `web/index.html`, `web/style.css` | `#path`, `#card`, `#hover`, shortcuts |
| `web/about/index.html`, `CLAUDE.md` | documentation |
| `tests/pick.test.mjs`, `tests/card.test.mjs`, `tests/test_web_js.py` | new tests |

For browser checks, copy data from the main checkout into the worktree (APFS clones, ignored by git), then serve. From the worktree root, `../../..` is the main checkout:

```bash
mkdir -p web/data
cp -Rc ../../../web/data/index.json ../../../web/data/basemap-*.json.gz ../../../web/data/2026-12-09-us ../../../web/data/2026-12-10-us ../../../web/data/2026-12-10-europe web/data/
python3 web/serve.py    # http://localhost:8800/us/2026-12-10
```

---

### Task 1: Find flights and gather paths

**Files:**
- Create: `web/pick.js`
- Test: `tests/pick.test.mjs`, `tests/test_web_js.py`

**Interfaces:**
- Consumes: a day `{meta: {quant, chunk_s, max_seg_s}, chunks}`; each chunk is `null` (not loaded) or `{t0, cpu: {legStart, legFlight, x, y, t, alt}}`, typed arrays as in `export_web.py`'s docstring. `x`, `y` are 0..65535 over `quant` = `[x0, y0, x1, y1]`; `t` is seconds after `t0`; `alt` is in 200 ft.
- Produces:
  - `candidates(day, T, [x, y], {mPerPx, radiusPx, trail, agePx = 8, accept = () => true}) -> [{day, row, px, age, score}]`, ascending by `score = px + agePx * age / trail`
  - `flightPath(day, row) -> {pieces: [{t, x, y, alt}], start, end, highest} | null` (plain arrays; `alt` and `highest` in feet, `highest` null if no altitude)
  - `positionAt(path, T) -> {x, y, alt, gap} | null`

- [ ] **Step 1: Write the test runner wrapper, `tests/test_web_js.py`**

`test_web_modules()` runs `node --test` on every `tests/*.test.mjs` from the repo root and asserts return code 0, with stdout and stderr as the message. It skips if `node` is not on PATH or its major version is under 22 (older ones don't read `.js` files as ES modules without a `package.json`).

- [ ] **Step 2: Write the failing tests, `tests/pick.test.mjs`**

```js
import test from "node:test";
import assert from "node:assert/strict";
import { candidates, flightPath, positionAt } from "../web/pick.js";

// quant is 0..65535 m, so a stored unit is a metre. legs: [flight row, [[t, x, y, alt200], ...]]
function chunk(t0, legs) {
  const v = legs.flatMap(([, p]) => p);
  let n = 0;
  const legStart = Uint32Array.from(legs, ([, p]) => (n += p.length) - p.length);
  return { t0, cpu: {
    legStart, legFlight: Int32Array.from(legs, ([f]) => f),
    t: Int16Array.from(v, (p) => p[0] - t0), x: Uint16Array.from(v, (p) => p[1]),
    y: Uint16Array.from(v, (p) => p[2]), alt: Uint8Array.from(v, (p) => p[3] ?? 50),
  } };
}
const day = (...chunks) => ({ meta: { quant: [0, 0, 65535, 65535], chunk_s: 3600, max_seg_s: 3600 }, chunks });
const opts = { mPerPx: 10, radiusPx: 12, trail: 900 };
const rows = (c) => c.map((m) => m.row);

test("distance is to the line between vertices, within the radius", () => {
  const d = day(chunk(0, [[7, [[0, 0, 1000], [900, 9000, 1000]]]]));
  const [m] = candidates(d, 900, [4500, 1050], opts);
  assert.equal(m.row, 7);
  assert.equal(m.day, d);
  assert.ok(Math.abs(m.px - 5) < 1e-6);
  assert.ok(Math.abs(m.age - 450) < 1e-6);
  assert.ok(Math.abs(m.score - 9) < 1e-6);
  assert.deepEqual(candidates(d, 900, [4500, 1130], opts), []);
});

test("only the trail counts: not the path ahead, nor older than the trail", () => {
  const d = day(chunk(0, [[7, [[0, 0, 1000], [3000, 30000, 1000]]]]));
  assert.equal(candidates(d, 1500, [15000, 1000], opts).length, 1);
  assert.equal(candidates(d, 1500, [16000, 1000], opts).length, 0);
  assert.equal(candidates(d, 1500, [5000, 1000], opts).length, 0);
});

test("fresh trail beats old trail at the same distance", () => {
  const d = day(chunk(0, [[1, [[0, 5000, 1000], [900, 5000, 9000]]], [2, [[0, 5020, 9000], [900, 5020, 1000]]]]));
  assert.deepEqual(rows(candidates(d, 900, [5010, 1100], opts)), [2, 1]);
});

test("one entry per flight across legs and chunks; filtered and unmatched legs left out", () => {
  const d = day(
    chunk(0, [[1, [[3000, 0, 1000], [3500, 5000, 1000]]], [-1, [[3000, 0, 1000], [3500, 5000, 1000]]]]),
    chunk(3600, [[1, [[3500, 5000, 1000], [3700, 7000, 1000]]], [2, [[3500, 5000, 1000], [3700, 7000, 1000]]]]));
  assert.deepEqual(rows(candidates(d, 3700, [5000, 1000], opts)).sort(), [1, 2]);
  assert.deepEqual(rows(candidates(d, 3700, [5000, 1000], { ...opts, accept: (r) => r === 2 })), [2]);
});

test("repeated times and one-vertex legs give no NaN", () => {
  const d = day(chunk(0, [[1, [[100, 5000, 1000], [100, 5000, 1000], [200, 6000, 1000]]], [2, [[150, 5000, 1000]]]]));
  const found = candidates(d, 200, [5000, 1000], opts);
  assert.ok(rows(found).includes(1));
  for (const m of found) assert.ok(Number.isFinite(m.score));
  const p = positionAt(flightPath(d, 1), 100);
  assert.ok(Number.isFinite(p.x) && Number.isFinite(p.y));
});

test("a path joins at chunk boundaries without repeating the copied vertex", () => {
  const d = day(chunk(0, [[1, [[3000, 0, 0, 10], [3500, 5000, 0, 190]]]]),
    chunk(3600, [[1, [[3500, 5000, 0, 190], [3700, 7000, 0, 0]]]]));
  const p = flightPath(d, 1);
  assert.equal(p.pieces.length, 1);
  assert.deepEqual(p.pieces[0].t, [3000, 3500, 3700]);
  assert.deepEqual([p.start, p.end, p.highest], [3000, 3700, 38000]);
});

test("chunks not loaded yet are skipped; an absent flight is null", () => {
  const d = day(null, chunk(3600, [[1, [[3700, 0, 0], [3800, 1000, 0]]]]), null);
  assert.equal(flightPath(d, 1).start, 3700);
  assert.equal(flightPath(d, 9), null);
  assert.equal(candidates(d, 3800, [1000, 0], opts).length, 1);
});

test("position: interpolated, across a gap, and null outside the flight", () => {
  const d = day(chunk(0, [[1, [[1000, 4000, 0, 100], [1100, 5000, 0, 0]]], [1, [[0, 0, 0, 100], [100, 1000, 0, 120]]]]));
  const p = flightPath(d, 1);
  assert.deepEqual(p.pieces.map((q) => q.t[0]), [0, 1000]);
  assert.deepEqual(positionAt(p, 50), { x: 500, y: 0, alt: 22000, gap: false });
  assert.deepEqual(positionAt(p, 550), { x: 2500, y: 0, alt: null, gap: true });
  assert.equal(positionAt(p, 1050).alt, null);   // one end unknown (0)
  assert.equal(positionAt(p, 1101), null);
  assert.equal(positionAt(p, -1), null);
});

test("no altitude at all: highest is null", () => {
  assert.equal(flightPath(day(chunk(0, [[1, [[0, 0, 0, 0], [9, 9, 0, 0]]]])), 1).highest, null);
});
```

- [ ] **Step 3: Run them to see them fail**

Run: `node --test tests/pick.test.mjs`. Expected: FAIL, `Cannot find module .../web/pick.js`.

- [ ] **Step 4: Implement `web/pick.js`**

- Work out the metres per stored unit first (`(x1 - x0) / 65535`), then multiply, so the tests' whole numbers stay exact.
- `candidates`: skip a chunk when `t0 > T + max_seg_s` or `t0 + chunk_s < T - trail` (`draw()`'s test). Cut each segment to `[T - trail, T]` by interpolation, take the nearest point on what is left, and keep each row's lowest score. `age` is `T` minus the time at that nearest point. Skip rows under 0.
- `flightPath`: the format has no leg number across chunks. Sort the flight's runs by first time, and append a run to the previous piece when its first vertex has the same time and stored x and y as that piece's last, dropping the copy; otherwise start a new piece.

- [ ] **Step 5: Run both ways**

Run: `node --test tests/pick.test.mjs && tests/run.sh -k web_modules`. Expected: all pass, `1 passed`.

- [ ] **Step 6: Commit** `Player: find flights near a point, gather a flight's path`

---

### Task 2: The card's words

**Files:**
- Create: `web/card.js`
- Modify: `web/app.js` (`partialNote`, about line 690)
- Test: `tests/card.test.mjs`

**Interfaces:**
- Consumes: `flights` as exported: `{columns: {origin, dest, airline, type, callsign}, dicts: {airports, airlines, types}}`.
- Produces: `flightInfo(flights, row) -> {callsign, from, to, type}` (strings; `callsign` and `type` are `""` when unknown, `from`/`to` are `"?"`); `timeText(ms, tz, dates) -> string`; `seenText(startMs, endMs, tz, dates) -> string`; `durationText(startMs, endMs) -> string`; `altText(now, highest) -> string` (feet or null).

- [ ] **Step 1: Write the failing tests, `tests/card.test.mjs`**

```js
import test from "node:test";
import assert from "node:assert/strict";
import { flightInfo, timeText, seenText, durationText, altText } from "../web/card.js";

const plain = (s) => s.replace(/ /g, " ");   // Intl puts a narrow space before AM and PM
const a = Date.UTC(2026, 11, 10, 19, 2, 40), b = Date.UTC(2026, 11, 10, 21, 20, 5), NY = "America/New_York";

test("times are the map's, in the chosen style", () => {
  assert.equal(plain(timeText(a, NY, "text")), "2:02 PM");
  assert.equal(timeText(a, NY, "iso"), "19:02Z");
  assert.equal(plain(seenText(a, b, NY, "text")), "Seen 2:02 PM to 4:20 PM EST, 2h 18m");
  assert.equal(seenText(a, b, NY, "iso"), "Seen 19:02Z to 21:20Z, 2h 18m");
});

test("durations agree with the minutes shown", () => {
  assert.equal(durationText(a, b), "2h 18m");
  assert.equal(durationText(0, 45 * 60e3), "45m");
  assert.equal(durationText(0, 120 * 60e3), "2h 0m");
});

test("altitudes", () => {
  assert.equal(altText(6800, 38000), "6,800 ft now, highest 38,000 ft");
  assert.equal(altText(6790, 38000), "6,800 ft now, highest 38,000 ft");
  assert.equal(altText(null, 38000), "Highest 38,000 ft");
  assert.equal(altText(null, null), "Altitude unknown");
});

test("unknowns", () => {
  const f = { columns: { origin: [0, -1], dest: [0, 1], type: [0, -1], callsign: ["DAL1421", ""] },
    dicts: { airports: ["LAX", "SFO"], types: ["B738"] } };
  assert.deepEqual(flightInfo(f, 0), { callsign: "DAL1421", from: "LAX", to: "LAX", type: "B738" });
  assert.deepEqual(flightInfo(f, 1), { callsign: "", from: "?", to: "SFO", type: "" });
});
```

- [ ] **Step 2: Run to see them fail**: `node --test tests/card.test.mjs`. Expected: FAIL, module not found.

- [ ] **Step 3: Implement `web/card.js`**

Durations: floor both ends to the minute, then subtract. The current altitude is rounded to 200 ft. The zone name is `timeZoneName: "short"` in `en-US` at the end time, as the clock writes it.

- [ ] **Step 4: Make `partialNote` use `timeText`** (import it in `app.js`). Its output stays `" · to 7:00 PM"` and `" · to 00:00Z"`: the day button's dot is not part of this change.

- [ ] **Step 5: Run** `tests/run.sh -k web_modules`. Expected: `1 passed`. In the browser the page loads with no console error.

- [ ] **Step 6: Commit** `Player: the flight card's words, sharing the time format`

---

### Task 3: Click to select, and the path layer

**Files:**
- Modify: `web/app.js`, `web/index.html` (`<canvas id="path">` between `#map` and `#labels`), `web/style.css` (`#path` with `#labels`' rules)

**Interfaces:**
- Consumes: Task 1's functions.
- Produces, in `app.js`:
  - `state.sel`: `null | {day, row, path, matches, view, follow}`; `matches` is the click's candidate list, `view` is `"flight" | "others"`, `follow` a boolean
  - `state.preview`: `null | {day, row, path}`
  - `dayT(day) -> number`: `state.T` in that day's clock
  - `pickAt(sx, sy, radiusPx) -> matches`: all loaded days, merged in score order
  - `select(match, matches)`, `clearSelection()`: both end by calling `showCard()`, an empty function here that Task 4 fills
  - `altRgb(ft) -> [r, g, b]`

- [ ] **Step 1: Data.** In `uploadChunk`, add `legFlight` and `alt` (`new Uint8Array(buf, 8 * L + 6 * N, N)`) to `cpu`. In `loadDay`, count arrived chunks in `d.have`, and set `d.settled = true` when `d.loaded` resolves, including after a failed chunk. In `selectFlights`, keep the mask as `d.mask`. `pickAt` passes `accept: (r) => d.mask[r] === 1` when `state.filterActive`, and skips days with no `meta` or `flights`.

- [ ] **Step 2: Clicks.** In `pointerEnd`, for `pointerup` only (not `pointercancel`), when the last pointer lifts with `moved < 6` and no second pointer was down since the first: if the controls are hidden, bring them back and stop there. Otherwise call `pickAt` immediately (20 px for `pointerType === "touch"`, else 12). On a hit, pause immediately, and keep `{matches, wasPlaying}` pending for 250 ms before calling `select(matches[0], matches)`. On a miss, call `clearSelection()` after the same wait. A new click within the wait replaces the pending one but keeps its `wasPlaying`. `dblclick` drops the pending click and resumes playback if `wasPlaying`, then zooms out as now. `moved` must reset only when the first pointer goes down.

- [ ] **Step 3: Lifetime.** `dropDay(d)` clears the selection, preview and any pending click on `d`, and removes `d`'s entries from `matches`. That covers choosing a day or region, and playing on into the next. Recompute `path` when `d.have` changes.

- [ ] **Step 4: Dimming.** `u_dim` is `BASE_DIM` when `state.filterActive || state.sel`. The tone shader's `u_altMode && !u_filter` branch multiplies by `u_dim`.

- [ ] **Step 5: Draw the path.** Split the interpolation inside `altTexture` out as `altRgb(ft)`, used by both. `drawPath()`, called in `frame()` after `draw()`, redraws only when a key of size, view, colour mode, `dayT`, selection, preview and `d.have` changes:

| Part | Line (CSS px) | Opacity |
|---|---|---|
| Up to now | 2 | 1 |
| Still to come | 1.5 | 0.35 |
| Between pieces (gaps) | 1, dashed 4/4 | 0.5 |
| Preview, whole path | 1.5 | 0.6 |
| Ring on the plane, if `positionAt` isn't null | 1.5, radius 6 | 1 |

Colour `#7cc7ff`; in altitude mode, per segment, `altRgb` of its mean altitude (gaps and ring keep the blue). The line splits exactly at the current position.

- [ ] **Step 6: Check in the browser** at `/us/2026-12-10`:
  - Playing at 30 min/s, click a plane: the map stops, and the ring is on the plane that was clicked.
  - Drag, pinch and double-click don't select; a double-click while playing leaves it playing. An empty click clears.
  - With `?airline=DAL`, only Delta flights can be picked, and they stay amber.
  - Reload and click at once, while `Loading n/24` shows: no console error, and the path grows.
  - `?colour=altitude` and no filter: other traffic dims and the path takes altitude colours.
  - Change day: the path goes.

- [ ] **Step 7: Run** `tests/run.sh -k web_modules`. Expected: `1 passed`.

- [ ] **Step 8: Commit** `Player: click a trail to select its flight and draw its path`

---

### Task 4: The card

**Files:**
- Modify: `web/app.js`, `web/index.html` (`<section id="card" aria-label="Selected flight" hidden>` outside `#ui`, so it doesn't fade when idle), `web/style.css`

**Interfaces:**
- Consumes: `state.sel`, `state.preview`, `select`, `clearSelection`, `dayT`, `positionAt`, Task 2's functions.
- Produces: `showCard()`, which builds the card from `state.sel`; `updateCard()`, called each frame, which changes only the altitude, "Seen" and loading lines, and only when their text changes. A `#follow` button, `hidden` until Task 5.

- [ ] **Step 1: Flight view**, as the spec draws it. An unknown airport's `?` has the title `Not seen: outside the region, or out of coverage`. An empty callsign reads `No callsign`, in the default face. With no type, there is no comma after the callsign. While `!day.settled`, a last line reads `Still loading this day…`. `Others here` shows only when `matches.length > 1`.

- [ ] **Step 2: Others view.** `‹ Back`, then a button per match: callsign, `FROM → TO`, type, in pick order, with `aria-current="true"` on the selected one, which also reads `(selected)`. Scrolls past eight rows. `pointerenter` and `focus` set `state.preview`; `pointerleave`, `blur`, choosing a row and leaving the view clear it. Choosing calls `select(match, matches)` with the same `matches`, so the list survives, and returns to the flight view with focus on `Others here`.

- [ ] **Step 3: Closing.** `×` (`aria-label="Clear the selected flight"`) clears. In the window `keydown` handler, Escape clears a selection if there is one; otherwise it does what it does now. `setHidden` also toggles `hidden` as a class on `#card`, as it does for `#legend`; the path stays.

- [ ] **Step 4: Style.** Right `18px`, bottom `46px`, `--overlay` background, buttons as in `#ui`, a `.code` class for B612 Mono. Under 640 px: left and right `6px`, bottom `66px`, or above the altitude key when that shows (`body:has(#legend:not([hidden]))`). `setDates` calls `showCard()`.

- [ ] **Step 5: Check in the browser**
  - The card matches the spec's two sketches, with no `·`. Inspect the fonts: B612 Mono only on callsigns and airport codes.
  - Switch Dates: the "Seen" line changes between `… PM EST` and `…Z`, agreeing with the clock.
  - With `?airline=VIR&into=SFO`, click `VIR19Z`: route `? → SFO`, with the tooltip.
  - Zoomed out over the east coast, go through Others here by mouse and by keyboard: previews follow, and the list survives a choice.
  - `H` hides the card and keeps the path; Escape clears. At 390 px wide, with the altitude key on, nothing overlaps.

- [ ] **Step 6: Commit** `Player: a card for the selected flight, with the others at that spot`

---

### Task 5: Hover and follow

**Files:**
- Modify: `web/app.js`, `web/index.html` (`<div id="hover" class="overlay" hidden>`), `web/style.css`

**Interfaces:**
- Consumes: `pickAt`, `state.sel`, `dayT`, `positionAt`, `flightInfo`, the `#follow` button.

- [ ] **Step 1: Hover.** Remember the last mouse position over the canvas (`pointerType === "mouse"`, no button down). In `frame()`, at most every 100 ms and only when the pointer, time or view has changed, call `pickAt`. On a hit, give `#map` a class with `cursor: pointer`, and show `#hover` 14 px right of and below the pointer (flipped at the window's edges): the callsign in B612 Mono, or `No callsign`, then ` +3` if there are three others. Clear it on `pointerleave`, on dragging, and while the controls are hidden.

- [ ] **Step 2: Follow.** Show the button; it toggles `state.sel.follow`, with `aria-pressed`. Turning it on raises `state.zoom` to 6 if lower. Each frame while on, before `draw()`, centre on `positionAt(path, T)` with `T` = `dayT(day)` held between `path.start` and `path.end`. `clampCenter()` schedules a hash write, so split the clamping from `noteView()` and call only the clamping here. Turning it on calls `noteView()` once, and pausing already does. A drag of 6 px or more, `fitView(true)`, `readHash()`, or choosing another flight turns it off.

- [ ] **Step 3: Check in the browser**
  - Hovering while playing stays smooth: in the performance panel, a pick takes under 10 ms on the US day.
  - Follow a flight to its end: the view rests there. It carries on over a coverage gap. Wheel zoom keeps the plane centred; a drag stops following.
  - While following and playing, the address doesn't change; pausing writes the time and view, and reloading that link gives the same view.
  - From `/us/2026-12-09?end=next`, follow a flight across 03:00: the selection clears about 15 minutes of data later, with no error.

- [ ] **Step 4: Commit** `Player: callsign on hover; follow the selected flight`

---

### Task 6: Documentation and the final check

**Files:**
- Modify: `web/index.html` (shortcuts), `web/about/index.html`, `CLAUDE.md`

- [ ] **Step 1: Shortcuts dialog.** Add `Click` / `Identify a trace` before `Double-click`, and `Esc` / `Clear the selected flight` after `?`.

- [ ] **Step 2: About page.** In the controls table, add the same click row. In the Visual Guide, replace "Light aircraft, helicopters and most military traffic are left out." with "Light aircraft and helicopters are left out. The categories go by weight, so military transports such as the C-130 and C-17 are included." After the paragraph on airlines and types, add: "Click a trace to see its callsign, aircraft type, airports and whole path. The callsign is what the aircraft broadcasts, and isn't always the flight number on a ticket: Virgin Atlantic's VS19 flies as VIR19Z. A ? means the airport wasn't seen, because it is outside the region or out of coverage."

- [ ] **Step 3: `CLAUDE.md`.** One bullet under "Browser player": picking (`pick.js`, scored by distance and age, filter respected), the two-view card (`card.js`), the `#path` canvas, follow, and that a selection is a day plus a row, so it ends when the day is dropped. Under Tests: `tests/*.test.mjs` run through `test_web_js.py` and skip without Node 22.

- [ ] **Step 4: Run everything**: `tests/run.sh`. Expected: all pass; only the tests that need `../t100` or `../airportcity` data may skip. Then repeat Task 3's and Task 4's browser checks on `/europe/2026-12-10`.

- [ ] **Step 5: Commit** `Document identifying a trace`, and push the branch. A merge to `main` touching `web/` deploys the live site, so merging is the owner's decision.
