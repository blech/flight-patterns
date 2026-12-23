// The events pages, /events/<region>/<date>/<code>: one event's affected flights (events-<h>.json, from
// scripts/attach_events.py) and the flights they carried on as, or all of the day's events ("" code). ev is that file's
// contents, or null for a day without one. Page-free, as diversions.js.

export const ENTER_S = 600;  // start this long before the first symptom, so its trail has grown
export const OUTCOMES = [["diverted", "diverted"], ["turned_back", "turned back"], ["go_around", "went around"],
  ["held", "held"]];
const KEY = { diverted: "diverted", "turned back": "turned_back", "go-around": "go_around", held: "held" };

// the events shown: the one called code, or every one of the day's
export function evEvents(ev, code) {
  if (!ev) return [];
  return ev.events.filter((e) => !code || e.code === code);
}

// the rows of the day's flights table drawn: the events' flights and the flights they carried on as
export function evRows(ev, code) {
  const rows = new Set();
  for (const e of evEvents(ev, code)) {
    for (const f of e.flights) {
      rows.add(f.row);
      if (f.next >= 0) rows.add(f.next);
    }
  }
  return rows;
}

// the box to frame (projected metres, [x0, y0, x1, y1]) round the events shown, or null
export function evBox(ev, code) {
  const boxes = evEvents(ev, code).map((e) => e.box).filter(Boolean);
  if (!boxes.length) return null;
  return [0, 1, 2, 3].map((i) => (i < 2 ? Math.min : Math.max)(...boxes.map((b) => b[i])));
}

// when to start and stop (UTC seconds), or null if none is shown
export function evStart(ev, code) {
  const at = evEvents(ev, code).map((e) => e.start - ENTER_S);
  return at.length ? Math.min(...at) : null;
}
export function evEnd(ev, code) {
  const at = evEvents(ev, code).map((e) => e.end);
  return at.length ? Math.max(...at) : null;
}

// the running tally at t (UTC seconds): the shown events' flights by outcome, each once its first symptom has happened;
// and flew_on, the diverted or turned-back ones whose onward flight has left (for the airport they were bound for)
export function evCounts(ev, code, t) {
  const n = { diverted: 0, turned_back: 0, go_around: 0, held: 0, flew_on: 0 };
  for (const e of evEvents(ev, code)) {
    for (const f of e.flights) {
      if (f.first <= t) n[KEY[f.outcome]]++;
      if (f.next >= 0 && (f.onward_left ?? Infinity) <= t) n.flew_on++;
    }
  }
  return n;
}

export function tallyText(n) {
  const parts = [...OUTCOMES, ["flew_on", "flew on"]].filter(([k]) => n[k]).map(([k, w]) => `${n[k]} ${w}`);
  return parts.length ? parts.join(", ") : "no flights affected yet";
}

export const AFTER_S = 120;  // one event's playback stops this long after its end (its last affected landing)

// one event's playback bar, [lo, hi] in seconds after the day's start (dayStart, dayEnd: UTC seconds): from ENTER_S
// before it to AFTER_S after it, within the day; null for all the day's events (or none), which get the whole day
export function evWindow(ev, code, dayStart, dayEnd) {
  if (!code) return null;
  const lo = evStart(ev, code), hi = evEnd(ev, code);
  if (lo === null) return null;
  return [Math.max(lo, dayStart) - dayStart, Math.min(hi + AFTER_S, dayEnd) - dayStart];
}
