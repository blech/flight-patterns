// How much an aircraft can carry, and so how bright its trail is (Display's Capacity colour), in Work Load Units: one
// is a passenger or 100 kg of cargo. The table is capacity.json (scripts/capacity.py). Page-free, tested.

export const REF_WLU = 175;   // an A320 or so: drawn as bright as in the single colour
const SMALL_WLU = 15;         // a type that isn't in the table: private jets, mostly
export const WEIGHT_STEPS = 24;  // weights are stored in a byte as 24ths of REF_WLU's: up to 10.6 times it

// what a flight can carry: type an ICAO designator, airline a callsign's prefix, either null if unknown
export function capacity(table, type, airline) {
  if (!type) return REF_WLU;
  const row = table.types[type];
  if (!row) return SMALL_WLU;
  const pax = table.freighters[type];
  const cargo = pax ? !pax.includes(airline) : table.cargo_airlines.includes(airline);
  return row[cargo ? 1 : 0];
}

// a byte per flight of a flights file
export function weights(table, fl) {
  const { types, airlines } = fl.dicts, { type, airline } = fl.columns;
  const seen = new Map();
  return Uint8Array.from({ length: fl.n }, (_, i) => {
    const k = `${type[i]},${airline[i]}`;
    if (!seen.has(k)) {
      const wlu = capacity(table, types[type[i]] ?? null, airlines[airline[i]] ?? null);
      seen.set(k, Math.min(255, Math.max(1, Math.round((wlu / REF_WLU) * WEIGHT_STEPS))));
    }
    return seen.get(k);
  });
}
