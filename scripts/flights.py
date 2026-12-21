# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = ["numpy", "pandas", "pyarrow>=17"]
# ///
"""Join legs into flights and give each flight an origin and destination airport.

Usage:
    uv run scripts/flights.py parquet/2026-11-1[2-9]-us -o analysis/flights.parquet
    uv run scripts/flights.py parquet/2026-11-12-us -o analysis/legs-naive.parquet --naive

Each end of every leg is classified:
    airport  within --max-km of an airport and less than --max-alt above it (major airports first, then any
             openflights one, but a small field nearer than the major and within 2 km wins: Boeing Field, not
             Seattle-Tacoma; altitude is barometric, above sea level, so it is compared with field elevation)
    cut      within 120 s of 00:00 UTC: the day file ended (or began) mid-flight
    edge     within 50 km of the region's box: the aircraft left (or entered) the region
    low      below --max-alt (above sea level) but no airport near (a small field, or coverage lost low down)
    air      anywhere else: coverage lost in flight (a gap over the converter's --max-gap)

Consecutive legs of one aircraft join into a flight unless the first ended at an airport or the second began
at one, the callsigns differ, the gap is over --max-join, or the implied speed across the gap is implausible.
--naive skips joining (every leg is a flight). Pass consecutive days so legs cut at midnight can join.

Writes the flights table (-o) and, beside it, <name>_legs.parquet mapping (source, leg_id) to flight_id;
`source` is the Parquet folder name and `leg_id` the converter's own id, so the map joins straight to points.
A summary of how many ends were identified (airliners, A3-A5) goes to stderr.

Flights that carry on are linked, not joined: next_flight and prev_flight name the same aircraft's next or previous
flight when it left, under the same callsign and within --continue hours, from the airport this one landed at, and
didn't go back to where the chain of them began (an out-and-back under one number is two trips). A diversion and the
flight on to where it was going are linked so, and so are through flights (Southwest's BWI-MYR-BNA).
"""

from __future__ import annotations

import argparse
import re
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.dataset as pads

import airports
import history

DAY = 86400
CUT_S = 120          # a leg end this close to 00:00 UTC was cut by the day file
EDGE_KM = 50.0       # a leg end this close to the region box left or entered the region
AT_FIELD_KM = 2.0    # a leg end this close to a small field was at it, even with a major airport within reach
KM_PER_DEG = 111.32
AIRLINERS = ("A3", "A4", "A5")
COLUMNS = ["leg_id", "t", "lat", "lon", "alt"]
META = ["icao", "callsign", "category", "type", "reg"]
AIRLINE_RE = re.compile(r"^([A-Z]{3})\d")


def region_of(path: Path) -> str:
    name = Path(path).name
    return name.rsplit("-", 1)[-1] if "-" in name else name


def leg_ends(path: str) -> pd.DataFrame:
    """One row per leg of a converter output: first and last point, highest altitude, point count."""
    ds = pads.dataset(path, format="parquet")
    parts = []
    for frag in ds.get_fragments():
        tbl = frag.to_table(columns=COLUMNS + META)
        if tbl.num_rows == 0:
            continue
        leg = tbl["leg_id"].to_numpy()
        t = tbl["t"].to_numpy()
        order = np.lexsort((t, leg))
        ls = leg[order]
        starts = np.r_[0, np.flatnonzero(ls[1:] != ls[:-1]) + 1]
        ends = np.r_[starts[1:], len(ls)]
        a, b = order[starts], order[ends - 1]
        lat = tbl["lat"].to_numpy().astype(np.float64)
        lon = tbl["lon"].to_numpy().astype(np.float64)
        alt = tbl["alt"].to_numpy(zero_copy_only=False).astype(np.float64)
        alt_sorted = alt[order]
        top = np.fmax.reduceat(np.where(np.isfinite(alt_sorted), alt_sorted, -np.inf), starts)
        meta = tbl.select(META).take(a).to_pandas()
        parts.append(pd.DataFrame(dict(
            source=Path(path).name, region=region_of(Path(path)), leg_id=ls[starts],
            t0=t[a], lat0=lat[a], lon0=lon[a], alt0=alt[a],
            t1=t[b], lat1=lat[b], lon1=lon[b], alt1=alt[b],
            max_alt=np.where(np.isfinite(top), top, np.nan), points=ends - starts)).join(meta))
    return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()


