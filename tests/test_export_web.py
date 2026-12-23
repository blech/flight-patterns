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
    assert [c["file"][:8] for c in meta["chunks"]] == ["chunk-01", "chunk-02", "chunk-03"]
    # a straight line in lat/lon is gently curved in Albers: thinned to a handful of vertices
    assert sum(c["vertices"] for c in meta["chunks"]) < 40
    body = gzip.decompress((out / meta["chunks"][0]["file"]).read_bytes())
    assert np.frombuffer(body, "<i4", 1, 4).tolist() == [0]
    fl = json.loads((out / meta["flights"]).read_text())
    assert fl["dicts"]["airports"] == ["JFK", "ORD"] and fl["columns"]["airline"] == [0]
    assert max(meta["counter"]["counts"]) == 1
    assert "partial" not in meta and "full_end" not in meta


DAY_13 = 1794528000.0  # 2026-11-13 00:00 UTC


def _one_flight(tmp_path, t0, n, step_s, dest="ORD"):
    rows = straight(t0, 40.64, -73.78, 41.98, -87.90, n, step_s=step_s, leg_id=7, icao="a00001", callsign="JBU1")
    src = write_parquet(tmp_path / "2026-11-13-us", rows)
    flights = pd.DataFrame(dict(flight_id=[1], origin=["JFK"], dest=[dest], airline=["JBU"], type=["A320"],
                                callsign=["JBU1"], icao=["a00001"]))
    flights.to_parquet(tmp_path / "f.parquet")
    pd.DataFrame(dict(source=["2026-11-13-us"], leg_id=[7], flight_id=[1])).to_parquet(tmp_path / "f_legs.parquet")
    return src


def test_partial_end_is_the_utc_midnight_after_the_start():
    from zoneinfo import ZoneInfo
    from export_web import partial_end
    from flightgeo import local_day_window
    s, e = local_day_window("2026-12-08", "03:00", ZoneInfo("America/New_York"))   # 08:00Z to 08:00Z
    assert partial_end(s, e) - s == 16 * 3600
    s, e = local_day_window("2026-12-08", "03:00", ZoneInfo("Europe/London"))      # 03:00Z to 03:00Z
    assert partial_end(s, e) - s == 21 * 3600
    assert partial_end(DAY_13, DAY_13 + 3600) == DAY_13 + 3600                       # never past the day's end


def test_export_partial_day(tmp_path):
    # 2026-11-13 09:00Z to 2026-11-14 02:00Z; the US local day runs 08:00Z to 08:00Z, partial stops at 00:00Z
    src = _one_flight(tmp_path, DAY_13 + 9 * 3600, 103, 600)
    out = tmp_path / "web" / "2026-11-13-us"
    main([str(src), "-o", str(out), "--day", "2026-11-13", "--partial", "--flights", str(tmp_path / "f.parquet"),
          "--no-basemap"])
    meta = json.loads((out / "meta.json").read_text())
    assert meta["partial"] is True
    assert meta["start"] == DAY_13 + 8 * 3600 and meta["end"] == DAY_13 + 86400
    assert meta["full_end"] == meta["start"] + 86400
    assert meta["chunks"] and all(c["t0"] < meta["end"] for c in meta["chunks"])
    index = json.loads((tmp_path / "web" / "index.json").read_text())
    assert index == {"datasets": ["2026-11-13-us"], "partial": ["2026-11-13-us"]}


def test_export_names_files_by_content(tmp_path):
    import re
    src = _one_flight(tmp_path, DAY_13 + 3600, 120, 10)
    metas = []
    for k in (1, 2):
        out = tmp_path / f"web{k}" / "2026-11-13-us"
        main([str(src), "-o", str(out), "--start", "2026-11-13T00:00", "--end", "2026-11-13T06:00",
              "--flights", str(tmp_path / "f.parquet"), "--no-basemap"])
        metas.append(json.loads((out / "meta.json").read_text()))
    files = [c["file"] for c in metas[0]["chunks"]]
    assert all(re.fullmatch(r"chunk-0[123]-[0-9a-f]{10}\.bin\.gz", f) for f in files)
    assert re.fullmatch(r"flights-[0-9a-f]{10}\.json", metas[0]["flights"])
    assert files == [c["file"] for c in metas[1]["chunks"]] and metas[0]["flights"] == metas[1]["flights"]


