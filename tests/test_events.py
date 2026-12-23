"""events.py: affected flights, departures against usual, episodes and events per airport area."""
from datetime import date, datetime, timezone

import numpy as np
import pandas as pd
import pytest

D = date(2026, 11, 18)


@pytest.fixture(autouse=True)
def any_size(monkeypatch):
    """Most tests build events of a few flights: no minimum, unless a test sets one."""
    import events
    monkeypatch.setattr(events, "MIN_ARRIVALS", 0)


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
    # no turn-away time known: the landing stands in, so it diverted, with no turn away seen
    assert [k for _, k, _ in r["symptoms"]] == ["go-around", "go-around", "divert"]
    assert r["onward_t1"] == ts("2026-11-18T20:50")


def test_turn_away_at_the_landing_is_a_divert(areas):
    # UAL2280 (ORD-MCO, 14 Dec 2026) came nearest Orlando where it landed, at Charleston: it never turned away
    from events import flight_outcomes
    f = flights(("a1", "UAL2280", "ORD", "CHS", "2026-12-14T14:00", "2026-12-14T16:41"),
                ("a2", "ASA597", "LAX", "FAT", "2026-11-18T16:30", "2026-11-18T18:40"))
    t1 = ts("2026-12-14T16:41")
    d = pd.concat([div(f, "a1", expected="SFO"), div(f, "a2")])
    o = flight_outcomes(f, d, NO_HOLDS, NO_GAS, areas,
                        turn_away={("a1", ts("2026-12-14T14:00")): t1 - 1, ("a2", ts("2026-11-18T16:30")): ts("2026-11-18T18:00")})
    sym = dict(zip(o["callsign"], o["symptoms"]))
    assert sym["UAL2280"] == [(t1 - 1, "divert", "CHS")]
    assert sym["ASA597"] == [(ts("2026-11-18T18:00"), "turn-away", "FAT")]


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


# ---- Task 5: events

def outcome(icao, area, first, outcome="diverted", cs=None, origin="LAX", dest="FAT", expected="SFO",
            origin_area="LA", t1=None, onward_t1=np.nan, symptoms=None):
    t = ts(first)
    sym = symptoms or [(t, {"diverted": "turn-away", "turned back": "turn-back", "go-around": "go-around",
                            "held": "hold"}[outcome], {"diverted": dest, "turned back": origin}.get(outcome, "SFO"))]
    return dict(flight_id=hash(icao) % 10**6, icao=icao, callsign=cs or f"UAL{abs(hash(icao)) % 1000}", t0=t - 3600,
                t1=ts(t1) if t1 else t + 1800, origin=origin, dest=dest, expected=expected, area=area,
                origin_area=origin_area, outcome=outcome, first_t=t, symptoms=sym, onward_t1=onward_t1)


def ep(area, a, b, departures_only=False):
    from events import Episode
    return Episode(area=area, start=ts(a), end=ts(b), departures_only=departures_only, peak_t=ts(a), bins=[40])


NO_SERIES = pd.DataFrame(columns=["area", "slot", "bin_t", "affected", "usual_affected", "held", "usual_held",
                                  "usual_held_day", "dep_to", "usual_to", "dep_from", "usual_from"])


def build(eps, outs, areas, s=NO_SERIES):
    from events import build_events
    return build_events(eps, pd.DataFrame(outs), s, areas, "us")


def test_merge_overlapping_shared_flight(areas):
    # SF's diversions landed at Fresno while Fresno had its own episode: one event
    outs = [outcome("a1", "SF", "2026-11-18T18:00", dest="FAT"), outcome("a2", "SF", "2026-11-18T18:10", dest="FAT"),
            outcome("a3", "SF", "2026-11-18T18:20"),
            outcome("f1", "FAT", "2026-11-18T18:30", outcome="held", dest="FAT", expected=None)]
    e = build([ep("SF", "2026-11-18T17:45", "2026-11-18T19:30"), ep("FAT", "2026-11-18T18:15", "2026-11-18T19:00")],
              outs, areas)
    assert len(e) == 1 and set(e[0]["areas"]) == {"SF", "FAT"} and e[0]["code"] == "SFO"


