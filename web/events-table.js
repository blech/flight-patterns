// The /events table (web/events/index.html): one row per event, from web/data/events/<region>/index.json
// (scripts/events_index.py). Page-free: sorting, filtering, the words in each cell and the query.

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
export const SORTS = ["date", "hours", "arrivals", "departures"];
export const SHOWS = ["diverted", "all"];   // only events with a diversion (the default), or every event

const KEY = {
  date: (r) => r.start,
  hours: (r) => r.end - r.start,
  arrivals: (r) => r.arrivals.total,
  departures: (r) => r.departures.to_short,
};

// rows by key (newest, longest or most first unless dir is "asc"), ties newest first
export function sortRows(rows, key = "date", dir = "desc") {
  const k = KEY[key] || KEY.date;
  const s = dir === "asc" ? 1 : -1;
  return [...rows].sort((a, b) => s * (k(a) - k(b)) || b.start - a.start);
}

// rows in month ("YYYY-MM", "" for any) whose airport codes start with airport, or whose area names contain it;
// with show "diverted", only those where at least one flight diverted
export function filterRows(rows, { month = "", airport = "", show = "" } = {}) {
  const q = airport.trim().toLowerCase();
  return rows.filter((r) => (!month || r.day.startsWith(month)) &&
    (show !== "diverted" || r.arrivals.diverted > 0) &&
    (!q || r.airports.some((c) => c.toLowerCase().startsWith(q)) ||
      r.areas.some((a) => a.toLowerCase().includes(q))));
}

// the months with events, newest first
export function months(rows) {
  return [...new Set(rows.map((r) => r.day.slice(0, 7)))].sort().reverse();
}

export function monthText(month) {
  const [y, m] = month.split("-");
  return `${MONTHS[+m - 1]} ${y}`;
}

export function dateText(day) {
  const [y, m, d] = day.split("-");
  return `${+d} ${MONTHS[+m - 1]} ${y}`;
}

const local = (s, tz) => {
  const p = Object.fromEntries(new Intl.DateTimeFormat("en-GB", {
    timeZone: tz, year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
    hourCycle: "h23",
  }).formatToParts(new Date(s * 1000)).map((x) => [x.type, x.value]));
  return { date: `${p.year}-${p.month}-${p.day}`, time: `${p.hour}:${p.minute}` };
};

// "14:00 – 01:30 +1", in the event's own time zone
export function spanText(start, end, tz) {
  const a = local(start, tz), b = local(end, tz);
  const days = Math.round((Date.parse(b.date) - Date.parse(a.date)) / 86400000);
  return `${a.time} – ${b.time}${days > 0 ? ` +${days}` : ""}`;
}

export const hoursText = (start, end) => ((end - start) / 3600).toFixed(1);

export const areaText = (areas) => areas[0] + (areas.length > 1 ? ` +${areas.length - 1}` : "");

export const eventPath = (region, r) => `/events/${region}/${r.day}/${r.code}`;

// the table's choices from the query, each falling back to its default
export function readQuery(search, defaults) {
  const q = new URLSearchParams(search);
  const out = { ...defaults };
  for (const k of Object.keys(defaults)) if (q.has(k)) out[k] = q.get(k);
  if (!SORTS.includes(out.sort)) out.sort = defaults.sort;
  if (!SHOWS.includes(out.show)) out.show = defaults.show;
  if (out.dir !== "asc" && out.dir !== "desc") out.dir = defaults.dir;
  return out;
}

// the query for state, leaving out what matches the defaults
export function queryFor(state, defaults) {
  const q = new URLSearchParams();
  for (const k of Object.keys(defaults)) if (state[k] && state[k] !== defaults[k]) q.set(k, state[k]);
  const s = q.toString();
  return s ? `?${s}` : "";
}