def test_reexport_removes_the_old_files(tmp_path):
    src = _one_flight(tmp_path, DAY_13 + 3600, 120, 10)
    out = tmp_path / "web" / "2026-11-13-us"
    (out).mkdir(parents=True)
    for old in ("chunk-00.bin.gz", "chunk-05-0123456789.bin.gz", "flights.json", "flights-0123456789.json",
                "ends-0123456789.bin.gz"):
        (out / old).write_text("old")
    main([str(src), "-o", str(out), "--start", "2026-11-13T00:00", "--end", "2026-11-13T06:00",
          "--flights", str(tmp_path / "f.parquet"), "--no-basemap"])
    meta = json.loads((out / "meta.json").read_text())
    assert sorted(p.name for p in out.iterdir()) == sorted([c["file"] for c in meta["chunks"]] + [meta["flights"], "meta.json"])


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


def test_grid_points_tag_the_coarsest_step_and_cut_to_the_box():
    from export_web import grid_points
    g = np.array(grid_points((-10.5, 39.5, 1.5, 45.5), _Identity(), (-10, 40, 0, 45))).reshape(-1, 5)
    assert (g[:, 3] == 0).all() and (g[:, 4] == 900).all()  # unprojected: east is +x, north is +y
    pts = {(x, y): k for x, y, k, _, _ in g}
    assert len(pts) == 11 * 6                     # -10..0 by 40..45, whole degrees, the box's edges included
    assert pts[(-10, 40)] == 10 and pts[(0, 40)] == 10
    assert pts[(-5, 45)] == 5 and pts[(-5, 40)] == 5
    assert pts[(-3, 42)] == 1 and pts[(-10, 41)] == 1


def test_grid_crosses_follow_the_meridians_of_a_conic_projection():
    import pytest
    pyproj = pytest.importorskip("pyproj")
    from export_web import grid_points
    t = pyproj.Transformer.from_crs("EPSG:4326", "EPSG:5070", always_xy=True)
    g = np.array(grid_points((-121, 39.5, -74, 40.5), t, (-1e8, -1e8, 1e8, 1e8))).reshape(-1, 5)
    at = {lon: g[k, 3:] for k, lon in enumerate(range(-121, -73))}   # one row of latitude 40
    assert len(g) == 48 and abs(at[-96][1] - 900) < 5     # the central meridian is straight up
    assert at[-120][1] < 850 and at[-75][1] > 950          # west of it north leans right, east of it left
    for east, north in at.values():
        assert abs((north - east) % 3600 - 900) < 5     # Albers keeps the graticule square


def test_reexport_that_dies_leaves_no_meta(tmp_path, monkeypatch):
    # the old meta.json names files the re-export deletes first: it must go before them, so a half-done folder is
    # not taken for a finished export (update_web.py and deploy_web.py go by meta.json)
    import pytest
    import export_web
    src = _one_flight(tmp_path, DAY_13 + 3600, 120, 10)
    out = tmp_path / "web" / "2026-11-13-us"
    args = [str(src), "-o", str(out), "--start", "2026-11-13T00:00", "--end", "2026-11-13T06:00",
            "--flights", str(tmp_path / "f.parquet"), "--no-basemap"]
    main(args)

    def boom(*a, **k):
        raise RuntimeError("out of memory")
    monkeypatch.setattr(export_web, "chunks", boom)
    with pytest.raises(RuntimeError):
        main(args)
    assert not (out / "meta.json").exists()


def _export(tmp_path, src, name, *extra, flights=True):
    """One six-hour export from DAY_13; its (folder, meta, flights json)."""
    out = tmp_path / name / "2026-11-13-us"
    main([str(src), "-o", str(out), "--start", "2026-11-13T00:00", "--end", "2026-11-13T06:00", "--no-basemap",
          *(["--flights", str(tmp_path / "f.parquet")] if flights else []), *map(str, extra)])
    meta = json.loads((out / "meta.json").read_text())
    return out, meta, json.loads((out / meta["flights"]).read_text()) if flights else None


def _links(tmp_path, **kw):
    row = dict(region="us", flight_id=1, origin="JFK", origin_region=None, origin_t=float("nan"),
               dest="LHR", dest_region="europe", dest_t=DAY_13 + 30000.4) | kw
    decoy = dict(region="europe", flight_id=1, origin="CDG", origin_region="neasia", origin_t=DAY_13,
                 dest="CDG", dest_region="neasia", dest_t=DAY_13)  # the same flight_id in another region's table
    pd.DataFrame([decoy, row]).to_parquet(tmp_path / "links.parquet")
    return tmp_path / "links.parquet"


