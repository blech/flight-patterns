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