def _km(lat1, lon1, lat2, lon2):
    p1, p2 = np.radians(lat1), np.radians(lat2)
    a = np.sin((p2 - p1) / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(np.radians(lon2 - lon1) / 2) ** 2
    return 6371.0088 * 2 * np.arcsin(np.minimum(1.0, np.sqrt(a)))


def _elevations(t100_db) -> dict[str, float]:
    con = airports.connect(t100_db)
    rows = con.execute("SELECT iata_code, altitude FROM openflights_airports WHERE altitude IS NOT NULL").fetchall()
    con.close()
    return {c: float(a) for c, a in rows if c}


class Matcher:
    """Nearest airport to many points at once: `major` airports are tried first, then `others`. Each is
    (codes, lats, lons) or (codes, lats, lons, elevations_ft) as lists; a point matches an airport within
    max_km that it is no more than max_alt above (or that reported no altitude). An airport of `others` wins
    over a major one if it is nearer and within AT_FIELD_KM: closer in than that the aircraft was at it, farther
    out it was more likely on approach to the major (Le Bourget lies under approaches to Charles de Gaulle)."""

    def __init__(self, major, others, max_km=10.0, max_alt=2000.0):
        self.tiers = []
        for tier in (major, others):
            if len(tier[0]):
                codes, lats, lons, *elev = (np.asarray(x) for x in tier)
                self.tiers.append((codes, lats.astype(float), lons.astype(float),
                                   elev[0].astype(float) if elev else np.zeros(len(codes))))
        self.max_km, self.max_alt = max_km, max_alt

    @classmethod
    def for_region(cls, region: str, max_km=10.0, max_alt=2000.0, t100_db=airports.T100_DB,
                   t_avia_db=airports.T_AVIA_DB):
        if not Path(t100_db).exists():
            print(f"warning: {t100_db} not found; no airports identified", file=sys.stderr)
            return cls(([], [], []), ([], [], []), max_km, max_alt)
        elev = _elevations(Path(t100_db))
        if region in airports.REGION_BBOX:
            maj = airports.major_airports(region, t100_db, t_avia_db)
            major = ([a.code for a in maj], [a.lat for a in maj], [a.lon for a in maj],
                     [elev.get(a.code, 0.0) for a in maj])
            w, s, e, n = airports.REGION_BBOX[region]
        else:
            major, (w, s, e, n) = ([], [], []), (-180.0, -90.0, 180.0, 90.0)
        of = airports._openflights(Path(t100_db))
        pad = 1.0  # degrees beyond the region box: an airport just outside can still be the nearest
        rows = [(c, v[2], v[3], elev.get(c, 0.0)) for c, v in of.items()
                if w - pad <= v[3] <= e + pad and s - pad <= v[2] <= n + pad]
        others = tuple(map(list, zip(*rows))) if rows else ([], [], [])
        return cls(major, others, max_km, max_alt)

    def match(self, lat, lon, alt=None, chunk=4000) -> np.ndarray:
        lat = np.asarray(lat, dtype=np.float64)
        lon = np.asarray(lon, dtype=np.float64)
        alt = np.full(len(lat), np.nan) if alt is None else np.asarray(alt, dtype=np.float64)
        out = np.full(len(lat), None, dtype=object)
        best = np.full(len(lat), np.inf)  # km to the airport in out
        todo = np.flatnonzero(np.isfinite(lat) & np.isfinite(lon))
        for codes, alat, alon, aelev in self.tiers:
            near = todo[~(alt[todo] > aelev.max() + self.max_alt)]  # skip ends above every airport (cruise)
            for k in range(0, len(near), chunk):
                idx = near[k:k + chunk]
                d = _km(lat[idx, None], lon[idx, None], alat[None, :], alon[None, :])
                high = alt[idx, None] > aelev[None, :] + self.max_alt  # nan altitude compares False: allowed
                d[high] = np.inf
                j = np.argmin(d, axis=1)
                km = d[np.arange(len(idx)), j]
                # a later tier replaces an earlier one's airport only when nearer and close enough to be at it
                ok = (km <= self.max_km) & (~np.isfinite(best[idx]) | ((km < best[idx]) & (km <= AT_FIELD_KM)))
                out[idx[ok]], best[idx[ok]] = codes[j[ok]], km[ok]
        return out


def _edge_km(lat, lon, bbox):
    w, s, e, n = bbox
    ns = np.minimum(lat - s, n - lat) * KM_PER_DEG
    ew = np.minimum(lon - w, e - lon) * KM_PER_DEG * np.cos(np.radians(lat))
    return np.minimum(ns, ew)


def classify(legs: pd.DataFrame, matcher: Matcher, max_alt=2000.0) -> pd.DataFrame:
    # max_alt here only decides "low" (above sea level); the matcher compares with each airport's elevation
    """Add origin/start_kind and dest/end_kind to a region's legs (see the module docstring)."""
    legs = legs.copy()
    bbox = airports.REGION_BBOX.get(legs["region"].iloc[0]) if len(legs) else None
    for end, (t, lat, lon, alt), code_col, kind_col in (
            ("start", ("t0", "lat0", "lon0", "alt0"), "origin", "start_kind"),
            ("end", ("t1", "lat1", "lon1", "alt1"), "dest", "end_kind")):
        tt, la, lo, al = (legs[c].to_numpy(np.float64) for c in (t, lat, lon, alt))
        low = ~np.isfinite(al) | (al <= max_alt)
        code = matcher.match(la, lo, al)
        since = tt - np.floor(tt / DAY) * DAY
        cut = since <= CUT_S if end == "start" else since >= DAY - CUT_S
        edge = _edge_km(la, lo, bbox) <= EDGE_KM if bbox else np.zeros(len(legs), bool)
        kind = np.select([cut, code != None, edge, low], ["cut", "airport", "edge", "low"], "air")  # noqa: E711
        code[kind != "airport"] = None
        legs[code_col], legs[kind_col] = code, kind
    return legs


def join_legs(legs: pd.DataFrame, max_join_s=7200.0, max_kmh=1100.0, min_kmh_long=150.0,
              long_gap_s=1800.0) -> pd.Series:
    """flight number per leg (legs of one region). Joins a leg to the same aircraft's previous one when neither
    end between them is an airport, the callsigns agree (or one is missing), the gap is at most max_join_s and
    the implied speed across it at most max_kmh (and, for gaps over long_gap_s, at least min_kmh_long: an
    aircraft that reappears where it vanished an hour later most likely landed somewhere unseen)."""
    legs = legs.sort_values(["icao", "t0"], kind="stable")
    prev = legs.shift(1)
    gap = legs["t0"].to_numpy() - prev["t1"].to_numpy(np.float64)
    km = _km(prev["lat1"].to_numpy(np.float64), prev["lon1"].to_numpy(np.float64),
             legs["lat0"].to_numpy(), legs["lon0"].to_numpy())
    kmh = km / np.maximum(gap, 1.0) * 3600
    cs, pcs = legs["callsign"], prev["callsign"]
    join = ((legs["icao"] == prev["icao"]).to_numpy()
            & (prev["end_kind"] != "airport").to_numpy() & (legs["start_kind"] != "airport").to_numpy()
            & (cs.isna() | pcs.isna() | (cs == pcs)).to_numpy()
            & (gap >= -60) & (gap <= max_join_s) & (kmh <= max_kmh)
            & ((gap <= long_gap_s) | (kmh >= min_kmh_long)))
    return pd.Series(np.cumsum(~join), index=legs.index)


def continuations(flights: pd.DataFrame, max_gap_s=12 * 3600.0, allow=None) -> pd.DataFrame:
    """next_flight and prev_flight (flight_id, or <NA>) for each flight, in its order (see the module docstring).
    allow: per flight, whether its operator may continue (history.scheduled); None allows every one."""
    f = flights.reset_index(drop=True)
    group = [c for c in ("region", "icao") if c in f]
    order = f.sort_values([*group, "t0"], kind="stable").index.to_numpy()
    a, b = order[:-1], order[1:]
    same = np.ones(len(a), dtype=bool)
    for c in group:
        same &= (f[c].to_numpy()[a] == f[c].to_numpy()[b])
    cs = f["callsign"].to_numpy(object)
    gap = f["t0"].to_numpy(np.float64)[b] - f["t1"].to_numpy(np.float64)[a]
    ok = (same & (f["end_kind"].to_numpy(object)[a] == "airport") & (f["start_kind"].to_numpy(object)[b] == "airport")
          & (f["dest"].to_numpy(object)[a] == f["origin"].to_numpy(object)[b])
          & np.array([isinstance(x, str) and x == y for x, y in zip(cs[a], cs[b])], dtype=bool)
          & (gap >= -60) & (gap <= max_gap_s))
    if allow is not None:
        ok &= np.asarray(allow, dtype=bool)[a]
    nxt = np.full(len(f), -1, dtype=np.int64)
    origin, dest = f["origin"].to_numpy(object), f["dest"].to_numpy(object)
    began = origin.copy()  # where each flight's chain began, carried forward in time order
    for i, j in zip(a[ok], b[ok]):  # pairs come in time order per aircraft, so a chain's start is known when needed
        if isinstance(dest[j], str) and dest[j] == began[i]:
            continue  # back to where the chain began: the trip back
        nxt[i], began[j] = j, began[i]
    ids = f["flight_id"].to_numpy()
    out = pd.DataFrame({"next_flight": pd.array([ids[k] if k >= 0 else pd.NA for k in nxt], dtype="Int64"),
                        "prev_flight": pd.array([pd.NA] * len(f), dtype="Int64")})
    has = np.flatnonzero(nxt >= 0)
    out.loc[nxt[has], "prev_flight"] = ids[has]
    return out


def operators_allowed(flights: pd.DataFrame, files: list[Path]) -> list[bool] | None:
    """Per flight, whether its operator flies a schedule, so may continue (NetJets' hops are charters), from history
    files; None (every operator) with fewer than history.MIN_SCORE_DAYS days, too few to see a route repeat."""
    if len(files) < history.MIN_SCORE_DAYS:
        print(f"only {len(files)} days of history: continuations for every operator", file=sys.stderr)
        return None
    allow = history.scheduled(history.operator_scores(history.read(files)), flights["airline"])
    print(f"continuations for {sum(allow):,} of {len(allow):,} flights' operators, from {len(files)} days of history",
          file=sys.stderr)
    return allow


GROUND_BLIP_S = 600  # an airliner's "flight" from an airport back to it in less time than this never flew
BLIP_CATEGORIES = ("A3", "A4", "A5")  # not light aircraft (A1) or rotorcraft (A7): their circuits and hops are real


def drop_ground_blips(flights: pd.DataFrame, legs: pd.DataFrame,
                      min_s: float = GROUND_BLIP_S) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Flights and legs without the ground blips: a transponder briefly reporting airborne on the ground (lining
    up, say) makes an airport-to-same-airport "flight" of seconds, just before the real one. Real turn-backs take 10
    minutes or more; in 14-19 Dec 2026 (US), 85 of 141 returns flagged by diversions.py were blips. Airliners only
    (A3-A5, about 450 in those days, a few seconds to a minute): 28,000 others were real, mostly light aircraft
    flying circuits (about 4 minutes) and helicopters. Their points stay in the Parquet, so they still draw, as
    traffic of no flight."""
    if flights.empty:
        return flights, legs
    blip = ((flights["start_kind"] == "airport") & (flights["end_kind"] == "airport")
            & (flights["origin"] == flights["dest"]) & ((flights["t1"] - flights["t0"]) < min_s)
            & flights["category"].isin(BLIP_CATEGORIES))
    gone = set(flights.loc[blip, "flight_id"])
    return flights[~blip].reset_index(drop=True), legs[~legs["flight_id"].isin(gone)].reset_index(drop=True)


def build_flights(legs: pd.DataFrame, naive=False, **join_kw) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(flights, legs with flight_id) from classified legs of any regions."""
    if not len(legs):
        return pd.DataFrame(), legs.assign(flight_id=pd.Series(dtype="int64"))
    legs = legs.copy()
    base = 0
    ids = pd.Series(0, index=legs.index, dtype="int64")
    for _, g in legs.groupby("region", sort=True):
        n = pd.Series(np.arange(1, len(g) + 1), index=g.sort_values(["icao", "t0"]).index) if naive \
            else join_legs(g, **join_kw)
        ids.loc[n.index] = n.to_numpy() + base
        base += int(n.max())
    legs["flight_id"] = ids
    legs = legs.sort_values(["flight_id", "t0"], kind="stable")
    g = legs.groupby("flight_id", sort=False)
    first, last = g.head(1).set_index("flight_id"), g.tail(1).set_index("flight_id")
    callsign = g["callsign"].agg(lambda s: s.dropna().mode().iloc[0] if s.notna().any() else None)
    flights = pd.DataFrame(dict(
        icao=first["icao"], callsign=callsign, airline=callsign.map(airline_of),
        category=first["category"], type=first["type"], reg=first["reg"], region=first["region"],
        origin=first["origin"], start_kind=first["start_kind"], dest=last["dest"], end_kind=last["end_kind"],
        t0=first["t0"], t1=last["t1"], max_alt=g["max_alt"].max(), legs=g.size(), points=g["points"].sum(),
    )).reset_index()
    return flights, legs


def airline_of(callsign) -> str | None:
    """ICAO airline designator from a callsign like DAL123 (the operating carrier); None for N-numbers etc."""
    m = AIRLINE_RE.match(callsign) if isinstance(callsign, str) else None
    return m.group(1) if m else None


def _codes(spec: str) -> set[str]:
    return {c.strip().upper() for c in spec.split(",") if c.strip()}


def select_flights(flights: pd.DataFrame, route: str | None = None, origin: str | None = None,
                   into: str | None = None, airline: str | None = None, type: str | None = None) -> pd.DataFrame:
    """Flights matching every filter given. route "JFK-SFO" means either direction; each side, and origin, into,
    airline and type, may be a comma list ("JFK,LGA,EWR-SFO"). airline is the ICAO prefix of the callsign (JBU);
    type is the ICAO aircraft type designator from readsb's database (B738, A388)."""
    keep = np.ones(len(flights), dtype=bool)
    o, d = flights["origin"], flights["dest"]
    if route:
        if route.count("-") != 1:
            raise ValueError(f"--route wants two ends, like JFK-SFO: {route!r}")
        a, b = (_codes(x) for x in route.split("-"))
        keep &= ((o.isin(a) & d.isin(b)) | (o.isin(b) & d.isin(a))).to_numpy()
    if origin:
        keep &= o.isin(_codes(origin)).to_numpy()
    if into:
        keep &= d.isin(_codes(into)).to_numpy()
    if airline:
        keep &= flights["airline"].isin(_codes(airline)).to_numpy()
    if type:
        keep &= flights["type"].isin(_codes(type)).to_numpy()
    return flights[keep]


def t100_routes(t100_db=airports.T100_DB, year=airports.US_YEAR) -> set[tuple[str, str]]:
    if not Path(t100_db).exists():
        return set()
    con = airports.connect(t100_db)
    rows = con.execute("SELECT origin, dest FROM route_year_totals WHERE year = ? AND deps > 0", (year,)).fetchall()
    con.close()
    return set(rows)


def summary(flights: pd.DataFrame, legs: pd.DataFrame, routes: set | None = None, top=15) -> str:
    """Text summary for airliners (A3-A5): how often each end was identified, and the busiest routes."""
    f = flights[flights["category"].isin(AIRLINERS)]
    lg = legs[legs["category"].isin(AIRLINERS)]
    out = [f"airliner legs {len(lg):,}  flights {len(f):,}  (multi-leg flights {int((f['legs'] > 1).sum()):,})"]
    if not len(f):
        return "\n".join(out)
    o, d = f["origin"].notna(), f["dest"].notna()
    both = o & d
    out.append(f"origin known {o.mean():.1%}  dest known {d.mean():.1%}  both {both.mean():.1%}")
    for col in ("start_kind", "end_kind"):
        vc = f[col].value_counts(normalize=True)
        out.append(f"{col:10s} " + "  ".join(f"{k} {v:.1%}" for k, v in vc.items()))
    same = both & (f["origin"] == f["dest"])
    out.append(f"origin == dest: {int(same.sum()):,} ({same.sum() / max(both.sum(), 1):.1%} of both-known)")
    pairs = f[both & ~same]
    if routes and len(pairs):
        us = pairs[pairs["region"] == "us"]
        if len(us):
            hit = np.array([(a, b) in routes for a, b in zip(us["origin"], us["dest"])])
            out.append(f"US routes with 2025 T-100 service: {hit.mean():.1%} of {len(us):,} flights; "
                       f"unmatched: " + ", ".join(f"{a}-{b} {n}" for (a, b), n in
                                                   us[~hit].groupby(["origin", "dest"]).size()
                                                   .sort_values(ascending=False).head(8).items()))
    out.append(f"airline from callsign {f['airline'].notna().mean():.1%}  type known {f['type'].notna().mean():.1%}")
    if "next_flight" in f:
        out.append(f"continue as another flight (a stop under one callsign): {int(f['next_flight'].notna().sum()):,}")
    top_routes = pairs.groupby(["origin", "dest"]).size().sort_values(ascending=False).head(top)
    out.append("top routes: " + ", ".join(f"{a}-{b} {n}" for (a, b), n in top_routes.items()))
    return "\n".join(out)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("parquet", type=Path, nargs="+", help="Parquet directories from traces_to_parquet.py")
    ap.add_argument("-o", "--out", type=Path, required=True, help="output flights table (.parquet)")
    ap.add_argument("--naive", action="store_true", help="don't join legs: every leg is a flight")
    ap.add_argument("--max-km", type=float, default=10.0, help="airport within this of a low leg end, km (default 10)")
    ap.add_argument("--max-alt", type=float, default=2000.0,
                    help="a leg end at most this far above an airport, ft, can be at it (default 2000)")
    ap.add_argument("--max-join", type=float, default=7200.0,
                    help="longest gap, s, between legs that join into one flight (default 7200)")
    ap.add_argument("--continue", dest="continue_h", type=float, default=12.0,
                    help="longest time on the ground, hours, for a flight to continue as the next (default 12)")
    ap.add_argument("--history-files", type=Path, nargs="+", default=[], metavar="FILE",
                    help="history files (history.py) of the days before: continuations only for operators that fly a "
                    f"schedule (a share of at least {history.CUT} of their flights on routes flown on {history.MIN_DAYS}+ "
                    "days; operators with too few flights to say count as scheduled); without them, every operator")
    ap.add_argument("-j", "--jobs", type=int, default=4, help="input directories read at once (default 4)")
    opts = ap.parse_args(argv)

    t0 = time.time()
    with ProcessPoolExecutor(max_workers=min(opts.jobs, len(opts.parquet))) as pool:
        parts = list(pool.map(leg_ends, [str(p) for p in opts.parquet]))
    legs = pd.concat([p for p in parts if len(p)], ignore_index=True)
    print(f"read {len(legs):,} legs from {len(opts.parquet)} folders ({time.time() - t0:.0f}s)", file=sys.stderr)
    legs = pd.concat([classify(g, Matcher.for_region(r, opts.max_km, opts.max_alt), opts.max_alt)
                      for r, g in legs.groupby("region")], ignore_index=True)
    flights, legs = build_flights(legs, naive=opts.naive, max_join_s=opts.max_join)
    n = len(flights)
    flights, legs = drop_ground_blips(flights, legs)
    print(f"left out {n - len(flights):,} ground blips (same airport, under {GROUND_BLIP_S // 60} min)", file=sys.stderr)
    if len(flights):
        allow = operators_allowed(flights, opts.history_files) if opts.history_files else None
        flights = pd.concat([flights, continuations(flights, opts.continue_h * 3600, allow)], axis=1)
    opts.out.parent.mkdir(parents=True, exist_ok=True)
    flights.to_parquet(opts.out, index=False)
    legs_out = opts.out.with_name(opts.out.stem + "_legs.parquet")
    legs.to_parquet(legs_out, index=False)
    print(f"wrote {len(flights):,} flights to {opts.out} and {len(legs):,} legs to {legs_out} "
          f"({time.time() - t0:.0f}s)", file=sys.stderr)
    print(summary(flights, legs, t100_routes()), file=sys.stderr)


if __name__ == "__main__":
    main()