def test_export_links(tmp_path):
    src = _one_flight(tmp_path, DAY_13 + 3600, 120, 10, dest=None)
    _, meta, fl = _export(tmp_path, src, "web", "--links", _links(tmp_path), "--linked-to", "2026-11-14")
    assert fl["dicts"]["airports"] == ["JFK", "LHR"] and fl["columns"]["dest"] == [1]
    assert fl["columns"]["icao"] == ["a00001"]
    assert fl["links"] == {"regions": ["europe"], "origin": [], "dest": [[0, 0, 1794558000]]}
    assert meta["linked_to"] == "2026-11-14"


def test_links_name_a_start_in_another_region(tmp_path):
    src = _one_flight(tmp_path, DAY_13 + 3600, 120, 10)
    links = _links(tmp_path, origin="NRT", origin_region="neasia", origin_t=DAY_13 - 20000.0, dest="ORD",
                   dest_region=None, dest_t=float("nan"))
    _, _, fl = _export(tmp_path, src, "web", "--links", links)
    assert fl["links"] == {"regions": ["neasia"], "origin": [[0, 0, 1794508000]], "dest": []}


def test_links_never_replace_a_known_airport(tmp_path):
    src = _one_flight(tmp_path, DAY_13 + 3600, 120, 10)
    _, _, fl = _export(tmp_path, src, "web", "--links", _links(tmp_path))
    assert fl["dicts"]["airports"] == ["JFK", "ORD"]


def test_links_leave_the_chunks_alone(tmp_path):
    src = _one_flight(tmp_path, DAY_13 + 3600, 120, 10, dest=None)
    _, plain, fl = _export(tmp_path, src, "plain")
    _, linked, _ = _export(tmp_path, src, "linked", "--links", _links(tmp_path), "--linked-to", "2026-11-14")
    assert plain["chunks"] == linked["chunks"]
    assert "links" not in fl and "linked_to" not in plain


START = DAY_13 + 6 * 3600  # the window of the path-ends tests: 06:00 to 12:00 UTC
END = START + 6 * 3600
JFK, ORD, SEA = (40.64, -73.78), (41.98, -87.90), (47.45, -122.31)


def _ends_export(tmp_path, folders, *extra, name="web"):
    """Export START..END. folders: {name: [(leg_id, t0, minutes, from, to), ...]}, all one flight; those not called
    "before" are the day's own. (folder, meta, decoded ends or None)"""
    legs, paths = [], {}
    for source, parts in folders.items():
        rows = []
        for leg_id, t0, minutes, frm, to in parts:
            rows += straight(t0, *frm, *to, minutes, step_s=10, leg_id=leg_id, icao="a00001", callsign="JBU1")
            legs.append(dict(source=source, leg_id=leg_id, flight_id=1, t0=t0, t1=t0 + minutes * 60))
        paths[source] = write_parquet(tmp_path / source, rows)
    pd.DataFrame(dict(flight_id=[1], origin=["JFK"], dest=["SEA"], airline=["JBU"], type=["A320"], callsign=["JBU1"],
                      icao=["a00001"])).to_parquet(tmp_path / "f.parquet")
    pd.DataFrame(legs).to_parquet(tmp_path / "f_legs.parquet")
    out = tmp_path / name / "d-us"
    main([*(str(p) for s, p in paths.items() if s != "before"), "-o", str(out), "--start", "2026-11-13T06:00",
          "--end", "2026-11-13T12:00", "--no-basemap", "--flights", str(tmp_path / "f.parquet"), *map(str, extra)])
    meta = json.loads((out / "meta.json").read_text())
    return out, meta, _runs(out / meta["ends"]["file"], meta["ends"], "<i4") if "ends" in meta else None


