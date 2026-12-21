// Which way a trail is going, up or down and round the compass, and the colours for it (Display's Climb and Direction
// colours). Page-free, so tests/motion.test.mjs can load it.

export const LEVEL_FPM = 300;   // a vertical rate within this many feet a minute is level flight
const RATE_S = 60;              // rates are measured over at least this long: altitudes come in 200 ft steps

export const CLIMB_RGB = { up: [255, 150, 30], level: [120, 146, 134], down: [60, 150, 255] };

// the compass as a colour wheel, every 60 degrees from north: red, yellow, green, cyan, blue, magenta (the blue and
// green lightened or darkened from the pure ones, to be about as visible as each other on black)
export const WHEEL = [[255, 60, 50], [255, 225, 30], [50, 225, 70], [40, 220, 235], [85, 115, 255], [240, 75, 240]];
export const MIXED_RGB = [190, 200, 195];  // where trails in opposite directions cancel out

// 1 climbing, -1 descending, 0 level, for the segment ending at each vertex from a to b (the first is 0): t in
// seconds, alt in units of unit feet. A short segment's rate is taken over RATE_S centred on it, inside a to b.
export function climbs(t, alt, a = 0, b = t.length, unit = 1) {
  const out = new Int8Array(b - a);
  let lo = a, hi = a;  // the segments holding the window's ends
  const at = (k, s) => {
    const d = t[k + 1] - t[k];
    return d > 0 ? alt[k] + (alt[k + 1] - alt[k]) * Math.min(1, Math.max(0, (s - t[k]) / d)) : alt[k + 1];
  };
  for (let v = a + 1; v < b; v++) {
    const mid = (t[v - 1] + t[v]) / 2, half = Math.max(RATE_S, t[v] - t[v - 1]) / 2;
    const s0 = Math.max(t[a], mid - half), s1 = Math.min(t[b - 1], mid + half);
    if (s1 <= s0) continue;
    while (lo > a && t[lo] > s0) lo--;
    while (lo < b - 2 && t[lo + 1] <= s0) lo++;
    while (hi > a && t[hi] > s1) hi--;
    while (hi < b - 2 && t[hi + 1] < s1) hi++;
    const fpm = ((at(hi, s1) - at(lo, s0)) * unit * 60) / (s1 - s0);
    out[v - a] = fpm > LEVEL_FPM ? 1 : fpm < -LEVEL_FPM ? -1 : 0;
  }
  return out;
}

export function climbRgb(c) {
  return c > 0 ? CLIMB_RGB.up : c < 0 ? CLIMB_RGB.down : CLIMB_RGB.level;
}

// the wheel's colour for a movement on the map (east, north): up the map is red
export function directionRgb(dx, dy) {
  const h = ((Math.atan2(dx, dy) / (2 * Math.PI) + 1) % 1) * 6;
  const k = Math.floor(h) % 6, f = h - Math.floor(h);
  return WHEEL[k].map((c, i) => Math.round(c + (WHEEL[(k + 1) % 6][i] - c) * f));
}
