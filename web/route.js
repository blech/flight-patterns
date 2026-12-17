// Which day the address names. Exports are named <date>-<region>.

export const split = (name) => [name.slice(0, 10), name.slice(11)];

const HOME = "us";  // the region / opens on
const DIVERSIONS = "/diversions";  // the diversions pages: the same day addresses under this, and an airport after

// ?data= (the old form), /<region>/<date>, /<region> (its latest) or / (HOME's latest). names: the index's days.
// unlisted: a date or region the index doesn't have (the latest of the region, or of HOME, is used instead).
// Under /diversions (/diversions/<region>/<date>/<airport>), diversions is the airport the flights were bound for, or
// "" for all of the day's; an unlisted day drops the airport.
export function routeName(names, { pathname, search }) {
  const data = new URLSearchParams(search).get("data");
  if (data) return { name: data, rewrite: true };
  const latest = (region) => names.filter((n) => !region || split(n)[1] === region).sort().at(-1);
  const home = latest(HOME) || latest();  // by region: the newest day of all is often Japan's, a date ahead
  const div = pathname === DIVERSIONS || pathname.startsWith(DIVERSIONS + "/");
  const rest = div ? pathname.slice(DIVERSIONS.length) : pathname;
  const mode = div ? { diversions: "" } : {};
  const m = rest.match(div ? /^\/([a-z]+)(?:\/(\d{4}-\d{2}-\d{2})(?:\/([A-Za-z0-9]{3,4}))?)?\/?$/
    : /^\/([a-z]+)(?:\/(\d{4}-\d{2}-\d{2}))?\/?$/);
  if (!m) return { name: home, ...mode };
  const name = m[2] ? `${m[2]}-${m[1]}` : latest(m[1]);
  if (name && names.includes(name)) return { name, ...(div ? { diversions: (m[3] || "").toUpperCase() } : {}) };
  const region = latest(m[1]) ? m[1] : null;
  const prefix = div ? DIVERSIONS : "";
  return { name: region ? latest(region) : home, ...mode, unlisted: true,
    path: region ? `${prefix}/${region}` : prefix || "/" };
}

// diversions: as routeName gives it (undefined: the ordinary player)
// The days a page offers, from index.json: on the diversions pages only those with a diversions file (index.diversions),
// unless the index is older than that list or has none at all.
export function diversionDays(index, location) {
  const names = index.datasets || [];
  if (routeName(names, location).diversions === undefined || !index.diversions || !index.diversions.length) return names;
  const have = new Set(index.diversions);
  return names.filter((n) => have.has(n));
}

export function dayPath(name, diversions) {
  const [date, region] = split(name);
  if (diversions === undefined) return `/${region}/${date}`;
  return `${DIVERSIONS}/${region}/${date}` + (diversions ? `/${diversions}` : "");
}

// The path for an address on the day called name. / and /<region> mean the latest day, whichever that is when they are
// opened, so once the address also has a moment or a flight of this day (pinned), the path has to name the day.
export function pathFor(pathname, name, pinned, diversions) {
  return pinned ? dayPath(name, diversions) : pathname;
}
