import test from "node:test";
import assert from "node:assert/strict";
import { ending, flightInfo, timeText, seenText, durationText, altText } from "../web/card.js";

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

test("after its last position: landed, or where it was last seen", () => {
  assert.equal(altText(null, 38000, { landed: true, at: 600 }), "Landed, highest 38,000 ft");
  assert.equal(altText(null, 26000, { landed: false, at: 12200 }), "Last seen at 12,200 ft, highest 26,000 ft");
  assert.equal(altText(null, 26000, { landed: false, at: null }), "Last seen, highest 26,000 ft");
  assert.equal(altText(null, null, { landed: true, at: null }), "Landed");
});

test("a flight has ended only once it is past its last position, unless the end of the data cut it off", () => {
  const path = { start: 100, end: 5000, pieces: [{ t: [100], alt: [400] }, { t: [4000, 5000], alt: [9000, 12200] }] };
  assert.equal(ending(path, 5000, "SFO", 86400), null);
  assert.equal(ending(path, 50, "SFO", 86400), null);
  assert.deepEqual(ending(path, 5001, "SFO", 86400), { landed: true, at: 12200 });
  assert.deepEqual(ending(path, 5001, "?", 86400), { landed: false, at: 12200 });
  assert.equal(ending(path, 5001, "SFO", 5030), null);   // cut by the end of the day: still flying, as far as we know
  assert.equal(ending(path, 5001, "?", 5030), null);
  path.pieces[1].alt[1] = 0;
  assert.equal(ending(path, 5001, "?", 86400).at, null);
});