def _runs(path, info, t_type):
    """[(flight row, [(t, x, y, alt), ...]), ...] of a chunk or ends file."""
    body = gzip.decompress(path.read_bytes())
    R, N = info.get("runs", info.get("legs")), info["vertices"]
    at, cols = 0, []
    for dtype, n in (("<u4", R), ("<i4", R), ("<u2", N), ("<u2", N), (t_type, N), ("u1", N)):
        cols.append(np.frombuffer(body, dtype, n, at))
        at += n * np.dtype(dtype).itemsize
    assert at == len(body)
    starts, flight, x, y, t, alt = cols
    ends = [*starts[1:].tolist(), N]
    return [(int(f), [tuple(map(int, v)) for v in zip(t[a:b], x[a:b], y[a:b], alt[a:b])])
            for f, a, b in zip(flight, starts, ends)]


def _day_vertices(out, meta):
    """The day's own vertices as (t from its start, x, y, alt), in time order."""
    return sorted({(int(c["t0"] - meta["start"]) + t, *rest) for c in meta["chunks"]
                   for _, run in _runs(out / c["file"], c, "<i2") for t, *rest in run})


def test_ends_hold_both_sides(tmp_path):
    out, meta, ends = _ends_export(tmp_path, {"day": [(7, START - 7200, 600, JFK, SEA)]})
    assert meta["ends"]["runs"] == 2 and meta["ends"]["bytes"] == (out / meta["ends"]["file"]).stat().st_size
    (f0, early), (f1, late) = ends
    day = _day_vertices(out, meta)
    assert (f0, f1) == (0, 0)
    assert early[0][0] == -7200 and early[-1] == day[0]  # joins the day at its own first vertex
    assert late[0] == day[-1] and late[-1][0] == 8 * 3600


def test_ends_gap_at_the_boundary(tmp_path):
    out, meta, ends = _ends_export(tmp_path, {"day": [(7, START - 7200, 90, JFK, ORD),          # lost 30 min before
                                                      (8, START + 1800, 60, ORD, SEA)]})
    ((_, run),) = ends
    assert run[-1][0] == -1800 and run[-1] not in _day_vertices(out, meta)


def test_no_ends_inside_the_day(tmp_path):
    out, meta, ends = _ends_export(tmp_path, {"day": [(7, START + 600, 120, JFK, ORD)]})
    assert ends is None and "ends" not in meta and not list(out.glob("ends-*"))


def test_before_folder_only_feeds_ends(tmp_path):
    # the first leg is in the UTC day before, which the converter cut at midnight
    folders = {"before": [(7, START - 7200, 100, JFK, ORD)], "day": [(7, START - 600, 120, ORD, SEA)]}
    _, plain, one = _ends_export(tmp_path, folders, name="plain")
    _, meta, two = _ends_export(tmp_path, folders, "--before", tmp_path / "before")
    assert len(one) == 1 and [r[0][0] for _, r in two] == [-7200, -600]
    assert meta["chunks"] == plain["chunks"] and meta["counter"] == plain["counter"]
    assert meta["sources"] == plain["sources"] == ["day"]


def test_ends_beyond_int16(tmp_path):
    _, _, ends = _ends_export(tmp_path, {"day": [(7, START - 36000, 660, JFK, SEA)]})
    assert ends[0][1][0][0] == -36000


def test_export_continuations(tmp_path):
    src = _one_flight(tmp_path, DAY_13 + 3600, 120, 10, dest="FAT")
    f = pd.read_parquet(tmp_path / "f.parquet")
    onward = dict(flight_id=2, origin="FAT", dest="SFO", airline="JBU", type="A320", callsign="JBU1", icao="a00001",
                  t0=DAY_13 + 30000.7, t1=DAY_13 + 33600.0)
    before = dict(onward, flight_id=3, origin="BOS", dest="JFK", t0=DAY_13 - 9000.0, t1=DAY_13 - 5000.2)
    f = pd.concat([f.assign(t0=DAY_13 + 3600.0, t1=DAY_13 + 4800.0), pd.DataFrame([onward, before])],
                  ignore_index=True)
    f["next_flight"] = pd.array([2, pd.NA, 1], dtype="Int64")
    f["prev_flight"] = pd.array([3, 1, pd.NA], dtype="Int64")
    f.to_parquet(tmp_path / "f.parquet")
    _, _, fl = _export(tmp_path, src, "web")
    assert fl["columns"]["callsign"] == ["JBU1"]                      # only the flight drawn is a row
    assert fl["continues"] == {"next": [[0, "SFO", int(DAY_13 + 30000)]], "prev": [[0, "BOS", int(DAY_13 - 5000.2)]]}


