import test from "node:test";
import assert from "node:assert/strict";
import { areaText, dateText, eventPath, filterRows, hoursText, months, queryFor, readQuery, sortRows, spanText }
  from "../web/events-table.js";

// as events_index.py writes web/data/events/<region>/index.json
const row = (code, day, start, hours, arrivals, short, areas = ["San Francisco, CA"], airports = ["SFO", "OAK"]) =>
  ({ code, day, tz: "America/Los_Angeles", areas, airports, start, end: start + hours * 3600,
     arrivals: { total: arrivals, diverted: code === "SFO" ? 0 : 3 }, departures: { to_short: short, to_usual: 100 } });
const ROWS = [
  row("SFO", "2026-11-18", 1795500000, 12.1, 46, 0),
  row("MIA", "2026-12-17", 1797500000, 9.7, 58, 41, ["Miami, FL"], ["MIA", "FLL"]),
  row("JFK", "2026-11-12", 1794900000, 17.3, 214, 346, ["New York City, NY", "Boston, MA"], ["JFK", "EWR", "BOS"]),
];

test("newest first by default; sortable by hours, arrivals and departures either way", () => {
  assert.deepEqual(sortRows(ROWS).map((r) => r.code), ["MIA", "SFO", "JFK"]);
  assert.deepEqual(sortRows(ROWS, "date", "asc").map((r) => r.code), ["JFK", "SFO", "MIA"]);
  assert.deepEqual(sortRows(ROWS, "hours").map((r) => r.code), ["JFK", "SFO", "MIA"]);
  assert.deepEqual(sortRows(ROWS, "arrivals", "asc").map((r) => r.code), ["SFO", "MIA", "JFK"]);
  assert.deepEqual(sortRows(ROWS, "departures").map((r) => r.code), ["JFK", "MIA", "SFO"]);
});

test("filtered by month, and by airport: any code, or the area's name", () => {
  assert.deepEqual(filterRows(ROWS, { month: "2026-11" }).map((r) => r.code), ["SFO", "JFK"]);
  assert.deepEqual(filterRows(ROWS, { airport: "fll" }).map((r) => r.code), ["MIA"]);
  assert.deepEqual(filterRows(ROWS, { airport: "boston" }).map((r) => r.code), ["JFK"]);
  assert.deepEqual(filterRows(ROWS, { airport: " " }).length, 3);
  assert.deepEqual(filterRows(ROWS, { month: "2026-11", airport: "MIA" }), []);
});

test("only events with diversions, if asked", () => {
  assert.deepEqual(filterRows(ROWS, { show: "diverted" }).map((r) => r.code), ["MIA", "JFK"]);
  assert.equal(filterRows(ROWS, { show: "all" }).length, 3);
});

test("months with events, newest first", () => {
  assert.deepEqual(months(ROWS), ["2026-12", "2026-11"]);
});

test("words: the date, the local time span (+1 past midnight), hours, the area", () => {
  assert.equal(dateText("2026-12-17"), "17 Dec 2026");
  // 2026-11-18 10:40 UTC is 02:40 PST
  assert.equal(spanText(Date.UTC(2026, 10, 18, 10, 40) / 1000, Date.UTC(2026, 10, 18, 19, 5) / 1000,
    "America/Los_Angeles"), "02:40 – 11:05");
  assert.equal(spanText(Date.UTC(2026, 10, 18, 22, 0) / 1000, Date.UTC(2026, 10, 19, 9, 30) / 1000,
    "America/Los_Angeles"), "14:00 – 01:30 +1");
  assert.equal(hoursText(0, 12.14 * 3600), "12.1");
  assert.equal(areaText(["Miami, FL"]), "Miami, FL");
  assert.equal(areaText(["New York City, NY", "Boston, MA", "Philadelphia, PA"]), "New York City, NY +2");
  assert.equal(eventPath("us", ROWS[0]), "/events/us/2026-11-18/SFO");
});

test("the query keeps choices that differ from the defaults", () => {
  const d = { region: "us", month: "", airport: "", show: "", sort: "date", dir: "desc" };
  assert.deepEqual(readQuery("?region=europe&airport=LHR&sort=arrivals&dir=asc", d),
    { region: "europe", month: "", airport: "LHR", show: "", sort: "arrivals", dir: "asc" });
  assert.equal(readQuery("?show=diverted", d).show, "diverted");
  assert.equal(readQuery("?show=bogus", d).show, d.show);
  assert.deepEqual(readQuery("?sort=bogus", d), d);
  assert.equal(queryFor({ ...d, month: "2026-12", sort: "hours" }, d), "?month=2026-12&sort=hours");
  assert.equal(queryFor(d, d), "");
});

test("the table shows events with diversions unless the query says all (?show=all)", () => {
  const d = { region: "us", month: "", airport: "", show: "diverted", sort: "date", dir: "desc" };
  assert.equal(readQuery("", d).show, "diverted");
  assert.equal(readQuery("?show=all", d).show, "all");
  assert.equal(readQuery("?show=diverted", d).show, "diverted");   // older links
  assert.equal(queryFor({ ...d, show: "all" }, d), "?show=all");
  assert.equal(queryFor(d, d), "");
});
