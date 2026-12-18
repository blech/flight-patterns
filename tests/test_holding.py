from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pandas as pd

from airports import Airport

NY = ZoneInfo("America/New_York")
JFK = Airport("JFK", "JFK", 40.64, -73.78, "America/New_York", "31703", "New York, NY", "us", 60_000_000)
EWR = Airport("EWR", "EWR", 40.69, -74.17, "America/New_York", "31703", "New York, NY", "us", 50_000_000)
BOS = Airport("BOS", "BOS", 42.36, -71.01, "America/New_York", "30721", "Boston, MA", "us", 40_000_000)
AIRPORTS = [JFK, EWR, BOS]


def t(day, hhmm, tz=NY):
    return datetime.fromisoformat(f"{day}T{hhmm}").replace(tzinfo=tz).timestamp()


def hold(icao, t0, minutes, lat=40.9, lon=-73.6, alt=12000, category="A3", land=(40.64, -73.78)):
    return dict(icao=icao, t0=t0, t1=t0 + minutes * 60, lat=lat, lon=lon, alt_min=alt, alt_max=alt + 500,
                alt_mean=alt, radius_km=8.0, turns=2, category=category, region="us", callsign=icao.upper(),
                leg_id=1, land_t=t0 + minutes * 60 + 1800, land_lat=land[0], land_lon=land[1], land_alt=100.0,
                land_cut=False)


def flight(icao, t0, t1, callsign, origin="BOS", dest="JFK", fid=None):
    return dict(flight_id=fid if fid is not None else hash(icao) % 10_000, icao=icao, callsign=callsign, t0=t0,
                t1=t1, origin=origin, dest=dest, type="A320", category="A3")


def placed(holds):
    """Holds already given an area, as assign_areas leaves them."""
    df = pd.DataFrame(holds)
    df["code"], df["area"], df["area_name"], df["area_tz"] = "jfk", "31703", "New York, NY", "America/New_York"
    df["flight_id"] = df.get("flight_id", df["icao"])
    df["fcallsign"] = df["icao"].str.upper()
    return df


def test_counted_drops_training_military_and_ga():
    from holding import counted
    day = "2026-11-12"
    holds = pd.DataFrame([hold("a", t(day, "10:00"), 10), hold("b", t(day, "10:00"), 10, category="A1"),
                          hold("c", t(day, "10:00"), 10), hold("d", t(day, "10:00"), 10)])
    flights = pd.DataFrame([flight("a", t(day, "08:00"), t(day, "12:00"), "BAW1", "PIK", "PIK", 1),
                            flight("b", t(day, "08:00"), t(day, "12:00"), "EZY12", "LGW", "PIK", 2),
                            flight("c", t(day, "08:00"), t(day, "12:00"), "N123AB", "LGW", "PIK", 3),
                            flight("d", t(day, "08:00"), t(day, "12:00"), "EZY81", "LGW", "PIK", 4)])
    got = counted(holds, flights)
    assert list(got["icao"]) == ["d"]
    assert list(got["flight_id"]) == [4] and got["origin"].iloc[0] == "LGW" and got["fcallsign"].iloc[0] == "EZY81"


def test_counted_keeps_a_flight_with_an_unknown_origin():
    from holding import counted
    day = "2026-11-12"
    holds = pd.DataFrame([hold("a", t(day, "10:00"), 10)])
    flights = pd.DataFrame([flight("a", t(day, "08:00"), t(day, "12:00"), "AAL1", None, "JFK", 1)])
    assert len(counted(holds, flights)) == 1


def test_minutes_sum_per_flight_across_midnight_utc():
    from holding import day_rows
    utc = timezone.utc
    a = hold("a", datetime(2026, 11, 13, 23, 50, tzinfo=utc).timestamp(), 10)
    b = hold("a", datetime(2026, 11, 14, 0, 0, tzinfo=utc).timestamp(), 12)
    rows = day_rows(placed([a, b]), "2026-11-13")
    assert rows["jfk"]["flights"] == 1 and rows["jfk"]["minutes"] == 22.0
    assert day_rows(placed([a, b]), "2026-11-14") == {}


def test_peak_and_longest():
    from holding import day_rows
    day = "2026-11-12"
    rows = day_rows(placed([hold("a", t(day, "18:00"), 20), hold("b", t(day, "18:05"), 35),
                            hold("c", t(day, "18:10"), 10), hold("d", t(day, "21:00"), 5)]), day)
    r = rows["jfk"]
    assert r["peak"] == 3 and r["flights"] == 4 and r["minutes"] == 70.0
    assert r["longest"] == {"callsign": "B", "minutes": 35.0}
    assert r["name"] == "New York, NY" and r["tz"] == "America/New_York"


def test_holds_before_0300_belong_to_the_day_before():
    from holding import day_rows
    rows = day_rows(placed([hold("a", t("2026-11-13", "02:30"), 10)]), "2026-11-12")
    assert rows["jfk"]["minutes"] == 10.0


def test_usual_counts_empty_days_and_waits_for_14():
    from holding import usual
    days = [f"2026-11-{d:02d}" for d in range(1, 22)]
    assert usual({}, days[:13], "2026-11-14") is None
    hist = {d: [40.0, 2, 1, 30.0] for d in days[:5]}
    u = usual(hist, days[:20], "2026-11-21")
    assert u == {"minutes": 0.0, "flights": 0.0, "peak": 0.0}
    hist = {d: [40.0, 2, 1, 30.0] for d in days[:15]}
    assert usual(hist, days[:20], "2026-11-21")["minutes"] == 40.0


