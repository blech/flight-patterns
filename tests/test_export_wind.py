import gzip
import json

import numpy as np
import pandas as pd
import pytest

import export_wind as ew

T0 = 1796716800.0  # 2026-12-08 08:00 UTC, 03:00 EST


def test_runs_join_consecutive_dates():
    assert ew.runs(["2026-12-09", "2026-12-08", "2026-12-11", "2026-12-08"]) == [
        ("2026-12-08", "2026-12-09"), ("2026-12-11", "2026-12-11")]
    assert ew.runs([]) == []


def test_utc_dates_and_span():
    meta = {"start": T0, "end": T0 + 86400}
    t0, t1 = ew.span(meta)
    assert (t0, t1) == (T0, T0 + 86400)
    assert ew.utc_dates(t0, t1) == ["2026-12-08", "2026-12-09"]
    # a partial day's span is its whole day
    assert ew.span({"start": T0, "end": T0 + 3600 * 16 + 5, "full_end": T0 + 86400})[1] == T0 + 86400


def test_grid_on_step_multiples():
    lats, lons = ew.grid((-127.0, 22.0, -64.0, 51.0), 1.5, 4.0)
    assert lons[0] <= -131 and lons[-1] >= -60 and lats[0] <= 18 and lats[-1] >= 55
    assert np.allclose(np.diff(lons), 1.5) and np.allclose(lons / 1.5, np.round(lons / 1.5))


def test_bilinear_midpoints_and_clipping():
    a = np.array([[0.0, 2.0], [4.0, 6.0]])
    assert ew.bilinear(a, np.array(0.5), np.array(0.5)) == pytest.approx(3.0)
    assert ew.bilinear(a, np.array(-3.0), np.array(9.0)) == pytest.approx(2.0)


def lat_lon_cube(u_kt, v_kt, hours=2):
    lats, lons = ew.grid((-127.0, 22.0, -64.0, 51.0), 1.5, 4.0)
    u = np.full((hours, len(lats), len(lons)), float(u_kt))
    v = np.full_like(u, float(v_kt))
    return u, v, lats, lons


BOX = [-3216460.0, -108465.0, 3316330.0, 3489997.0]  # the US view's extent in EPSG:5070


def test_resample_turns_east_into_the_projection():
    u, v, lats, lons = lat_lon_cube(100, 0)
    wx, wy = ew.resample(u, v, lats, lons, "EPSG:5070", BOX, pad=4.0, cell=200_000)
    ny, nx = wx.shape[1:]
    # full strength inside, speed kept by the rotation
    assert np.hypot(wx, wy)[0, ny // 2, nx // 2] == pytest.approx(100, abs=0.5)
    # east is +x on the central meridian (96°W); the parallels are arcs that sag in the middle (the 49th parallel
    # rises towards Seattle), so in the west east points a little down the map, in the east a little up
    assert wx[0, ny // 2, nx // 2] == pytest.approx(100, abs=3)
    assert wy[0, ny // 2, 1] < -10 and wy[0, ny // 2, -2] > 10


def test_resample_fades_at_the_edge_of_the_data():
    u, v, lats, lons = lat_lon_cube(100, 0)
    big = [-6e6, -2e6, 6e6, 5e6]  # wider than the fetched grid
    wx, wy = ew.resample(u, v, lats, lons, "EPSG:5070", big, pad=4.0, cell=250_000)
    speed = np.hypot(wx, wy)[0]
    assert speed[0, 0] == pytest.approx(0) and speed.max() == pytest.approx(100, abs=0.5)


def test_cube_places_rows_and_skips_others():
    lats, lons = np.array([30.0, 31.5]), np.array([-100.5, -99.0])
    hours = np.array([T0, T0 + 3600])
    df = pd.DataFrame(dict(t=[T0, T0 + 3600, T0 + 7200], lat=[31.5, 30.0, 30.0], lon=[-99.0, -100.5, -100.5],
                           u=[50.0, 20.0, 99.0], v=[-5.0, np.nan, 99.0]))
    u, v = ew.cube(df, lats, lons, hours)
    assert u[0, 1, 1] == 50 and v[0, 1, 1] == -5 and u[1, 0, 0] == 20 and v[1, 0, 0] == 0
    assert u.sum() == 70  # the hour outside the span is left out


def test_export_writes_file_and_meta(tmp_path, monkeypatch):
    folder = tmp_path / "2026-12-08-us"
    folder.mkdir()
    meta = {"view": "us", "proj": "EPSG:5070", "start": T0, "end": T0 + 86400, "quant": BOX, "chunks": []}
    (folder / "meta.json").write_text(json.dumps(meta))
    (folder / "wind-old.bin.gz").write_bytes(b"old")

    def fake_grid(dates, lats, lons, step, cache, log=print):
        assert dates == ["2026-12-08", "2026-12-09"]
        t = np.arange(T0, T0 + 86401, 3600)
        la, lo, tt = np.meshgrid(lats, lons, t, indexing="ij")
        return pd.DataFrame(dict(t=tt.ravel(), lat=la.ravel(), lon=lo.ravel(), u=127.0, v=0.0))

    monkeypatch.setattr(ew, "load_grid", fake_grid)
    w = ew.export(folder, 1.5, 4.0, None, log=lambda m: None)
    m = json.loads((folder / "meta.json").read_text())
    assert m["wind"] == w and w["hours"] == 25 and w["t0"] == T0 and w["box"] == BOX
    assert not (folder / "wind-old.bin.gz").exists()
    q = np.frombuffer(gzip.decompress((folder / w["file"]).read_bytes()), dtype=np.int8)
    q = q.reshape(w["hours"], w["ny"], w["nx"], 2)
    mid = q[0, w["ny"] // 2, w["nx"] // 2].astype(float) / 127 * w["scale"]
    assert np.hypot(*mid) == pytest.approx(127, abs=3)
