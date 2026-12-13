// The selected flight in the address, ?flight=: its callsign, and when that is used again the same day, the UTC time
// the flight was first seen, for all but the first (BOE405, BOE405-1423Z). Rows of the flights table won't do, as they
// change when a day is exported again. A day is an export as app.js loads it (see pick.js); settled: all of it is in.

// when each of these rows was first seen in the day, seconds after its start, earliest first: [[row, T], ...]
function firstSeen(day, rows) {
  const first = new Map(rows.map((row) => [row, Infinity]));
  for (const c of day.chunks) {
    if (!c) continue;
    const { legStart, legFlight, t } = c.cpu;
    legFlight.forEach((row, l) => {
      if (first.has(row)) first.set(row, Math.min(first.get(row), c.t0 + t[legStart[l]]));
    });
  }
  return [...first].filter(([, T]) => T < Infinity).sort((a, b) => a[1] - b[1] || a[0] - b[0]);
}

function rowsOf(day, callsign) {
  const rows = [];
  if (callsign) day.flights?.columns.callsign?.forEach((c, row) => { if (c === callsign) rows.push(row); });
  return rows;
}

// minutes after 00:00 UTC
const clock = (day, T) => Math.floor((day.meta.start + T) / 60) % 1440;

// how the address names a flight, or null: it has no callsign, or (a repeated one) the day is still loading
export function flightKey(day, row) {
  const callsign = day.flights?.columns.callsign?.[row];
  if (!callsign) return null;
  const rows = rowsOf(day, callsign);
  if (rows.length === 1) return callsign;
  if (!day.settled) return null;
  const seen = firstSeen(day, rows), i = seen.findIndex(([r]) => r === row);
  if (i < 0) return null;
  if (i === 0) return callsign;
  const min = clock(day, seen[i][1]), two = (n) => String(n).padStart(2, "0");
  return `${callsign}-${two(Math.floor(min / 60))}${two(min % 60)}Z`;
}

// the row it names: the first with the callsign, or the one first seen nearest the time. null if the day doesn't have
// it, undefined while that can't be told yet.
export function findFlight(day, key) {
  const [, callsign, h, m] = /^(.*?)(?:-(\d\d)(\d\d)Z)?$/.exec(key.trim().toUpperCase()) || [];
  const rows = rowsOf(day, callsign);
  if (!rows.length) return null;
  if (rows.length > 1 && !day.settled) return undefined;
  const seen = firstSeen(day, rows);
  if (!seen.length) return day.settled ? null : undefined;
  if (h === undefined) return seen[0][0];
  const away = ([, T]) => {
    const d = Math.abs(clock(day, T) - (h * 60 + +m));
    return Math.min(d, 1440 - d);
  };
  return seen.reduce((a, b) => (away(b) < away(a) ? b : a))[0];
}
