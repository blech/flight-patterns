import math

import numpy as np
import pandas as pd
import pytest

from fixtures import KM_PER_DEG, path_rows, racetrack, racetrack_points, straight, write_parquet

LAT, LON = 40.9, -73.6


def arrays(rows):
    df = pd.DataFrame(rows)
    return (df.t.to_numpy(), df.lon.to_numpy(), df.lat.to_numpy(), df.track.to_numpy(dtype=float),
            df.alt.to_numpy(dtype=float))


def holds_of(rows, **kw):
    from find_loops import find_holds
    return find_holds(*arrays(rows), **kw)


def circle_rows(radius_km, minutes, step_s=4, degrees=360.0):
    n = int(minutes * 60 / step_s)
    pts = []
    for k in range(n + 1):
        a = math.radians(degrees) * k / n
        pts.append((radius_km * math.sin(a), radius_km * math.cos(a), math.degrees(a) + 90))
    return path_rows(pts, 0, step_s, 1, "a1", 12000, lat0=LAT, lon0=LON)


def test_racetrack_three_circuits():
    h = holds_of(racetrack(0, LAT, LON, 12000, 3))
    assert len(h) == 1
    assert h[0]["turns"] == 3 and h[0]["direction"] == "R"
    r = 426 / 60 / math.pi  # km: turn radius of the fixture racetrack
    clat = LAT + (426 / 60 / 2) / KM_PER_DEG
    clon = LON + r / (KM_PER_DEG * math.cos(math.radians(LAT)))
    d = math.hypot((h[0]["lat"] - clat) * KM_PER_DEG, (h[0]["lon"] - clon) * KM_PER_DEG * math.cos(math.radians(LAT)))
    assert d < 2.0
    assert h[0]["alt_min"] == h[0]["alt_max"] == 12000


def test_left_hand_hold():
    h = holds_of(racetrack(0, LAT, LON, 12000, 2, direction="L"))
    assert len(h) == 1 and h[0]["direction"] == "L" and h[0]["turns"] == 2


def test_straight_none():
    assert holds_of(straight(0, 40.6, -73.8, 42.3, -71.0, 40)) == []


def test_270_turn_none():
    assert holds_of(circle_rows(3, 3, degrees=270)) == []


def test_wide_arc_none():
    assert holds_of(circle_rows(40, 9)) == []


def test_slow_orbit_none():
    assert holds_of(circle_rows(3, 15)) == []


def test_track_missing_uses_bearing():
    rows = racetrack(0, LAT, LON, 12000, 3)
    for r in rows:
        r["track"] = None
    h = holds_of(rows)
    assert len(h) == 1 and h[0]["turns"] == 3


def test_gap_breaks_turn():
    pts = racetrack_points(1)
    rows = path_rows(pts, 0, 4, 1, "a1", 12000, lat0=LAT, lon0=LON)
    # remove 2 minutes from the middle of the circuit: the turn there is unseen
    rows = [r for r in rows if not (80 <= r["t"] < 200)]
    assert holds_of(rows) == []


def test_two_holds_separate_places():
    a = racetrack_points(2)
    v = 426 / 3600 * 4
    leg = a + [(0.0, k * v, 0.0) for k in range(1, int(50 / v))]
    leg += [(x, y + 50, h) for x, y, h in racetrack_points(2)]
    h = holds_of(path_rows(leg, 0, 4, 1, "a1", 12000, lat0=LAT, lon0=LON))
    assert len(h) == 2


def test_cli_writes_holds(tmp_path):
    from find_loops import main
    rows = racetrack(0, LAT, LON, 12000, 3, leg_id=7, icao="abc123")
    rows += straight(0, 40.6, -73.8, 42.3, -71.0, 40, leg_id=8)
    write_parquet(tmp_path / "2026-11-12-us", rows)
    out = tmp_path / "holds.parquet"
    main([str(tmp_path / "2026-11-12-us"), "-o", str(out)])
    df = pd.read_parquet(out)
    assert len(df) == 1
    row = df.iloc[0]
    assert row.icao == "abc123" and row.region == "us" and row.category == "A3" and row.turns == 3


def test_tiny_spin_none():
    # GPS jitter or a taxiing turn: a full circle of 300 m radius
    assert holds_of(circle_rows(0.3, 2, degrees=420)) == []


def test_climbing_spiral_none():
    # a departure turning right through 360° while climbing from 500 to 9,000 ft is not a hold
    rows = circle_rows(6, 5, degrees=400)
    for k, r in enumerate(rows):
        r["alt"] = 500 + 8500 * k / (len(rows) - 1)
    assert holds_of(rows) == []


def test_descending_stack_still_holds():
    # moved down the stack 1,000 ft per circuit
    rows = racetrack(0, LAT, LON, 12000, 3)
    for r in rows:
        r["alt"] = 12000 - 1000 * max(0, (r["t"] - 640) // 240)
    h = holds_of(rows)
    assert len(h) == 1 and h[0]["turns"] == 3


def test_cli_records_landing(tmp_path):
    from find_loops import main
    rows = racetrack(0, LAT, LON, 12000, 3, leg_id=7, icao="abc123")
    rows[-1].update(lat=40.64, lon=-73.78, alt=400)  # the leg's last point: on short final at JFK
    write_parquet(tmp_path / "2026-11-12-us", rows)
    out = tmp_path / "holds.parquet"
    main([str(tmp_path / "2026-11-12-us"), "-o", str(out)])
    r = pd.read_parquet(out).iloc[0]
    assert r.land_t == rows[-1]["t"] and r.land_lat == pytest.approx(40.64) and r.land_alt == 400
    assert not r.land_cut


def test_cli_landing_cut_at_utc_midnight(tmp_path):
    from find_loops import main
    rows = racetrack(0, LAT, LON, 12000, 3, leg_id=7, icao="abc123")
    shift = 1794528000 - 30 - rows[-1]["t"]  # the leg's last point is 30 s before 00:00 UTC
    for r in rows:
        r["t"] += shift
    write_parquet(tmp_path / "2026-11-12-us", rows)
    out = tmp_path / "holds.parquet"
    main([str(tmp_path / "2026-11-12-us"), "-o", str(out)])
    assert pd.read_parquet(out).iloc[0].land_cut


def test_holds_for_dir_uses_the_defaults(tmp_path):
    from find_loops import holds_for_dir
    write_parquet(tmp_path / "2026-11-12-us", racetrack(0, LAT, LON, 12000, 3, leg_id=7, icao="abc123"))
    h = holds_for_dir(tmp_path / "2026-11-12-us")
    assert len(h) == 1 and h["turns"].iloc[0] >= 2 and h["source"].iloc[0] == "2026-11-12-us"
