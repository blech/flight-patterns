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


# --- movements, episodes, switches -------------------------------------------------------------------------------

DIRS = {"01": 28.0, "10": 118.0, "19": 208.0, "28": 298.0}


def _leg(leg, t0, bearing, kind, km_from=-5.0, km_to=1.0, n=12):
    """Points along a bearing through the airport, descending (arr) or climbing (dep)."""
    rows = []
    for i in range(n):
        f = i / (n - 1)
        km = km_from + (km_to - km_from) * f
        lon, lat = _offset(LAT, LON, bearing, km)
        alt = (1400 - 1300 * f) if kind == "arr" else (100 + 1300 * f)
        rows.append(dict(leg=leg, icao=f"a{leg}", t=t0 + 15 * i, lat=lat, lon=lon, alt=alt, track=bearing))
    return rows


def test_classify():
    from runway_flow import classify
    rows = _leg(1, 0, 298, "arr") + _leg(2, 100, 28, "dep", -1.0, 5.0) + _leg(3, 200, 70, "arr")
    far = _leg(4, 300, 298, "arr")
    for r in far:
        r["lat"] += 0.2  # 22 km north: another airport
    m = classify(pd.DataFrame(rows + far), LAT, LON, 13.0, DIRS, radius_km=6.0)
    got = {(r.leg, r.kind, r.dir) for r in m.itertuples()}
    assert got == {(1, "arr", "28"), (2, "dep", "01")}


def _arrivals(spec, t=0.0):
    """spec: [(direction, minutes, per_hour)] -> times and directions of evenly spaced arrivals."""
    ts, ds = [], []
    for d, minutes, rate in spec:
        n = int(minutes * rate / 60)
        for k in range(n):
            ts.append(t + k * 3600 / rate)
            ds.append(d)
        t += minutes * 60
    return np.array(ts), np.array(ds)


def test_episodes_and_switch():
    from runway_flow import episodes, switches
    t, d = _arrivals([("28", 180, 30), ("mixed", 30, 30), ("19", 180, 30)])
    mixed = d == "mixed"
    d[mixed] = np.where(np.arange(mixed.sum()) % 2 == 0, "28", "19")
    eps = episodes(t, d)
    assert [e["dir"] for e in eps] == ["28", "19"]
    movs = pd.DataFrame(dict(t=t, kind="arr", dir=d))
    sw = switches(movs, eps)
    assert len(sw) == 1
    s = sw[0]
    assert (s["from_dir"], s["to_dir"]) == ("28", "19")
    assert 170 * 60 <= s["change_t0"] <= 195 * 60 and 195 * 60 <= s["change_t1"] <= 215 * 60
    assert s["before_t1"] == s["change_t0"] and s["after_t0"] == s["change_t1"]
    assert s["after_t1"] - s["after_t0"] == 3600  # 30 an hour: an hour holds 20 movements


def test_stray_arrival_is_not_a_switch():
    from runway_flow import episodes, switches
    t, d = _arrivals([("28", 360, 30)])
    d[100] = "19"
    eps = episodes(t, d)
    assert len(switches(pd.DataFrame(dict(t=t, kind="arr", dir=d)), eps)) == 0


def test_windows_stretch_at_low_traffic():
    from runway_flow import episodes, switches
    t, d = _arrivals([("28", 300, 8), ("19", 300, 8)])  # 8 an hour: 20 movements need 2.5 h
    eps = episodes(t, d, min_n=8)
    s = switches(pd.DataFrame(dict(t=t, kind="arr", dir=d)), eps)[0]
    assert 2.4 * 3600 <= s["after_t1"] - s["after_t0"] <= 3 * 3600
    assert s["n_after"] >= 20


def test_windows_stop_at_three_hours():
    from runway_flow import episodes, switches
    t, d = _arrivals([("28", 400, 3), ("19", 400, 3)])
    s = switches(pd.DataFrame(dict(t=t, kind="arr", dir=d)), episodes(t, d, min_n=8))[0]
    assert s["after_t1"] - s["after_t0"] == 3 * 3600


def test_pattern():
    from runway_flow import pattern
    m = pd.DataFrame(dict(t=range(9), kind=["arr"] * 5 + ["dep"] * 4, dir=["28"] * 5 + ["01"] * 3 + ["28"]))
    assert pattern(m, 0, 8) == "arr 28 5 · dep 01 3, 28 1"


