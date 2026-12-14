import test from "node:test";
import assert from "node:assert/strict";
import { findFlight, flightKey, partKey } from "../web/link.js";

// a day starting 08:00 UTC; flights: [callsign, seconds after the start it was first seen (null: no positions)]
const START = Date.UTC(2026, 11, 9, 8) / 1000;
function day(flights, settled = true) {
  const seen = flights.map(([, t], row) => [row, t]).filter(([, t]) => t !== null).reverse();
  const chunk = (hour, legs) => {
    const here = legs.filter(([, t]) => Math.floor(t / 3600) === hour), t0 = hour * 3600;
    return { t0, cpu: {
      legStart: Uint32Array.from(here, (_, i) => i * 2), legFlight: Int32Array.from(here, ([row]) => row),
      t: Int16Array.from(here.flatMap(([, t]) => [t - t0, t - t0 + 60])),
    } };
  };
  // each flight also has a run an hour later: the first one counts
  return { meta: { start: START }, settled, flights: { columns: { callsign: flights.map(([c]) => c) } },
    chunks: [null, ...Array.from({ length: 24 }, (_, h) => chunk(h, [...seen, ...seen.map(([row, t]) => [row, t + 3600])]))] };
}

test("a callsign used once is the whole name, whether or not the day has loaded", () => {
  assert.equal(flightKey(day([["VIR19Z", 60], ["BAW1", 0]]), 0), "VIR19Z");
  assert.equal(flightKey(day([["VIR19Z", 60], ["BAW1", 0]], false), 0), "VIR19Z");
  assert.equal(flightKey(day([["", 60]]), 0), null);
  assert.equal(flightKey({ ...day([]), flights: { columns: {} } }, 0), null);   // an export from before callsigns
});

test("a repeated callsign: the first that day is the callsign alone, the others add when they were first seen", () => {
  const d = day([["BOE405", 22980], ["BOE405", 600], ["DAL1", 0]]);
  assert.equal(flightKey(d, 1), "BOE405");
  assert.equal(flightKey(d, 0), "BOE405-1423Z");
  assert.equal(flightKey({ ...d, settled: false }, 0), null);   // an earlier one may still arrive
  // a row with no positions can't be clicked, so it doesn't count as the first
  assert.equal(flightKey(day([["BOE405", null], ["BOE405", 600]]), 1), "BOE405");
});

test("finding it again", () => {
  const d = day([["BOE405", 22980], ["BOE405", 600], ["BOE405", 40000], ["DAL1", 0]]);
  for (const row of [0, 1, 2, 3]) assert.equal(findFlight(d, flightKey(d, row)), row);
  assert.equal(findFlight(d, "boe405-1420z"), 0);   // typed, and a few minutes out: the nearest
  assert.equal(findFlight(d, "BOE405-0809Z"), 1);
  assert.equal(findFlight(d, "DAL1-2300Z"), 3);     // the only one, whatever the time
  assert.equal(findFlight(d, "KLM1"), null);
  assert.equal(findFlight(d, ""), null);
  assert.equal(findFlight({ ...d, flights: null }, "DAL1"), null);
});

test("times past midnight UTC belong to the same day", () => {
  const d = day([["BOE405", 600], ["BOE405", 17 * 3600], ["BOE405", 15 * 3600]]);
  assert.equal(flightKey(d, 1), "BOE405-0100Z");
  assert.equal(findFlight(d, "BOE405-0100Z"), 1);
  assert.equal(findFlight(d, "BOE405-2355Z"), 2);
  assert.equal(findFlight(d, "BOE405-0005Z"), 1);
});

test("while the day loads: undefined until it is certain", () => {
  const d = day([["BOE405", 22980], ["BOE405", 600], ["DAL1", 0], ["KLM1", null]], false);
  assert.equal(findFlight(d, "BOE405"), undefined);
  assert.equal(findFlight(d, "DAL1"), 2);
  assert.equal(findFlight(d, "KLM1"), undefined);
  assert.equal(findFlight({ ...d, settled: true }, "KLM1"), null);
  assert.equal(findFlight(d, "AFR1"), null);
});

test("a part in another region: the aircraft, and when it was first or last seen", () => {
  const at = (T) => START + T;
  assert.equal(partKey("AAL20", "aba155", at(1354)), "AAL20-ABA155-0822Z");
  // each flight is seen from its time to an hour and a minute later
  const d = day([["AAL20", 600], ["AAL20", 30000], ["AAL20", 60000], ["AAL20", 30300]]);
  d.flights.columns.icao = ["aba155", "aba155", "aba155", "ab9630"];
  for (const [row, T] of [[0, 600], [1, 30000], [2, 60000]]) {
    for (const t of [T, T + 3660]) assert.equal(findFlight(d, partKey("AAL20", "aba155", at(t))), row);
  }
  assert.equal(findFlight(d, partKey("AAL20", "ab9630", at(30000))), 3);   // the other aircraft, though 1 is nearer
  assert.equal(findFlight(d, "AAL20-ABA155"), 0);
  assert.equal(findFlight(d, "AAL20-FFFFFF-0822Z"), null);
  assert.equal(findFlight({ ...d, settled: false }, "AAL20-ABA155-0822Z"), undefined);
  d.flights.columns.icao[3] = "~b9630a";   // not an ICAO address
  assert.equal(findFlight(d, partKey("AAL20", "~b9630a", at(30000))), 3);
});
