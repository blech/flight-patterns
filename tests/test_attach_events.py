import gzip
import json

import numpy as np

from attach_events import attach, export_vertices, main, match_rows

QUANT = [-1_000_000.0, -1_000_000.0, 1_000_000.0, 1_000_000.0]
START = 1795500000.0


def q(v):
    return np.round((np.asarray(v) - QUANT[0]) / (QUANT[2] - QUANT[0]) * 65535).astype("<u2")


def write_export(d, legs, flights):
    """legs: [(row, [(x_m, y_m, t), ...])], one chunk from START. flights: [(callsign, icao)]."""
    d.mkdir(parents=True)
    starts, rows, xs, ys, ts = [], [], [], [], []
    for row, pts in legs:
        starts.append(len(xs))
        rows.append(row)
        for x, y, t in pts:
            xs.append(x), ys.append(y), ts.append(t - START)
    body = (np.array(starts, "<u4").tobytes() + np.array(rows, "<i4").tobytes() + q(xs).tobytes() + q(ys).tobytes()
            + np.array(ts, "<i2").tobytes() + np.zeros(len(xs), "u1").tobytes())
    (d / "chunk-00-x.bin.gz").write_bytes(gzip.compress(body, mtime=0))
    cols = dict(callsign=[c for c, _ in flights], icao=[i for _, i in flights])
    (d / "flights-x.json").write_text(json.dumps(dict(n=len(flights), columns=cols, dicts={})))
    meta = dict(view="us", proj="EPSG:5070", quant=QUANT, tz="America/New_York", start=START, end=START + 86400,
                chunk_s=3600, flights="flights-x.json",
                chunks=[dict(file="chunk-00-x.bin.gz", t0=START, legs=len(starts), vertices=len(xs))])
    (d / "meta.json").write_text(json.dumps(meta))


def flight(icao, t0, t1, outcome, cs="UAL1", expected="SFO", dest="FAT"):
    return dict(icao=icao, callsign=cs, t0=t0, t1=t1, origin="LAX", dest=dest, expected=expected, outcome=outcome,
                symptoms=[[t0 + 600, "turn-away", dest]])


def event(flights, day="2026-11-18", start=START + 3000, end=START + 9000):
    return dict(code="SFO", day=day, region="us", tz="America/Los_Angeles", areas=["32457"],
                area_names=["San Francisco, CA"], airports=["SFO"], start=start, end=end,
                box=[-122.5, 37.5, -122.3, 37.7], arrivals=dict(total=len(flights), diverted=1, turned_back=0,
                                                                go_around=0, held=0),
                departures=dict(to_short=0, to_usual=0, from_short=0, from_usual=0), flights=flights,
                moments=[[start, "a/1", "turn-away", "UAL1 turns away for FAT", True]], related=[])


def test_rows_matched_by_aircraft_and_first_seen():
    # a's two flights: the event's starts at START+1000; b's export first sight is clipped to the day's start
    first = {"a": [(0, START + 990), (2, START + 20000)], "b": [(1, START)]}
    assert match_rows("a", START + 1000, first) == 0
    assert match_rows("a", START + 19950, first) == 2
    assert match_rows("b", START - 5000, first, day_start=START) == 1
    assert match_rows("a", START + 9000, first) == -1        # nothing near
    assert match_rows("zz", START, first) == -1


def test_attach_writes_the_days_events_with_rows_onward_and_box(tmp_path):
    d = tmp_path / "2026-11-18-us"
    # row 0: UAL1 diverting (seen 1000-5000), row 1: its onward flight (6000-8000), row 2: another aircraft
    write_export(d, [(0, [(0, 0, START + 1000), (50_000, 0, START + 5000)]),
                     (1, [(50_000, 0, START + 6000), (10_000, 20_000, START + 8000)]),
                     (2, [(900_000, 900_000, START + 1000), (900_000, 900_000, START + 2000)])],
             [("UAL1", "a"), ("UAL1", "a"), ("DAL2", "b")])
    ev = event([flight("a", START + 1000, START + 5000, "diverted")])
    other_day = event([flight("b", START + 1000, START + 2000, "held")], day="2026-11-19")
    name = attach(d, [ev, other_day])
    doc = json.loads((d / name).read_text())
    meta = json.loads((d / "meta.json").read_text())
    assert meta["events"] == name and name.startswith("events-")
    [e] = doc["events"]
    assert e["code"] == "SFO" and e["start"] == START + 3000 and e["end"] == START + 9000
    [f] = e["flights"]
    assert f["row"] == 0 and f["next"] == 1 and f["outcome"] == "diverted"
    assert f["onward_left"] == START + 6000 and f["landed"] == START + 5000
    x0, y0, x1, y1 = e["box"]
    assert x0 < 0 and x1 > 50_000 and y1 > 20_000 and x1 - x0 >= 250_000    # padded, at least MIN_BOX_M
    assert x1 < 900_000                                                      # the other aircraft isn't in it


def test_held_flights_get_no_onward(tmp_path):
    d = tmp_path / "2026-11-18-us"
    write_export(d, [(0, [(0, 0, START + 1000), (5_000, 0, START + 5000)]),
                     (1, [(5_000, 0, START + 6000), (8_000, 0, START + 8000)])], [("UAL1", "a"), ("UAL1", "a")])
    doc = json.loads((d / attach(d, [event([flight("a", START + 1000, START + 5000, "held")])])).read_text())
    assert doc["events"][0]["flights"][0]["next"] == -1