def test_no_merge_hours_apart_but_related(areas):
    outs = [outcome(f"s{k}", "SF", "2026-11-18T15:00") for k in range(3)] + \
           [outcome(f"l{k}", "LA", "2026-11-18T19:30", outcome="held", dest="LAX", expected=None, origin="SFO",
                    origin_area="SF") for k in range(3)]
    e = build([ep("SF", "2026-11-18T14:45", "2026-11-18T16:00"), ep("LA", "2026-11-18T19:15", "2026-11-18T20:30")],
              outs, areas)
    assert sorted(x["code"] for x in e) == ["LAX", "SFO"]
    by = {x["code"]: x for x in e}
    assert [r["code"] for r in by["SFO"]["related"]] == ["LAX"]
    assert [r["code"] for r in by["LAX"]["related"]] == ["SFO"]


def test_turned_back_to_disrupted_origin(areas):
    # an SFO departure for LAX came back to SFO during SF's event, LA calm: counts at SF
    outs = [outcome("a1", "SF", "2026-11-18T18:00"), outcome("a2", "SF", "2026-11-18T18:05"),
            outcome("b1", "LA", "2026-11-18T18:10", outcome="turned back", origin="SFO", dest="SFO", expected="LAX",
                    origin_area="SF")]
    e = build([ep("SF", "2026-11-18T17:45", "2026-11-18T19:00")], outs, areas)
    assert len(e) == 1 and e[0]["arrivals"]["turned_back"] == 1 and e[0]["arrivals"]["total"] == 3


def test_event_across_utc_midnight_is_one(areas):
    outs = [outcome(f"m{k}", "SF", t) for k, t in enumerate(["2026-11-18T23:10", "2026-11-19T00:20",
                                                            "2026-11-19T01:40"])]
    e = build([ep("SF", "2026-11-18T23:00", "2026-11-19T02:00")], outs, areas)
    assert len(e) == 1 and e[0]["day"] == "2026-11-18" and e[0]["arrivals"]["total"] == 3


def test_code_busiest_and_suffix(areas):
    outs = [outcome("o1", "SF", "2026-11-18T15:00", expected="OAK"), outcome("o2", "SF", "2026-11-18T21:00",
                                                                          expected="OAK")]
    e = build([ep("SF", "2026-11-18T14:45", "2026-11-18T15:30"), ep("SF", "2026-11-18T20:45", "2026-11-18T21:30")],
              outs, areas)
    assert [x["code"] for x in sorted(e, key=lambda x: x["start"])] == ["SFO", "SFO-2"]
    assert e[0]["airports"] == ["OAK"]


def test_end_waits_for_onward_flight(areas):
    outs = [outcome("w1", "SF", "2026-11-18T18:00", t1="2026-11-18T18:40", onward_t1=ts("2026-11-18T21:15"))]
    e = build([ep("SF", "2026-11-18T17:45", "2026-11-18T18:30")], outs, areas)
    assert e[0]["end"] == ts("2026-11-18T21:15")


def test_end_capped(areas):
    from events import CAP_S
    outs = [outcome("c1", "SF", "2026-11-18T18:00", t1="2026-11-18T18:40", onward_t1=ts("2026-11-19T04:00"))]
    e = build([ep("SF", "2026-11-18T17:45", "2026-11-18T18:30")], outs, areas)
    assert e[0]["end"] == ts("2026-11-18T18:00") + CAP_S


def test_moments_first_of_kind_key_rest_not(areas):
    outs = [outcome("g1", "SF", "2026-11-18T17:33", outcome="go-around", cs="ASA597"),
            outcome("g2", "SF", "2026-11-18T17:40", outcome="go-around", cs="UAL500"),
            outcome("d1", "SF", "2026-11-18T18:05", cs="UAL1534", dest="FAT")]
    e = build([ep("SF", "2026-11-18T17:15", "2026-11-18T19:00")], outs, areas)[0]
    m = [(x[2], x[3], x[4]) for x in e["moments"]]
    assert ("go-around", "ASA597 goes around", True) in m
    assert ("go-around", "UAL500 goes around", False) in m
    assert ("turn-away", "UAL1534 turns away for FAT", True) in m
    assert m[-1][0] == "recovered" and m[-1][2]
    assert [x[0] for x in e["moments"]] == sorted(x[0] for x in e["moments"])


def test_departures_only_event_moments(areas):
    from events import episodes, region_short, series
    la = counts_for("LA", BASE, n_to=40)
    sf = counts_for("SF", BASE, today={s: (0, 0) for s in range(50, 56)})
    s = series(pd.concat([sf, la]), D, BASE + [D], areas)
    eps = episodes(s, region_short(s))
    assert [x.departures_only for x in eps] == [True]
    e = build(eps, [], areas, s)[0]
    assert e["arrivals"]["total"] == 0 and e["departures"]["to_short"] >= 50
    kinds = [x[2] for x in e["moments"]]
    assert "dep-low" in kinds and "dep-resume" in kinds
    assert e["airports"] == ["SFO"]


