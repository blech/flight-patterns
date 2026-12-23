import test from "node:test";
import assert from "node:assert/strict";
import { AFTER_S, ENTER_S, evBox, evCounts, evEnd, evEvents, evRows, evStart, evWindow, tallyText } from "../web/events.js";

// as attach_events.py writes events-<h>.json
const f = (row, outcome, first, landed, next = -1, onward_landed = null) =>
  ({ row, outcome, first, landed, next, onward_landed, onward_left: next >= 0 ? landed + 1000 : null,
     origin: "LAX", dest: "FAT", expected: "SFO" });
const EV = {
  events: [
    { code: "SFO", start: 1000, end: 9000, box: [0, 0, 100, 50],
      flights: [f(5, "diverted", 1000, 4000, 9, 8000), f(6, "go-around", 1500, 2500), f(7, "held", 2000, 3000)] },
    { code: "SFO-2", start: 20000, end: 26000, box: [-50, 10, 60, 200], flights: [f(2, "turned back", 20500, 22000, 4, 25000)] },
  ],
};

test("one event by code, or all the day's", () => {
  assert.deepEqual(evEvents(EV, "SFO-2").map((e) => e.code), ["SFO-2"]);
  assert.deepEqual(evEvents(EV, "").map((e) => e.code), ["SFO", "SFO-2"]);
  assert.deepEqual(evEvents(EV, "JFK"), []);
  assert.deepEqual(evEvents(null, ""), []);
});

test("the rows drawn: the event's flights and their onward flights", () => {
  assert.deepEqual([...evRows(EV, "SFO")].sort((a, b) => a - b), [5, 6, 7, 9]);
  assert.deepEqual([...evRows(EV, "")].sort((a, b) => a - b), [2, 4, 5, 6, 7, 9]);
});

test("box, start (ENTER_S before the first symptom) and end", () => {
  assert.deepEqual(evBox(EV, "SFO"), [0, 0, 100, 50]);
  assert.deepEqual(evBox(EV, ""), [-50, 0, 100, 200]);
  assert.equal(evStart(EV, "SFO"), 1000 - ENTER_S);
  assert.equal(evStart(EV, "SFO-2"), 20000 - ENTER_S);
  assert.equal(evEnd(EV, "SFO"), 9000);
  assert.equal(evEnd(EV, ""), 26000);
  assert.equal(evStart(EV, "JFK"), null);
  assert.equal(evBox(EV, "JFK"), null);
});

test("the tally: each flight counted by its outcome once its first symptom has happened", () => {
  assert.deepEqual(evCounts(EV, "SFO", 0), { diverted: 0, turned_back: 0, go_around: 0, held: 0, flew_on: 0 });
  assert.deepEqual(evCounts(EV, "SFO", 1600), { diverted: 1, turned_back: 0, go_around: 1, held: 0, flew_on: 0 });
  // the diverted flight's onward flight left at 5000
  assert.equal(evCounts(EV, "SFO", 4999).flew_on, 0);
  assert.equal(evCounts(EV, "SFO", 5000).flew_on, 1);
  assert.deepEqual(evCounts(EV, "", 30000), { diverted: 1, turned_back: 1, go_around: 1, held: 1, flew_on: 2 });
});

test("tally words leave out the outcomes not seen; nothing yet says so", () => {
  assert.equal(tallyText({ diverted: 12, turned_back: 0, go_around: 3, held: 20 }), "12 diverted, 3 went around, 20 held");
  assert.equal(tallyText({ diverted: 12, turned_back: 0, go_around: 0, held: 0, flew_on: 5 }), "12 diverted, 5 flew on");
  assert.equal(tallyText({ diverted: 0, turned_back: 1, go_around: 0, held: 0 }), "1 turned back");
  assert.equal(tallyText({ diverted: 0, turned_back: 0, go_around: 0, held: 0 }), "no flights affected yet");
});

test("one event's playback bar: ENTER_S before it to AFTER_S after it, within the day (seconds after its start)", () => {
  // the day runs 300 to 30000 UTC
  assert.deepEqual(evWindow(EV, "SFO", 300, 30000), [1000 - ENTER_S - 300, 9000 + AFTER_S - 300]);
  assert.deepEqual(evWindow(EV, "SFO", 900, 30000), [0, 9000 + AFTER_S - 900]);         // it began before the day
  assert.deepEqual(evWindow(EV, "SFO-2", 500, 25500), [20000 - ENTER_S - 500, 25500 - 500]); // runs past the day's end
  assert.equal(evWindow(EV, "", 500, 30000), null);   // all the day's events: the whole day
  assert.equal(evWindow(EV, "JFK", 500, 30000), null);
});
