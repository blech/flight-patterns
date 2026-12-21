// The diversions pages, /diversions/<region>/<date>/<airport>: a day's diverted flights (diversions-<h>.json, from
// export_web.py --diversions) bound for one airport, or for any ("" airport), and the flights they carried on as.
// div is that file's contents, or null for a day without one. possible: include diversions.py's `possible` level
// (no onward flight seen) as well as `likely`.

const counts = (c, possible) => c.likely + (possible ? c.possible : 0);

// the clusters a list shows, [{airport, likely, possible, n}], biggest first
export function divClusters(div, possible) {
  if (!div) return [];
  return Object.entries(div.clusters).map(([airport, c]) => ({ airport, ...c, n: counts(c, possible) }))
    .filter((c) => c.n > 0).sort((a, b) => b.n - a.n || b.likely - a.likely || a.airport.localeCompare(b.airport));
}

// the diverted flights bound for airport (any, if ""), in order of landing
export function divFlights(div, airport, possible) {
  if (!div) return [];
  return div.flights.filter((f) => (!airport || f.expected === airport) && (possible || f.level === "likely"));
}

// the rows of the day's flights table drawn: those flights and the flights they carried on as
export function divRows(flights) {
  const rows = new Set();
  for (const f of flights) {
    rows.add(f.row);
    if (f.next >= 0) rows.add(f.next);
  }
  return rows;
}

const shown = (div, airport, possible) => divClusters(div, possible).filter((c) => !airport || c.airport === airport);

// the box to frame (projected metres, [x0, y0, x1, y1]) round one cluster or all the day's, or null
export function divBox(div, airport, possible) {
  const boxes = shown(div, airport, possible).map((c) => c.box).filter(Boolean);
  if (!boxes.length) return null;
  return [0, 1, 2, 3].map((i) => (i < 2 ? Math.min : Math.max)(...boxes.map((b) => b[i])));
}

export const LEAD_S = 3600;  // as export_web.DIVERSION_LEAD_S: a guess, for an export without `entered`
export const ENTER_S = 600;  // start this long before the first flight came into its cluster's box, as its trail grows

// when to start (UTC seconds): a little before the first of the flights shown came into its cluster's box (about what
// the page frames), or an hour before it landed if the export doesn't say; null if none is shown
export function divStart(div, airport, possible) {
  const at = divFlights(div, airport, possible).map((f) => (f.entered ?? null) !== null ? f.entered - ENTER_S
    : f.landed - LEAD_S);
  return at.length ? Math.min(...at) : null;
}

// when to stop (UTC seconds): the last landing of the flights shown or the flights they carried on as, or null
export function divEnd(div, airport, possible) {
  const at = divFlights(div, airport, possible).map((f) => Math.max(f.landed, f.onward_landed ?? -Infinity));
  return at.length ? Math.max(...at) : null;
}

// divClusters' list grouped by size: [{n, clusters}], biggest first
export function divGroups(clusters) {
  const groups = [];
  for (const c of clusters) {
    if (groups.at(-1)?.n === c.n) groups.at(-1).clusters.push(c);
    else groups.push({ n: c.n, clusters: [c] });
  }
  return groups;
}

// the running tally at time t (UTC seconds), of the flights shown: diverting, yet to land away from their airport (all of
// them at the start, in the air or not); continuing, in the air again on their onward flights; complete, landed from
// those. One on the ground in between, or that never flew on, is in none. When the onward flight left: onward_left in
// the diversions file, or for an older export continues, the flights file's, whose next has [row, airport, when]
export function divCounts(div, airport, possible, t, continues) {
  const left = new Map((continues?.next || []).map(([row, , at]) => [row, at]));
  const n = { diverting: 0, continuing: 0, complete: 0 };
  for (const f of divFlights(div, airport, possible)) {
    if (t < f.landed) n.diverting++;
    else if ((f.onward_landed ?? null) === null) continue;
    else if (t >= f.onward_landed) n.complete++;
    else if (t >= (f.onward_left ?? left.get(f.row) ?? f.landed)) n.continuing++;
  }
  return n;
}