def test_vertices_dequantised(tmp_path):
    d = tmp_path / "2026-11-18-us"
    write_export(d, [(3, [(100_000, -200_000, START + 10), (0, 0, START + 70)])], [("X", "a")] * 4)
    v = export_vertices(d, json.loads((d / "meta.json").read_text()))
    assert list(v["row"]) == [3, 3] and list(v["t"]) == [START + 10, START + 70]
    assert abs(v["x"][0] - 100_000) < 40 and abs(v["y"][0] + 200_000) < 40


def test_main_attaches_to_each_matching_export(tmp_path):
    data = tmp_path / "data"
    write_export(data / "2026-11-18-us", [(0, [(0, 0, START + 1000), (5_000, 0, START + 5000)])], [("UAL1", "a")])
    evs = tmp_path / "events-us.json"
    evs.write_text(json.dumps(dict(region="us", days=["2026-11-18"],
                                   events=[event([flight("a", START + 1000, START + 5000, "held")])])))
    main([str(evs), "--data", str(data)])
    assert "events" in json.loads((data / "2026-11-18-us" / "meta.json").read_text())


def test_unknown_airports_are_null_not_nan(tmp_path):
    # events.py writes a flight first seen in the air with origin NaN; browsers can't parse NaN
    d = tmp_path / "2026-11-18-us"
    write_export(d, [(0, [(0, 0, START + 1000), (5_000, 0, START + 5000)])], [("UAL1", "a")])
    fl = flight("a", START + 1000, START + 5000, "held", expected=float("nan"))
    fl["origin"] = float("nan")
    text = (d / attach(d, [event([fl])])).read_text()

    def refuse(c):
        raise ValueError(c)
    f = json.loads(text, parse_constant=refuse)["events"][0]["flights"][0]
    assert f["origin"] is None and f["expected"] is None


def test_moments_name_a_row_or_an_airport(tmp_path):
    d = tmp_path / "2026-11-18-us"
    write_export(d, [(0, [(0, 0, START + 1000), (5_000, 0, START + 5000)])], [("UAL1", "a")])
    ev = event([flight("a", START + 1000, START + 5000, "held")])
    ev["moments"] = [[START + 1600, f"a/{int(START + 1000)}", "go-around", "UAL1 goes around", True],
                     [START + 2000, "zz/123", "go-around", "XYZ9 goes around", False],    # not in the export
                     [START + 3000, "SFO", "dep-stop", "departures from SFO stop", True],
                     [START + 9000, "SFO", "recovered", "recovered", True]]
    doc = json.loads((d / attach(d, [ev], locate=lambda c: None)).read_text())
    assert doc["events"][0]["moments"] == [
        dict(t=START + 1600, row=0, airport=None, x=None, y=None, kind="go-around", text="UAL1 goes around", key=True),
        dict(t=START + 3000, row=-1, airport="SFO", x=None, y=None, kind="dep-stop", text="departures from SFO stop",
             key=True),
        dict(t=START + 9000, row=-1, airport="SFO", x=None, y=None, kind="recovered", text="recovered", key=True)]


def test_airport_moments_carry_their_position(tmp_path):
    # the player knows only the basemap's 50 airports: PBI's position comes in the file, projected as the export is
    from pyproj import Transformer
    d = tmp_path / "2026-11-18-us"
    write_export(d, [(0, [(0, 0, START + 1000), (5_000, 0, START + 5000)])], [("UAL1", "a")])
    ev = event([flight("a", START + 1000, START + 5000, "held")])
    ev["moments"] = [[START + 3000, "PBI", "dep-stop", "departures from PBI stop", True],
                     [START + 4000, "XXX", "dep-low", "departures for XXX fall below half", True]]
    where = {"PBI": (26.6832, -80.0956)}
    doc = json.loads((d / attach(d, [ev], locate=where.get)).read_text())
    pbi, xxx = doc["events"][0]["moments"]
    x, y = Transformer.from_crs("EPSG:4326", "EPSG:5070", always_xy=True).transform(-80.0956, 26.6832)
    assert abs(pbi["x"] - x) < 1 and abs(pbi["y"] - y) < 1
    assert xxx["x"] is None and xxx["y"] is None


def test_holds_unlabelled_and_onward_departures_labelled(tmp_path):
    # UAL1 diverts to FAT (row 0) and flies on to SFO (row 1, first seen at 6000); holds get no moment
    d = tmp_path / "2026-11-18-us"
    write_export(d, [(0, [(0, 0, START + 1000), (50_000, 0, START + 5000)]),
                     (1, [(50_000, 0, START + 6000), (10_000, 20_000, START + 8000)])],
                 [("UAL1", "a"), ("UAL1", "a")])
    fl = json.loads((d / "flights-x.json").read_text())
    fl["columns"]["dest"], fl["dicts"]["airports"] = [0, 1], ["FAT", "OAK"]   # it went on to OAK, not SFO
    (d / "flights-x.json").write_text(json.dumps(fl))
    ev = event([flight("a", START + 1000, START + 5000, "diverted")])
    ev["moments"] = [[START + 1600, f"a/{int(START + 1000)}", "hold", "UAL1 holds (12 min)", True],
                     [START + 4000, f"a/{int(START + 1000)}", "divert", "UAL1 diverts to FAT", True]]
    ms = json.loads((d / attach(d, [ev], locate=lambda c: None)).read_text())["events"][0]["moments"]
    assert [(m["t"], m["row"], m["kind"], m["text"], m["key"]) for m in ms] == [
        (START + 4000, 0, "divert", "UAL1 diverts to FAT", True),
        (START + 6000, 1, "onward", "UAL1 leaves FAT for OAK", False)]
