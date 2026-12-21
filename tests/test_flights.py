from datetime import date
import numpy as np
import pandas as pd
import pytest

from fixtures import straight, write_parquet

from flights import Matcher, airline_of, build_flights, classify, leg_ends, select_flights

JFK, BOS, ORD = (40.64, -73.78), (42.36, -71.01), (41.98, -87.90)
DAY0 = 1794528000.0  # 2026-11-13 00:00 UTC


def matcher():
    codes, lats, lons = zip(("JFK", *JFK), ("BOS", *BOS), ("ORD", *ORD))
    return Matcher((list(codes), list(lats), list(lons)), ([], [], []))


def climb(t0, frm, to, minutes, leg_id, icao="a00001", callsign="DAL1", low_start=True, low_end=True, **kw):
    """A straight leg from frm to to; low (1,000 ft) at an end that is an airport, else 30,000 ft."""
    rows = straight(t0, *frm, *to, minutes, step_s=20, leg_id=leg_id, icao=icao, callsign=callsign, **kw)
    for r in rows:
        r["alt"] = 30000
    if low_start:
        rows[0]["alt"] = 1000
    if low_end:
        rows[-1]["alt"] = 1000
    return rows


def run(tmp_path, folders, naive=False):
    legs = pd.concat([leg_ends(str(write_parquet(tmp_path / name, rows))) for name, rows in folders.items()],
                     ignore_index=True)
    legs = classify(legs, matcher())
    return build_flights(legs, naive=naive)


def test_one_leg_airport_to_airport(tmp_path):
    f, _ = run(tmp_path, {"2026-11-13-us": climb(DAY0 + 3600, JFK, BOS, 50, 1)})
    assert f[["origin", "dest", "airline"]].values.tolist() == [["JFK", "BOS", "DAL"]]


def test_gap_in_flight_joins(tmp_path):
    mid = ((JFK[0] + ORD[0]) / 2, (JFK[1] + ORD[1]) / 2)
    rows = climb(DAY0 + 3600, JFK, mid, 60, 1, low_end=False) + climb(DAY0 + 3600 + 75 * 60, mid, ORD, 60, 2,
                                                                     low_start=False)
    naive, _ = run(tmp_path / "n", {"2026-11-13-us": rows}, naive=True)
    assert len(naive) == 2 and naive["dest"].isna().sum() == 1
    f, legs = run(tmp_path / "j", {"2026-11-13-us": rows})
    assert f[["origin", "dest", "legs"]].values.tolist() == [["JFK", "ORD", 2]]
    assert legs["flight_id"].nunique() == 1


def test_midnight_cut_joins_across_folders(tmp_path):
    mid = ((JFK[0] + ORD[0]) / 2, (JFK[1] + ORD[1]) / 2)
    a = climb(DAY0 - 3600, JFK, mid, 60, 1, low_end=False)
    a[-1]["t"] = DAY0 - 5
    b = climb(DAY0 + 5, mid, ORD, 60, 1, low_start=False)
    f, legs = run(tmp_path, {"2026-11-12-us": a, "2026-11-13-us": b})
    assert f[["origin", "dest", "start_kind", "end_kind"]].values.tolist() == [["JFK", "ORD", "airport", "airport"]]
    assert set(legs["source"]) == {"2026-11-12-us", "2026-11-13-us"}


def test_never_joins_across_a_landing(tmp_path):
    rows = climb(DAY0 + 3600, JFK, BOS, 50, 1) + climb(DAY0 + 3600 + 55 * 60, BOS, JFK, 50, 2)
    f, _ = run(tmp_path, {"2026-11-13-us": rows})
    assert f[["origin", "dest"]].values.tolist() == [["JFK", "BOS"], ["BOS", "JFK"]]


def test_callsign_change_or_slow_reappearance_splits(tmp_path):
    mid = ((JFK[0] + ORD[0]) / 2, (JFK[1] + ORD[1]) / 2)
    rows = climb(DAY0 + 3600, JFK, mid, 60, 1, low_end=False) + climb(DAY0 + 3600 + 65 * 60, mid, ORD, 60, 2,
                                                                     callsign="DAL2", low_start=False)
    assert len(run(tmp_path / "c", {"2026-11-13-us": rows})[0]) == 2
    # reappears at the same spot 90 minutes later: an unseen landing, not one flight
    rows = climb(DAY0 + 3600, JFK, mid, 60, 1, low_end=False) + climb(DAY0 + 3600 + 150 * 60, mid, ORD, 60, 2,
                                                                     low_start=False)
    assert len(run(tmp_path / "s", {"2026-11-13-us": rows})[0]) == 2


