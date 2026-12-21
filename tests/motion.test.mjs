import assert from "node:assert/strict";
import { test } from "node:test";
import { climbs, directionRgb, WHEEL } from "../web/motion.js";

test("climbing, level and descending segments", () => {
  assert.deepEqual([...climbs([0, 600, 1200, 1800], [0, 20000, 20000, 5000])], [0, 1, 0, -1]);
});

test("a 200 ft step over a few seconds of level flight is not a climb", () => {
  assert.deepEqual([...climbs([0, 100, 105, 200, 300], [100, 100, 101, 101, 101], 0, 5, 200)], [0, 0, 0, 0, 0]);
});

test("short segments of a steady climb all climb", () => {
  const t = Array.from({ length: 40 }, (_, i) => i * 5), alt = t.map((s) => Math.round((s * 25) / 200));
  assert.ok([...climbs(t, alt, 0, 40, 200)].slice(1).every((c) => c === 1));
});

test("a range is one leg, whatever lies either side", () => {
  assert.deepEqual([...climbs([0, 60, 0, 60, 0, 60], [0, 9000, 5000, 5000, 9000, 0], 2, 4)], [0, 0]);
});

test("repeated times don't break it", () => {
  assert.deepEqual([...climbs([5, 5], [0, 1000])], [0, 0]);
});

test("the wheel: north red, 60 yellow, 120 green, 240 blue", () => {
  const at = (deg) => directionRgb(Math.sin((deg * Math.PI) / 180), Math.cos((deg * Math.PI) / 180));
  for (const k of [0, 1, 2, 4]) at(k * 60).forEach((c, i) => assert.ok(Math.abs(c - WHEEL[k][i]) <= 1));
});