def test_export_without_continuations(tmp_path):
    src = _one_flight(tmp_path, DAY_13 + 3600, 120, 10)
    _, _, fl = _export(tmp_path, src, "web")
    assert "continues" not in fl


def _div_inputs():
    # flights in the export: 10 diverted SFO->FAT... (row 0), its onward FAT->SFO (row 1), and an unrelated flight (row 2)
    flights = pd.DataFrame(dict(flight_id=[10, 11, 12], icao=["a1", "a1", "b2"], callsign=["UAL1", "UAL1", "DAL2"],
                                t0=[1000.0, 9000.0, 500.0], t1=[7200.0, 11000.0, 4000.0],
                                next_flight=[11, pd.NA, pd.NA]))
    csv = pd.DataFrame(dict(day=["2026-11-18", "2026-11-17"], level=["likely", "possible"],
                            reason=["diverted", "one-off"], callsign=["UAL1", "DAL2"], icao=["a1", "b2"],
                            origin=["ORD", "ATL"], expected=["SFO", "LAX"], dest=["FAT", "SAN"],
                            t0=["1970-01-01T00:16Z", "1970-01-01T00:08Z"], t1=["1970-01-01T02:00Z", "x"],
                            holds=[2, 0]))
    # points: fid per point, x, y, t
    fid = np.array([10, 10, 10, 11, 11, 12], dtype=float)
    x = np.array([0.0, 500_000, 600_000, 600_000, 700_000, 9e6])
    y = np.array([0.0, 100_000, 120_000, 120_000, 130_000, 9e6])
    t = np.array([1000.0, 5000, 7000, 9100, 10900, 600])
    return csv, flights, fid, x, y, t


def test_diversions_match_rows_and_onward_flights():
    from export_web import diversions_table
    csv, flights, fid, x, y, t = _div_inputs()
    out = diversions_table(csv, flights, fid, x, y, t, day="2026-11-18")
    assert out["flights"] == [dict(row=0, level="likely", reason="diverted", origin="ORD", expected="SFO", dest="FAT",
                                   landed=7200, next=1, holds=2, entered=5000,
                                   onward_left=9000, onward_landed=11000)]
    c = out["clusters"]["SFO"]
    assert c["likely"] == 1 and c["possible"] == 0
    # the last hour before landing (t 5000 and 7000, not 1000) and the onward flight: x 500-700 km, padded, and at
    # least MIN_BOX_M wide
    x0, y0, x1, y1 = c["box"]
    assert x0 < 500_000 and x1 > 700_000 and x1 - x0 >= 250_000 and y0 < 100_000 and y1 > 130_000
    assert c["start"] == 7200 - 3600


def test_diversion_from_an_unseen_origin_is_written_as_a_question_mark():
    from export_web import diversions_table
    csv, flights, fid, x, y, t = _div_inputs()
    csv["origin"] = [np.nan, "ATL"]
    out = diversions_table(csv, flights, fid, x, y, t, day="2026-11-18")
    assert out["flights"][0]["origin"] == "?"
    json.dumps(out, allow_nan=False)


def test_diversions_say_when_each_entered_the_box_and_its_onward_flight_landed():
    from export_web import diversions_table
    csv, flights, fid, x, y, t = _div_inputs()
    f = diversions_table(csv, flights, fid, x, y, t, day="2026-11-18")["flights"][0]
    assert f["entered"] == 5000  # its first position inside the box (the one at t 1000 is outside)
    assert f["onward_landed"] == 11000


def test_diversion_origin_unseen_in_the_region_comes_from_the_linked_flights_table():
    from export_web import diversions_table
    csv, flights, fid, x, y, t = _div_inputs()
    csv["origin"] = [np.nan, "ATL"]
    flights = flights.assign(origin=["LHR", None, "ATL"])  # as apply_links fills it in from another region
    assert diversions_table(csv, flights, fid, x, y, t, day="2026-11-18")["flights"][0]["origin"] == "LHR"


def test_diversions_without_a_day_take_every_matched_flight():
    from export_web import diversions_table
    csv, flights, fid, x, y, t = _div_inputs()
    out = diversions_table(csv, flights, fid, x, y, t)
    assert [f["row"] for f in out["flights"]] == [2, 0]  # in order of landing
    assert out["flights"][0]["next"] == -1


