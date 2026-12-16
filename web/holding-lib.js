// The /holding pages' arithmetic, with no page (tested with Node: tests/holding.test.mjs). An area's `days` is
// {date: [minutes, flights, peak, longest]}; `days` lists the region's processed days, oldest first, so a day
// that isn't in an area's record had no holding there.

export const WINDOW = 28;   // days a usual or a regular area is judged over (holding_web.py's PLACE_DAYS)
export const REGULAR = 7;   // an area holding on this many of them is a regular

const EMPTY = { region: null, code: null, date: null };

// /holding, /holding/<region>, /holding/<region>/<code>, /holding/<region>/<code>/<date>
export function route(pathname) {
  const m = pathname.replace(/\/index\.html$/, "").match(
    /^\/holding(?:\/([a-z]+)(?:\/([A-Za-z0-9]+)(?:\/(\d{4}-\d{2}-\d{2}))?)?)?\/?$/);
  if (!m) return { ...EMPTY };
  return { region: m[1] || null, code: m[2] ? m[2].toLowerCase() : null, date: m[3] || null };
}

const last = (days) => days.slice(-WINDOW);
const minutes = (area, d) => (area.days[d] ? area.days[d][0] : 0);

export function median(values) {
  if (!values.length) return 0;
  const s = [...values].sort((a, b) => a - b);
  const mid = s.length >> 1;
  return s.length % 2 ? s[mid] : (s[mid - 1] + s[mid]) / 2;
}

export function regular(area, days) {
  return last(days).filter((d) => area.days[d]).length >= REGULAR;
}

export function typical(area, days) {
  return median(last(days).map((d) => minutes(area, d)));
}

// a day's areas, best score first: {code, name, minutes, usual (minutes or null), score, image}
export function rank(index, dayFile) {
  return Object.entries(dayFile.areas)
    .map(([code, a]) => ({ code, name: index.areas[code]?.name ?? a.name ?? code, minutes: a.minutes,
      usual: a.usual ? a.usual.minutes : null, score: a.score, image: a.image }))
    .sort((a, b) => b.score - a.score || b.minutes - a.minutes);
}

// one bar per processed day, left to right, height proportional to that day's minutes
export function bars(area, days, width, height) {
  const top = Math.max(1, ...days.map((d) => minutes(area, d)));
  const w = width / Math.max(1, days.length);
  return days.map((d, i) => ({ date: d, x: i * w, w, h: (minutes(area, d) / top) * height }));
}

// [x0, y0, x1, y1] round points [[x, y], ...], padded by pad of its size each side and at least min across
export function crop(points, pad, min = 0) {
  const xs = points.map((p) => p[0]), ys = points.map((p) => p[1]);
  let [x0, x1, y0, y1] = [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)];
  const cx = (x0 + x1) / 2, cy = (y0 + y1) / 2;
  const w = Math.max((x1 - x0) * (1 + 2 * pad), min), h = Math.max((y1 - y0) * (1 + 2 * pad), min);
  return [cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2];
}
