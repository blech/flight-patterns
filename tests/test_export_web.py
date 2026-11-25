import gzip
import json

import numpy as np
import pandas as pd

from fixtures import straight, write_parquet

from export_web import chunks, counter, main, simplify, split_outside


def test_simplify_straight_line_keeps_ends():
    x = np.linspace(0, 100_000, 200)
    y = np.zeros(200)
    keep = simplify(x, y, np.zeros(200, int), 250)
    assert np.flatnonzero(keep).tolist() == [0, 199]


def test_simplify_keeps_corner_and_leg_breaks():
    # an L (corner at index 50), then a second straight leg
    x = np.r_[np.linspace(0, 50_000, 51), np.full(50, 50_000.0), np.linspace(0, 10_000, 20)]
    y = np.r_[np.zeros(51), np.linspace(1000, 50_000, 50), np.full(20, 90_000.0)]
    leg = np.r_[np.zeros(101, int), np.ones(20, int)]
    keep = np.flatnonzero(simplify(x, y, leg, 250))
    assert keep.tolist() == [0, 50, 100, 101, 120]


def test_simplify_circle_within_tolerance():
    a = np.linspace(0, 2 * np.pi, 400)
    x, y = 8000 * np.cos(a), 8000 * np.sin(a)
    keep = simplify(x, y, np.zeros(400, int), 100)
    k = np.flatnonzero(keep)
    assert 10 < len(k) < 100
    # every dropped point lies within tolerance of the polyline through the kept ones
    for i in range(400):
        j = np.searchsorted(k, i, side="right") - 1
        if i in k:
            continue
        a_, b_ = k[j], k[j + 1]
        p, q, r = np.array([x[a_], y[a_]]), np.array([x[b_], y[b_]]), np.array([x[i], y[i]])
        u = np.clip(np.dot(r - p, q - p) / np.dot(q - p, q - p), 0, 1)
        assert np.linalg.norm(r - (p + u * (q - p))) <= 100


def test_split_outside_starts_new_leg():
    x = np.array([0.0, 1, 9, 2, 3])
    keep, leg = split_outside(x, np.zeros(5), np.zeros(5, int), (0, -1, 5, 1))
    assert keep.tolist() == [True, True, False, True, True]
    assert leg[keep].tolist() == [1, 1, 2, 2]


def test_chunks_copy_boundary_vertex():
    t = np.array([0.0, 1000, 3500, 3700, 5000, 100, 200])
    leg = np.array([1, 1, 1, 1, 1, 2, 2])
    z = np.zeros(7, int)
    parts = chunks(t, np.arange(7), z, z, leg, np.array([5, 5, 5, 5, 5, 6, 6]), 0.0, 3600)
    assert [p["index"] for p in parts] == [0, 1]
    c0, c1 = parts
    assert (c0["legs"], c0["vertices"]) == (2, 5)
    assert (c1["legs"], c1["vertices"]) == (1, 3)  # vertex at 3500 copied in front of 3700 and 5000
    body = c1["body"]
    L, N = 1, 3
    ls = np.frombuffer(body, "<u4", L)
    fl = np.frombuffer(body, "<i4", L, 4 * L)
    xs = np.frombuffer(body, "<u2", N, 8 * L)
    ts = np.frombuffer(body, "<i2", N, 8 * L + 4 * N)
    assert ls.tolist() == [0] and fl.tolist() == [5]
    assert xs.tolist() == [2, 3, 4] and ts.tolist() == [-100, 100, 1400]


def test_counter_counts_last_90s():
    icao = np.array(["a", "a", "b", "c"])
    t = np.array([10.0, 70, 40, 200])
    c = counter(icao, t, 0.0, 300.0)
    # tick k*30 counts aircraft reporting in [k*30-90, k*30)
    assert c[:9] == [0, 1, 2, 2, 2, 1, 0, 1, 1]


def test_export_end_to_end(tmp_path):
    t0 = 1794528000.0 + 3600  # 2026-11-13 01:00 UTC
    rows = straight(t0, 40.64, -73.78, 41.98, -87.90, 120, step_s=10, leg_id=7, icao="a00001", callsign="JBU1")
    src = write_parquet(tmp_path / "2026-11-13-us", rows)
    flights = pd.DataFrame(dict(flight_id=[1], origin=["JFK"], dest=["ORD"], airline=["JBU"], type=["A320"],
                                callsign=["JBU1"]))
    flights.to_parquet(tmp_path / "f.parquet")
    pd.DataFrame(dict(source=["2026-11-13-us"], leg_id=[7], flight_id=[1])).to_parquet(tmp_path / "f_legs.parquet")
    out = tmp_path / "web"
    main([str(src), "-o", str(out), "--start", "2026-11-13T00:00", "--end", "2026-11-13T06:00",
          "--flights", str(tmp_path / "f.parquet")])
    meta = json.loads((out / "meta.json").read_text())
    assert [c["file"] for c in meta["chunks"]] == ["chunk-01.bin.gz", "chunk-02.bin.gz", "chunk-03.bin.gz"]
    # a straight line in lat/lon is gently curved in Albers: thinned to a handful of vertices
    assert sum(c["vertices"] for c in meta["chunks"]) < 40
    body = gzip.decompress((out / "chunk-01.bin.gz").read_bytes())
    assert np.frombuffer(body, "<i4", 1, 4).tolist() == [0]
    fl = json.loads((out / "flights.json").read_text())
    assert fl["dicts"]["airports"] == ["JFK", "ORD"] and fl["columns"]["airline"] == [0]
    assert max(meta["counter"]["counts"]) == 1


class _Identity:
    def transform(self, x, y):
        return np.asarray(x, float), np.asarray(y, float)


def test_basemap_lines_cut_at_box_and_drop_lone_vertices():
    from export_web import _lines
    lines = [[(0, 0), (50, 0), (100, 0), (200, 0), (300, 0)],   # leaves the box after x=100
             [(10, 10), (10, 500)]]                             # only one vertex inside: nothing to draw
    out = _lines(lines, _Identity(), (-1, -1, 150, 150), tol=1.0)
    assert out == {"starts": [0], "xy": [0, 0, 100, 0]}


def test_basemap_airports_rank_by_passengers_or_freight():
    import pytest
    from airports import T100_DB
    from export_web import basemap_airports
    from flightgeo import VIEWS
    if not T100_DB.exists():
        pytest.skip("needs ../t100")
    ranked = {c: r for c, _, _, r in basemap_airports(VIEWS["us"], 10)}
    assert ranked["ATL"] == 0 and ranked["MEM"] == 0  # busiest by passengers and by freight
    assert "SDF" in ranked and max(ranked.values()) < 10
