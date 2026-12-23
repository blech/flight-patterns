import test from "node:test";
import assert from "node:assert/strict";
import { dayPath, diversionDays, pathFor, routeName, sectionDays } from "../web/route.js";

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

test("/diversions/<region>/<date>/<airport>: a day's diversions to one airport; without it, all of the day's", () => {
  assert.deepEqual(at("/diversions/us/2026-12-12/SFO"), { name: "2026-12-12-us", diversions: "SFO" });
  assert.deepEqual(at("/diversions/us/2026-12-12/sfo/"), { name: "2026-12-12-us", diversions: "SFO" });
  assert.deepEqual(at("/diversions/us/2026-12-12"), { name: "2026-12-12-us", diversions: "" });
  assert.deepEqual(at("/diversions/europe"), { name: "2026-12-13-europe", diversions: "" });
  assert.deepEqual(at("/diversions"), { name: "2026-12-13-us", diversions: "" });
});

test("diversions on a day not listed: the region's latest, still diversions", () => {
  assert.deepEqual(at("/diversions/us/2020-01-01/SFO"),
    { name: "2026-12-13-us", diversions: "", unlisted: true, path: "/diversions/us" });
  assert.deepEqual(at("/diversions/world/2026-12-12"),
    { name: "2026-12-13-us", diversions: "", unlisted: true, path: "/diversions" });
});

test("a diversions address keeps naming its day and airport", () => {
  assert.equal(dayPath("2026-12-13-us", "SFO"), "/diversions/us/2026-12-13/SFO");
  assert.equal(dayPath("2026-12-13-us", ""), "/diversions/us/2026-12-13");
  assert.equal(dayPath("2026-12-13-us"), "/us/2026-12-13");
  assert.equal(pathFor("/diversions/us", "2026-12-13-us", true, ""), "/diversions/us/2026-12-13");
  assert.equal(pathFor("/diversions/us", "2026-12-13-us", false, ""), "/diversions/us");
});

test("diversions pages offer only the days with a diversions file; an old index without the list, every day", () => {
  const index = { datasets: NAMES, diversions: ["2026-12-12-us", "2026-12-12-europe"] };
  const loc = { pathname: "/diversions/us", search: "" };
  assert.deepEqual(diversionDays(index, loc), ["2026-12-12-europe", "2026-12-12-us"]);
  assert.equal(routeName(diversionDays(index, loc), loc).name, "2026-12-12-us");
  assert.deepEqual(diversionDays(index, { pathname: "/us", search: "" }), NAMES);  // the ordinary pages: all
  assert.deepEqual(diversionDays({ datasets: NAMES }, loc), NAMES);
  assert.deepEqual(diversionDays({ datasets: NAMES, diversions: [] }, loc), NAMES);  // none at all: don't go blank
});

test("/events/<region>/<date>/<code>: one event; without a code, the day's events", () => {
  assert.deepEqual(at("/events/us/2026-12-12/SFO"), { name: "2026-12-12-us", events: "SFO" });
  assert.deepEqual(at("/events/us/2026-12-12/jfk-2/"), { name: "2026-12-12-us", events: "JFK-2" });
  assert.deepEqual(at("/events/us/2026-12-12"), { name: "2026-12-12-us", events: "" });
  assert.deepEqual(at("/events/europe"), { name: "2026-12-13-europe", events: "" });
  assert.deepEqual(at("/events/us/2020-01-01/SFO"),
    { name: "2026-12-13-us", events: "", unlisted: true, path: "/events/us" });
});

test("an events address keeps naming its day and event", () => {
  assert.equal(dayPath("2026-12-12-us", "JFK-2", "events"), "/events/us/2026-12-12/JFK-2");
  assert.equal(dayPath("2026-12-12-us", "", "events"), "/events/us/2026-12-12");
  assert.equal(pathFor("/events/us/2026-12-12/SFO", "2026-12-12-us", true, "SFO", "events"),
    "/events/us/2026-12-12/SFO");
});

test("the events pages offer only days with an events file", () => {
  const index = { datasets: NAMES, events: ["2026-12-12-us"], diversions: ["2026-12-13-us"] };
  assert.deepEqual(sectionDays(index, { pathname: "/events/us", search: "" }), ["2026-12-12-us"]);
  assert.deepEqual(sectionDays(index, { pathname: "/diversions/us", search: "" }), ["2026-12-13-us"]);
  assert.deepEqual(sectionDays(index, { pathname: "/us", search: "" }), NAMES);
});
