"""go_arounds.py: approaches that get low near a field, then climb away without landing."""
import math

import numpy as np

from fixtures import KM_PER_DEG, _row, write_parquet

SFO = ("SFO", 37.619, -122.375, 13.0)
FIELDS = [SFO]
T0 = 1795521600.0  # 2026-11-18 12:00 UTC


def leg(profile, start_km=-40.0, step_s=5, speed_kms=0.07, field=SFO, offset_km=0.0):
    """t, lat, lon, alt along a line through the field (west to east), x from start_km, with alt from profile(x_km)."""
    _, lat0, lon0, _ = field
    t, lat, lon, alt = [], [], [], []
    x = start_km
    k = 0
    while True:
        a = profile(x)
        if a is None:
            break
        t.append(T0 + k * step_s)
        lat.append(lat0 + offset_km / KM_PER_DEG)
        lon.append(lon0 + x / (KM_PER_DEG * math.cos(math.radians(lat0))))
        alt.append(a)
        x += speed_kms * step_s
        k += 1
    return np.array(t), np.array(lat), np.array(lon), np.array(alt, dtype=float)


def approach_then(after):
    """Descend from 5,000 ft at 40 km out to 300 ft over the field, then after(x) beyond it."""
    def p(x):
        if x <= 0:
            return 300 + (5000 - 300) * (-x / 40)
        return after(x)
    return p


def test_one_go_around():
    from go_arounds import find_go_arounds
    climb = approach_then(lambda x: min(300 + x * 600, 3000) if x < 30 else None)
    r = find_go_arounds(*leg(climb), FIELDS)
    assert len(r) == 1
    assert r[0]["airport"] == "SFO"
    assert r[0]["min_agl_ft"] < 400


def test_double_go_around():
    from go_arounds import find_go_arounds
    # over the field low, climb to 3,000 ft, fly out and come back down over a second field-crossing
    def p(x):
        if x <= 0:
            return 300 + 4700 * (-x / 40)
        if x <= 20:
            return min(300 + x * 600, 3000)
        if x <= 40:
            return 3000 - (x - 20) * (2700 / 20)      # down to 300 ft at x=40 (a second field, below)
        if x <= 60:
            return min(300 + (x - 40) * 600, 3000)
        return None
    second = ("SF2", SFO[1], SFO[2] + 40 / (KM_PER_DEG * math.cos(math.radians(SFO[1]))), 13.0)
    r = find_go_arounds(*leg(p), [SFO, second])
    assert [g["airport"] for g in r] == ["SFO", "SF2"]


def test_landing_is_not():
    from go_arounds import find_go_arounds
    land = approach_then(lambda x: 300 if x < 0.5 else None)   # the leg ends low: ground points are dropped
    assert find_go_arounds(*leg(land), FIELDS) == []


def test_departure_is_not():
    from go_arounds import find_go_arounds
    dep = lambda x: (200 + (x + 1) * 500) if x < 20 else None   # starts low at the field and climbs
    assert find_go_arounds(*leg(dep, start_km=-1.0), FIELDS) == []


def test_low_pass_far_from_field_is_not():
    from go_arounds import find_go_arounds
    climb = approach_then(lambda x: min(300 + x * 600, 3000) if x < 30 else None)
    assert find_go_arounds(*leg(climb, offset_km=30.0), FIELDS) == []


def test_missing_altitudes_skipped():
    from go_arounds import find_go_arounds
    t, lat, lon, alt = leg(approach_then(lambda x: min(300 + x * 600, 3000) if x < 30 else None))
    alt[::7] = np.nan
    assert len(find_go_arounds(t, lat, lon, alt, FIELDS)) == 1


def test_go_arounds_in_dir(tmp_path):
    from go_arounds import go_arounds_in_dir
    t, lat, lon, alt = leg(approach_then(lambda x: min(300 + x * 600, 3000) if x < 30 else None))
    rows = [_row(7, "a0b1c2", tt, la, lo, int(a), 90.0, callsign="UAL1534") for tt, la, lo, a in zip(t, lat, lon, alt)]
    d = write_parquet(tmp_path / "2026-11-18-us", rows)
    g = go_arounds_in_dir(str(d), 0, fields=FIELDS)
    assert list(g["icao"]) == ["a0b1c2"]
    assert list(g["callsign"]) == ["UAL1534"]
    assert g["region"].iloc[0] == "us" and g["source"].iloc[0] == "2026-11-18-us"
    assert {"t", "airport", "min_agl_ft", "lat", "lon", "category", "type"} <= set(g.columns)


def test_turnaround_without_ground_flag_is_not():
    from go_arounds import find_go_arounds
    # lands (no ground flag, so the leg carries on at field level for 40 minutes), then leaves again
    def p(x):
        if x <= 0:
            return 300 + 4700 * (-x / 40)
        if x <= 170:
            return 20.0               # 170 km at 0.07 km/s: about 40 minutes "low"
        return min(20 + (x - 170) * 600, 5000) if x < 200 else None
    assert find_go_arounds(*leg(p), FIELDS) == []


def test_go_around_at_a_high_field():
    from go_arounds import find_go_arounds
    den = ("MEX", 19.436, -99.072, 7316.0)
    climb = approach_then(lambda x: min(300 + x * 600, 3000) if x < 30 else None)
    t, lat, lon, alt = leg(climb, field=den)
    r = find_go_arounds(t, lat, lon, alt + den[3], [den])
    assert [g["airport"] for g in r] == ["MEX"]
