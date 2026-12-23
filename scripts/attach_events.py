# /// script
# requires-python = ">=3.11"
# dependencies = ["numpy", "pandas", "pyproj"]
# ///
"""Add events.py's events to player exports that already exist: events-<h>.json beside each day's other files,
named in its meta.json (`meta.events`), for the player's /events pages. No export is redone.

    uv run scripts/attach_events.py analysis/events-us.json analysis/events-europe.json --data web/data

For each export <date>-<region> in --data, the events of that local day and region. Each event's flights are matched
to rows of the export's flights table by aircraft and first-seen time (the export's own, from its chunks: a flight
first seen before the day's start is first seen at it there), and a diversion's or turn-back's onward flight is the
same aircraft's next row under the same callsign, first seen within ONWARD_S of its landing. The file:

    {"events": [{code, areas (names), airports, tz, start, end (UTC seconds), arrivals, departures,
                 moments: [{t, row (of the flight, or -1), airport (for departures, the peak and recovery), x, y
                            (the airport's position, projected metres, or null: the player's basemap has only the
                            busiest 50), kind, text, key (pause there)}, ...],
                 box (projected metres: the flights from 10 minutes before the start to their landing, and their
                      onward flights, within BOX_REACH_M of where they were at their first symptom; padded),
                 flights: [{row, outcome, origin, expected, dest, first (first symptom), landed, next (row of the
                            onward flight, or -1), onward_left, onward_landed, symptoms}, ...]}, ...]}

Flights not found in the export are left out (the count is printed).
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
from pathlib import Path

import numpy as np

MATCH_S = 600            # an event's flight and an export row match if first seen within this
ONWARD_S = 12 * 3600     # the onward flight leaves within this of the landing (events.ONWARD_H)
ENTER_S = 600            # the box covers each flight from this long before the event's start
MIN_BOX_M = 250_000      # as export_web.py's diversions boxes
BOX_PAD = 0.15
BOX_REACH_M = 600_000


def export_vertices(d: Path, meta: dict) -> dict:
    """Every vertex of the export: row (in the flights table, -1 for none), x, y (projected metres), t (UTC s)."""
    q = meta["quant"]
    rows, xs, ys, ts = [], [], [], []
    for c in meta["chunks"]:
        buf = gzip.decompress((d / c["file"]).read_bytes())
        L, N = c["legs"], c["vertices"]
        start = np.frombuffer(buf, "<u4", L, 0).astype(np.int64)
        flight = np.frombuffer(buf, "<i4", L, 4 * L)
        x = np.frombuffer(buf, "<u2", N, 8 * L)
        y = np.frombuffer(buf, "<u2", N, 8 * L + 2 * N)
        t = np.frombuffer(buf, "<i2", N, 8 * L + 4 * N)
        rows.append(np.repeat(flight, np.diff(np.append(start, N))))
        xs.append(q[0] + x / 65535 * (q[2] - q[0]))
        ys.append(q[1] + y / 65535 * (q[3] - q[1]))
        ts.append(c["t0"] + t.astype(np.float64))
    cat = lambda a, dt: np.concatenate(a) if a else np.zeros(0, dt)
    return dict(row=cat(rows, np.int32), x=cat(xs, float), y=cat(ys, float), t=cat(ts, float))


def match_rows(icao: str, t0: float, first: dict, day_start: float | None = None) -> int:
    """The row of icao's flight first seen nearest t0 (clipped to day_start), within MATCH_S; else -1."""
    target = max(t0, day_start) if day_start is not None else t0
    best = min(first.get(icao, []), key=lambda rf: abs(rf[1] - target), default=None)
    return best[0] if best is not None and abs(best[1] - target) <= MATCH_S else -1


def _code(v) -> str | None:
    """An airport code, or None (events.py writes NaN for one not known, which browsers can't parse)."""
    return v if isinstance(v, str) else None