def test_turn_away_closest_point_before_climbout():
    from events import turn_away
    t = np.arange(0, 1000, 10.0)
    # towards the target (0, 0) along latitude until t=400, then away
    lat = np.abs(t - 400) / 4000.0 + 0.02
    lon = np.zeros_like(t)
    assert turn_away(t, lat, lon, (0.0, 0.0), not_before=0) == 400
    # a hold near the target ends at 600: the turn-away is no earlier
    assert turn_away(t, lat, lon, (0.0, 0.0), not_before=600) == 600


def test_box_takes_other_airports_landings(areas):
    # diverted to Sacramento (not in the area list): the box reaches it (38.70 N)
    outs = [outcome("s1", "SF", "2026-11-18T18:00", dest="SMF")]
    e = build([ep("SF", "2026-11-18T17:45", "2026-11-18T19:00")], outs, areas)[0]
    assert e["box"][3] > 38.6


# ---- Task 6: the command line

def test_main_writes_json(tmp_path):
    import json
    from events import main
    rows, n = [], 0
    for k in range(20):                                    # 1-20 Nov, an LAX-SFO flight every 15 minutes
        day = date(2026, 11, 1) + pd.Timedelta(days=k)
        for q in range(56, 120):
            n += 1
            t0 = datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp() + q * 900
            rows.append(dict(flight_id=n, icao=f"a{n:05x}", callsign=f"UAL{n}", airline="UAL", category="A3",
                             type="A320", region="us", origin="LAX", start_kind="airport", dest="SFO",
                             end_kind="airport", t0=t0, t1=t0 + 4800))
    f = pd.DataFrame(rows)
    f.to_parquet(tmp_path / "flights-us-2026-11-01-to-2026-11-20.parquet")
    on18 = f[(f["t0"] >= ts("2026-11-18T16:15")) & (f["t0"] < ts("2026-11-18T17:15"))]
    pd.DataFrame(dict(icao=on18["icao"], t=ts("2026-11-18T17:30"), airport="SFO")).to_parquet(tmp_path / "ga.parquet")
    pd.DataFrame(columns=["icao", "t0", "t1"]).astype(float).to_parquet(tmp_path / "holds.parquet")
    out = tmp_path / "events.json"
    main(["--region", "us", "--flights", str(tmp_path / "flights-us-2026-11-01-to-2026-11-20.parquet"),
          "--holds", str(tmp_path / "holds.parquet"), "--go-arounds", str(tmp_path / "ga.parquet"),
          "--days", "2026-11-18..2026-11-18", "-o", str(out)])
    doc = json.loads(out.read_text())
    assert doc["region"] == "us" and doc["days"] == ["2026-11-18"]
    assert [e["code"] for e in doc["events"]] == ["SFO"]
    assert doc["events"][0]["arrivals"]["go_around"] == 4


def test_load_flights_drops_blips_military_and_non_airline(tmp_path):
    from events import load_flights
    f = flights(("b1", "UPS945", "OAK", "OAK", "2026-11-18T10:00", "2026-11-18T10:01"),   # a ground blip
                ("b2", "UPS945", "OAK", "SDF", "2026-11-18T10:05", "2026-11-18T14:00"),
                ("m1", "RCH123", "SFO", "LAX", "2026-11-18T10:00", "2026-11-18T11:00"),   # military callsign
                ("n1", "N123AB", "SFO", "LAX", "2026-11-18T10:00", "2026-11-18T11:00"))   # not an airline's
    f.to_parquet(tmp_path / "f.parquet")
    assert list(load_flights([tmp_path / "f.parquet"])["icao"]) == ["b2"]


def test_turn_away_times_from_parquet(tmp_path, areas):
    from fixtures import _row, write_parquet
    from events import turn_away_times
    # heads north to within 3 km of SFO at 18:10, then away; another aircraft nearby is ignored
    t0 = ts("2026-11-18T17:30")
    rows = []
    for k in range(0, 80):
        t = t0 + k * 60
        lat = 37.62 + 0.027 + abs(40 - k) * 0.02
        rows.append(_row(1, "a1", t, lat, -122.38, 8000, 0.0))
        rows.append(_row(2, "zz", t, 37.62, -122.38, 3000, 0.0))
    d = write_parquet(tmp_path / "2026-11-18-us", rows)
    o = pd.DataFrame([outcome("a1", "SF", "2026-11-18T19:00", t1="2026-11-18T18:49")])
    o["t0"] = t0
    o["symptoms"] = [[(ts("2026-11-18T18:49"), "turn-away", "FAT")]]
    got = turn_away_times(o, [d], areas)
    assert got == {("a1", t0): ts("2026-11-18T18:10")}


