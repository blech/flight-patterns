import test from "node:test";
import assert from "node:assert/strict";
import { GONE_S, LABEL_S, MAX_LABELS, crossed, labelText, marks, momentsFor, showing } from "../web/guide.js";

// as attach_events.py writes them
const m = (t, kind, key, row = 5, airport = null) => ({ t, row, airport, kind, text: `${kind} text`, key });
const EV = {
  events: [
    { code: "SFO", moments: [m(3000, "hold", false), m(1000, "go-around", true), m(2000, "turn-away", true)] },
    { code: "SFO-2", moments: [m(20000, "dep-stop", true, -1, "SFO")] },
  ],
};

test("an event's moments in time order, or all of the day's", () => {
  assert.deepEqual(momentsFor(EV, "SFO").map((x) => x.t), [1000, 2000, 3000]);
  assert.deepEqual(momentsFor(EV, "").map((x) => x.t), [1000, 2000, 3000, 20000]);
  assert.deepEqual(momentsFor(null, ""), []);
});

test("the key moments a frame passed: after the last frame, up to and including this one", () => {
  const ms = momentsFor(EV, "");
  assert.deepEqual(crossed(ms, 900, 1000).map((x) => x.t), [1000]);
  assert.deepEqual(crossed(ms, 1000, 1100), []);                       // paused at it: not again
  assert.deepEqual(crossed(ms, 500, 2500).map((x) => x.t), [1000, 2000]);  // a long frame skips none
  assert.deepEqual(crossed(ms, 2500, 3500), []);                       // not key
  assert.deepEqual(crossed(ms, 2500, 1500), []);                       // going back
});

test("labels show from their moment for LABEL_S, newest first, at most MAX_LABELS", () => {
  const ms = momentsFor(EV, "SFO");
  assert.deepEqual(showing(ms, 999), []);
  assert.deepEqual(showing(ms, 1000).map((x) => x.t), [1000]);
  assert.deepEqual(showing(ms, 2100).map((x) => x.t), [2000, 1000].filter((t) => 2100 < t + LABEL_S));
  assert.deepEqual(showing(ms, 3000 + LABEL_S), []);
  const many = Array.from({ length: 10 }, (_, i) => m(100 + i, "hold", false));
  assert.equal(showing(many, 120).length, MAX_LABELS);
  assert.equal(showing(many, 120)[0].t, 109);
});

test("a label's words: the time as the clock shows it, then what happened", () => {
  assert.equal(labelText({ text: "KAL023 turns away for LAX" }, "12:18 PM"), "12:18 PM, KAL023 turns away for LAX");
});

test("an aircraft's label goes GONE_S after it was last seen, as its trail fades (UAL2280 landing at CHS)", () => {
  const ms = [m(1000, "divert", false, 5), m(1000, "dep-stop", true, -1, "MCO")];
  const lastSeen = (x) => (x.row === 5 ? 1000 : undefined);
  assert.deepEqual(showing(ms, 1000 + GONE_S - 1, lastSeen).map((x) => x.kind), ["divert", "dep-stop"]);
  assert.deepEqual(showing(ms, 1000 + GONE_S, lastSeen).map((x) => x.kind), ["dep-stop"]);  // an airport's stays
});

test("the bar's marks: key moments as fractions of the window [lo, hi] (seconds after the day's start)", () => {
  const ms = [m(1500, "go-around", true), m(1600, "hold", false), m(3000, "turn-away", true), m(9000, "recovered", true)];
  // the day starts at 1000; the window is 0 to 4000 after it
  assert.deepEqual(marks(ms, 1000, 0, 4000).map(([f, x]) => [f, x.t]), [[0.125, 1500], [0.5, 3000]]);
  assert.deepEqual(marks(ms, 1000, 0, 0), []);
});
