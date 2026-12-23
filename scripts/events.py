# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = ["numpy", "pandas", "pyarrow>=17"]
# ///
"""Disruption events per airport area: the flights that diverted, turned back, went around or held, and the
departures that didn't happen, gathered into one event per disruption (docs/superpowers/specs/2026-12-21-events-
design.md).

Usage:
    uv run scripts/events.py --region us --flights analysis/flights-us-*.parquet \\
        --holds analysis/holds-*-us.parquet --go-arounds analysis/go-arounds-*-us.parquet \\
        --parquet parquet/*-us --days 2026-11-09..2026-12-19 -o analysis/events-us.json

Symptoms come from the separate detectors: holds (find_loops.py, 10 minutes or more in a flight), go-arounds
(go_arounds.py), diversions and returns (diversions.py, run here on the same flights). Each affected flight counts
once, at the area it was trying to land in, by its final outcome. Departures to and from each area are counted per
15 minutes of the local day (from 03:00 in the airport's own time zone) and compared with the usual: the median over
the 14 nearest days, earlier ones first (later ones only to make up the number), of the same weekday if at least two.

All thresholds are module constants and starting points, to be tuned on known cases.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

import airports
import diversions
import military

AIRLINE_CALLSIGN = re.compile(r"^[A-Z]{3}\d")
HOLD_MIN = 10.0      # minutes held in a flight that make it affected
ONWARD_H = 12.0      # an onward flight (same aircraft and callsign, from where it landed) within this long
BASELINE_DAYS = 14
SAME_WEEKDAY_MIN = 2
SLOT_S = 900
DAY_START_H = 3      # the local day starts at 03:00 (as region_config.DAY_START)
OUTCOMES = ("diverted", "turned back", "go-around", "held")   # in priority order


def area_map(region: str) -> pd.DataFrame:
    """The region's major airports, indexed by code: area, area_name, tz, lat, lon, rank (0 = most passengers)."""
    ap = sorted(airports.major_airports(region), key=lambda a: -a.passengers)
    return pd.DataFrame([dict(code=a.code, area=a.area, area_name=a.area_name, tz=a.tz, lat=a.lat, lon=a.lon,
                              rank=k) for k, a in enumerate(ap)]).set_index("code")


def load_flights(paths: list[Path]) -> pd.DataFrame:
    """Airliner flights with an airline callsign, not military, not ground blips (flights.drop_ground_blips, for
    tables made before flights.py dropped them), from flights tables (newest first: where tables overlap, the first
    copy of a flight is kept, diversions.load)."""
    import flights as flights_mod
    f = diversions.load(paths)
    f, _ = flights_mod.drop_ground_blips(f, pd.DataFrame(columns=["flight_id"]))
    ok = f["callsign"].fillna("").str.match(AIRLINE_CALLSIGN)
    f = f[ok & ~np.array(military.military_mask(f["icao"], f["callsign"], f["type"]), dtype=bool)]
    return f.reset_index(drop=True)


def _symptom_rows(f: pd.DataFrame, events: pd.DataFrame, tcol: str) -> pd.DataFrame:
    """events (with icao and a time tcol) matched to the flight they happened in, by aircraft and time: the
    aircraft's latest flight starting at or before tcol, if it hadn't ended."""
    cols = ["flight_id", "t0", "t1"]
    if events is None or events.empty:
        return pd.DataFrame(columns=cols + (list(events.columns) if events is not None else []))
    e = events[events["icao"].isin(set(f["icao"]))].copy()
    e[tcol] = e[tcol].astype(np.float64)
    e = e.sort_values(tcol)
    ff = f[["flight_id", "icao", "t0", "t1"]].astype({"t0": np.float64}).sort_values("t0")
    m = pd.merge_asof(e, ff, left_on=tcol, right_on="t0", by="icao", direction="backward",
                      suffixes=("_e", ""))
    m = m[m["flight_id"].notna() & (m[tcol] <= m["t1"])]
    return m.astype({"flight_id": f["flight_id"].dtype})


LANDED_S = 120  # a diversion's nearest point to the expected airport this close to its landing is the landing