def test_usual_looks_back_28_processed_days_only():
    from holding import usual
    days = [f"2026-10-{d:02d}" for d in range(1, 32)] + ["2026-11-01"]
    hist = {d: [100.0, 5, 3, 30.0] for d in days[:3]}  # only the oldest three, outside the 28 before 11-01
    assert usual(hist, days, "2026-11-01")["minutes"] == 0.0


def test_notable_rule():
    from holding import notable
    rows = {c: {"score": s, "minutes": s + 10.0, "usual": {"minutes": 10.0}}
            for c, s in zip("abcdef", [50, 40, 30, 20, 10, 5])}
    assert notable(rows) == set("abcde")
    rows["g"] = {"score": 3.0, "minutes": 90.0, "usual": {"minutes": 25.0}}
    rows["h"] = {"score": 0.0, "minutes": 61.0, "usual": None}
    assert notable(rows) == set("abcdeg")
    assert notable({"z": {"score": -5.0, "minutes": 1.0, "usual": {"minutes": 6.0}}}) == set()


def test_area_from_landing_else_nearest():
    from holding import assign_areas
    day = "2026-11-12"
    holds = pd.DataFrame([hold("a", t(day, "10:00"), 10, lat=42.4, lon=-74.5),     # ~200 km from JFK, lands there
                          hold("b", t(day, "10:00"), 10, lat=43.0, lon=-71.5),     # ~340 km from JFK: BOS is nearest
                          hold("c", t(day, "10:00"), 10, lat=45.5, lon=-63.0)])    # far from everything
    got = assign_areas(holds, AIRPORTS).set_index("icao")
    assert set(got.index) == {"a", "b"}
    assert got.loc["a", "code"] == "jfk" and got.loc["a", "area_name"] == "New York, NY"
    assert got.loc["b", "code"] == "bos" and got.loc["a", "land_code"] == "JFK"


def test_counted_adds_where_the_flight_went_next():
    from holding import counted
    day = "2026-11-12"
    holds = pd.DataFrame([hold("a", t(day, "10:00"), 10), hold("b", t(day, "10:00"), 10)])
    flights = pd.DataFrame([flight("a", t(day, "08:00"), t(day, "12:00"), "AAL1", "ORD", "BOS", 1),
                            flight("a", t(day, "13:00"), t(day, "14:00"), "AAL1", "BOS", "JFK", 2),
                            flight("b", t(day, "08:00"), t(day, "12:00"), "AAL2", "ORD", "JFK", 3)])
    flights["next_flight"] = pd.array([2, pd.NA, pd.NA], dtype="Int64")
    got = counted(holds, flights).set_index("icao")
    assert got.loc["a", "then"] == "JFK" and pd.isna(got.loc["b", "then"])
    # a flights table from before flights.py linked them
    assert counted(holds, flights.drop(columns="next_flight"))["then"].isna().all()


def test_a_diverted_flights_holds_count_where_it_was_going():
    # held off New York, gave up, landed in Boston, then flew on to JFK under the same callsign
    from holding import assign_areas
    day = "2026-11-12"
    bos = (42.36, -71.01)
    haven = dict(lat=41.3, lon=-72.9)   # about 105 km from JFK, 195 km from Boston
    rows = [hold("a", t(day, "10:00"), 30, land=bos, **haven) | {"then": "JFK"},
            # a through flight: held at Boston, landed there, went on to JFK; the hold is Boston's
            hold("b", t(day, "10:00"), 10, lat=42.2, lon=-70.8, land=bos) | {"then": "JFK"},
            # went on somewhere far from the hold: stays where it landed
            hold("c", t(day, "10:00"), 10, lat=42.2, lon=-70.8, land=bos) | {"then": "LAX"},
            hold("d", t(day, "10:00"), 10, land=bos, **haven) | {"then": None}]
    got = assign_areas(pd.DataFrame(rows), AIRPORTS).set_index("icao")
    assert got.loc["a", "code"] == "jfk" and got.loc["a", "land_code"] == "BOS"
    assert got.loc["b", "code"] == "bos" and got.loc["c", "code"] == "bos"
    assert got.loc["d", "code"] == "bos"   # nearer JFK, but landed in Boston and it's within 250 km


def test_counted_leaves_out_military_flights():
    from holding import counted
    day = "2026-11-12"
    holds = pd.DataFrame([hold("ae0001", t(day, "10:00"), 10), hold("a00002", t(day, "10:00"), 10),
                          hold("a00003", t(day, "10:00"), 10)])
    flights = pd.DataFrame([flight("ae0001", t(day, "08:00"), t(day, "12:00"), "PAT21", "ADW", "TUP", 1),
                            flight("a00002", t(day, "08:00"), t(day, "12:00"), "RCH871", "DOV", "JFK", 2),
                            flight("a00003", t(day, "08:00"), t(day, "12:00"), "DAL352", "ATL", "JFK", 3)])
    assert list(counted(holds, flights)["icao"]) == ["a00003"]
