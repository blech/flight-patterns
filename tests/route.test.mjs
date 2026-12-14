import test from "node:test";
import assert from "node:assert/strict";
import { pathFor, routeName } from "../web/route.js";

// the index is sorted by name; Japan's newest (partial) day is dated a day ahead of the others'
const NAMES = ["2026-12-12-europe", "2026-12-12-neasia", "2026-12-12-us", "2026-12-13-europe", "2026-12-13-neasia",
  "2026-12-13-us", "2026-12-14-neasia"];
const at = (pathname, search = "", names = NAMES) => routeName(names, { pathname, search });

test("with no region, the latest US day, even if another region has a later one", () => {
  assert.deepEqual(at("/"), { name: "2026-12-13-us" });
  assert.deepEqual(at("/index.html"), { name: "2026-12-13-us" });
});

test("with no region and no US days, the latest of any region", () => {
  assert.deepEqual(at("/", "", ["2026-12-12-neasia", "2026-12-13-europe"]), { name: "2026-12-13-europe" });
  assert.equal(at("/", "", []).name, undefined);
});

test("a region alone is its latest day; with a date, that day", () => {
  assert.deepEqual(at("/neasia"), { name: "2026-12-14-neasia" });
  assert.deepEqual(at("/europe/"), { name: "2026-12-13-europe" });
  assert.deepEqual(at("/europe/2026-12-12"), { name: "2026-12-12-europe" });
});

test("a day or region not listed: the region's latest, or the US's", () => {
  assert.deepEqual(at("/neasia/2020-01-01"), { name: "2026-12-14-neasia", unlisted: true, path: "/neasia" });
  assert.deepEqual(at("/world"), { name: "2026-12-13-us", unlisted: true, path: "/" });
});

test("an old ?data= link names its day", () => {
  assert.deepEqual(at("/", "?data=2026-12-12-neasia"), { name: "2026-12-12-neasia", rewrite: true });
});

test("an address with a time or a flight names its day; otherwise the path stays as it is", () => {
  const day = "2026-12-13-us";
  for (const p of ["/", "/us", "/us/", "/index.html"]) {
    assert.equal(pathFor(p, day, true), "/us/2026-12-13");
    assert.equal(pathFor(p, day, false), p);
  }
  assert.equal(pathFor("/us/2026-12-13", day, true), "/us/2026-12-13");
  assert.equal(pathFor("/us/2026-12-13", day, false), "/us/2026-12-13");
});