def flight_outcomes(f: pd.DataFrame, div: pd.DataFrame, holds: pd.DataFrame, gas: pd.DataFrame,
                    areas: pd.DataFrame, turn_away: dict | None = None) -> pd.DataFrame:
    """One row per affected flight: flight_id, icao, callsign, t0, t1, origin, dest, expected, area (the area it was
    trying to land in), origin_area, outcome (OUTCOMES, the first that applies), first_t, symptoms ([(t, kind, detail)]
    in time order: go-around/airport, hold/minutes, turn-away/where it landed (divert/where it landed, at its
    landing, if it came nearest the expected airport there), turn-back/its origin) and onward_t1
    (when the flight it carried on as landed, else NaN). div: diversions.find rows (likely, and possible ones that
    returned or flew on). turn_away: {(icao, t0): UTC seconds} when a diverted or returned flight turned away; else
    its landing time stands in."""
    area_of = areas["area"].to_dict()
    onward = _onward(f)
    f = f.copy()
    sym: dict[int, list] = {}

    # diversions and returns
    d = div if div is not None else pd.DataFrame(columns=["icao", "t0"])
    if len(d):
        d = d[(d["level"] == "likely") | (d["reason"] == "returned") | d["onward_callsign"].notna()]
    d = f[["flight_id", "icao", "t0", "t1", "origin", "dest"]].merge(
        d[["icao", "t0", "reason", "expected"]], on=["icao", "t0"]) if len(d) else d.assign(flight_id=[])
    kind = {}
    for r in d.itertuples():
        returned = r.reason == "returned"
        t = (turn_away or {}).get((r.icao, r.t0), r.t1)
        # nearest the expected airport where it landed: it never turned away from it (UAL2280, ORD to MCO, came down
        # at Charleston), so the moment is its landing
        what = "turn-back" if returned else "divert" if t >= r.t1 - LANDED_S else "turn-away"
        sym.setdefault(r.flight_id, []).append((float(t), what, r.origin if returned else r.dest))
        kind[r.flight_id] = ("turned back" if returned else "diverted", r.expected)

    # go-arounds
    for r in _symptom_rows(f, gas, "t").itertuples():
        sym.setdefault(r.flight_id, []).append((float(r.t), "go-around", r.airport))

    # holds: a flight counts as held if its holds total HOLD_MIN or more
    h = _symptom_rows(f, None if holds is None else holds.rename(columns={"t0": "h0", "t1": "h1"}), "h0")
    held = set()
    if len(h):
        h = h.assign(minutes=(h["h1"] - h["h0"]) / 60)
        tot = h.groupby("flight_id")["minutes"].sum()
        held = set(tot[tot >= HOLD_MIN].index)
        for r in h[h["flight_id"].isin(held)].itertuples():
            sym.setdefault(r.flight_id, []).append((float(r.h0), "hold", round(float(r.minutes))))

    gone = {fid for fid, s in sym.items() if any(k == "go-around" for _, k, _ in s)}
    affected = set(kind) | gone | held
    f = f[f["flight_id"].isin(affected)].copy()
    if f.empty:
        return pd.DataFrame(columns=["flight_id", "icao", "callsign", "t0", "t1", "origin", "dest", "expected", "area",
                                     "origin_area", "outcome", "first_t", "symptoms", "onward_t1"])
    f["outcome"] = [kind[i][0] if i in kind else "go-around" if i in gone else "held" for i in f["flight_id"]]
    f["expected"] = [kind[i][1] if i in kind else None for i in f["flight_id"]]
    # where it was trying to land: the usual airport for a diversion or return, else where it landed
    f["intended"] = f["expected"].where(f["expected"].notna(), f["dest"])
    # training (back to its origin, not a return) is not affected
    f = f[(f["origin"] != f["dest"]) | f["flight_id"].isin(kind)]
    f["area"] = f["intended"].map(area_of)
    f["origin_area"] = f["origin"].map(area_of)
    f = f[f["area"].notna()].copy()
    f["symptoms"] = [sorted(sym.get(i, ()), key=lambda s: s[0]) for i in f["flight_id"]]
    f = f[f["symptoms"].map(len) > 0]
    f["first_t"] = [s[0][0] for s in f["symptoms"]]
    f["onward_t1"] = f["flight_id"].map(onward).to_numpy()
    return f[["flight_id", "icao", "callsign", "t0", "t1", "origin", "dest", "expected", "area", "origin_area",
              "outcome", "first_t", "symptoms", "onward_t1"]].reset_index(drop=True)


def _onward(f_all: pd.DataFrame) -> pd.Series:
    """For each flight of f_all, its onward flight's landing time: the same aircraft's next flight, under the same
    callsign, from where this one landed, within ONWARD_H; else NaN. Indexed by flight_id."""
    g = f_all.sort_values(["icao", "t0"])
    nxt = g.groupby("icao")[["callsign", "origin", "t0", "t1"]].shift(-1)
    ok = (nxt["callsign"] == g["callsign"]) & (nxt["origin"] == g["dest"]) & (nxt["t0"] - g["t1"] <= ONWARD_H * 3600)
    return pd.Series(np.where(ok, nxt["t1"], np.nan), index=g["flight_id"].to_numpy())


def _local(t: pd.Series, tz: pd.Series) -> tuple[list, list]:
    """Local day (from DAY_START_H) and 15-minute slot of UTC seconds t, each in its own time zone."""
    days, slots = [None] * len(t), [0] * len(t)
    t = pd.Series(np.asarray(t, dtype=np.float64))
    tz = pd.Series(np.asarray(tz, dtype=object))
    for zone, idx in tz.groupby(tz).groups.items():
        loc = pd.to_datetime(t[idx], unit="s", utc=True).dt.tz_convert(zone).dt.tz_localize(None)
        loc = loc - pd.Timedelta(hours=DAY_START_H)
        for k, v in zip(idx, loc):
            days[k], slots[k] = v.date(), (v.hour * 60 + v.minute) // 15
    return days, slots


def slot_counts(f: pd.DataFrame, areas: pd.DataFrame) -> pd.DataFrame:
    """Departures per area, local day and 15-minute slot (from 03:00 in the area airport's own time zone): n_to, the
    flights that left a seen airport for the area, and n_from, the flights that left the area. Not training flights
    (back to their origin). A count_dest column, if present, stands in for a destination not seen (so a coverage
    gap at the destination doesn't look like flights not leaving)."""
    f = f[f["origin"].notna() & (f["start_kind"] == "airport") & (f["origin"] != f["dest"])]
    if "count_dest" in f:   # its usual destination where it wasn't seen arriving (a coverage gap there)
        f = f.assign(dest=f["dest"].where(f["dest"].notna(), f["count_dest"]))
    parts = []
    for side, col in (("n_to", "dest"), ("n_from", "origin")):
        g = f[f[col].isin(areas.index)]
        if g.empty:
            continue
        a = areas.loc[g[col]]
        day, slot = _local(g["t0"].to_numpy(), a["tz"].to_numpy())
        parts.append(pd.DataFrame(dict(day=day, area=a["area"].to_numpy(), slot=slot)).assign(side=side))
    if not parts:
        return pd.DataFrame(columns=["day", "area", "slot", "n_to", "n_from"])
    c = pd.concat(parts).groupby(["day", "area", "slot", "side"]).size().unstack("side", fill_value=0)
    for side in ("n_to", "n_from"):
        if side not in c:
            c[side] = 0
    return c[["n_to", "n_from"]].reset_index().rename_axis(None, axis=1)


