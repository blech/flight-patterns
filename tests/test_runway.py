import json
import math

import numpy as np
import pandas as pd
import pytest

LAT, LON = 37.6189, -122.375


def _offset(lat, lon, bearing, km):
    """A point km away on a bearing (flat-earth, fine at runway scale)."""
    b = math.radians(bearing)
    return (lon + km * math.sin(b) / (111.32 * math.cos(math.radians(lat))), lat + km * math.cos(b) / 111.32)


def _line(lat, lon, bearing, km=3.0):
    a = _offset(lat, lon, bearing + 180, km / 2)
    b = _offset(lat, lon, bearing, km / 2)
    return [list(a), list(b)]


def _feature(ref, geom):
    return "\x1e" + json.dumps({"type": "Feature", "properties": {"aeroway": "runway", "ref": ref}, "geometry": geom})


@pytest.fixture
def aero(tmp_path):
    a = _line(LAT, LON, 118.0)
    b = _line(LAT - 0.004, LON + 0.002, 118.0)
    c = _line(LAT + 0.003, LON - 0.004, 28.0)
    # a polygon outline for 01/19: four corners around a 2.5 km x 60 m strip
    p0, p1 = c
    poly = [p0, p1, [p1[0] + 0.0007, p1[1]], [p0[0] + 0.0007, p0[1]], p0]
    far = _line(LAT + 0.5, LON, 90.0)  # 55 km away: another airport
    lines = [_feature("10L/28R", {"type": "LineString", "coordinates": a}),
             _feature("10R/28L", {"type": "LineString", "coordinates": b[::-1]}),
             _feature("01/19", {"type": "Polygon", "coordinates": [poly]}),
             _feature("H1", {"type": "LineString", "coordinates": _line(LAT, LON, 45.0, 0.05)}),
             _feature("09/27", {"type": "LineString", "coordinates": far})]
    path = tmp_path / "aero.geojsonseq"
    path.write_text("\n".join(lines) + "\n")
    return path


def test_directions(aero, tmp_path):
    from runway_dirs import directions
    d = directions(LAT, LON, src=aero, cache_dir=tmp_path / "cache")
    assert set(d) == {"10", "28", "01", "19"}
    assert abs(d["10"] - 118) < 1 and abs(d["28"] - 298) < 1
    assert abs(d["01"] - 28) < 1 and abs(d["19"] - 208) < 1
    # cached: the same answer without the source
    assert directions(LAT, LON, src=tmp_path / "missing", cache_dir=tmp_path / "cache") == d


def test_directions_merge_parallel_numbers(tmp_path):
    """ATL: 08L/26R, 09R/27L and 10/28 are parallel; a flow uses them together. FRA's 18 is one-way."""
    from runway_dirs import directions
    lines = [_feature("08L/26R", {"type": "LineString", "coordinates": _line(LAT, LON, 90.0)}),
             _feature("09R/27L", {"type": "LineString", "coordinates": _line(LAT - 0.01, LON, 90.3)}),
             _feature("10/28", {"type": "LineString", "coordinates": _line(LAT - 0.02, LON, 89.8)}),
             _feature("18", {"type": "LineString", "coordinates": _line(LAT + 0.01, LON, 180.0)})]
    path = tmp_path / "aero.geojsonseq"
    path.write_text("\n".join(lines) + "\n")
    d = directions(LAT, LON, src=path, cache_dir=tmp_path / "cache")
    assert set(d) == {"08+09+10", "26+27+28", "18"}
    assert abs(d["08+09+10"] - 90) < 1 and abs(d["18"] - 180) < 1


def test_directions_missing_source(tmp_path):
    from runway_dirs import directions
    assert directions(LAT, LON, src=tmp_path / "missing", cache_dir=tmp_path / "cache") == {}


def test_reach(aero, tmp_path):
    from runway_dirs import reach_km
    r = reach_km(LAT, LON, src=aero, cache_dir=tmp_path / "cache")
    assert 1.4 < r < 2.5


def test_nearest():
    from runway_dirs import nearest
    d = {"10": 118.0, "28": 298.0, "01": 28.0, "19": 208.0}
    assert nearest(300, d) == "28"
    assert nearest(5, d) == "01"   # wraps past north
    assert nearest(70, d) is None
    assert nearest(float("nan"), d) is None
