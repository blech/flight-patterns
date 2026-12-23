// Which day the address names. Exports are named <date>-<region>.

export const split = (name) => [name.slice(0, 10), name.slice(11)];

const HOME = "us";  // the region / opens on
// sections: the same day addresses under a prefix, with something after the date: /diversions/<region>/<date>/<airport>
// (the airport the flights were bound for) and /events/<region>/<date>/<code> (an event, such as SFO or JFK-2)
const SECTIONS = {
  diversions: { prefix: "/diversions", sub: "[A-Za-z0-9]{3,4}" },
  events: { prefix: "/events", sub: "[A-Za-z0-9]{3,4}(?:-\\d+)?" },
};
const sectionOf = (pathname) => Object.keys(SECTIONS).find((k) => {
  const p = SECTIONS[k].prefix;
  return pathname === p || pathname.startsWith(p + "/");
});

// ?data= (the old form), /<region>/<date>, /<region> (its latest) or / (HOME's latest). names: the index's days.
// unlisted: a date or region the index doesn't have (the latest of the region, or of HOME, is used instead).
// In a section the result has its key (diversions or events) with what follows the date, upper case, or "" for all of
// the day's; an unlisted day drops it.
export function routeName(names, { pathname, search }) {
  const data = new URLSearchParams(search).get("data");
  if (data) return { name: data, rewrite: true };
  const latest = (region) => names.filter((n) => !region || split(n)[1] === region).sort().at(-1);
  const home = latest(HOME) || latest();  // by region: the newest day of all is often Japan's, a date ahead
  const sec = sectionOf(pathname);
  const rest = sec ? pathname.slice(SECTIONS[sec].prefix.length) : pathname;
  const mode = sec ? { [sec]: "" } : {};
  const m = rest.match(sec ? new RegExp(`^/([a-z]+)(?:/(\\d{4}-\\d{2}-\\d{2})(?:/(${SECTIONS[sec].sub}))?)?/?$`)
    : /^\/([a-z]+)(?:\/(\d{4}-\d{2}-\d{2}))?\/?$/);
  if (!m) return { name: home, ...mode };
  const name = m[2] ? `${m[2]}-${m[1]}` : latest(m[1]);
  if (name && names.includes(name)) return { name, ...(sec ? { [sec]: (m[3] || "").toUpperCase() } : {}) };
  const region = latest(m[1]) ? m[1] : null;
  const prefix = sec ? SECTIONS[sec].prefix : "";
  return { name: region ? latest(region) : home, ...mode, unlisted: true,
    path: region ? `${prefix}/${region}` : prefix || "/" };
}

// The days a page offers, from index.json: in a section only those with its file (index.diversions, index.events),
// unless the index is older than that list or has none at all.
export function sectionDays(index, location) {
  const names = index.datasets || [];
  const sec = sectionOf(location.pathname);
  const list = sec && index[sec];
  if (!list || !list.length) return names;
  const have = new Set(list);
  return names.filter((n) => have.has(n));
}
export const diversionDays = sectionDays;

// sub: what follows the date in section (undefined: the ordinary player)
export function dayPath(name, sub, section = "diversions") {
  const [date, region] = split(name);
  if (sub === undefined) return `/${region}/${date}`;
  return `${SECTIONS[section].prefix}/${region}/${date}` + (sub ? `/${sub}` : "");
}

// The path for an address on the day called name. / and /<region> mean the latest day, whichever that is when they are
// opened, so once the address also has a moment or a flight of this day (pinned), the path has to name the day.
export function pathFor(pathname, name, pinned, sub, section = "diversions") {
  return pinned ? dayPath(name, sub, section) : pathname;
}
