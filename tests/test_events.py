"""events.py: affected flights, departures against usual, episodes and events per airport area."""
from datetime import date, datetime, timezone

import numpy as np
import pandas as pd
import pytest

D = date(2026, 11, 18)


def ts(s: str) -> float:
    """UTC seconds of an ISO time such as '2026-11-18T17:30'."""
    return datetime.fromisoformat(s).replace(tzinfo=timezone.utc).timestamp()


@pytest.fixture
def areas():
    rows = [("SFO", "SF", "San Francisco", "America/Los_Angeles", 37.62, -122.38, 0),
            ("OAK", "SF", "San Francisco", "America/Los_Angeles", 37.72, -122.22, 1),
            ("LAX", "LA", "Los Angeles", "America/Los_Angeles", 33.94, -118.41, 2),
            ("FAT", "FAT", "Fresno", "America/Los_Angeles", 36.78, -119.72, 3),
            ("LHR", "LON", "London", "Europe/London", 51.47, -0.45, 4),
            ("CDG", "PAR", "Paris", "Europe/Paris", 49.01, 2.55, 5)]
    return pd.DataFrame(rows, columns=["code", "area", "area_name", "tz", "lat", "lon", "rank"]).set_index("code")


def flights(*rows):
    """rows: (icao, callsign, origin, dest, t0, t1) with times as ISO strings; dest None for unknown."""
    out = []
    for i, (icao, cs, o, d, a, b) in enumerate(rows, 1):
        out.append(dict(flight_id=i, icao=icao, callsign=cs, airline=cs[:3], category="A3", type="A320",
                        region="us", origin=o, start_kind="airport" if o else "air", dest=d,
                        end_kind="airport" if d else "air", t0=ts(a), t1=ts(b)))
    return pd.DataFrame(out)


NO_DIV = pd.DataFrame(columns=["icao", "t0", "level", "reason", "expected", "dest", "onward_callsign"])
NO_HOLDS = pd.DataFrame(columns=["icao", "t0", "t1"])
NO_GAS = pd.DataFrame(columns=["icao", "t", "airport"])


def gas(*rows):
    return pd.DataFrame([dict(icao=i, t=ts(t), airport=a) for i, t, a in rows])


def holds(*rows):
    return pd.DataFrame([dict(icao=i, t0=ts(a), t1=ts(b)) for i, a, b in rows])


def div(f, icao, reason="diverted", level="likely", expected="SFO", onward="ASA597"):
    r = f[f["icao"] == icao].iloc[0]
    return pd.DataFrame([dict(icao=icao, t0=r["t0"], level=level, reason=reason, expected=expected, dest=r["dest"],
                              onward_callsign=onward)])


# ---- Task 3: outcomes, departures, usual

def test_outcome_priority(areas):
    from events import flight_outcomes
    f = flights(("a1", "ASA597", "LAX", "FAT", "2026-11-18T16:30", "2026-11-18T18:40"),
                ("a1", "ASA597", "FAT", "SFO", "2026-11-18T20:00", "2026-11-18T20:50"))
    o = flight_outcomes(f, div(f, "a1"), NO_HOLDS,
                        gas(("a1", "2026-11-18T17:33", "SFO"), ("a1", "2026-11-18T17:57", "SFO")), areas)
    assert len(o) == 1
    r = o.iloc[0]
    assert r["outcome"] == "diverted" and r["area"] == "SF" and r["origin_area"] == "LA"
    assert r["first_t"] == ts("2026-11-18T17:33")
    assert [k for _, k, _ in r["symptoms"]] == ["go-around", "go-around", "turn-away"]
    assert r["onward_t1"] == ts("2026-11-18T20:50")


def test_short_hold_not_counted(areas):
    from events import flight_outcomes
    f = flights(("b1", "UAL1", "LAX", "SFO", "2026-11-18T16:00", "2026-11-18T17:30"),
                ("b2", "UAL2", "LAX", "SFO", "2026-11-18T16:00", "2026-11-18T17:30"))
    o = flight_outcomes(f, NO_DIV, holds(("b1", "2026-11-18T17:00", "2026-11-18T17:08"),
                                         ("b2", "2026-11-18T17:00", "2026-11-18T17:06"),
                                         ("b2", "2026-11-18T17:10", "2026-11-18T17:15")), NO_GAS, areas)
    assert list(o["icao"]) == ["b2"]          # 8 minutes is not enough; 6 + 5 is
    assert o.iloc[0]["outcome"] == "held"


def test_return_kept_training_dropped(areas):
    from events import flight_outcomes
    f = flights(("c1", "SWA1", "LAX", "LAX", "2026-11-18T16:00", "2026-11-18T17:00"),   # a return
                ("c2", "SWA2", "LAX", "LAX", "2026-11-18T16:00", "2026-11-18T17:00"))   # training
    o = flight_outcomes(f, div(f, "c1", reason="returned", expected="SFO", onward=None), NO_HOLDS,
                        gas(("c2", "2026-11-18T16:30", "LAX")), areas)
    assert list(o["icao"]) == ["c1"]
    assert o.iloc[0]["outcome"] == "turned back" and o.iloc[0]["area"] == "SF"


def test_unknown_dest_ignored(areas):
    from events import flight_outcomes, slot_counts
    f = flights(("d1", "UAL3", "LAX", None, "2026-11-18T16:00", "2026-11-18T17:00"),
                ("d2", "UAL4", None, "SFO", "2026-11-18T16:00", "2026-11-18T17:00"))
    o = flight_outcomes(f, NO_DIV, NO_HOLDS, gas(("d1", "2026-11-18T16:40", "SFO")), areas)
    assert o.empty
    c = slot_counts(f, areas)
    assert c["n_to"].sum() == 0               # d1 has no destination, d2 no seen departure
    assert c["n_from"].sum() == 1             # d1 left LAX