def test_edge_and_air_kinds(tmp_path):
    # enters the US box from the east (55°W) at cruise, ends in the air over Ohio
    rows = climb(DAY0 + 3600, (45.0, -55.2), (40.0, -83.0), 120, 1, low_start=False, low_end=False)
    f, _ = run(tmp_path, {"2026-11-13-us": rows})
    assert f[["start_kind", "end_kind"]].values.tolist() == [["edge", "air"]]
    assert f["origin"].isna().all() and f["dest"].isna().all()


def test_airline_of():
    assert airline_of("UAL1234") == "UAL" and airline_of("N123AB") is None and airline_of(None) is None


def test_matcher_prefers_major_then_any():
    # YYY is the only airport near the second point; the first is 5 km short of JFK, nearer a small field 3 km off
    m = Matcher((["JFK"], [JFK[0]], [JFK[1]]), (["XXX", "YYY"], [JFK[0] + 0.072, 50.0], [JFK[1], 10.0]))
    got = m.match(np.array([JFK[0] + 0.045, 50.0, 0.0]), np.array([JFK[1], 10.0, 0.0]))
    assert list(got) == ["JFK", "YYY", None]


def test_matcher_takes_a_small_field_the_aircraft_was_at():
    # Boeing Field is 9 km from Seattle-Tacoma
    sea, bfi = (47.449, -122.309), (47.530, -122.302)
    m = Matcher((["SEA"], [sea[0]], [sea[1]], [433.0]), (["BFI"], [bfi[0]], [bfi[1]], [21.0]))
    lat, lon = np.array([47.534, 47.500, sea[0]]), np.array([-122.306, -122.305, sea[1]])
    assert list(m.match(lat, lon, np.array([0.0, 1200.0, 400.0]))) == ["BFI", "SEA", "SEA"]


def test_matcher_keeps_a_major_nearer_than_the_small_field():
    m = Matcher((["JFK"], [JFK[0]], [JFK[1]]), (["XXX"], [JFK[0] + 0.015], [JFK[1]]))
    assert list(m.match(np.array([JFK[0] + 0.005]), np.array([JFK[1]]))) == ["JFK"]


def test_matcher_uses_field_elevation():
    # Denver sits at 5,434 ft: a leg end at 6,000 ft over the field is at the airport, one at 9,000 ft is not
    m = Matcher((["DEN"], [39.86], [-104.67], [5434.0]), ([], [], []))
    got = m.match(np.array([39.86, 39.86, 39.86]), np.array([-104.67] * 3), np.array([6000.0, 9000.0, np.nan]))
    assert list(got) == ["DEN", None, "DEN"]


def test_select_flights():
    f = pd.DataFrame(dict(origin=["JFK", "SFO", "JFK", "LGA", None], dest=["SFO", "JFK", "ATL", "ATL", "ATL"],
                          airline=["JBU", "UAL", "DAL", "JBU", None], type=["A320", "B738", "B738", None, "A388"]))
    assert select_flights(f, route="JFK-SFO").index.tolist() == [0, 1]
    assert select_flights(f, into="atl").index.tolist() == [2, 3, 4]
    assert select_flights(f, airline="JBU").index.tolist() == [0, 3]
    assert select_flights(f, origin="JFK,LGA", into="ATL").index.tolist() == [2, 3]
    assert select_flights(f, type="b738,A388").index.tolist() == [1, 2, 4]
    assert select_flights(f, type="B738", into="ATL").index.tolist() == [2]
    with pytest.raises(ValueError):
        select_flights(f, route="JFK")


def _fl(rows):
    cols = ["flight_id", "icao", "callsign", "origin", "start_kind", "dest", "end_kind", "t0", "t1"]
    return pd.DataFrame([dict(zip(cols, r)) for r in rows])