def test_diversion_box_leaves_out_flights_far_from_the_airport():
    from export_web import diversions_table
    csv, flights, fid, x, y, t = _div_inputs()
    # a second flight bound for SFO turned back to its origin 3,000 km away
    flights = pd.concat([flights, pd.DataFrame(dict(flight_id=[13], icao=["c3"], callsign=["UAL3"], t0=[200.0],
                                                    t1=[7000.0], next_flight=[pd.NA]))], ignore_index=True)
    csv = pd.concat([csv, pd.DataFrame(dict(day=["2026-11-18"], level=["likely"], reason=["returned"],
                                            callsign=["UAL3"], icao=["c3"], origin=["EWR"], expected=["SFO"],
                                            dest=["EWR"], t0=["1970-01-01T00:03Z"], t1=["x"], holds=[0]))])
    fid, x, y, t = np.r_[fid, 13, 13], np.r_[x, 3.5e6, 3.6e6], np.r_[y, 0, 0], np.r_[t, 6000, 7000]
    out = diversions_table(csv, flights, fid, x, y, t, day="2026-11-18")
    assert len(out["flights"]) == 2
    x0, _, x1, _ = out["clusters"]["SFO"]["box"]
    assert x1 < 1_000_000


def test_a_whole_day_writes_its_history_file_and_a_partial_day_does_not(tmp_path):
    import history
    src = _one_flight(tmp_path, DAY_13 + 9 * 3600, 103, 600)
    f = pd.read_parquet(tmp_path / "f.parquet").assign(category="A3", region="us", t0=DAY_13 + 9 * 3600)
    f.to_parquet(tmp_path / "f.parquet")
    web = tmp_path / "web"
    main([str(src), "-o", str(web / "2026-11-13-us"), "--day", "2026-11-13", "--partial",
          "--flights", str(tmp_path / "f.parquet"), "--no-basemap"])
    assert not list(web.glob("history-*"))
    main([str(src), "-o", str(web / "2026-11-13-us"), "--day", "2026-11-13", "--flights", str(tmp_path / "f.parquet"),
          "--no-basemap"])
    c = history.read([web / "history-us-2026-11-13.csv.gz"])
    assert c[["callsign", "origin", "dest", "airliner", "n"]].values.tolist() == [["JBU1", "JFK", "ORD", 1, 1]]


def test_a_diversion_without_next_flight_finds_its_onward_flight_from_the_csv():
    # flights.py links only scheduled operators' stops; diversions.py found the flight on itself (onward_min)
    from export_web import diversions_table
    csv, flights, fid, x, y, t = _div_inputs()
    flights["next_flight"] = pd.array([pd.NA] * 3, dtype="Int64")
    csv["onward_min"] = pd.array([30, pd.NA], dtype="Int64")  # 7200 + 1800 = 9000, row 1's start
    f = diversions_table(csv, flights, fid, x, y, t, day="2026-11-18")["flights"][0]
    assert (f["next"], f["onward_left"], f["onward_landed"]) == (1, 9000, 11000)
    csv["onward_min"] = pd.array([60, pd.NA], dtype="Int64")  # nothing of this aircraft's starts then
    f = diversions_table(csv, flights, fid, x, y, t, day="2026-11-18")["flights"][0]
    assert (f["next"], f["onward_left"], f["onward_landed"]) == (-1, None, None)


def test_basemap_has_no_state_lines(tmp_path, monkeypatch):
    # Without national borders beside them, state lines ran on past the US (Washington's into Canada)
    import export_web
    called = []
    monkeypatch.setattr(export_web.basemap, "state_lines", lambda *a, **k: called.append(1) or [[(-120.0, 45.0), (-110.0, 45.0)]])
    monkeypatch.setattr(export_web.basemap, "runways", lambda *a, **k: [])
    monkeypatch.setattr(export_web, "basemap_airports", lambda view, n: [])
    monkeypatch.setattr(export_web, "grid_points", lambda *a, **k: [])
    from pyproj import Transformer
    import flightgeo
    view = flightgeo.VIEWS["us"]
    tr = Transformer.from_crs("EPSG:4326", view["proj"], always_xy=True)
    out = tmp_path / "basemap-us.json.gz"
    export_web.export_basemap(out, view, tr, (-3e6, 0.0, 3e6, 4e6), 50)
    import gzip, json
    d = json.loads(gzip.decompress(out.read_bytes()))
    assert d["layers"]["states"] == {"starts": [], "xy": []} and not called