def _box(v: dict, sel: np.ndarray, centre) -> list | None:
    if centre is not None:
        sel = sel & (np.hypot(v["x"] - centre[0], v["y"] - centre[1]) <= BOX_REACH_M)
    if not sel.any():
        return None
    x0, x1, y0, y1 = v["x"][sel].min(), v["x"][sel].max(), v["y"][sel].min(), v["y"][sel].max()
    pw = max((x1 - x0) * (1 + 2 * BOX_PAD), MIN_BOX_M)
    ph = max((y1 - y0) * (1 + 2 * BOX_PAD), MIN_BOX_M)
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    return [round(cx - pw / 2), round(cy - ph / 2), round(cx + pw / 2), round(cy + ph / 2)]


def airport_locator(region: str):
    """code -> (lat, lon), from the region's major airports (which have IST and BER, missing from openflights), else
    any openflights airport; None if unknown."""
    import airports
    majors = {a.code: (a.lat, a.lon) for a in airports.major_airports(region)}

    def locate(code):
        if code in majors:
            return majors[code]
        info = airports.airport_info(code)
        return (info[2], info[3]) if info else None
    return locate


UNLABELLED = {"hold"}  # moments the player doesn't label: a busy day's holds (New York, 12 Nov) bury the rest


def _onward_dest(flights: dict, row: int) -> str | None:
    """Where a flights-table row landed (dictionary-coded), or None."""
    v = flights["columns"].get("dest", [None] * (row + 1))[row]
    names = flights.get("dicts", {}).get("airports")
    if isinstance(v, int) and v >= 0 and names:
        return names[v]
    return v if isinstance(v, str) else None


def events_doc(events: list[dict], flights: dict, v: dict, day_start: float, place=None) -> tuple[dict, int]:
    """The events file for one export, and how many of the events' flights weren't found in it. place: airport code ->
    projected (x, y), or None."""
    cols = flights["columns"]
    order = np.argsort(v["row"], kind="stable")
    rows_sorted = v["row"][order]
    have = np.unique(rows_sorted[rows_sorted >= 0])
    lo = np.searchsorted(rows_sorted, have, "left")
    hi = np.searchsorted(rows_sorted, have, "right")
    seen = {int(r): (float(v["t"][order[a:b]].min()), float(v["t"][order[a:b]].max())) for r, a, b in zip(have, lo, hi)}
    first: dict[str, list] = {}
    for r, (fs, _) in seen.items():
        first.setdefault(cols["icao"][r], []).append((r, fs))
    out, missing = [], 0
    for e in events:
        fl, sel, starts, row_of = [], np.zeros(len(v["t"]), bool), [], {}
        for f in sorted(e["flights"], key=lambda f: f["symptoms"][0][0] if f["symptoms"] else f["t0"]):
            row = match_rows(f["icao"], f["t0"], first, day_start)
            if row < 0:
                missing += 1
                continue
            row_of[f"{f['icao']}/{int(f['t0'])}"] = row
            nxt = -1
            if f["outcome"] in ("diverted", "turned back"):
                later = [(fs, r) for r, fs in first.get(f["icao"], []) if r != row
                         and cols["callsign"][r] == cols["callsign"][row] and f["t1"] - 120 <= fs <= f["t1"] + ONWARD_S]
                nxt = min(later)[1] if later else -1
            sym = f["symptoms"]
            t_first = sym[0][0] if sym else f["t0"]
            mine = v["row"] == row
            sel |= mine & (v["t"] >= e["start"] - ENTER_S) & (v["t"] <= f["t1"])
            if mine.any():
                k = np.flatnonzero(mine)[np.argmin(np.abs(v["t"][mine] - t_first))]
                starts.append((v["x"][k], v["y"][k]))
            if nxt >= 0:
                sel |= v["row"] == nxt
            fl.append(dict(row=row, outcome=f["outcome"], origin=_code(f["origin"]), expected=_code(f.get("expected")),
                           dest=_code(f["dest"]), first=t_first, landed=f["t1"], next=nxt,
                           onward_left=seen[nxt][0] if nxt >= 0 else None,
                           onward_landed=seen[nxt][1] if nxt >= 0 else None, symptoms=sym))
        # each moment's subject: a row of the flights table ("icao/t0" in events.py), or an airport code; moments of a
        # flight not found here are left out
        moments = []
        for t, subject, kind, text, key in e["moments"]:
            if kind in UNLABELLED:
                continue
            if "/" in subject:
                if subject not in row_of:
                    continue
                moments.append(dict(t=t, row=row_of[subject], airport=None, x=None, y=None, kind=kind, text=text,
                                    key=key))
            else:
                xy = place(subject) if place else None
                moments.append(dict(t=t, row=-1, airport=subject, x=xy[0] if xy else None, y=xy[1] if xy else None,
                                    kind=kind, text=text, key=key))
        # a diverted or turned-back flight's onward flight leaving: a label, not a pause
        for f in fl:
            if f["next"] >= 0:
                # "flies on", as the tally's "flew on": the same flight carrying on, not a new departure
                to = _onward_dest(flights, f["next"]) or f["expected"] or "?"
                moments.append(dict(t=f["onward_left"], row=f["next"], airport=None, x=None, y=None, kind="onward",
                                    text=f"{cols['callsign'][f['next']]} flies on to {to}", key=False))
        moments.sort(key=lambda m: m["t"])
        centre = tuple(np.median(np.array(starts), axis=0)) if starts else None
        out.append(dict(code=e["code"], areas=e["area_names"], airports=e["airports"], tz=e.get("tz"),
                        start=e["start"], end=e["end"], arrivals=e["arrivals"], departures=e["departures"],
                        moments=moments, box=_box(v, sel, centre), flights=fl))
    return dict(events=out), missing


