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
    """Airliner flights with an airline callsign, not military, from flights tables (newest first: where tables
    overlap, the first copy of a flight is kept, diversions.load)."""
    f = diversions.load(paths)
    ok = f["callsign"].fillna("").str.match(AIRLINE_CALLSIGN)
    f = f[ok & ~np.array(military.military_mask(f["icao"], f["callsign"], f["type"]), dtype=bool)]
    return f.reset_index(drop=True)


def _symptom_rows(f: pd.DataFrame, events: pd.DataFrame, tcol: str) -> pd.DataFrame:
    """events (with icao and a time tcol) matched to the flight they happened in, by aircraft and time."""
    if events is None or events.empty:
        return pd.DataFrame(columns=["flight_id", *events.columns] if events is not None else ["flight_id"])
    m = f[["flight_id", "icao", "t0", "t1"]].merge(events, on="icao", suffixes=("", "_e"))
    return m[(m[tcol] >= m["t0"]) & (m[tcol] <= m["t1"])]


def flight_outcomes(f: pd.DataFrame, div: pd.DataFrame, holds: pd.DataFrame, gas: pd.DataFrame,
                    areas: pd.DataFrame, turn_away: dict | None = None) -> pd.DataFrame:
    """One row per affected flight: flight_id, icao, callsign, t0, t1, origin, dest, expected, area (the area it was
    trying to land in), origin_area, outcome (OUTCOMES, the first that applies), first_t, symptoms ([(t, kind, detail)]
    in time order: go-around/airport, hold/minutes, turn-away/where it landed, turn-back/its origin) and onward_t1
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
        sym.setdefault(r.flight_id, []).append((float(t), "turn-back" if returned else "turn-away",
                                                r.origin if returned else r.dest))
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
    (back to their origin)."""
    f = f[f["origin"].notna() & (f["start_kind"] == "airport") & (f["origin"] != f["dest"])]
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
          available=None) -> pd.DataFrame:
    """The median of cols per keys over the baseline days for day, a key missing on a day counting as 0. available:
    the days processed (default: those in counts; a processed day with no rows at all must be named here)."""
    keys, cols = list(keys), list(cols)
    base = baseline_days(day, set(counts["day"]) if available is None else set(available))
    c = counts[counts["day"].isin(base)]
    if c.empty:
        return pd.DataFrame(columns=keys + cols)
    grid = c.set_index(["day", *keys])[cols]
    full = pd.MultiIndex.from_product([base, *[sorted(set(c[k])) for k in keys]], names=["day", *keys])
    grid = grid.groupby(level=list(range(len(keys) + 1))).sum().reindex(full, fill_value=0)
    out = grid.groupby(level=list(range(1, len(keys) + 1))).median()
    return out[(out != 0).any(axis=1)].astype(float).reset_index()
