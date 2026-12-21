import test from "node:test";
import assert from "node:assert/strict";
import { divBox, divClusters, divCounts, divEnd, divFlights, divGroups, divRows, divStart } from "../web/diversions.js";

// as export_web.py writes diversions-<h>.json
const DIV = {
  flights: [
    { row: 5, level: "likely", reason: "diverted", origin: "ORD", expected: "SFO", dest: "FAT", landed: 1000, next: 9, holds: 1 },
    { row: 6, level: "possible", reason: "one-off", origin: "ATL", expected: "SFO", dest: "OAK", landed: 1500, next: -1, holds: 0 },
    { row: 7, level: "likely", reason: "returned", origin: "DEN", expected: "SAN", dest: "DEN", landed: 2000, next: 8, holds: 0 },
    { row: 2, level: "likely", reason: "diverted", origin: "JFK", expected: "SFO", dest: "SMF", landed: 3000, next: 4, holds: 0 },
  ],
  clusters: {
    SFO: { likely: 2, possible: 1, box: [0, 0, 100, 50], start: 400 },
    SAN: { likely: 1, possible: 0, box: [200, -40, 300, 10], start: 1400 },
  },
};

test("a cluster's flights: likely ones, possible too if asked, in order of landing", () => {
  assert.deepEqual(divFlights(DIV, "SFO", false).map((f) => f.row), [5, 2]);
  assert.deepEqual(divFlights(DIV, "SFO", true).map((f) => f.row), [5, 6, 2]);
  assert.deepEqual(divFlights(DIV, "", false).map((f) => f.row), [5, 7, 2]);
  assert.deepEqual(divFlights(DIV, "LAX", false), []);
  assert.deepEqual(divFlights(null, "", true), []);
});

test("the rows drawn: the diverted flights and the flights they carried on as", () => {
  assert.deepEqual([...divRows(divFlights(DIV, "SFO", false))].sort((a, b) => a - b), [2, 4, 5, 9]);
  assert.deepEqual([...divRows(divFlights(DIV, "SFO", true))].sort((a, b) => a - b), [2, 4, 5, 6, 9]);
});

test("clusters by size, likely first; possible-only ones only when asked", () => {
  const more = { ...DIV, clusters: { ...DIV.clusters, BOS: { likely: 0, possible: 4, box: null, start: 0 } } };
  assert.deepEqual(divClusters(more, false).map((c) => c.airport), ["SFO", "SAN"]);
  assert.deepEqual(divClusters(more, true).map((c) => [c.airport, c.n]), [["BOS", 4], ["SFO", 3], ["SAN", 1]]);
  assert.deepEqual(divClusters(null, true), []);
});

test("the box and start of one cluster, or of the whole day's", () => {
  assert.deepEqual(divBox(DIV, "SFO", false), [0, 0, 100, 50]);
  assert.deepEqual(divBox(DIV, "", false), [0, -40, 300, 50]);
  assert.equal(divBox(DIV, "LAX", false), null);
  assert.equal(divStart(DIV, "SAN", false), 2000 - 3600);
  assert.equal(divStart(DIV, "", false), 1000 - 3600);
  assert.equal(divStart({ ...DIV, flights: DIV.flights.slice(1) }, "SFO", false), 3000 - 3600);  // not the possible one
  assert.equal(divStart({ ...DIV, flights: DIV.flights.slice(1) }, "SFO", true), 1500 - 3600);
  assert.equal(divStart(DIV, "LAX", false), null);
});

test("start: a little before the first shown flight came into its box; without that, an hour before it landed", () => {
  const div = { ...DIV, flights: DIV.flights.map((f, i) => ({ ...f, entered: i === 0 ? 100 : f.landed - 50 })) };
  assert.equal(divStart(div, "SFO", false), 100 - 600);
  assert.equal(divStart(div, "SAN", false), 1950 - 600);
  assert.equal(divStart(DIV, "SAN", false), 2000 - 3600);  // an older export, without entered
});

test("end: when the last shown onward flight landed, or the last diversion if none flew on", () => {
  const div = { ...DIV, flights: DIV.flights.map((f) => ({ ...f, onward_landed: f.next >= 0 ? f.landed + 5000 : null })) };
  assert.equal(divEnd(div, "SFO", false), 3000 + 5000);
  assert.equal(divEnd(div, "SFO", true), 3000 + 5000);
  assert.equal(divEnd({ ...div, flights: div.flights.slice(1, 2) }, "SFO", true), 1500);
  assert.equal(divEnd(div, "LAX", false), null);
});

test("clusters grouped by how many diverted, biggest first", () => {
  const c = (airport, n) => ({ airport, n });
  assert.deepEqual(divGroups([c("JFK", 36), c("EWR", 30), c("LGA", 22), c("PHL", 9), c("ORD", 9), c("SFO", 2),
    c("BOS", 2), c("IAD", 1)]).map((g) => [g.n, g.clusters.map((x) => x.airport)]),
  [[36, ["JFK"]], [30, ["EWR"]], [22, ["LGA"]], [9, ["PHL", "ORD"]], [2, ["SFO", "BOS"]], [1, ["IAD"]]]);
});

test("the tally: still to land elsewhere, then in the air again, then complete; none while on the ground between", () => {
  const div = { ...DIV, flights: DIV.flights.map((f) => ({ ...f, onward_landed: f.next >= 0 ? f.landed + 500 : null })) };
  const continues = { next: [[5, "SFO", 1200], [7, "SAN", 2200], [2, "SFO", 3200]], prev: [] };
  const at = (airport, possible, t) => Object.values(divCounts(div, airport, possible, t, continues));
  assert.deepEqual(divCounts(div, "SFO", false, 0, continues), { diverting: 2, continuing: 0, complete: 0 });
  assert.deepEqual(at("SFO", false, 999), [2, 0, 0]);
  assert.deepEqual(at("SFO", false, 1000), [1, 0, 0]);  // the first has landed at its alternate
  assert.deepEqual(at("SFO", false, 1200), [1, 1, 0]);  // and left it
  assert.deepEqual(at("SFO", false, 1500), [1, 0, 1]);  // and reached its airport
  assert.deepEqual(at("SFO", true, 1400), [2, 1, 0]);
  assert.deepEqual(at("SFO", true, 9999), [0, 0, 2]);   // the possible one never flew on
  assert.deepEqual(at("", false, 9999), [0, 0, 3]);
  assert.deepEqual(Object.values(divCounts(div, "SFO", false, 1000)), [1, 1, 0]);  // no departure times: from landing
  const left = { ...div, flights: div.flights.map((f) => ({ ...f, onward_left: f.landed + 300 })) };
  assert.deepEqual(Object.values(divCounts(left, "SFO", false, 1200, continues)), [1, 0, 0]);  // onward_left first
});
