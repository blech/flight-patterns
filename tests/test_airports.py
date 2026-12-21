from pathlib import Path

import pytest

T100 = Path(__file__).resolve().parent.parent.parent / "t100"
DB, AVIA = T100 / "t100.db", T100 / "t_avia.db"
pytestmark = pytest.mark.skipif(not (DB.exists() and AVIA.exists()), reason="../t100 databases not present")


@pytest.fixture(scope="module")
def us():
    from airports import major_airports
    return {a.code: a for a in major_airports("us", DB, AVIA)}


@pytest.fixture(scope="module")
def europe():
    from airports import major_airports
    return {a.code: a for a in major_airports("europe", DB, AVIA)}


def test_nyc_one_area(us):
    assert us["JFK"].area == us["LGA"].area == us["EWR"].area
    assert us["JFK"].area_name == "New York, NY"
    assert us["SFO"].area != us["JFK"].area


def test_london_one_area(europe):
    assert europe["LHR"].area == europe["LGW"].area == europe["STN"].area == "LHR"
    assert europe["LHR"].area_name == "London"


def test_paris_not_london(europe):
    assert europe["CDG"].area != europe["LHR"].area


def test_tz(us, europe):
    assert europe["LHR"].tz == "Europe/London"
    assert us["LAX"].tz == "America/Los_Angeles"


def test_counts(us, europe):
    assert len(us) == 100 and len(europe) >= 95
    assert all(a.region == "us" for a in us.values())


def test_nearest_jfk(us):
    from airports import nearest
    a, km = nearest(list(us.values()), 40.64, -73.78)
    assert a.code == "JFK" and km < 2


def test_nearest_none_far(us):
    from airports import nearest
    a, km = nearest(list(us.values()), 35.0, -40.0)
    assert a is None


def test_tz_near_bbox_centre():
    from airports import tz_near
    assert tz_near(33.9, -118.4, DB) == "America/Los_Angeles"
    assert tz_near(51.5, -0.4, DB) == "Europe/London"


def test_new_airports_fall_back_to_t_avia(europe):
    # IST (opened 2018) and BER (2020) are not in openflights
    assert europe["IST"].tz == "Europe/Istanbul" and europe["BER"].tz == "Europe/Berlin"
    assert abs(europe["BER"].lat - 52.37) < 0.1


def test_landing_code(us):
    from airports import landing_code
    aps = list(us.values())
    assert landing_code(40.645, -73.775, 400, aps, DB) == "JFK"
    assert landing_code(40.645, -73.775, 9000, aps, DB) is None       # still high: not a landing
    assert landing_code(41.2, -72.0, 500, aps, DB) is None             # nowhere near an airport
    assert landing_code(40.274, -76.763, 500, aps, DB) == "MDT"         # Harrisburg: not a top-100 airport
    assert landing_code(40.645, -73.775, float("nan"), aps, DB) == "JFK"  # no altitude reported: trust position


def test_landing_code_high_airports(us):
    """The altitude limit is above each airport's own elevation, not sea level."""
    from airports import landing_code, landing_codes
    aps = list(us.values())
    assert landing_code(39.856, -104.674, 6500, aps, DB) == "DEN"       # Denver, 5,431 ft
    assert landing_code(39.856, -104.674, 8000, aps, DB) is None        # 2,569 ft above the field: still flying
    assert landing_code(39.223, -106.869, 8500, aps, DB) == "ASE"       # Aspen, 7,820 ft, not a top-100 airport
    assert landing_codes([39.856, 39.856], [-104.674, -104.674], [6500, 8000], aps, DB) == ["DEN", None]


def test_airports_for_view():
    from airports import airports_for_view
    from flightgeo import VIEWS, bbox_view
    us = airports_for_view(bbox_view((-75, 40, -73, 41)), 50, DB, AVIA)
    assert len(us) == 50 and ("JFK", pytest.approx(40.64, abs=0.01), pytest.approx(-73.78, abs=0.01)) in us
    eu = airports_for_view(VIEWS["europe"], 10, DB, AVIA)
    assert eu[0][0] == "LHR"
    ne = airports_for_view(VIEWS["neasia"], 2, DB, AVIA)
    assert [c for c, _, _ in ne] == ["HND", "ICN"]


def test_neasia_ranking_and_areas():
    from airports import major_airports
    ne = {a.code: a for a in major_airports("neasia", DB, AVIA)}
    assert [a.code for a in major_airports("neasia", DB, AVIA, n=3)] == ["HND", "ICN", "NRT"]
    assert ne["HND"].area == ne["NRT"].area == "HND"                       # Tokyo
    assert ne["ICN"].area == ne["GMP"].area == "ICN"                       # Seoul
    assert ne["KIX"].area == ne["ITM"].area == ne["UKB"].area == "KIX"     # Osaka
    assert ne["CJU"].area == "CJU" and ne["PUS"].area == "PUS"
    assert major_airports("neasia", DB, AVIA, n=1, by="freight")[0].code == "ICN"


def test_region_for():
    from airports import region_for
    assert region_for(-74, 40.7) == "us"
    assert region_for(0, 51.5) == "europe"
    assert region_for(139.8, 35.6) == "neasia"
    assert region_for(100, 13) == "europe"   # outside every box: the old east-of-30°W fallback


def test_field_elevations_has_denver():
    from airports import field_elevations
    assert field_elevations()["DEN"] > 5000
