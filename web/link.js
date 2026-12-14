// The selected flight in the address, ?flight=: its callsign, and when that is used again the same day, the UTC time
// the flight was first seen, for all but the first (BOE405, BOE405-1423Z). Rows of the flights table won't do, as they
// change when a day is exported again. The card's links to a flight's part in another region also name the aircraft, by its
// address, and a time it was first or last seen there (AAL20-ABA155-0822Z, partKey); once found it is written as above.
// A day is an export as app.js loads it (see pick.js); settled: all of it is in.

// when each of these rows was first and last seen in the day, seconds after its start, earliest first:
// [[row, first, last], ...]
function seenTimes(day, rows) {
  const seen = new Map(rows.map((row) => [row, [Infinity, -Infinity]]));
  for (const c of day.chunks) {
    if (!c) continue;
    const { legStart, legFlight, t } = c.cpu;
    legFlight.forEach((row, l) => {
      const s = seen.get(row);
      if (!s) return;
      s[0] = Math.min(s[0], c.t0 + t[legStart[l]]);
      s[1] = Math.max(s[1], c.t0 + t[(legStart[l + 1] ?? t.length) - 1]);
    });
  }
  return [...seen].map(([row, s]) => [row, ...s]).filter(([, T]) => T < Infinity).sort((a, b) => a[1] - b[1] || a[0] - b[0]);
}

function rowsOf(day, callsign) {
  const rows = [];
  if (callsign) day.flights?.columns.callsign?.forEach((c, row) => { if (c === callsign) rows.push(row); });
  return rows;
}

// minutes after 00:00 UTC
const clock = (day, T) => Math.floor((day.meta.start + T) / 60) % 1440;
const clockText = (min) => [min / 60, min % 60].map((n) => String(Math.floor(n)).padStart(2, "0")).join("") + "Z";

// how the address names a flight, or null: it has no callsign, or (a repeated one) the day is still loading
export function flightKey(day, row) {
  const callsign = day.flights?.columns.callsign?.[row];
  if (!callsign) return null;
  const rows = rowsOf(day, callsign);
  if (rows.length === 1) return callsign;
  if (!day.settled) return null;
  const seen = seenTimes(day, rows), i = seen.findIndex(([r]) => r === row);
  if (i < 0) return null;
  if (i === 0) return callsign;
  return `${callsign}-${clockText(clock(day, seen[i][1]))}`;
}

// names a flight in a day that isn't loaded, from its aircraft and when it was first or last seen there (UTC seconds)
export function partKey(callsign, icao, t) {
  return [callsign, icao.toUpperCase(), clockText(Math.floor(t / 60) % 1440)].join("-");
}

// the row it names: the first with the callsign, or the one first seen nearest the time (of that aircraft's, if the key
// names one, the one first or last seen nearest it). null if the day doesn't have it, undefined while that can't be told
// yet.
export function findFlight(day, key) {
  const [, callsign, icao, h, m] = /^(.*?)(?:-(~?[\dA-F]{6}))?(?:-(\d\d)(\d\d)Z)?$/.exec(key.trim().toUpperCase()) || [];
  const rows = rowsOf(day, callsign).filter((row) => !icao || day.flights.columns.icao?.[row].toUpperCase() === icao);
  if (!rows.length) return null;
  if (rows.length > 1 && !day.settled) return undefined;
  const seen = seenTimes(day, rows);
  if (!seen.length) return day.settled ? null : undefined;
  if (h === undefined) return seen[0][0];
  const away = ([, first, last]) => Math.min(...(icao ? [first, last] : [first]).map((T) => {
    const d = Math.abs(clock(day, T) - (h * 60 + +m));
    return Math.min(d, 1440 - d);
  }));
  return seen.reduce((a, b) => (away(b) < away(a) ? b : a))[0];
}