def test_no_merge_by_origin_alone(areas):
    # SF's diversions started at LAX while LA had its own episode: two events (the flights didn't go there)
    outs = [outcome(f"a{k}", "SF", "2026-11-18T18:00", dest="FAT", origin="LAX", origin_area="LA") for k in range(3)]
    outs += [outcome(f"l{k}", "LA", "2026-11-18T18:10", outcome="held", dest="LAX", expected=None, origin="SFO",
                     origin_area="SF") for k in range(3)]
    e = build([ep("SF", "2026-11-18T17:45", "2026-11-18T19:30"), ep("LA", "2026-11-18T17:50", "2026-11-18T19:00")],
              outs, areas)
    assert sorted(x["code"] for x in e) == ["LAX", "SFO"]


def test_merge_by_turn_back_to_other_area(areas):
    # a Fresno departure for SFO turned back to Fresno (250 km) while Fresno had its own episode: one event
    outs = [outcome(f"a{k}", "SF", "2026-11-18T18:00", origin="SEA", origin_area=None) for k in range(2)]
    outs += [outcome("t1", "SF", "2026-11-18T18:05", outcome="turned back", origin="FAT", dest="FAT",
                     origin_area="FAT")]
    outs += [outcome(f"f{k}", "FAT", "2026-11-18T18:10", outcome="held", dest="FAT", expected=None, origin="DEN",
                     origin_area=None) for k in range(3)]
    e = build([ep("SF", "2026-11-18T17:45", "2026-11-18T19:30"), ep("FAT", "2026-11-18T17:50", "2026-11-18T19:00")],
              outs, areas)
    assert len(e) == 1


def test_shared_landings_far_apart_relate_not_merge(areas):
    # SF's diversions went on to LA (540 km) while LA had its own episode: related, not one event
    outs = [outcome(f"a{k}", "SF", "2026-11-18T18:00", dest="LAX", origin="SEA", origin_area=None) for k in range(3)]
    outs += [outcome(f"l{k}", "LA", "2026-11-18T18:10", outcome="held", dest="LAX", expected=None, origin="DEN",
                     origin_area=None) for k in range(3)]
    e = build([ep("SF", "2026-11-18T17:45", "2026-11-18T19:30"), ep("LA", "2026-11-18T17:50", "2026-11-18T19:00")],
              outs, areas)
    assert sorted(x["code"] for x in e) == ["LAX", "SFO"]
    assert [r["code"] for r in e[0]["related"]]


def test_departures_counted_to_usual_destination_when_unseen(areas):
    from events import slot_counts
    f = flights(("u1", "UAL5", "LAX", None, "2026-11-18T16:00", "2026-11-18T17:00"))
    f["count_dest"] = ["SFO"]     # where its callsign usually goes: it left, we just didn't see it arrive
    c = slot_counts(f, areas).set_index("area")
    assert c.loc["SF", "n_to"] == 1


def test_small_departures_only_dip_is_not_an_event(areas, monkeypatch):
    import events
    from events import episodes, region_short, series
    la = counts_for("LA", BASE, n_to=40)
    sf = counts_for("SF", BASE, today={s: (2, 0) for s in range(50, 53)})     # 3 slots at 2: 24 fewer
    s = series(pd.concat([sf, la]), D, BASE + [D], areas)
    eps = episodes(s, region_short(s))
    assert build(eps, [], areas, s) == []
    monkeypatch.setattr(events, "DEP_ONLY_MIN_SHORT", 0)
    assert len(build(eps, [], areas, s)) == 1


# ---- tuning: holds against their own usual, a minimum of affected flights

def held_counts(area, days, n_held, today):
    rows = [dict(day=d, area=area, slot=s, n_to=10, n_from=10, n_aff=0, n_held=n_held) for d in days
            for s in range(30, 80)]
    rows += [dict(day=D, area=area, slot=s, n_to=10, n_from=10, n_aff=0, n_held=today.get(s, n_held))
             for s in range(30, 80)]
    return pd.DataFrame(rows)


