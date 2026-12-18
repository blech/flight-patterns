// Which flights pass near a point, and one flight's whole path: the parts of "click a trail" that need no page.
// A day is an export as app.js loads it: {meta, chunks}, each chunk null until it arrives, or {t0, cpu} with the
// arrays of export_web.py's chunk files. Times (T) are seconds after the day's start, positions projected metres.

import { inBand } from "./band.js";

// metres per stored unit and the box's corner
function scale(meta) {
  const [x0, y0, x1, y1] = meta.quant;
  return { x0, y0, sx: (x1 - x0) / 65535, sy: (y1 - y0) / 65535 };
}

const legEnd = (cpu, l) => (l + 1 < cpu.legStart.length ? cpu.legStart[l + 1] : cpu.t.length);

// Flights whose trail (the last `trail` seconds, up to T) passes within radiusPx of a point, best first: the score is
// the distance in pixels plus up to agePx for the age of the trail there, so planes and fresh trail win. One entry
// per flight; legs that belong to no flight, and rows accept() turns down, are left out. With band ([low, high] feet,
// high may be Infinity), only the part of each segment inside it counts, altitude interpolated as the shader does.
export function candidates(day, T, [px, py], { mPerPx, radiusPx, trail, agePx = 8, accept = () => true, band = null }) {
  const { x0, y0, sx, sy } = scale(day.meta);
  const from = T - trail, r2 = (radiusPx * mPerPx) ** 2;
  const best = new Map();
  for (const c of day.chunks) {
    if (!c || c.t0 > T + day.meta.max_seg_s || c.t0 + day.meta.chunk_s < from) continue;
    const { legStart, legFlight, x, y, t, alt } = c.cpu;
    for (let l = 0; l < legStart.length; l++) {
      const row = legFlight[l], a = legStart[l], b = legEnd(c.cpu, l);
      if (row < 0 || b - a < 2 || c.t0 + t[a] > T || c.t0 + t[b - 1] < from || !accept(row)) continue;
      for (let v = a + 1; v < b; v++) {
        const ta = c.t0 + t[v - 1], tb = c.t0 + t[v];
        if (tb < from) continue;
        if (ta > T) break;
        // the segment, cut to the trail, relative to the point
        let ax = x0 + x[v - 1] * sx - px, ay = y0 + y[v - 1] * sy - py;
        let dx = x0 + x[v] * sx - px - ax, dy = y0 + y[v] * sy - py - ay;
        let f0 = ta < from ? (from - ta) / (tb - ta) : 0, f1 = tb > T ? (T - ta) / (tb - ta) : 1;
        if (band) {
          const [g0, g1] = inBand(alt[v - 1] * 200, alt[v] * 200, band);
          f0 = Math.max(f0, g0);
          f1 = Math.min(f1, g1);
          if (f0 > f1) continue;
        }
        ax += dx * f0;
        ay += dy * f0;
        dx *= f1 - f0;
        dy *= f1 - f0;
        const len2 = dx * dx + dy * dy;
        const u = len2 > 0 ? Math.min(1, Math.max(0, -(ax * dx + ay * dy) / len2)) : 1;
        const d2 = (ax + u * dx) ** 2 + (ay + u * dy) ** 2;
        if (d2 > r2) continue;
        const age = T - (ta + (tb - ta) * (f0 + u * (f1 - f0)));
        const dist = Math.sqrt(d2) / mPerPx, score = dist + (agePx * age) / trail;
        const had = best.get(row);
        if (!had || score < had.score) best.set(row, { day, row, px: dist, age, score });
      }
    }
  }
  return [...best.values()].sort((a, b) => a.score - b.score);
}

// Whether a click that found these clears the selection rather than choosing: the best match is the selected flight, or
// the click is at the same place as the one that led to it (it may have been picked from the list there).
export function clears(matches, sel, samePlace) {
  if (!sel) return false;
  const i = matches.findIndex((m) => m.day === sel.day && m.row === sel.row);
  return i === 0 || (i > 0 && samePlace);
}

