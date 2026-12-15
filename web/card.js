// The words on the selected flight's card, and the time format it shares with the rest of the page.

const formats = new Map();  // making an Intl formatter is slow, and the card asks every frame
function format(tz, zone, date = false) {
  const key = [tz, zone, date].join();
  if (!formats.has(key)) {
    formats.set(key, new Intl.DateTimeFormat("en-US", {
      timeZone: tz, hour: "numeric", minute: "2-digit", timeZoneName: zone ? "short" : undefined,
      ...(date ? { month: "short", day: "numeric" } : {}),
    }));
  }
  return formats.get(key);
}

// a time of day in the map's zone, as the clock writes it: 2:02 PM, or with ISO dates always UTC, 19:02Z
export function timeText(ms, tz, dates, zone = false) {
  return dates === "iso" ? new Date(ms).toISOString().slice(11, 16) + "Z" : format(tz, zone).format(ms);
}

// between the two minutes shown, so it agrees with them
export function durationText(startMs, endMs) {
  const min = Math.floor(endMs / 60e3) - Math.floor(startMs / 60e3);
  return min < 60 ? `${min}m` : `${Math.floor(min / 60)}h ${min % 60}m`;
}

// with the dates too if the flight was seen on two
export function seenText(startMs, endMs, tz, dates) {
  const dated = (ms, zone) => (dates === "iso"
    ? new Date(ms).toISOString().slice(0, 16).replace("T", " ") + "Z" : format(tz, zone, true).format(ms));
  const date = (ms) => (dates === "iso" ? dated(ms).slice(0, 10) : dated(ms, false).split(",")[0]);
  const text = date(startMs) === date(endMs) ? (ms, zone) => timeText(ms, tz, dates, zone) : dated;
  return `Seen ${text(startMs, false)} to ${text(endMs, true)}, ${durationText(startMs, endMs)}`;
}

// Once T is past a flight's last position: {landed (its destination is known), at (its last altitude in feet, or
// null), far}; until then null. Also null if the end of the day's data (span, seconds) cut it off: it was still
// flying. far is {place, time}, as text, if the flight left this map and was last seen in another region.
const CUT_S = 120;  // a path that stops this close to the end of the data was cut by it
export function ending(path, T, to, span, far = null) {
  if (T <= path.end || (!far && path.end >= span - CUT_S)) return null;
  return { landed: to !== "?", at: path.pieces.at(-1).alt.at(-1) || null, far };
}

// now and highest in feet, or null where unknown (the exports hold altitude in steps of 200 ft); ended as above
export function altText(now, highest, ended = null) {
  const ft = (a) => `${(Math.round(a / 200) * 200).toLocaleString("en-US")} ft`;
  let first = "";
  if (ended?.far) first = `${ended.landed ? "Landed" : "Last seen"} in ${ended.far.place} at ${ended.far.time}`;
  else if (ended) first = ended.landed ? "Landed" : ended.at === null ? "Last seen" : `Last seen at ${ft(ended.at)}`;
  else if (now !== null) first = `${ft(now)} now`;
  if (highest === null) return first || "Altitude unknown";
  return first ? `${first}, highest ${ft(highest)}` : `Highest ${ft(highest)}`;
}

// a row of the flights table as text: "?" for an airport that wasn't seen, "" for no callsign or type
export function flightInfo(flights, row) {
  const { columns, dicts } = flights;
  const airport = (i) => dicts.airports[i] ?? "?";
  return {
    callsign: columns.callsign?.[row] ?? "", from: airport(columns.origin[row]), to: airport(columns.dest[row]),
    type: dicts.types[columns.type[row]] ?? "",
  };
}

// where a flight that carries on into another region was last seen: {region, t (UTC seconds)}, or null
export function farEnd({ links }, row) {
  const link = links?.dest.find((l) => l[0] === row);
  return link ? { region: links.regions[link[1]], t: link[2] } : null;
}

// The parts of a flight's journey on other maps: [{end: "origin" | "dest", region, t}], the first place it was seen before
// this region and the last after it, t being when (UTC seconds).
export function otherParts({ links }, row) {
  if (!links) return [];
  return ["origin", "dest"].flatMap((end) => links[end].filter((l) => l[0] === row)
    .map(([, r, t]) => ({ end, region: links.regions[r], t })));
}

// the local day (03:00 to 03:00 in the region's zone, as the exports run) that t (UTC seconds) falls in: 2026-11-09
export function localDay(t, tz) {
  const parts = new Intl.DateTimeFormat("en-US", { timeZone: tz, hourCycle: "h23", year: "numeric", month: "numeric",
    day: "numeric", hour: "numeric" }).formatToParts(t * 1000);
  const { year, month, day, hour } = Object.fromEntries(parts.map((p) => [p.type, +p.value]));
  return new Date(Date.UTC(year, month - 1, day - (hour < 3 ? 1 : 0))).toISOString().slice(0, 10);
}

// airport-pages.json (airport_snapshot.py) as a lookup: an airport's page on t100.husk.org, or null if it has none
export function airportPages({ europe, t100 }) {
  const base = "https://t100.husk.org/airports/", [eu, us] = [europe, t100].map((s) => new Set(s.split(" ")));
  return (code) => (eu.has(code) ? `${base}europe/${code}` : us.has(code) ? base + code : null);
}

// The flights this one continued from and as, under the same callsign after a landing (a diversion, or a through
// flight): [{end: "prev" | "next", airport, t}], airport where the previous one began or the next one went ("?" if
// unseen), t when the previous one was last seen or the next one first seen (UTC seconds).
export function continuations({ continues }, row) {
  if (!continues) return [];
  return ["prev", "next"].flatMap((end) => continues[end].filter((c) => c[0] === row)
    .map(([, airport, t]) => ({ end, airport, t })));
}
