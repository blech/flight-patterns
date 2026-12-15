import test from "node:test";
import assert from "node:assert/strict";
import { airportPages, continuations, ending, farEnd, flightInfo, localDay, otherParts, timeText, seenText, durationText, altText } from "../web/card.js";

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
  assert.deepEqual(ending(path, 5001, "SFO", 86400), { landed: true, at: 12200, far: null });
  assert.deepEqual(ending(path, 5001, "?", 86400), { landed: false, at: 12200, far: null });
  assert.equal(ending(path, 5001, "SFO", 5030), null);   // cut by the end of the day: still flying, as far as we know
  assert.equal(ending(path, 5001, "?", 5030), null);
  path.pieces[1].alt[1] = 0;
  assert.equal(ending(path, 5001, "?", 86400).at, null);
});

test("a flight that carries on into another region: where and when it landed, not that it landed here", () => {
  const flights = { links: { regions: ["neasia", "us"], origin: [[3, 0, 50]], dest: [[7, 1, 1796842320], [9, 0, 60]] } };
  assert.deepEqual(farEnd(flights, 7), { region: "us", t: 1796842320 });
  assert.equal(farEnd(flights, 3), null);   // it came from another region, but ends in this one
  assert.equal(farEnd({}, 7), null);        // an export from before links

  const path = { start: 100, end: 5000, pieces: [{ alt: [38000, 36000] }] }, far = { place: "US", time: "6:52 PM GMT" };
  assert.equal(ending(path, 5000, "SFO", 86400, far), null);
  const landed = ending(path, 5001, "SFO", 86400, far), lost = ending(path, 5001, "?", 86400, far);
  assert.equal(altText(null, 38000, landed), "Landed in US at 6:52 PM GMT, highest 38,000 ft");
  assert.equal(altText(null, 38000, lost), "Last seen in US at 6:52 PM GMT, highest 38,000 ft");
  // leaving just before the day's end isn't being cut off by it: the link says where it went
  assert.equal(altText(null, null, ending(path, 5001, "SFO", 5030, far)), "Landed in US at 6:52 PM GMT");
});

test("seen on two dates names both", () => {
  const from = Date.UTC(2026, 11, 11, 4, 2), to = Date.UTC(2026, 11, 11, 6, 20);  // 11:02 PM to 1:20 AM in New York
  assert.equal(plain(seenText(from, to, NY, "text")), "Seen Dec 10, 11:02 PM to Dec 11, 1:20 AM EST, 2h 18m");
  assert.equal(seenText(from, to, NY, "iso"), "Seen 04:02Z to 06:20Z, 2h 18m");
  const late = Date.UTC(2026, 11, 10, 23, 2), early = Date.UTC(2026, 11, 11, 1, 20);
  assert.equal(seenText(late, early, NY, "iso"), "Seen 2026-12-10 23:02Z to 2026-12-11 01:20Z, 2h 18m");
  assert.equal(plain(seenText(late, early, NY, "text")), "Seen 6:02 PM to 8:20 PM EST, 2h 18m");
});

test("an airport's page on t100.husk.org: the European one first, and none for a code it doesn't know", () => {
  const pages = airportPages({ europe: "LHR SAW", t100: "ATL JFK" });
  assert.equal(pages("LHR"), "https://t100.husk.org/airports/europe/LHR");
  assert.equal(pages("JFK"), "https://t100.husk.org/airports/JFK");
  assert.equal(pages("ECN"), null);
  assert.equal(pages("?"), null);
});

test("a flight's parts on other maps", () => {
  const flights = { links: { regions: ["neasia", "us"], origin: [[3, 1, 100], [7, 0, 200]], dest: [[7, 1, 300]] } };
  assert.deepEqual(otherParts(flights, 3), [{ end: "origin", region: "us", t: 100 }]);
  assert.deepEqual(otherParts(flights, 7), [{ end: "origin", region: "neasia", t: 200 }, { end: "dest", region: "us", t: 300 }]);
  assert.deepEqual(otherParts(flights, 1), []);
  assert.deepEqual(otherParts({}, 3), []);
});

test("the local day a time falls in runs from 03:00", () => {
  const at = (...utc) => Date.UTC(...utc) / 1000;
  assert.equal(localDay(at(2026, 10, 8, 23, 30), NY), "2026-11-08");
  assert.equal(localDay(at(2026, 10, 10, 7, 59), NY), "2026-11-09");
  assert.equal(localDay(at(2026, 10, 10, 8, 0), NY), "2026-11-10");
  assert.equal(localDay(at(2026, 10, 9, 18, 0), "Asia/Tokyo"), "2026-11-10");
  assert.equal(localDay(at(2027, 0, 1, 2, 0), "Europe/London"), "2026-12-31");
  assert.equal(localDay(at(2026, 2, 8, 7, 0), NY), "2026-03-08");   // the clocks go forward: 03:00 EDT
});

test("the flights a flight continued from and as", () => {
  const flights = { continues: { next: [[3, "SFO", 1795030000], [5, "?", 1795031000]], prev: [[3, "MCI", 1795000000]] } };
  assert.deepEqual(continuations(flights, 3), [
    { end: "prev", airport: "MCI", t: 1795000000 }, { end: "next", airport: "SFO", t: 1795030000 }]);
  assert.deepEqual(continuations(flights, 5), [{ end: "next", airport: "?", t: 1795031000 }]);
  assert.deepEqual(continuations(flights, 1), []);
  assert.deepEqual(continuations({}, 3), []);   // an export from before continuations
});
