import test from "node:test";
import assert from "node:assert/strict";
import { bars, crop, rank, regular, route, typical } from "../web/holding-lib.js";

const DAYS = Array.from({ length: 30 }, (_, i) => `2026-11-${String(i + 1).padStart(2, "0")}`);

test("route reads the section, region, area and day", () => {
  assert.deepEqual(route("/holding"), { region: null, code: null, date: null });
  assert.deepEqual(route("/holding/"), { region: null, code: null, date: null });
  assert.deepEqual(route("/holding/index.html"), { region: null, code: null, date: null });
  assert.deepEqual(route("/holding/us"), { region: "us", code: null, date: null });
  assert.deepEqual(route("/holding/us/JFK/"), { region: "us", code: "jfk", date: null });
  assert.deepEqual(route("/holding/europe/lhr/2026-11-12"), { region: "europe", code: "lhr", date: "2026-11-12" });
  assert.deepEqual(route("/holding/us/jfk/yesterday"), { region: null, code: null, date: null });
  assert.deepEqual(route("/us/2026-11-12"), { region: null, code: null, date: null });
});

test("regular means holding on at least 7 of the last 28 processed days", () => {
  const on = (n) => ({ days: Object.fromEntries(DAYS.slice(-n).map((d) => [d, [10, 1, 1, 10]])) });
  assert.equal(regular(on(7), DAYS), true);
  assert.equal(regular(on(6), DAYS), false);
  // days before the last 28 don't count
  const old = { days: Object.fromEntries(DAYS.slice(0, 7).map((d) => [d, [10, 1, 1, 10]])) };
  assert.equal(regular(old, DAYS), false);
});

test("typical is the median daily minutes over the last 28 days, empty days counting as 0", () => {
  const area = { days: Object.fromEntries(DAYS.slice(-15).map((d) => [d, [40, 2, 1, 20]])) };
  assert.equal(typical(area, DAYS), 40);
  const sparse = { days: { [DAYS[29]]: [90, 3, 2, 50] } };
  assert.equal(typical(sparse, DAYS), 0);
});

test("rank orders a day's areas by score, then minutes", () => {
  const index = { areas: { jfk: { name: "New York" }, atl: { name: "Atlanta" }, ord: { name: "Chicago" } } };
  const day = {
    areas: {
      jfk: { minutes: 90, usual: { minutes: 30 }, score: 60, image: "img/a.png" },
      atl: { minutes: 50, usual: null, score: 50, image: null },
      ord: { minutes: 70, usual: { minutes: 20 }, score: 50, image: null },
    },
  };
  const r = rank(index, day);
  assert.deepEqual(r.map((a) => a.code), ["jfk", "ord", "atl"]);
  assert.deepEqual(r[0], { code: "jfk", name: "New York", minutes: 90, usual: 30, score: 60, image: "img/a.png" });
  assert.equal(r[2].usual, null);
});

test("bars are proportional to minutes, with empty days at height 0", () => {
  const area = { days: { [DAYS[0]]: [100, 1, 1, 1], [DAYS[2]]: [50, 1, 1, 1] } };
  const b = bars(area, DAYS.slice(0, 4), 400, 100);
  assert.equal(b.length, 4);
  assert.deepEqual(b.map((x) => x.h), [100, 0, 50, 0]);
  assert.deepEqual(b.map((x) => x.x), [0, 100, 200, 300]);
  assert.equal(b[0].w, 100);
  assert.equal(b[1].date, DAYS[1]);
});

test("crop pads the points' box, and never collapses to nothing", () => {
  assert.deepEqual(crop([[0, 0], [100, 50]], 0.1), [-10, -5, 110, 55]);
  const [x0, y0, x1, y1] = crop([[5, 5]], 0.1, 20000);
  assert.deepEqual([x1 - x0, y1 - y0], [20000, 20000]);
  assert.equal((x0 + x1) / 2, 5);
});