def test_routine_holding_needs_hold_factor(areas):
    # usually 1 held a slot in the morning only (slots 30-40); today a burst of 6 a slot for an hour in the afternoon,
    # which makes the day's total over 1.5x usual: an event
    base = {s: 1 for s in range(30, 41)}

    def day(burst):
        rows = [dict(day=d, area="LON", slot=s, n_to=10, n_from=10, n_aff=0, n_held=base.get(s, 0)) for d in BASE
                for s in range(30, 80)]
        rows += [dict(day=D, area="LON", slot=s, n_to=10, n_from=10, n_aff=0,
                      n_held=burst if 50 <= s < 54 else base.get(s, 0)) for s in range(30, 80)]
        return pd.DataFrame(rows)
    assert len(run_episodes(day(6), areas)) == 1


def test_holds_only_needs_bad_day(areas):
    # an hour of 6 a slot (24, 6x the hour's usual of 4) on a day that is only 1.4x its usual total: not an event
    assert run_episodes(held_counts("LON", BASE, 1, {s: 6 for s in range(50, 54)}), areas) == []
    # the same hour on a bad day (2 a slot all day): an event
    bad = held_counts("LON", BASE, 1, {s: (6 if 50 <= s < 54 else 2) for s in range(30, 80)})
    assert len(run_episodes(bad, areas)) == 1


def test_departures_only_held_back_after_region_short(areas):
    from events import REGION_AFTER_S, SLOT_S

    def counts(dip):
        rows = []
        for area, n in (("SF", 10), ("LA", 40)):
            rows += [dict(day=d, area=area, slot=s, n_to=n, n_from=n, n_aff=0, n_held=0) for d in BASE
                     for s in range(0, 96)]
            for s in range(0, 96):
                to = 0 if s < 8 else n           # the whole region stopped for the first two hours
                if area == "SF" and dip <= s < dip + 6:
                    to = 0
                rows.append(dict(day=D, area=area, slot=s, n_to=to, n_from=to, n_aff=0, n_held=0))
        return pd.DataFrame(rows)
    assert run_episodes(counts(20), areas) == []                       # 3 h after: held back
    late = 8 + REGION_AFTER_S // SLOT_S + 8
    assert [e.area for e in run_episodes(counts(late), areas)] == ["SF"]


def test_min_arrivals(areas, monkeypatch):
    import events
    outs = [outcome(f"a{k}", "SF", "2026-11-18T18:00") for k in range(4)]
    eps = [ep("SF", "2026-11-18T17:45", "2026-11-18T19:00")]
    monkeypatch.setattr(events, "MIN_ARRIVALS", 5)
    assert build(eps, outs, areas) == []
    monkeypatch.setattr(events, "MIN_ARRIVALS", 4)
    assert len(build(eps, outs, areas)) == 1


def test_main_min_arrivals_option(tmp_path):
    import json
    test_main_writes_json(tmp_path)          # builds the inputs, 4 go-arounds at SFO
    from events import main
    out = tmp_path / "strict.json"
    main(["--region", "us", "--flights", str(tmp_path / "flights-us-2026-11-01-to-2026-11-20.parquet"),
          "--holds", str(tmp_path / "holds.parquet"), "--go-arounds", str(tmp_path / "ga.parquet"),
          "--days", "2026-11-18..2026-11-18", "--min-arrivals", "5", "-o", str(out)])
    assert json.loads(out.read_text())["events"] == []


def test_departures_judged_against_regions_day(areas):
    # a holiday: the whole region flies 30% less all day; SF's dip to 40% of usual is no worse than that allows
    la = counts_for("LA", BASE, n_to=40, today={s: (28, 0) for s in range(30, 80)})
    sf = counts_for("SF", BASE, today={s: (4 if 50 <= s < 56 else 7, 0) for s in range(30, 80)})
    assert run_episodes(pd.concat([sf, la]), areas) == []
    # the same dip on an ordinary day is an episode
    la = counts_for("LA", BASE, n_to=40)
    sf = counts_for("SF", BASE, today={s: (4, 0) for s in range(50, 56)})
    assert [x.area for x in run_episodes(pd.concat([sf, la]), areas)] == ["SF"]


