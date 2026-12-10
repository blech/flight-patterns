from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest

from fixtures import straight, write_parquet
from lanes import build, crossings, daily, gc_lat, local_day, pair_split, per_flight, render_map, transcon, wind_daily
from wind250 import parse_range, to_table

NYC = ZoneInfo("America/New_York")
T0 = 1794916800.0  # 2026-11-17 12:00 UTC, 07:00 EST
COORDS = {"JFK": (40.64, -73.78), "LAX": (33.94, -118.41)}


def test_gc_lat_endpoints_and_bulge():
    assert gc_lat(40.64, -73.78, 33.94, -118.41, -73.78) == pytest.approx(40.64)
    assert gc_lat(40.64, -73.78, 33.94, -118.41, -118.41) == pytest.approx(33.94)
    assert gc_lat(0, -120, 0, -70, -95) == pytest.approx(0)
    # a great circle bows poleward of the straight line between its ends
    assert gc_lat(40.64, -73.78, 33.94, -118.41, -96.0) > (40.64 + 33.94) / 2 + 1


def test_crossings_interpolate_and_skip_gaps():
    t = np.arange(5, dtype=float) * 60
    lon = np.array([-104.0, -102.0, -100.0, -98.0, -96.0])
    lat = np.array([40.0, 40.5, 41.0, 41.5, 42.0])
    alt = np.full(5, 35000.0)
    gs = np.array([400.0, 410, 420, 430, 440])
    cx = crossings(t, lon, lat, alt, gs, meridians=[-103.0, -97.0, -90.0])
    assert [c[0] for c in cx] == [-103.0, -97.0]            # -90 never crossed
    assert cx[0][1] == pytest.approx(40.25) and cx[0][3] == pytest.approx(405) and cx[0][4] == pytest.approx(30)
    t2 = t.copy()
    t2[4:] += 600                                            # a 10-minute hole between -98 and -96
    assert [c[0] for c in crossings(t2, lon, lat, alt, gs, meridians=[-103.0, -97.0])] == [-103.0]


def test_local_day_uses_day_start():
    early = T0 - 6 * 3600   # 01:00 EST on the 17th: still the 16th's day
    assert list(local_day([early, T0], NYC)) == ["2026-11-16", "2026-11-17"]


def flights_fixture(tmp_path, north_east: bool):
    """One JFK->LAX (westbound) and one LAX->JFK (eastbound) flight; the eastbound one 1.5° north of westbound
    across the middle of the country if north_east, else south."""
    d = 1.5 if north_east else -1.5
    w = straight(T0, 40.64, -73.78, 38.0, -100.0, 180, step_s=60, leg_id=1, icao="a00001") + \
        straight(T0 + 180 * 60 + 60, 38.0, -100.0, 33.94, -118.41, 120, step_s=60, leg_id=2, icao="a00001")
    e = straight(T0, 33.94, -118.41, 38.0 + d, -100.0, 120, step_s=60, leg_id=3, icao="a00002") + \
        straight(T0 + 120 * 60 + 60, 38.0 + d, -100.0, 40.64, -73.78, 180, step_s=60, leg_id=4, icao="a00002")
    write_parquet(tmp_path / "2026-11-17-us", w + e)
    flights = pd.DataFrame(dict(flight_id=[10, 11, 12], origin=["JFK", "LAX", "JFK"], dest=["LAX", "JFK", "BOS"],
                                category=["A3", "A3", "A3"], airline=["AAL", "AAL", "DAL"], type="A321",
                                t0=[T0, T0, T0]))
    legs = pd.DataFrame(dict(source="2026-11-17-us", leg_id=[1, 2, 3, 4], flight_id=[10, 10, 11, 11]))
    return flights, legs


def test_transcon_direction():
    flights = pd.DataFrame(dict(flight_id=[1, 2, 3, 4], origin=["JFK", "SFO", "JFK", "JFK"],
                                dest=["SFO", "BOS", "ORD", "LAX"], category=["A3", "A5", "A3", "A1"]))
    sel = transcon(flights)
    assert sel[["flight_id", "dir"]].values.tolist() == [[1, "W"], [2, "E"]]


def test_build_daily_and_pairs(tmp_path):
    flights, legs = flights_fixture(tmp_path, north_east=True)
    cx = build(flights, legs, tmp_path, coords=COORDS.get)
    assert set(cx["flight_id"]) == {10, 11} and set(cx["pair"]) == {"JFK-LAX"}
    at100 = cx[cx["meridian"] == -100].set_index("dir")
    assert at100.loc["W", "lat"] == pytest.approx(38.0, abs=0.01)
    assert at100.loc["E", "lat"] == pytest.approx(39.5, abs=0.01)
    assert at100.loc["E", "offset"] - at100.loc["W", "offset"] == pytest.approx(1.5, abs=0.01)
    f = per_flight(cx)
    days = daily(f)
    assert days["day"].tolist() == ["2026-11-17"]
    assert days["sep"].iloc[0] > 1 and days["n_E"].iloc[0] == 1 and not days["partial"].iloc[0]

    wind = pd.DataFrame([(T0 + h * 3600, la, -95.0, 0, 0, 80.0 if la >= 42 else 20.0, 0.0)
                         for h in range(-12, 12) for la in range(30, 50)],
                        columns=["t", "lat", "lon", "ws", "wd", "u", "v"])
    wd = wind_daily(wind)
    assert wd.set_index("day").loc["2026-11-17", "u_diff"] == pytest.approx(60)
    days = days.merge(wd, on="day")
    split = pair_split(f, days)
    assert split.loc[0, "pair"] == "JFK-LAX" and split.loc[0, "jet_north"] > 1


def test_render_map(tmp_path):
    flights, legs = flights_fixture(tmp_path, north_east=False)
    out = tmp_path / "map.png"
    n = render_map(flights, legs, tmp_path, "2026-11-17", out, width=320)
    assert n == {"W": 1, "E": 1} and out.exists()


def test_wind_table():
    assert parse_range("25..27") == [25, 26, 27] and parse_range("-100,-95") == [-100, -95]
    doc = [{"hourly": {"time": ["2026-11-17T00:00", "2026-11-17T01:00"], "wind_speed_250hPa": [100, 50],
                       "wind_direction_250hPa": [270, 180]}}]
    w = to_table(doc, [40], [-95])
    assert w["t"].tolist() == [1794873600.0, 1794877200.0]
    assert w["u"].tolist() == pytest.approx([100, 0]) and w["v"].tolist() == pytest.approx([0, 50])