def baseline_days(day: date, available, n: int = BASELINE_DAYS, same_weekday: bool = True) -> list[date]:
    """The days the usual for day is taken from: up to n days before it, nearest first, made up with the nearest days
    after it when there are fewer; of those, the same weekday if at least SAME_WEEKDAY_MIN. Sorted."""
    avail = sorted(set(available) - {day})
    before = [d for d in reversed(avail) if d < day][:n]
    after = [d for d in avail if d > day][:max(0, n - len(before))]
    pick = before + after
    if same_weekday:
        same = [d for d in pick if d.weekday() == day.weekday()]
        if len(same) >= SAME_WEEKDAY_MIN:
            pick = same
    return sorted(pick)


def usual(counts: pd.DataFrame, day: date, cols=("n_to", "n_from"), keys=("area", "slot"),
          available=None, same_weekday: bool = True) -> pd.DataFrame:
    """The median of cols per keys over the baseline days for day, a key missing on a day counting as 0. available:
    the days processed (default: those in counts; a processed day with no rows at all must be named here)."""
    keys, cols = list(keys), list(cols)
    base = baseline_days(day, set(counts["day"]) if available is None else set(available), same_weekday=same_weekday)
    c = counts[counts["day"].isin(base)]
    if c.empty:
        return pd.DataFrame(columns=keys + cols)
    grid = c.set_index(["day", *keys])[cols]
    full = pd.MultiIndex.from_product([base, *[sorted(set(c[k])) for k in keys]], names=["day", *keys])
    grid = grid.groupby(level=list(range(len(keys) + 1))).sum().reindex(full, fill_value=0)
    out = grid.groupby(level=list(range(1, len(keys) + 1))).median()
    return out[(out != 0).any(axis=1)].astype(float).reset_index()


# ---- series and episodes

AFFECTED_MIN = 3       # affected arrivals in a rolling hour that can make a bin abnormal
AFFECTED_FACTOR = 3.0  # ... and at least this many times the usual for that hour
HOLD_FACTOR = 5.0      # flights that only held judged on their own: this many times the usual held, as holding is
                       # routine at some airports (Heathrow's stacks)
HOLD_DAY_FACTOR = 1.5  # ... on a day when the area's holding was this many times its usual daily total (Heathrow's
                       # holding is mostly 05:00-13:00, so an evening burst is "5x" an hour that is usually empty)
REGION_AFTER_S = 12 * 3600  # departures-only episodes are held back this long after a region-wide shortfall (the
                            # recovery from a countrywide stop)
DEP_SHARE = 0.5        # departures to the area in a rolling hour at or below this share of usual
DEP_MIN_USUAL = 8      # ... where the usual for that hour is at least this many
GAP_S = 2700           # quiet stretches shorter than this inside an episode don't split it
WINDOW = 4             # bins in the rolling hour
SPAN_SLOTS = 48        # the series runs this many slots (12 h) either side of the day


def affected_counts(outcomes: pd.DataFrame, areas: pd.DataFrame) -> pd.DataFrame:
    """Affected arrivals per area, local day and slot of their first symptom: day, area, slot, n_aff (diverted,
    turned back, went around) and n_held (only held)."""
    if outcomes.empty:
        return pd.DataFrame(columns=["day", "area", "slot", "n_aff", "n_held"])
    tz = areas.drop_duplicates("area").set_index("area")["tz"]
    day, slot = _local(outcomes["first_t"].to_numpy(), outcomes["area"].map(tz).to_numpy())
    held = (outcomes["outcome"] == "held").to_numpy() if "outcome" in outcomes else np.zeros(len(outcomes), bool)
    c = pd.DataFrame(dict(day=day, area=outcomes["area"].to_numpy(), slot=slot, n_aff=~held, n_held=held))
    return c.groupby(["day", "area", "slot"])[["n_aff", "n_held"]].sum().astype("int64").reset_index()


def _slot_t(day: date, slots: np.ndarray, zone: str) -> np.ndarray:
    """UTC seconds at the start of each slot of day (slots may run below 0 or past the day), in zone's wall clock."""
    start = pd.Timestamp(day) + pd.Timedelta(hours=DAY_START_H)
    wall = start + pd.to_timedelta(slots * 15, unit="min")
    loc = pd.DatetimeIndex(wall).tz_localize(zone, ambiguous="NaT", nonexistent="shift_forward")
    t = (loc.tz_convert("UTC").tz_localize(None) - pd.Timestamp("1970-01-01")).total_seconds().to_numpy()
    return np.where(np.isfinite(t), t, (start - pd.Timestamp("1970-01-01")).total_seconds() + slots * SLOT_S)