def test_baseline_nearest_earlier_first():
    from events import baseline_days
    avail = [date(2026, 11, 7) + pd.Timedelta(days=k) for k in range(44)]   # 7 Nov - 20 Dec
    b = baseline_days(date(2026, 11, 9), avail, same_weekday=False)
    assert len(b) == 14
    assert b[:2] == [date(2026, 11, 7), date(2026, 11, 8)]
    assert b[2:] == [date(2026, 11, 10) + pd.Timedelta(days=k) for k in range(12)]
    late = baseline_days(date(2026, 12, 15), avail, same_weekday=False)
    assert late == [date(2026, 12, 1) + pd.Timedelta(days=k) for k in range(14)]


def test_baseline_same_weekday():
    from events import baseline_days
    avail = [date(2026, 11, 7) + pd.Timedelta(days=k) for k in range(44)]
    assert baseline_days(date(2026, 12, 15), avail) == [date(2026, 12, 1), date(2026, 12, 8)]
    # only one Tuesday among the 14: all 14
    assert len(baseline_days(date(2026, 11, 10), avail[:10])) == 9


def test_no_baseline_days():
    from events import usual
    c = pd.DataFrame(dict(day=[D], area=["SF"], slot=[40], n_to=[5], n_from=[3]))
    u = usual(c, D)
    assert u.empty and {"area", "slot", "n_to", "n_from"} <= set(u.columns)


def test_usual_counts_missing_as_zero():
    from events import usual
    days = [date(2026, 12, 1), date(2026, 12, 8), date(2026, 12, 15)]
    c = pd.DataFrame(dict(day=days[:1] + days[2:], area=["SF", "SF"], slot=[40, 40], n_to=[6, 9], n_from=[1, 1]))
    u = usual(c, date(2026, 12, 15), available=days).set_index(["area", "slot"])
    assert u.loc[("SF", 40), "n_to"] == 3.0    # 1 and 8 Dec: 6 and 0


def test_europe_slots_own_tz(areas):
    from events import slot_counts
    f = flights(("e1", "BAW1", "LHR", "CDG", "2026-12-15T06:00", "2026-12-15T07:15"))
    c = slot_counts(f, areas).set_index("area")
    assert c.loc["LON", "slot"] == 12          # 06:00 GMT is 3 h after 03:00
    assert c.loc["PAR", "slot"] == 16          # 07:00 CET is 4 h after
    assert set(c["day"]) == {date(2026, 12, 15)}


def test_area_map_groups_bay_area():
    from events import area_map
    a = area_map("us")
    assert a.loc["SFO", "area"] == a.loc["OAK", "area"]
    assert a.loc["SFO", "rank"] < a.loc["OAK", "rank"]


# ---- Task 4: series and episodes

BASE = [date(2026, 11, 4) + pd.Timedelta(days=k) for k in range(14)]       # 4-17 Nov, before D


def counts_for(area, days, n_to=10, n_aff=0, slots=range(30, 80), today=None):
    """Departures to area of n_to per slot (and n_aff affected) on each day; today: {slot: (n_to, n_aff)} for D."""
    rows = [dict(day=d, area=area, slot=s, n_to=n_to, n_from=n_to, n_aff=n_aff) for d in days for s in slots]
    for s in slots:
        to, aff = (today or {}).get(s, (n_to, 0))
        rows.append(dict(day=D, area=area, slot=s, n_to=to, n_from=to, n_aff=aff))
    return pd.DataFrame(rows)


def run_episodes(counts, areas):
    from events import episodes, region_short, series
    s = series(counts, D, BASE + [D], areas)
    return episodes(s, region_short(s))


def test_spike_makes_episode(areas):
    e = run_episodes(counts_for("SF", BASE, today={50: (10, 3), 51: (10, 3)}), areas)
    assert len(e) == 1 and e[0].area == "SF" and not e[0].departures_only


def test_steady_busy_area_no_episode(areas):
    today = {s: (10, 2 if s == 52 else 1) for s in range(30, 80)}
    assert run_episodes(counts_for("SF", BASE, n_aff=1, today=today), areas) == []


def test_departures_only_episode(areas):
    sf = counts_for("SF", BASE, today={s: (0, 0) for s in range(50, 56)})
    la = counts_for("LA", BASE, n_to=40)
    e = run_episodes(pd.concat([sf, la]), areas)
    assert [(x.area, x.departures_only) for x in e] == [("SF", True)]


def test_departures_only_suppressed_region_wide(areas):
    stop = {s: (0, 0) for s in range(50, 56)}
    both = pd.concat([counts_for("SF", BASE, today=stop), counts_for("LA", BASE, n_to=40, today=stop)])
    assert run_episodes(both, areas) == []


def test_short_gap_does_not_split(areas):
    today = {50: (10, 3), 51: (10, 3), 57: (10, 3), 58: (10, 3)}
    assert len(run_episodes(counts_for("SF", BASE, today=today), areas)) == 1


def test_long_gap_splits(areas):
    today = {50: (10, 3), 51: (10, 3), 61: (10, 3), 62: (10, 3)}
    assert len(run_episodes(counts_for("SF", BASE, today=today), areas)) == 2


def test_affected_counts_bins_first_symptom(areas):
    from events import affected_counts
    o = pd.DataFrame(dict(area=["SF", "SF"], first_t=[ts("2026-11-18T19:00"), ts("2026-11-18T19:10")]))
    c = affected_counts(o, areas)
    assert list(c["n_aff"]) == [2] and c["slot"].iloc[0] == (8 * 60) // 15   # 11:00 PST is 8 h after 03:00
