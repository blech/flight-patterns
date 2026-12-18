// The altitude band filter: its address form (?alt=0-10000, ?alt=20000-), its readout, and which part of a segment
// lies inside it. A band is [low, high] in feet, high Infinity for no ceiling; null is no band.

export const ALT_TOP = 45000;  // the slider's top, meaning no ceiling
export const ALT_STEP = 500;

const snap = (ft) => Math.min(ALT_TOP, Math.max(0, Math.round(ft / ALT_STEP) * ALT_STEP));

// the band for a floor and a ceiling in feet (the slider's values, or the address's), or null for the whole range
export function band(low, high) {
  let [a, b] = [snap(low), snap(high)];
  if (a > b) [a, b] = [b, a];
  if (a === 0 && b === ALT_TOP) return null;
  return [a, b === ALT_TOP ? Infinity : b];
}

export function parseBand(s) {
  const m = /^(\d+)-(\d*)$/.exec(s || "");
  return m ? band(Number(m[1]), m[2] ? Number(m[2]) : ALT_TOP) : null;
}

export function bandParam(b) {
  return b ? `${b[0]}-${b[1] === Infinity ? "" : b[1]}` : null;
}

const ft = (n) => n.toLocaleString("en-US");
export function bandText(b) {
  if (!b) return "Any altitude";
  return b[1] === Infinity ? `${ft(b[0])} ft and up` : `${ft(b[0])}–${ft(b[1])} ft`;
}

// the fractions [g0, g1] of a segment from altitude a to b that lie inside band [low, high]; g0 > g1 if none does
export function inBand(a, b, [low, high]) {
  if (a === b) return a >= low && a <= high ? [0, 1] : [1, 0];
  const f = (h) => (h - a) / (b - a);
  const [u, w] = a < b ? [f(low), f(high)] : [f(high), f(low)];
  return [Math.max(0, u), Math.min(1, w)];
}