def test_player_view():
    from pyproj import Transformer
    from flightgeo import VIEWS
    from runway_flow import player_view
    v = player_view(LAT, LON, "us")
    zoom, x, y = (float(p) for p in v.lstrip("#").split("/"))
    lon, lat = Transformer.from_crs(VIEWS["us"]["proj"], "EPSG:4326", always_xy=True).transform(x * 1000, y * 1000)
    assert abs(lat - LAT) < 0.01 and abs(lon - LON) < 0.01
    assert 20 < zoom <= 64


def test_turn():
    from runway_flow import turn
    assert turn("28", "19", DIRS) == 90
    assert turn("28", "10", DIRS) == 180
    assert turn("01", "28", DIRS) == 90


def test_render_window_colours():
    from runway_report import ARR, DEP, render_window
    rows = _leg(1, 0, 298, "arr", -30, 0, 40) + _leg(2, 0, 118, "dep", 0, 30, 40) + _leg(3, 0, 28, "arr", -30, 30, 40)
    pts = pd.DataFrame(rows)
    kinds = {1: "arr", 2: "dep"}  # leg 3 belongs to another airport: grey
    img = render_window(pts, kinds, LAT, LON, width=480, layers=[], labels=[], title="t", key=True)
    assert img.shape == (270, 480, 3)
    px = img.reshape(-1, 3).astype(int)

    def near(c, tol=40):
        return (np.abs(px - np.array(c)).sum(axis=1) < tol).sum()

    assert near((255, 255, 255)) > 0.8 * len(px)  # white background
    assert near(ARR) > 20 and near(DEP) > 20


def _utc(s):
    from datetime import datetime, timezone
    return datetime.fromisoformat(s).replace(tzinfo=timezone.utc).timestamp()


def test_player_link_uses_region_clock():
    # SFO 06:10 PST is 09:10 Eastern, the us export's clock; the link starts 15 min before
    from runway_flow import player_link, player_view
    url = player_link(_utc("2026-11-13T14:10"), LAT, LON, "us")
    assert url == "https://patterns.husk.org/?data=2026-11-13-us&t=0855" + player_view(LAT, LON, "us")


def test_player_link_before_day_start_is_previous_day():
    # 01:15 Eastern is before the 03:00 day start: it belongs to the 13th's export
    from runway_flow import player_link
    url = player_link(_utc("2026-11-14T06:30"), LAT, LON, "us")
    assert "?data=2026-11-13-us&t=0115#" in url


def test_player_link_europe():
    from runway_flow import player_link
    url = player_link(_utc("2026-11-13T02:00"), 51.47, -0.45, "europe", site="https://x.test/")
    assert url.startswith("https://x.test/?data=2026-11-12-europe&t=0145#")


def test_published_days(tmp_path):
    from runway_report import published_days
    f = tmp_path / "index.json"
    f.write_text(json.dumps({"datasets": ["2026-11-12-us", "2026-11-12-europe"]}))
    assert published_days(f.as_uri()) == {"2026-11-12-us", "2026-11-12-europe"}
    assert published_days((tmp_path / "missing.json").as_uri()) is None


def test_event_entry():
    from types import SimpleNamespace
    from runway_report import event
    sw = SimpleNamespace(airport="SFO", from_dir="28", to_dir="19", tz="America/Los_Angeles",
                         change_t0=_utc("2026-11-13T14:10"), change_t1=_utc("2026-11-13T14:40"), gap_s=600,
                         turn_deg=90, before="arr 28 12", after="arr 19 9",
                         before_t0=_utc("2026-11-13T13:10"), before_t1=_utc("2026-11-13T14:10"),
                         after_t0=_utc("2026-11-13T14:40"), after_t1=_utc("2026-11-13T15:40"),
                         lat=LAT, lon=LON, region="us")
    e = event(sw, "b.png", "a.png", {"2026-11-13-us"})
    assert e["id"] == "2026-11-13T06:10"
    assert (e["from"], e["to"]) == ("28", "19")
    assert e["stills"] == ["stills/b.png", "stills/a.png"]
    assert "?data=2026-11-13-us&t=0855#" in e["url"] and e["published"] is True
    assert "30 min" in e["changeover"]
    assert e["player_at"] == "08:55 EST (05:55 PST)"  # the player's clock, and the airport's
    assert event(sw, "b.png", "a.png", {"2026-11-14-us"})["published"] is False
    assert event(sw, "b.png", "a.png", None)["published"] is None  # unknown: not greyed


def test_page_data_cannot_close_its_script():
    import pages
    page = pages.render("runway.html.j2", regions=[dict(region="us", label="US", airports=[
        dict(code="XXX", name="</script><b>bold", events=[])])])
    assert "</script><b>" not in page and page.count("</script>") == 2