def attach(d: Path, events: list[dict], locate=None) -> str | None:
    """Write the events of export d's day and region into it and name the file in its meta.json; returns the name
    (None, and any old file dropped from meta, if the day has none). locate: airport code -> (lat, lon) or None
    (default airport_locator)."""
    date, region = d.name[:10], d.name[11:]
    mine = [e for e in events if e["day"] == date and e["region"] == region]
    meta = json.loads((d / "meta.json").read_text())
    old = meta.pop("events", None)
    name = None
    if mine:
        flights = json.loads((d / meta["flights"]).read_text())
        from pyproj import Transformer
        tf = Transformer.from_crs("EPSG:4326", meta["proj"], always_xy=True)
        locate = locate or airport_locator(region)

        def place(code):
            ll = locate(code)
            return tuple(round(float(c)) for c in tf.transform(ll[1], ll[0])) if ll else None
        doc, missing = events_doc(mine, flights, export_vertices(d, meta), meta["start"], place)
        data = json.dumps(doc, separators=(",", ":"), allow_nan=False).encode()
        name = f"events-{hashlib.sha1(data).hexdigest()[:10]}.json"
        (d / name).write_bytes(data)
        meta["events"] = name
        n = sum(len(e["flights"]) for e in mine)
        print(f"{d.name}: {len(mine)} events, {n - missing} of {n} flights found")
    if old and old != name and (d / old).exists():
        (d / old).unlink()
    (d / "meta.json").write_text(json.dumps(meta, separators=(",", ":")))
    return name


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("events", type=Path, nargs="+", help="events.py output, one per region")
    ap.add_argument("--data", type=Path, default=Path("web/data"), help="where the exports are (default web/data)")
    opts = ap.parse_args(argv)
    for p in opts.events:
        doc = json.loads(p.read_text())
        locate = airport_locator(doc["region"])  # once per region: it reads the airport databases
        for d in sorted(opts.data.glob(f"*-{doc['region']}")):
            if (d / "meta.json").exists() and d.name[:10] in doc["days"]:
                attach(d, doc["events"], locate)


if __name__ == "__main__":
    main()
