import test from "node:test";
import assert from "node:assert/strict";
import { candidates, clears, fitPath, flightPath, isCurrent, needsEnds, positionAt } from "../web/pick.js";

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

test("a second click clears: on the selected flight, or where it was picked from the list", () => {
  const d = {}, other = {}, m = (row, day = d) => ({ day, row });
  const sel = { day: d, row: 2 };
  assert.equal(clears([m(2), m(1)], sel, false), true);      // the best match is the selected one
  assert.equal(clears([m(1), m(2)], sel, false), false);     // a neighbour is nearer: select that
  assert.equal(clears([m(1), m(2)], sel, true), true);       // the same spot, B chosen from the list
  assert.equal(clears([m(1)], sel, true), false);            // same spot, but the flight has moved on
  assert.equal(clears([m(2, other)], sel, false), false);    // the same row of another day
  assert.equal(clears([m(2)], null, true), false);
  assert.equal(clears([], sel, true), false);
});

test("a flight is current from its first position until its trail has faded", () => {
  const p = { start: 1000, end: 2000 };
  assert.deepEqual([999, 1000, 2000, 2900, 2901].map((T) => isCurrent(p, T, 900)), [false, true, true, true, false]);
});

test("fitting a path: centred in the roomier free area, at the zoom that fills it", () => {
  const path = { pieces: [{ x: [0, 1000], y: [0, 0] }, { x: [500], y: [100] }] };   // 1000 m by 100 m
  const window = [1000, 800], fit = 0.1;                                            // CSS px per metre at zoom 1
  const wide = [0, 100, 1000, 500], tall = [0, 100, 600, 800];
  const v = fitPath(path, window, [tall, wide], fit, 64);
  assert.ok(Math.abs(v.zoom - 10) < 1e-9);                 // 1000 px over 1000 m, not the tall area's 600
  assert.deepEqual(v.center.map(Math.round), [500, -50]);  // the area's middle is 100 px above the window's: 100 m
  assert.equal(fitPath(path, window, [wide], fit, 4).zoom, 4);
  const point = fitPath({ pieces: [{ x: [5], y: [5] }] }, window, [[0, 0, 1000, 800]], fit, 64);
  assert.deepEqual(point, { zoom: 64, center: [5, 5] });
  assert.equal(fitPath({ pieces: [{ x: [0, 1e6], y: [0, 0] }] }, window, [wide], fit, 64).zoom, 1);
});

// path ends, as app.js keeps them: one chunk-shaped block, its times in 32 bits from the day's start
function withEnds(d, runs) {
  const c = chunk(0, runs);
  c.cpu.t = Int32Array.from(runs.flatMap(([, p]) => p), (p) => p[0]);
  return { ...d, ends: c };
}

test("a path runs on past both ends of the day", () => {
  const d = withEnds(day(chunk(0, [[7, [[0, 100, 100], [3600, 900, 100]]]])),
    [[7, [[-50000, 10, 100], [0, 100, 100]]], [8, [[-10, 5, 5], [0, 6, 6]]], [7, [[3600, 900, 100], [90000, 2000, 100]]]]);
  const p = flightPath(d, 7);
  assert.equal(p.pieces.length, 1);
  assert.deepEqual(p.pieces[0].t, [-50000, 0, 3600, 90000]);
  assert.deepEqual([p.start, p.end], [-50000, 90000]);
  assert.equal(flightPath({ ...d, ends: null }, 7).start, 0);
});

test("path ends are for the selected path, not for clicks", () => {
  const d = withEnds(day(chunk(0, [[7, [[0, 100, 100], [3600, 900, 100]]]])), [[7, [[-600, 100, 9000], [0, 100, 100]]]]);
  assert.deepEqual(rows(candidates(d, 100, [100, 9000], opts)), []);
});

test("only a path cut by the day needs its ends", () => {
  assert.ok(needsEnds({ start: 60, end: 5000 }, 86400));
  assert.ok(needsEnds({ start: 5000, end: 86340 }, 86400));
  // lost over 03:00 and found again: flights.py joins gaps of up to two hours
  assert.ok(needsEnds({ start: 7000, end: 40000 }, 86400));
  assert.ok(needsEnds({ start: 40000, end: 86400 - 7000 }, 86400));
  assert.ok(!needsEnds({ start: 7400, end: 86400 - 7400 }, 86400));
});

test("an altitude band finds only the part of a segment inside it", () => {
  // climbing from 0 to 40,000 ft along x = 0..10000 m: 10,000 ft is reached at x = 2500
  const d = day(chunk(0, [[1, [[0, 0, 1000, 0], [900, 10000, 1000, 200]]]]));
  const low = { ...opts, band: [0, 10000] }, high = { ...opts, band: [20000, Infinity] };
  assert.equal(candidates(d, 900, [1000, 1000], low).length, 1);
  assert.equal(candidates(d, 900, [5000, 1000], low).length, 0);
  assert.equal(candidates(d, 900, [1000, 1000], high).length, 0);
  assert.equal(candidates(d, 900, [8000, 1000], high).length, 1);
  // just past the band's edge, the distance is to the edge
  const [m] = candidates(d, 900, [2550, 1000], low);
  assert.ok(Math.abs(m.px - 5) < 1e-6);
  // no band: as before
  assert.equal(candidates(d, 900, [5000, 1000], opts).length, 1);
});

test("a level segment is in a band or not as a whole", () => {
  const d = day(chunk(0, [[1, [[0, 0, 1000, 175], [900, 9000, 1000, 175]]]]));
  assert.equal(candidates(d, 900, [4500, 1000], { ...opts, band: [20000, Infinity] }).length, 1);
  assert.equal(candidates(d, 900, [4500, 1000], { ...opts, band: [0, 10000] }).length, 0);
});