def series(counts: pd.DataFrame, day: date, available, areas: pd.DataFrame) -> pd.DataFrame:
    """Per area with any counts near day, its 15-minute bins from SPAN_SLOTS before the day to SPAN_SLOTS after it:
    area, slot (from the day's 03:00), bin_t (UTC seconds), and affected, dep_to, dep_from with their usual
    (usual_affected, usual_to, usual_from). A bin outside the day takes its own day's counts and usual. counts: the
    union of slot_counts and affected_counts (missing columns count 0)."""
    counts = counts.copy()
    for c in ("n_to", "n_from", "n_aff", "n_held"):
        counts[c] = counts[c].fillna(0) if c in counts else 0
    tz = areas.drop_duplicates("area").set_index("area")["tz"]
    near = {day - timedelta(days=1): -96, day: 0, day + timedelta(days=1): 96}
    parts = []
    for d, off in near.items():
        own = counts[counts["day"] == d].groupby(["area", "slot"])[["n_to", "n_from", "n_aff", "n_held"]].sum()
        u = usual(counts, d, cols=("n_to", "n_from", "n_aff"), available=available)
        # holding is judged against all fourteen days, not two of the same weekday: at airports where holding is
        # routine, two quiet days would make an ordinary one look bad
        uh = usual(counts, d, cols=("n_held",), available=available, same_weekday=False)
        u = u.merge(uh, on=["area", "slot"], how="outer").set_index(["area", "slot"])
        u = u.reindex(columns=["n_to", "n_from", "n_aff", "n_held"]).add_suffix("_u")
        both = own.join(u, how="outer")
        both = both.fillna(0).reset_index()
        both["slot"] = both["slot"] + off
        parts.append(both)
    s = pd.concat(parts, ignore_index=True)
    s = s[(s["slot"] >= -SPAN_SLOTS) & (s["slot"] < 96 + SPAN_SLOTS) & s["area"].isin(tz.index)]
    out = []
    for area, g in s.groupby("area"):
        full = pd.DataFrame(dict(slot=np.arange(-SPAN_SLOTS, 96 + SPAN_SLOTS)))
        g = full.merge(g, on="slot", how="left").fillna({c: 0 for c in g.columns if c not in ("area", "slot")})
        g["area"] = area
        g["bin_t"] = _slot_t(day, g["slot"].to_numpy(), tz[area])
        out.append(g)
    cols = ["area", "slot", "bin_t", "affected", "usual_affected", "held", "usual_held", "usual_held_day", "dep_to",
            "usual_to", "dep_from", "usual_from"]
    if not out:
        return pd.DataFrame(columns=cols)
    # a usual day's holding: the median of whole days' totals (bursts come at different times, so the sum of each
    # slot's median would be far too low)
    daily = counts.groupby(["day", "area"])["n_held"].sum().reset_index()
    uday = usual(daily, day, cols=("n_held",), keys=("area",), available=available, same_weekday=False)
    uday = uday.set_index("area")["n_held"] if len(uday) else pd.Series(dtype=float)
    s = pd.concat(out, ignore_index=True)
    s["usual_held_day"] = s["area"].map(uday).fillna(0.0).to_numpy()
    s = s.rename(columns={
        "n_aff": "affected", "n_aff_u": "usual_affected", "n_held": "held", "n_held_u": "usual_held",
        "n_to": "dep_to", "n_to_u": "usual_to",
        "n_from": "dep_from", "n_from_u": "usual_from"})
    return s[cols].sort_values(["area", "slot"]).reset_index(drop=True)


def _roll(s: pd.DataFrame, col: str) -> pd.Series:
    return s.groupby("area")[col].transform(lambda x: x.rolling(WINDOW, min_periods=1).sum())


