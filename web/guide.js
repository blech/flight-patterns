// Guided playback on the events pages: the moments of an event (events-<h>.json, from attach_events.py: {t, row,
// airport, kind, text, key}), which playback pauses at (key ones) and labels. Page-free: app.js places and draws them.

export const LABEL_S = 900;   // a label shows for this long in map time after its moment (3 s at 5 min/s)
export const MAX_LABELS = 4;  // at most this many at once, the newest

// the moments of the event called code, or of all the day's events, in time order
export function momentsFor(ev, code) {
  if (!ev) return [];
  return ev.events.filter((e) => !code || e.code === code).flatMap((e) => e.moments || [])
    .sort((a, b) => a.t - b.t);
}

// the key moments playback passed going from `from` to `to` (UTC seconds): after from, up to and including to, so a
// pause exactly at one doesn't find it again; none going backwards
export function crossed(moments, from, to) {
  if (!(to > from)) return [];
  return moments.filter((m) => m.key && m.t > from && m.t <= to);
}

// the labels showing at t: moments from LABEL_S before it, newest first
export const GONE_S = 180;  // an aircraft's label stays this long after it was last seen (landed, or out of coverage)

// the labels showing at t (UTC s), newest first: each for LABEL_S from its moment, an aircraft's no longer than GONE_S
// after lastSeen(m), when it was last seen (undefined: not known, or an airport's)
export function showing(moments, t, lastSeen = () => undefined) {
  const until = (m) => Math.min(m.t + LABEL_S, (lastSeen(m) ?? Infinity) + GONE_S);
  return moments.filter((m) => m.t <= t && t < until(m)).sort((a, b) => b.t - a.t).slice(0, MAX_LABELS);
}

export const labelText = (m, time) => `${time}, ${m.text}`;

// the playback bar's marks: [fraction along it, moment] for each key moment inside the window [lo, hi] (seconds after
// the day's start, dayStart UTC)
export function marks(moments, dayStart, lo, hi) {
  if (!(hi > lo)) return [];
  return moments.filter((m) => m.key && m.t - dayStart >= lo && m.t - dayStart <= hi)
    .map((m) => [(m.t - dayStart - lo) / (hi - lo), m]);
}