def test_continuations_link_a_stop_under_one_callsign():
    from flights import continuations
    H = 3600.0
    f = _fl([
        (1, "a1", "UAL2051", "MCI", "airport", "FAT", "airport", 0, 3 * H),        # diverted to Fresno
        (2, "a1", "UAL2051", "FAT", "airport", "SFO", "airport", 5 * H, 6 * H),    # then on to SFO
        (3, "a1", "UAL2051", "SFO", "airport", "MCI", "airport", 7 * H, 10 * H),   # the next trip: SFO-MCI
        (4, "b1", "DAL1546", "DTW", "airport", "BWI", "airport", 0, H),            # out and back: a turn
        (5, "b1", "DAL1546", "BWI", "airport", "DTW", "airport", 2 * H, 3 * H),
        (6, "c1", "SWA1912", "BWI", "airport", "MYR", "airport", 0, H),            # a through flight
        (7, "c1", "SWA1912", "MYR", "airport", "BNA", "airport", 2 * H, 3 * H),
        (8, "d1", "DAL5", "ATL", "airport", "ATL", "airport", 0, H),               # back to the origin, then on
        (9, "d1", "DAL5", "ATL", "airport", "LGA", "airport", 2 * H, 4 * H),
        (10, "e1", "JBU1", "BOS", "airport", "JFK", "airport", 0, H),              # another callsign
        (11, "e1", "JBU2", "JFK", "airport", "SFO", "airport", 2 * H, 8 * H),
        (12, "f1", "AAL1", "MIA", "airport", "DFW", "airport", 0, H),              # too long on the ground
        (13, "f1", "AAL1", "DFW", "airport", "LAX", "airport", 14 * H, 17 * H),
        (14, "g1", "UAL9", "DEN", "airport", None, "air", 0, H),                   # landing not seen
        (15, "g1", "UAL9", "ORD", "airport", "BOS", "airport", 2 * H, 4 * H),
    ])
    nxt = continuations(f).set_index(f["flight_id"])
    # 2 -> 3 returns to where the chain began (MCI): the trip back, not part of this one
    assert nxt["next_flight"].dropna().to_dict() == {1: 2, 6: 7, 8: 9}
    assert nxt["prev_flight"].dropna().to_dict() == {2: 1, 7: 6, 9: 8}


def test_continuations_only_for_operators_allowed():
    # NetJets keeps a callsign per aircraft, so its charter hops look like a stop under one callsign
    from flights import continuations
    H = 3600.0
    f = _fl([
        (1, "a1", "UAL2051", "MCI", "airport", "FAT", "airport", 0, 3 * H),
        (2, "a1", "UAL2051", "FAT", "airport", "SFO", "airport", 5 * H, 6 * H),
        (3, "b1", "EJA149", "PBI", "airport", "TEB", "airport", 0, 3 * H),
        (4, "b1", "EJA149", "TEB", "airport", "RDU", "airport", 5 * H, 7 * H),
    ])
    nxt = continuations(f, allow=[True, True, False, False]).set_index(f["flight_id"])
    assert nxt["next_flight"].dropna().to_dict() == {1: 2}
    assert nxt["prev_flight"].dropna().to_dict() == {2: 1}
    assert continuations(f)["next_flight"].notna().sum() == 2  # without allow: every operator


def test_too_little_history_scores_no_operator(tmp_path, capsys):
    import history
    from flights import operators_allowed
    f = pd.DataFrame({"airline": ["UAL", "EJA"]})
    days = [history.file_name("us", date(2026, 11, d)) for d in (7, 8)]
    for n in days:
        history.write(pd.DataFrame([dict(callsign="UAL1", airline="UAL", origin="ORD", dest="SFO", airliner=1, n=1)]),
                      tmp_path / n)
    assert operators_allowed(f, [tmp_path / n for n in days]) is None
    assert "2 days" in capsys.readouterr().err


def test_a_few_seconds_at_one_airport_is_a_ground_blip_not_a_flight():
    # UPS945 at OAK: a transponder briefly airborne before its real departure was an OAK-OAK "flight", then a diversion
    from flights import drop_ground_blips
    H = 3600.0
    f = _fl([
        (1, "a1", "UPS945", "OAK", "airport", "OAK", "airport", 0, 6),              # six seconds
        (2, "a1", "UPS945", "OAK", "airport", "SDF", "airport", 400, 4 * H),
        (3, "b1", "DAL5", "ATL", "airport", "ATL", "airport", 0, 25 * 60),         # a real turn-back
        (4, "c1", "JBU1", "BOS", "airport", "BOS", "airport", 0, 9 * 60),           # nine minutes: still a blip
        (5, "d1", "UAL9", "DEN", "airport", None, "air", 0, 60),                    # landing not seen: left alone
        (6, "e1", "N123AB", "PAO", "airport", "PAO", "airport", 0, 4 * 60),         # a light aircraft's circuit
    ]).assign(category=["A5", "A5", "A3", "A3", "A3", "A1"])
    legs = pd.DataFrame({"flight_id": [1, 2, 3, 4, 5, 6], "leg_id": [10, 20, 30, 40, 50, 60]})
    kept, kept_legs = drop_ground_blips(f, legs)
    assert kept["flight_id"].tolist() == [2, 3, 5, 6] and kept_legs["leg_id"].tolist() == [20, 30, 50, 60]