// Everything the day holds of one flight, or null: pieces in time order, each unbroken (the space between two is a
// gap in coverage), with altitudes in feet (0: unknown or on the ground). A leg's runs in successive chunks share a
// vertex, the later one's first being a copy, and that is how they are joined.
export function flightPath(day, row) {
  const { x0, y0, sx, sy } = scale(day.meta);
  const runs = [];
  for (const c of [...day.chunks, day.ends]) {  // ends: the parts before and after the day, once app.js has them
    if (!c) continue;
    const { legStart, legFlight, x, y, t, alt } = c.cpu;
    for (let l = 0; l < legStart.length; l++) {
      if (legFlight[l] !== row) continue;
      const run = { t: [], x: [], y: [], alt: [] };
      for (let v = legStart[l], b = legEnd(c.cpu, l); v < b; v++) {
        run.t.push(c.t0 + t[v]);
        run.x.push(x0 + x[v] * sx);
        run.y.push(y0 + y[v] * sy);
        run.alt.push(alt[v] * 200);
      }
      if (run.t.length) runs.push(run);
    }
  }
  if (!runs.length) return null;
  runs.sort((a, b) => a.t[0] - b.t[0] || a.t.at(-1) - b.t.at(-1));
  const pieces = [];
  for (const run of runs) {
    const p = pieces.at(-1);
    if (p && p.t.at(-1) === run.t[0] && p.x.at(-1) === run.x[0] && p.y.at(-1) === run.y[0]) {
      for (const k of ["t", "x", "y", "alt"]) p[k].push(...run[k].slice(1));
    } else {
      pieces.push(run);
    }
  }
  const highest = Math.max(...pieces.map((p) => p.alt.reduce((a, b) => Math.max(a, b), 0)));
  return { pieces, start: pieces[0].t[0], end: Math.max(...pieces.map((p) => p.t.at(-1))), highest: highest || null };
}

// Whether a day's start or end (span, seconds) may have cut the path, so the rest of it is in the day's ends file: it
// comes within JOIN_S, as a flight can be out of coverage just then (flights.py joins gaps up to --max-join, 2 h)
const JOIN_S = 7200;
export function needsEnds(path, span) {
  return path.start <= JOIN_S || path.end >= span - JOIN_S;
}

// Whether there is anything of the flight on the map at T besides its path: the plane, or its fading trail
export function isCurrent(path, T, trail) {
  return T >= path.start && T <= path.end + trail;
}

// Where the flight is at T, or null outside its times: between vertices, or (gap: true) straight across a gap.
// alt is null in a gap or where either end's is unknown.
export function positionAt(path, T) {
  if (T < path.start || T > path.end) return null;
  let prev = null;
  for (const p of path.pieces) {
    if (T < p.t[0]) {
      const n = prev.t.length - 1, f = (T - prev.t[n]) / (p.t[0] - prev.t[n]);
      return { x: prev.x[n] + (p.x[0] - prev.x[n]) * f, y: prev.y[n] + (p.y[0] - prev.y[n]) * f, alt: null, gap: true };
    }
    if (T <= p.t.at(-1)) {
      const i = p.t.findIndex((t) => t >= T);
      if (i === 0 || p.t[i] === T) return { x: p.x[i], y: p.y[i], alt: p.alt[i] || null, gap: false };
      const f = (T - p.t[i - 1]) / (p.t[i] - p.t[i - 1]);
      const at = (k) => p[k][i - 1] + (p[k][i] - p[k][i - 1]) * f;
      return { x: at("x"), y: at("y"), alt: p.alt[i - 1] && p.alt[i] ? at("alt") : null, gap: false };
    }
    prev = p;
  }
  return null;
}

// The view {zoom, center} that shows a whole path in one of the window's free areas, [left, top, right, bottom] in
// CSS px: the one it can be drawn largest in. fit is CSS px per metre at zoom 1; the zoom stays within 1 to maxZoom.
export function fitPath(path, [W, H], areas, fit, maxZoom) {
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  for (const p of path.pieces) {
    for (let i = 0; i < p.x.length; i++) {
      x0 = Math.min(x0, p.x[i]);
      x1 = Math.max(x1, p.x[i]);
      y0 = Math.min(y0, p.y[i]);
      y1 = Math.max(y1, p.y[i]);
    }
  }
  const scale = ([l, t, r, b]) => Math.min(Math.max(r - l, 1) / (x1 - x0), Math.max(b - t, 1) / (y1 - y0));
  const area = areas.reduce((a, b) => (scale(b) > scale(a) ? b : a));
  const zoom = Math.min(maxZoom, Math.max(1, scale(area) / fit)), s = zoom * fit;
  const [l, t, r, b] = area;
  return { zoom, center: [(x0 + x1) / 2 - ((l + r) / 2 - W / 2) / s, (y0 + y1) / 2 + ((t + b) / 2 - H / 2) / s] };
}
