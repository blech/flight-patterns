// Which day the address names. Exports are named <date>-<region>.

export const split = (name) => [name.slice(0, 10), name.slice(11)];

const HOME = "us";  // the region / opens on

// ?data= (the old form), /<region>/<date>, /<region> (its latest) or / (HOME's latest). names: the index's days.
// unlisted: a date or region the index doesn't have (the latest of the region, or of HOME, is used instead).
export function routeName(names, { pathname, search }) {
  const data = new URLSearchParams(search).get("data");
  if (data) return { name: data, rewrite: true };
  const latest = (region) => names.filter((n) => !region || split(n)[1] === region).sort().at(-1);
  const home = latest(HOME) || latest();  // by region: the newest day of all is often Japan's, a date ahead
  const m = pathname.match(/^\/([a-z]+)(?:\/(\d{4}-\d{2}-\d{2}))?\/?$/);
  if (!m) return { name: home };
  const name = m[2] ? `${m[2]}-${m[1]}` : latest(m[1]);
  if (name && names.includes(name)) return { name };
  const region = latest(m[1]) ? m[1] : null;
  return { name: region ? latest(region) : home, unlisted: true, path: region ? `/${region}` : "/" };
}

export function dayPath(name) {
  const [date, region] = split(name);
  return `/${region}/${date}`;
}

// The path for an address on the day called name. / and /<region> mean the latest day, whichever that is when they are
// opened, so once the address also has a moment or a flight of this day (pinned), the path has to name the day.
export function pathFor(pathname, name, pinned) {
  return pinned ? dayPath(name) : pathname;
}