def test_held_usual_uses_all_days(areas):
    # the two Wednesdays before had no holds; the other twelve days had 2 a slot. Today 3 a slot for an hour is
    # nothing special against all fourteen days
    rows = []
    for d in BASE:
        h = 0 if d.weekday() == D.weekday() else 2
        rows += [dict(day=d, area="LON", slot=s, n_to=10, n_from=10, n_aff=0, n_held=h) for s in range(30, 80)]
    rows += [dict(day=D, area="LON", slot=s, n_to=10, n_from=10, n_aff=0, n_held=3 if 50 <= s < 54 else 0)
             for s in range(30, 80)]
    assert run_episodes(pd.DataFrame(rows), areas) == []


def test_bad_day_judged_by_whole_days_not_slot_medians(areas):
    # each earlier day had a burst of 8 held in one hour, at a different hour each day: every slot's usual is 0,
    # but a usual day has 8. Today's burst of 8 is an ordinary day
    rows = []
    for k, d in enumerate(BASE):
        burst = range(30 + 3 * k, 34 + 3 * k)
        rows += [dict(day=d, area="LON", slot=s, n_to=10, n_from=10, n_aff=0, n_held=2 if s in burst else 0)
                 for s in range(30, 80)]
    rows += [dict(day=D, area="LON", slot=s, n_to=10, n_from=10, n_aff=0, n_held=2 if 60 <= s < 64 else 0)
             for s in range(30, 80)]
    assert run_episodes(pd.DataFrame(rows), areas) == []


def test_event_day_is_the_run_day_even_if_symptoms_start_before_0300(areas):
    # the episode's first abnormal bin is 03:15 PST on D (it belongs to D), the first symptom 02:30 PST
    from events import build_events
    outs = [outcome("a1", "SF", "2026-11-18T10:30")]
    e = build_events([ep("SF", "2026-11-18T10:30", "2026-11-18T12:00")], pd.DataFrame(outs), NO_SERIES, areas,
                     "us", day=D)
    assert [x["day"] for x in e] == ["2026-11-18"]


def two_dips(areas):
    from events import episodes, region_short, series
    la = counts_for("LA", BASE, n_to=40)
    sf = counts_for("SF", BASE, today={s: (0, 0) for s in list(range(40, 46)) + list(range(64, 70))})
    s = series(pd.concat([sf, la]), D, BASE + [D], areas)
    return episodes(s, region_short(s)), s


def test_departure_dips_of_one_area_stay_apart(areas):
    eps, s = two_dips(areas)
    assert len(eps) == 2
    e = build(eps, [], areas, s)
    assert len(e) == 2 and e[0]["end"] <= e[1]["start"]
    # each counts its own dip only: 6 slots of 10 missing (against usual scaled by the region's day, 0.95)
    assert all(50 <= x["departures"]["to_short"] <= 60 for x in e)
    assert [[m[2] for m in x["moments"]].count("dep-resume") for x in e] == [1, 1]


def test_same_area_episodes_merge_while_flights_still_landing(areas):
    outs = [outcome("a1", "SF", "2026-11-18T17:30", t1="2026-11-18T19:30"),
            outcome("b1", "SF", "2026-11-18T19:15")]
    e = build([ep("SF", "2026-11-18T17:00", "2026-11-18T18:00"), ep("SF", "2026-11-18T19:00", "2026-11-18T20:00")],
              outs, areas)
    assert len(e) == 1 and e[0]["arrivals"]["total"] == 2


def test_onward_flight_extends_only_diversions(areas):
    outs = [outcome("h1", "SF", "2026-11-18T18:00", outcome="held", t1="2026-11-18T18:40",
                    onward_t1=ts("2026-11-18T21:40"))]
    e = build([ep("SF", "2026-11-18T17:45", "2026-11-18T18:45")], outs, areas)[0]
    assert e["end"] == ts("2026-11-18T18:40")


def test_departures_column_only_counts_short_bins(areas):
    # departures a little under usual all day (8 of 10), never short: an arrivals event shows no shortfall
    from events import series
    sf = counts_for("SF", BASE, today={s: (8, 0) for s in range(30, 80)})
    s = series(sf, D, BASE + [D], areas)
    outs = [outcome("a1", "SF", "2026-11-18T18:00"), outcome("a2", "SF", "2026-11-18T18:10")]
    e = build([ep("SF", "2026-11-18T17:45", "2026-11-18T19:00")], outs, areas, s)[0]
    assert e["departures"]["to_short"] == 0


def test_event_has_its_airports_time_zone(areas):
    e = build([ep("LON", "2026-11-18T08:00", "2026-11-18T09:00")],
              [outcome("l1", "LON", "2026-11-18T08:10", dest="LHR", expected=None, outcome="held")], areas)[0]
    assert e["tz"] == "Europe/London"