def region_short(s: pd.DataFrame) -> pd.Series:
    """For each bin time, whether the whole region's departures over the rolling hour were at or below DEP_SHARE of
    usual (a countrywide stop, left to a later region-wide check). Indexed by bin_t."""
    r = s.groupby("bin_t")[["dep_to", "usual_to"]].sum().sort_index()
    rr = r.rolling(WINDOW, min_periods=1).sum()
    short = (rr["usual_to"] >= DEP_MIN_USUAL) & (rr["dep_to"] <= DEP_SHARE * rr["usual_to"])
    # and for REGION_AFTER_S after it ends
    after = short.astype(int).rolling(int(REGION_AFTER_S // SLOT_S) + 1, min_periods=1).max()
    return after.astype(bool)


def region_day_ratio(s: pd.DataFrame) -> float:
    """The whole region's departures over the day (slots 0-95) as a share of usual, at most 1: under 1 on a holiday,
    or the day after a countrywide stop. An area's departures must fall DEP_SHARE below this, not below usual."""
    d = s[(s["slot"] >= 0) & (s["slot"] < 96)]
    u = d["usual_to"].sum()
    return float(min(1.0, d["dep_to"].sum() / u)) if u > 0 else 1.0


@dataclass
class Episode:
    area: str
    start: float           # UTC seconds: the start of the rolling hour of the first abnormal bin
    end: float             # UTC seconds: the end of the last abnormal bin
    departures_only: bool  # no bin was abnormal for affected arrivals
    peak_t: float = 0.0    # the bin with the most affected arrivals over the rolling hour (or the deepest shortfall)
    bins: list = field(default_factory=list)
    dep_bins: list = field(default_factory=list)   # bin_t of its bins whose rolling hour of departures was short


def episodes(s: pd.DataFrame, short: pd.Series) -> list[Episode]:
    """Runs of abnormal bins per area (see the constants), joined across quiet stretches under GAP_S, that begin on the
    day itself (slots 0-95). A departures-only bin is not abnormal while the whole region is short."""
    if s.empty:
        return []
    s = s.copy()
    for c in ("held", "usual_held"):
        if c not in s:
            s[c] = 0.0
    for c in ("affected", "usual_affected", "held", "usual_held", "dep_to", "usual_to"):
        s[f"r_{c}"] = _roll(s, c)
    other = (s["r_affected"] >= AFFECTED_MIN) & (s["r_affected"] >= AFFECTED_FACTOR * s["r_usual_affected"])
    if "usual_held_day" not in s:
        s["usual_held_day"] = 0.0
    day = s[(s["slot"] >= 0) & (s["slot"] < 96)].groupby("area").agg(held=("held", "sum"),
                                                                       usual=("usual_held_day", "first"))
    bad_day = (day["held"] >= HOLD_DAY_FACTOR * day["usual"]).reindex(s["area"]).fillna(False).to_numpy()
    held = (s["r_held"] >= AFFECTED_MIN) & (s["r_held"] >= HOLD_FACTOR * s["r_usual_held"]) & bad_day
    s["aff"] = other | held
    s["r_affected"] = s["r_affected"] + s["r_held"]
    s["dep"] = (s["r_usual_to"] >= DEP_MIN_USUAL) & (s["r_dep_to"] <= DEP_SHARE * region_day_ratio(s) * s["r_usual_to"])
    wide = s["bin_t"].map(short).fillna(False).astype(bool)
    s["bad"] = s["aff"] | (s["dep"] & ~wide)
    out = []
    for area, g in s.groupby("area"):
        g = g[g["bad"]].sort_values("bin_t")
        if g.empty:
            continue
        run = [g.iloc[0]]
        for _, r in list(g.iterrows())[1:]:
            if r["bin_t"] - (run[-1]["bin_t"] + SLOT_S) < GAP_S:
                run.append(r)
            else:
                out.append(_episode(area, run))
                run = [r]
        out.append(_episode(area, run))
    return [e for e in out if 0 <= e.bins[0] < 96]


def _episode(area: str, run: list) -> Episode:
    r = pd.DataFrame(run)
    aff = bool(r["aff"].any())
    key = r["r_affected"] if aff else (r["r_usual_to"] - r["r_dep_to"])
    peak = r.loc[key.idxmax()]
    return Episode(area=area, start=float(r["bin_t"].iloc[0] - (WINDOW - 1) * SLOT_S),
                   end=float(r["bin_t"].iloc[-1] + SLOT_S), departures_only=not aff, peak_t=float(peak["bin_t"]),
                   bins=[int(x) for x in r["slot"]],
                   dep_bins=[float(x) for x in r.loc[r["dep"].astype(bool), "bin_t"]] if "dep" in r else [])


# ---- events

CAP_S = 6 * 3600         # an event ends no later than this after its last symptom or shortfall
MERGE_KM = 150           # overlapping episodes this close (busiest airports) are one event, shared flights or not
MERGE_SHARED_KM = 400    # ... and this close if flights of one landed in the other (farther: related, not merged)
RELATED_KM = 800         # events this close that start within RELATED_S of each other are related
RELATED_S = 6 * 3600
DEP_ONLY_MIN_SHORT = 30  # a departures-only event needs at least this many fewer departures to it than usual
MIN_ARRIVALS = 10        # any other event needs at least this many affected arrivals
RECOVER_SHARE = 0.8      # departures back to this share of usual, for RECOVER_BINS bins in a row, is recovery
RECOVER_BINS = 4
STOP_BINS = 2            # departures from the area at 0 for this many bins in a row (where usual is 2+) is a stop
BOX_REACH_KM = 600       # landings farther than this from the event's airport don't stretch its box
KM_PER_DEG = 111.32


def _km(lat1, lon1, lat2, lon2):
    x = (np.asarray(lon2) - lon1) * KM_PER_DEG * np.cos(np.radians((np.asarray(lat2) + lat1) / 2))
    return np.hypot(x, (np.asarray(lat2) - lat1) * KM_PER_DEG)


def turn_away(t, lat, lon, target: tuple[float, float], not_before: float) -> float:
    """When a flight turned away from target (lat, lon): its closest point to it at or after not_before (the end of
    its last hold or go-around there, if any)."""
    t, lat, lon = (np.asarray(a, dtype=np.float64) for a in (t, lat, lon))
    ok = t >= not_before
    if not ok.any():
        return float(t[-1])
    d = _km(target[0], target[1], lat[ok], lon[ok])
    return float(t[ok][int(np.argmin(d))])


def _centres(areas: pd.DataFrame) -> pd.DataFrame:
    """Each area's busiest airport: indexed by area, with code, lat, lon, tz, area_name, rank."""
    a = areas.reset_index().sort_values("rank")
    return a.drop_duplicates("area").set_index("area")[["code", "lat", "lon", "tz", "area_name", "rank"]]


def _coords(code: str, areas: pd.DataFrame):
    if code in areas.index:
        return float(areas.at[code, "lat"]), float(areas.at[code, "lon"])
    info = airports.airport_info(code) if isinstance(code, str) else None
    return (float(info[2]), float(info[3])) if info else None


def _dep_profile(s: pd.DataFrame, area: str, bins: list, hi: float, ratio: float = 1.0) -> dict:
    """Departures to and from area for an event whose episodes had short rolling hours ending at bins (bin_t): the
    start of the first one's hour, the last one, recovery after it (before hi), when departures from the area
    stopped, and the shortfall over those hours against usual scaled by the region's day (ratio)."""
    out = dict(first=None, last=None, recovered=None, stop=None, to_short=0.0, to_usual=0.0, from_short=0.0,
               from_usual=0.0)
    if not bins:
        return out
    g = s[(s["area"] == area)].sort_values("bin_t")
    first, last = min(bins) - (WINDOW - 1) * SLOT_S, max(bins)
    out["first"], out["last"] = float(first), float(last)
    bt = g["bin_t"].to_numpy()
    covered = np.zeros(len(g), bool)
    for b in bins:
        covered |= (bt >= b - (WINDOW - 1) * SLOT_S) & (bt <= b)
    c = g[covered]
    for k in ("to", "from"):
        u = ratio * c[f"usual_{k}"]
        out[f"{k}_usual"] = float(u.sum())
        out[f"{k}_short"] = float(max(0.0, (u - c[f"dep_{k}"]).sum()))
    after = g[(bt > last) & (bt <= hi)]
    ok = (after["dep_to"].to_numpy() >= RECOVER_SHARE * ratio * after["usual_to"].to_numpy())
    ok &= after["usual_to"].to_numpy() > 0
    abt = after["bin_t"].to_numpy()
    for k in range(len(after) - RECOVER_BINS + 1):
        if ok[k:k + RECOVER_BINS].all():
            out["recovered"] = float(abt[k])
            break
    w = g[(bt >= first) & (bt <= hi)]
    stopped = (w["dep_from"].to_numpy() == 0) & (w["usual_from"].to_numpy() >= 2)
    wbt = w["bin_t"].to_numpy()
    for k in range(len(w) - STOP_BINS + 1):
        if stopped[k:k + STOP_BINS].all():
            out["stop"] = float(wbt[k])
            break
    return out


def _local_day(t: float, zone: str) -> str:
    loc = pd.Timestamp(t, unit="s", tz="UTC").tz_convert(zone).tz_localize(None) - pd.Timedelta(hours=DAY_START_H)
    return loc.date().isoformat()


def _subject(r) -> str:
    return f"{r['icao']}/{int(r['t0'])}"


TEXT = {"go-around": "{cs} goes around", "hold": "{cs} holds ({d} min)", "turn-away": "{cs} turns away for {d}",
        "divert": "{cs} diverts to {d}",
        "turn-back": "{cs} turns back to {d}"}


def build_events(eps: list[Episode], outcomes: pd.DataFrame, s: pd.DataFrame, areas: pd.DataFrame,
                 region: str, day: date | None = None) -> list[dict]:
    """Episodes gathered into events (merged when they overlap in time and share flights or lie within MERGE_KM,
    and when two events of one area would overlap), with their flights, counts, departures, moments and related
    events; sorted by start. day: the local day the episodes belong to (episodes() keeps those whose first
    abnormal bin is on it), which every event takes; else the local day of its start."""
    cen = _centres(areas)
    ratio = region_day_ratio(s) if len(s) else 1.0
    eps = sorted(eps, key=lambda e: e.start)
    area_of = areas["area"].to_dict()

    # each affected flight to the episode of its area that covers its first symptom; a turned-back flight to its
    # origin's episode if that area was disrupted then and the area it was going to wasn't
    def cover(area, t):
        return next((i for i, e in enumerate(eps) if e.area == area and e.start - SLOT_S <= t <= e.end + SLOT_S),
                    None)
    assigned: dict[int, list] = {i: [] for i in range(len(eps))}
    for _, r in (outcomes.iterrows() if len(outcomes) else []):
        i = cover(r["area"], r["first_t"])
        if r["outcome"] == "turned back" and i is None and isinstance(r["origin_area"], str):
            i = cover(r["origin_area"], r["first_t"])
        if i is not None:
            assigned[i].append(r)

    # merge
    parent = list(range(len(eps)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def touches(i, j):
        for a, b in ((i, j), (j, i)):
            for r in assigned[a]:
                # it landed there: a diversion to it, or a turn-back to it (a flight that only started there
                # doesn't tie the two together)
                if area_of.get(r["dest"]) == eps[b].area:
                    return True
        return False
    for i in range(len(eps)):
        for j in range(i + 1, len(eps)):
            a, b = eps[i], eps[j]
            if a.area == b.area or not (a.start < b.end and b.start < a.end):
                continue
            ca, cb = cen.loc[a.area], cen.loc[b.area]
            km = _km(ca["lat"], ca["lon"], cb["lat"], cb["lon"])
            if km <= MERGE_KM or (km <= MERGE_SHARED_KM and touches(i, j)):
                parent[find(j)] = find(i)
    def make(members):
        ev_areas = sorted({eps[i].area for i in members}, key=lambda a: cen.at[a, "rank"])
        top = cen.loc[ev_areas[0]]
        fl = [r for i in members for r in assigned[i]]
        lo = min(eps[i].start for i in members) - 3600
        hi = max(eps[i].end for i in members) + CAP_S
        deps = {a: _dep_profile(s, a, [b for i in members if eps[i].area == a for b in eps[i].dep_bins], hi, ratio)
                for a in ev_areas}
        firsts = [r["first_t"] for r in fl] + [d["first"] for d in deps.values() if d["first"] is not None]
        start = min(firsts) if firsts else min(eps[i].start for i in members)
        last = max([t for r in fl for t, _, _ in r["symptoms"]] +
                   [d["last"] + SLOT_S for d in deps.values() if d["last"] is not None] + [start])
        # a diversion or turn-back ends when its flight on lands; others when they land (a through flight's next
        # leg isn't part of the disruption)
        landed = [max(r["t1"], r["onward_t1"])
                  if r["outcome"] in ("diverted", "turned back") and np.isfinite(r["onward_t1"]) else r["t1"]
                  for r in fl]
        recov = [d["recovered"] for d in deps.values() if d["recovered"] is not None]
        end = max(landed + recov) if landed or recov else max(eps[i].end for i in members)
        end = min(end, last + CAP_S)

        intended = {r["expected"] if isinstance(r["expected"], str) else r["dest"] for r in fl}
        codes = sorted((c for c in intended if c in areas.index), key=lambda c: areas.at[c, "rank"])
        if not codes:
            codes = [cen.at[a, "code"] for a in ev_areas]

        pts = [(cen.at[a, "lat"], cen.at[a, "lon"]) for a in ev_areas]
        for r in fl:
            c = _coords(r["dest"], areas)
            if c and _km(top["lat"], top["lon"], c[0], c[1]) <= BOX_REACH_KM:
                pts.append(c)
        lats, lons = [p[0] for p in pts], [p[1] for p in pts]

        span = s[s["area"].isin(ev_areas) & (s["bin_t"] >= start) & (s["bin_t"] < end)]
        dep = {k: int(round(sum(d[k] for d in deps.values())))
               for k in ("to_short", "to_usual", "from_short", "from_usual")}
        count = {o: sum(r["outcome"] == o for r in fl) for o in OUTCOMES}

        moments, seen = [], set()
        for r in sorted(fl, key=lambda r: r["first_t"]):
            for t, kind, detail in r["symptoms"]:
                if not start - SLOT_S <= t <= end:
                    continue
                moments.append([float(t), _subject(r), kind, TEXT[kind].format(cs=r["callsign"], d=detail),
                                kind not in seen])
                seen.add(kind)
        for a, d in deps.items():
            code = cen.at[a, "code"]
            if d["first"] is not None:
                moments.append([d["first"], code, "dep-low", f"departures for {code} fall below half", True])
            if d["stop"] is not None and start <= d["stop"] <= end:
                moments.append([d["stop"], code, "dep-stop", f"departures from {code} stop", True])
            if d["recovered"] is not None and d["recovered"] <= end:
                moments.append([d["recovered"], code, "dep-resume", f"departures for {code} recover", True])
        if fl:
            a = (span["affected"] + span["held"]).groupby(span["bin_t"]).sum().rolling(WINDOW, min_periods=1).sum()
            if len(a) and a.max() > 0:
                moments.append([float(a.idxmax()), top["code"], "peak",
                                f"{int(a.max())} affected arrivals in an hour", True])
        moments.sort(key=lambda m: m[0])
        if moments:
            moments[0][4] = True          # the first sign of trouble always pauses
        moments.append([float(end), top["code"], "recovered", "recovered", True])

        return dict(
            code=top["code"], day=day.isoformat() if day else _local_day(start, top["tz"]), region=region,
            tz=top["tz"], areas=ev_areas,
            area_names=[cen.at[a, "area_name"] for a in ev_areas], airports=codes, start=float(start),
            end=float(end), box=[min(lons), min(lats), max(lons), max(lats)],
            arrivals=dict(total=len(fl), diverted=count["diverted"], turned_back=count["turned back"],
                          go_around=count["go-around"], held=count["held"]),
            departures=dep,
            flights=[dict(icao=r["icao"], callsign=r["callsign"], t0=float(r["t0"]), t1=float(r["t1"]),
                          origin=r["origin"] if isinstance(r["origin"], str) else None,
                          dest=r["dest"] if isinstance(r["dest"], str) else None,
                          expected=r["expected"] if isinstance(r["expected"], str) else None,
                          outcome=r["outcome"], symptoms=[[float(t), k, d] for t, k, d in r["symptoms"]])
                     for r in sorted(fl, key=lambda r: r["first_t"])],
            moments=moments, related=[], _lat=float(top["lat"]), _lon=float(top["lon"]), _members=members)

    groups: dict[int, list] = {}
    for i in range(len(eps)):
        groups.setdefault(find(i), []).append(i)
    events = [make(m) for m in groups.values()]
    # two events of one area that overlap (the first's flights still landing, or its departures not yet back when
    # the second began) are one
    merged = True
    while merged:
        merged = False
        for x in range(len(events)):
            for y in range(x + 1, len(events)):
                a, b = events[x], events[y]
                if set(a["areas"]) & set(b["areas"]) and a["start"] < b["end"] and b["start"] < a["end"]:
                    events[x] = make(sorted(a["_members"] + b["_members"]))
                    del events[y]
                    merged = True
                    break
            if merged:
                break

    events = [e for e in events if e["arrivals"]["total"] >= max(MIN_ARRIVALS, 1)
              or (e["arrivals"]["total"] == 0 and e["departures"]["to_short"] >= DEP_ONLY_MIN_SHORT)]
    events.sort(key=lambda e: e["start"])
    seen_codes: dict[tuple, int] = {}
    for e in events:
        k = (e["day"], e["code"])
        seen_codes[k] = seen_codes.get(k, 0) + 1
        if seen_codes[k] > 1:
            e["code"] = f"{e['code']}-{seen_codes[k]}"
    for e in events:
        e["related"] = [dict(code=o["code"], day=o["day"], start=o["start"]) for o in events if o is not e
                        and abs(o["start"] - e["start"]) <= RELATED_S
                        and _km(e["_lat"], e["_lon"], o["_lat"], o["_lon"]) <= RELATED_KM]
    for e in events:
        del e["_lat"], e["_lon"], e["_members"]
    return events


# ---- command line

def whole_days(f: pd.DataFrame, region: str) -> list[date]:
    """The local days (03:00 to 03:00 in the region's time zone) that the flights cover from start to end."""
    import region_config
    zone = region_config.tz(region)
    lo, hi = f["t0"].min(), f["t0"].max()
    first = pd.Timestamp(lo, unit="s", tz="UTC").tz_convert(zone).date() - timedelta(days=1)
    last = pd.Timestamp(hi, unit="s", tz="UTC").tz_convert(zone).date()
    out = []
    d = first
    while d <= last:
        a = _slot_t(d, np.array([0]), zone)[0]
        b = _slot_t(d + timedelta(days=1), np.array([0]), zone)[0]
        if a >= lo - SLOT_S and b <= hi + SLOT_S:
            out.append(d)
        d += timedelta(days=1)
    return out


def turn_away_times(outcomes: pd.DataFrame, parquet: list[Path], areas: pd.DataFrame) -> dict:
    """{(icao, t0): when it turned away} for the diverted and turned-back flights, from their positions."""
    import pyarrow.compute as pc
    import pyarrow.dataset as pads
    d = outcomes[outcomes["outcome"].isin(["diverted", "turned back"])]
    if d.empty or not parquet:
        return {}
    want = pc.field("icao").isin(sorted(set(d["icao"])))
    want &= (pc.field("t") >= float(d["t0"].min())) & (pc.field("t") <= float(d["t1"].max()))
    pts = pd.concat([pads.dataset(str(p), format="parquet").to_table(columns=["icao", "t", "lat", "lon"],
                                                                     filter=want).to_pandas() for p in parquet],
                    ignore_index=True).sort_values(["icao", "t"], kind="stable")
    icao = pts["icao"].to_numpy()
    t, lat, lon = (pts[c].to_numpy(np.float64) for c in ("t", "lat", "lon"))
    first = {k: (a, b) for k, a, b in zip(*_runs(icao))}
    out = {}
    for r in d.itertuples():
        target = _coords(r.expected, areas)
        if target is None or r.icao not in first:
            continue
        a, b = first[r.icao]
        i, j = a + np.searchsorted(t[a:b], r.t0, "left"), a + np.searchsorted(t[a:b], r.t1, "right")
        if j - i < 2:
            continue
        # no earlier than the end of its last hold or go-around
        ends = [st + (60 * x if k == "hold" else 0) for st, k, x in r.symptoms if k in ("hold", "go-around")]
        out[(r.icao, r.t0)] = turn_away(t[i:j], lat[i:j], lon[i:j], target, max(ends, default=r.t0))
    return out


def _runs(keys: np.ndarray):
    """The distinct values of a sorted array, with the start and end of each one's run."""
    if len(keys) == 0:
        return [], [], []
    edge = np.r_[0, np.flatnonzero(keys[1:] != keys[:-1]) + 1]
    return keys[edge], edge, np.r_[edge[1:], len(keys)]


def _read(paths: list[Path], cols: list[str]) -> pd.DataFrame:
    parts = [pd.read_parquet(p) for p in paths]
    parts = [p for p in parts if len(p)]
    return pd.concat(parts, ignore_index=True)[cols] if parts else pd.DataFrame(columns=cols)


def table(events: list[dict], areas: pd.DataFrame) -> str:
    """The landing page's columns, as text."""
    lines = [f"{'Date':10}  {'Code':7} {'Area':24} {'Airports':16} {'Time span':13} {'Hours':>5} {'Arr':>4} "
             f"{'Dep':>5}"]
    for e in events:
        code = e["code"].split("-")[0]
        zone = areas.at[code, "tz"] if code in areas.index else "UTC"
        loc = [pd.Timestamp(t, unit="s", tz="UTC").tz_convert(zone).strftime("%H:%M") for t in (e["start"], e["end"])]
        dep = -e["departures"]["to_short"] if e["departures"]["to_short"] > 0 else 0
        lines.append(f"{e['day']:10}  {e['code']:7} {', '.join(e['area_names'])[:24]:24} "
                     f"{' '.join(e['airports'])[:16]:16} {loc[0]}-{loc[1]:7} {(e['end'] - e['start']) / 3600:5.1f} "
                     f"{e['arrivals']['total']:4d} {dep:5d}")
    return "\n".join(lines)


def main(argv=None) -> None:
    global MIN_ARRIVALS
    import argparse
    import json
    import sys
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--region", required=True)
    ap.add_argument("--flights", type=Path, nargs="+", required=True,
                    help="flights tables (flights.py), newest first: where they overlap the first copy is kept")
    ap.add_argument("--holds", type=Path, nargs="*", default=[], help="holds tables (find_loops.py)")
    ap.add_argument("--go-arounds", type=Path, nargs="*", default=[], help="go-around tables (go_arounds.py)")
    ap.add_argument("--parquet", type=Path, nargs="*", default=[],
                    help="Parquet folders, for when diverted flights turned away (else their landing time)")
    ap.add_argument("--days", help="local days A..B to find events on (default: every whole day)")
    ap.add_argument("--min-arrivals", type=int, default=MIN_ARRIVALS,
                    help=f"affected arrivals an event needs, unless departures alone fell short (default {MIN_ARRIVALS})")
    ap.add_argument("-o", "--out", type=Path, required=True, help="events JSON")
    opts = ap.parse_args(argv)
    MIN_ARRIVALS = opts.min_arrivals

    areas = area_map(opts.region)
    f = load_flights(opts.flights)
    f = f[f["region"] == opts.region].reset_index(drop=True)
    holds = _read(opts.holds, ["icao", "t0", "t1"])
    gas = _read(opts.go_arounds, ["icao", "t", "airport"])
    div = diversions.find(f)
    f["count_dest"] = diversions.usual(f)["expected"].to_numpy()
    print(f"{len(f):,} flights, {len(holds):,} holds, {len(gas):,} go-arounds, {len(div):,} diversion candidates",
          file=sys.stderr)
    outcomes = flight_outcomes(f, div, holds, gas, areas)
    ta = turn_away_times(outcomes, opts.parquet, areas)
    if ta:
        outcomes = flight_outcomes(f, div, holds, gas, areas, turn_away=ta)
    counts = slot_counts(f, areas).merge(affected_counts(outcomes, areas), on=["day", "area", "slot"], how="outer")
    available = whole_days(f, opts.region)
    days = available
    if opts.days:
        a, b = diversions.parse_days(opts.days)
        days = [d for d in available if a <= d <= b]
    events = []
    for day in days:
        s = series(counts, day, available, areas)
        lo, hi = s["bin_t"].min(), s["bin_t"].max() + SLOT_S
        near = outcomes[(outcomes["first_t"] >= lo) & (outcomes["first_t"] <= hi)]
        evs = build_events(episodes(s, region_short(s)), near, s, areas, opts.region, day=day)
        events += [e for e in evs if e["day"] == day.isoformat()]
    opts.out.parent.mkdir(parents=True, exist_ok=True)
    opts.out.write_text(json.dumps(dict(region=opts.region, days=[d.isoformat() for d in days], events=events)))
    print(table(events, areas), file=sys.stderr)
    print(f"{len(events)} events on {len(days)} days; wrote {opts.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
