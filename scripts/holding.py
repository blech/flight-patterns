"""Holding per airport area and local day, for the /holding pages (holding_web.py); needs numpy and pandas.

A hold (find_loops.py) counts when its flight (flights.py) is an airliner (categories A3-A5) with an airline-style
callsign that doesn't land where it took off. It belongs to the area its flight landed in, if that is within
ATTACH_KM, else to the nearest major airport's area within NEAREST_KM, else to none. Areas are named by the IATA
code of their busiest airport, in lower case (jfk for New York), since area names repeat.
"""
from __future__ import annotations

import re
from pathlib import Path
from statistics import median
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from airports import T100_DB, Airport, airport_info, km_between, landing_codes, nearest
from rank_holds import ATTACH_KM, _peak, local_day

AIRLINERS = ("A3", "A4", "A5")
AIRLINE_CALLSIGN = re.compile(r"^[A-Z]{3}\d")
NEAREST_KM = 150.0
USUAL_DAYS, USUAL_MIN = 28, 14     # usual: the median over up to 28 processed days before, once there are 14
TOP, TIMES_USUAL, MIN_MINUTES = 5, 3.0, 60.0   # notable: the top 5 by score, or 3 × usual and over an hour


def counted(holds: pd.DataFrame, flights: pd.DataFrame) -> pd.DataFrame:
    """The holds that count, joined to the flight that contains them (same icao, flight span covering the hold);
    adds flight_id, origin, dest, fcallsign and ftype."""
    f = flights[["flight_id", "icao", "t0", "t1", "origin", "dest", "callsign", "type"]].rename(
        columns={"t0": "f_t0", "t1": "f_t1", "callsign": "fcallsign", "type": "ftype"})
    h = holds.reset_index(drop=True).reset_index(names="_hold")
    m = h.merge(f, on="icao")
    m = m[(m["f_t0"] <= m["t0"] + 1) & (m["f_t1"] >= m["t1"] - 1)].drop_duplicates("_hold")
    m = m[m["category"].isin(AIRLINERS)]
    m = m[m["fcallsign"].fillna("").astype(str).str.strip().str.match(AIRLINE_CALLSIGN)]
    o, d = m["origin"].astype(object).fillna(""), m["dest"].astype(object).fillna("")
    m = m[~((o != "") & (o == d))]
    return m.drop(columns=["_hold", "f_t0", "f_t1"]).reset_index(drop=True)


def _area_names(airports: list[Airport]) -> dict[str, Airport]:
    """area -> its busiest airport."""
    best: dict[str, Airport] = {}
    for a in airports:
        if a.area not in best or a.passengers > best[a.area].passengers:
            best[a.area] = a
    return best


def assign_areas(holds: pd.DataFrame, airports: list[Airport], t100_db: Path = T100_DB) -> pd.DataFrame:
    """Adds land_code, area, code, area_name and area_tz; drops holds with no area."""
    holds = holds.reset_index(drop=True).copy()
    cut = holds["land_cut"].fillna(False).to_numpy(bool) if "land_cut" in holds else np.zeros(len(holds), bool)
    codes = landing_codes(holds["land_lat"].to_numpy(float), holds["land_lon"].to_numpy(float),
                          holds["land_alt"].to_numpy(float), airports, t100_db)
    holds["land_code"] = [None if c else code for c, code in zip(cut, codes)]
    by_code = {a.code: a for a in airports}
    busiest = _area_names(airports)
    out = []
    for r in holds.itertuples():
        area = code = name = tz = None
        if r.land_code and km_between(r.lat, r.lon, r.land_lat, r.land_lon) <= ATTACH_KM:
            a = by_code.get(r.land_code)
            if a:
                b = busiest[a.area]
                area, code, name, tz = a.area, b.code, b.area_name, b.tz
            elif info := airport_info(r.land_code, t100_db):
                area, code, name, tz = r.land_code, r.land_code, info[1] or info[0], info[4]
        if area is None:
            a, _ = nearest(airports, r.lat, r.lon, NEAREST_KM)
            if a:
                b = busiest[a.area]
                area, code, name, tz = a.area, b.code, b.area_name, b.tz
        out.append((area, code.lower() if code else None, name, tz))
    holds["area"], holds["code"], holds["area_name"], holds["area_tz"] = zip(*out) if out else ([], [], [], [])
    return holds[holds["code"].notna()].reset_index(drop=True)


def day_rows(holds: pd.DataFrame, day: str) -> dict[str, dict]:
    """Per area code, the local day's measures: minutes (summed per flight, over flights), flights, peak (most
    aircraft holding at once), peak_t, and the longest flight's callsign and minutes. A flight's holds in an area
    count on the local day its first one starts."""
    out: dict[str, dict] = {}
    for code, g in holds.groupby("code"):
        tz = g["area_tz"].iloc[0]
        g = g.assign(minutes=(g["t1"] - g["t0"]) / 60)
        first = g.groupby("flight_id")["t0"].transform("min")
        g = g[first.map(lambda x: local_day(x, ZoneInfo(tz))) == day]
        if g.empty:
            continue
        per = g.groupby("flight_id").agg(minutes=("minutes", "sum"), callsign=("fcallsign", "first"))
        peak, peak_t = _peak(list(zip(g["t0"], g["t1"], g["icao"])))
        top = per.sort_values("minutes", ascending=False).iloc[0]
        out[code] = dict(name=g["area_name"].iloc[0], tz=tz, minutes=round(float(per["minutes"].sum()), 1),
                         flights=int(len(per)), peak=int(peak), peak_t=float(peak_t),
                         longest=dict(callsign=str(top["callsign"]), minutes=round(float(top["minutes"]), 1)))
    return out


def usual(history: dict[str, list], days: list[str], day: str) -> dict | None:
    """The median minutes, flights and peak over the up to 28 processed days before day (a day without holds
    counting as 0); None if fewer than 14 days were processed before it. history: {date: [minutes, flights, peak,
    longest]}."""
    prior = sorted(d for d in days if d < day)[-USUAL_DAYS:]
    if len(prior) < USUAL_MIN:
        return None
    rows = [history.get(d) or [0, 0, 0, 0] for d in prior]
    return {k: round(float(median(r[i] for r in rows)), 1) for i, k in enumerate(("minutes", "flights", "peak"))}


def notable(rows: dict[str, dict]) -> set[str]:
    """Areas that get a still: the TOP by score (above 0), and any at TIMES_USUAL its usual minutes and over
    MIN_MINUTES."""
    ranked = sorted((r["score"], c) for c, r in rows.items() if r["score"] > 0)[::-1]
    out = {c for _, c in ranked[:TOP]}
    for c, r in rows.items():
        u = r.get("usual")
        if u and r["minutes"] > MIN_MINUTES and r["minutes"] >= TIMES_USUAL * u["minutes"]:
            out.add(c)
    return out
