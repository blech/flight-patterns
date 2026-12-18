import json
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from airports import Airport

NY, LA = ZoneInfo("America/New_York"), ZoneInfo("America/Los_Angeles")
AIRPORTS = [Airport(c, c, la, lo, "America/New_York", c, c + " city", "us", p) for c, la, lo, p in [
    ("JFK", 40.64, -73.78, 70), ("ATL", 33.64, -84.43, 69), ("ORD", 41.98, -87.90, 68), ("DFW", 32.90, -97.04, 67),
    ("DEN", 39.86, -104.67, 66), ("SEA", 47.45, -122.31, 65), ("MIA", 25.80, -80.29, 64), ("BOS", 42.36, -71.01, 63)]]


def t(day, hhmm, tz=NY):
    return datetime.fromisoformat(f"{day}T{hhmm}").replace(tzinfo=tz).timestamp()


def holds_at(day, airport, n, minutes, hhmm="18:00", dlat=0.2, prefix=None):
    """n aircraft holding near airport on day, each landing there."""
    rows = []
    for k in range(n):
        t0 = t(day, hhmm) + k * 60
        icao = f"{prefix or airport.code.lower()}{day[-2:]}{k}"
        rows.append(dict(icao=icao, t0=t0, t1=t0 + minutes * 60, lat=airport.lat + dlat, lon=airport.lon, alt_min=9000.0,
                         alt_max=11000.0, alt_mean=10000.0, radius_km=8.0, turns=3, category="A3", region="us",
                         callsign=icao.upper(), leg_id=1, land_t=t0 + minutes * 60 + 1200, land_lat=airport.lat,
                         land_lon=airport.lon, land_alt=100.0, land_cut=False))
    return rows


def flights_for(holds):
    return pd.DataFrame([dict(flight_id=i, icao=h["icao"], callsign=f"AAL{100 + i}", t0=h["t0"] - 7200,
                              t1=h["land_t"], origin="XXX", dest="YYY", type="A321", category="A3")
                         for i, h in enumerate(holds)])


def run_day(out, day, rows, renders=None, **kw):
    from holding_web import load_index, process_day
    holds = pd.DataFrame(rows)
    index = load_index("us", out, site=None)
    calls = renders if renders is not None else []
    process_day("us", day, holds, flights_for(rows), index, out, paths=[], airports=AIRPORTS,
                render=lambda ev, paths, png: (calls.append(ev.code), png.write_bytes(b"png" + ev.code.encode())), **kw)
    return json.loads((out / "us" / "index.json").read_text())


def test_player_link_uses_the_region_clock():
    from holding_web import player_link
    # 01:00 on the 21st in Los Angeles is still LA's local day the 20th, but 04:00 in New York: the player's 21st
    t0 = t("2026-11-21", "00:50", LA)
    link = player_link("us", "AAL1", "a1b2c3", t0, t0 + 1200, 1_000_000.0, 2_000_000.0)
    assert link.startswith("/us/2026-11-21?flight=AAL1-a1b2c3-0850Z#0400/")
    assert link.endswith("/1000.00/2000.00")
    # 23:30 in Los Angeles is 02:30 in New York: before 03:00, so still the player's day before
    t0 = t("2026-11-20", "23:20", LA)
    assert player_link("us", "AAL1", "a1b2c3", t0, t0 + 1200, 0.0, 0.0).startswith("/us/2026-11-20?flight=")
    assert "#0230/" in player_link("us", "AAL1", "a1b2c3", t0, t0 + 1200, 0.0, 0.0)


def test_reprocessing_a_day_replaces_it(tmp_path):
    day = "2026-11-12"
    rows = holds_at(day, AIRPORTS[0], 3, 20)
    first = run_day(tmp_path, day, rows)
    second = run_day(tmp_path, day, rows[:2])
    assert second["days"] == [day]
    assert list(second["files"]) == [day]
    assert second["areas"]["jfk"]["days"] == {day: [40.0, 2, 2, 20.0]}
    assert len(second["areas"]["jfk"]["images"]) == 1
    assert first["files"][day] != second["files"][day]
    assert (tmp_path / "us" / second["files"][day]).exists()


def test_starts_from_the_live_index():
    from holding_web import merge_index

    def doc(days, tag):
        return {"version": 1, "days": days, "files": {d: f"days/{d}-{tag}.json" for d in days},
                "areas": {"jfk": {"name": "J", "days": {d: [float(len(tag)), 1, 1, 1.0] for d in days}}}}
    live, local = doc(["d1", "d2", "d3", "d4", "d5"], "live"), doc(["d1", "d2", "d3", "d6"], "local!")
    got = merge_index(live, local)
    assert got["days"] == ["d1", "d2", "d3", "d4", "d5", "d6"]
    assert got["files"]["d1"] == "days/d1-live.json" and got["files"]["d6"] == "days/d6-local!.json"
    assert got["areas"]["jfk"]["days"]["d2"] == [4.0, 1, 1, 1.0] and got["areas"]["jfk"]["days"]["d6"][0] == 6.0
    assert merge_index(None, local) == local and merge_index(live, None) == live
    # an area only the local index has brings only the extra days' rows and images
    local["areas"]["sfo"] = {"name": "S", "days": {"d2": [1, 1, 1, 1], "d6": [2, 1, 1, 1]},
                             "images": {"d2": "img/d2.png", "d6": "img/d6.png"}}
    got = merge_index(live, local)["areas"]["sfo"]
    assert got["days"] == {"d6": [2, 1, 1, 1]} and got["images"] == {"d6": "img/d6.png"}


def test_places_from_the_last_28_days(tmp_path):
    start = date(2026, 11, 1)
    for k in range(30):
        day = (start + timedelta(days=k)).isoformat()
        rows = holds_at(day, AIRPORTS[0], 2, 10, dlat=0.3, prefix="b")
        if k < 2:
            rows += holds_at(day, AIRPORTS[0], 2, 10, dlat=-0.5, prefix="a")
        index = run_day(tmp_path, day, rows)
    places = json.loads((tmp_path / "us" / index["places"]).read_text())
    assert places["from"] == "2026-11-03" and places["to"] == "2026-11-30"
    spots = places["areas"]["jfk"]
    assert len(spots) == 1 and spots[0][2] == 1.0
    assert sum(spots[0][5]) == pytest.approx(28 * 20.0)


def test_only_notable_areas_get_images(tmp_path):
    day = "2026-11-12"
    rows = []
    for k, ap in enumerate(AIRPORTS[:7]):  # seven areas, minutes 70, 60, ... 10
        rows += holds_at(day, ap, 1, 70 - 10 * k)
    calls = []
    run_day(tmp_path, day, rows, renders=calls)
    assert sorted(calls) == sorted(["jfk", "atl", "ord", "dfw", "den"])
    index = json.loads((tmp_path / "us" / "index.json").read_text())
    dayfile = json.loads((tmp_path / "us" / index["files"][day]).read_text())
    assert dayfile["areas"]["jfk"]["image"].startswith(f"img/{day}-jfk-")
    assert (tmp_path / "us" / dayfile["areas"]["jfk"]["image"]).exists()
    assert dayfile["areas"]["mia"]["image"] is None
    # the index names each area's images, so an area's page needs no day files for its thumbnails
    assert index["areas"]["jfk"]["images"] == {day: dayfile["areas"]["jfk"]["image"]}
    assert index["areas"]["mia"]["images"] == {}
    top = dayfile["areas"]["jfk"]["top"][0]
    assert top["minutes"] == 70.0 and top["player"].startswith(f"/us/{day}?flight=AAL")
    assert len(dayfile["areas"]["jfk"]["holds"]) == 1 and dayfile["areas"]["jfk"]["holds"][0][5] == 18


def test_no_stills(tmp_path):
    calls = []
    run_day(tmp_path, "2026-11-12", holds_at("2026-11-12", AIRPORTS[0], 2, 30), renders=calls, stills=False)
    assert calls == []


def test_partial_day_is_refused():
    from holding_web import day_folders
    folders = [Path("parquet/2026-11-20-us"), Path("parquet/2026-11-21-us")]
    assert day_folders("us", "2026-11-20", folders) == folders
    with pytest.raises(SystemExit, match="2026-11-21"):
        day_folders("us", "2026-11-20", folders[:1])


def test_missing_altitudes_and_airports_are_null(tmp_path):
    day = "2026-11-12"
    rows = holds_at(day, AIRPORTS[0], 1, 30)
    rows[0].update(alt_min=float("nan"), alt_max=float("nan"))
    from holding_web import load_index, process_day
    flights = flights_for(rows)
    flights["origin"] = float("nan")
    process_day("us", day, pd.DataFrame(rows), flights, load_index("us", tmp_path, None), tmp_path, [], AIRPORTS,
                stills=False)
    index = json.loads((tmp_path / "us" / "index.json").read_text())
    area = json.loads((tmp_path / "us" / index["files"][day]).read_text())["areas"]["jfk"]
    assert area["top"][0]["origin"] is None and area["top"][0]["alt_min"] is None
    assert area["holds"][0][2] is None


def test_places_run_to_the_newest_day_when_an_older_one_is_redone(tmp_path):
    for k in range(1, 6):
        run_day(tmp_path, f"2026-11-0{k}", holds_at(f"2026-11-0{k}", AIRPORTS[0], 2, 10))
    index = run_day(tmp_path, "2026-11-02", holds_at("2026-11-02", AIRPORTS[0], 1, 10))
    places = json.loads((tmp_path / "us" / index["places"]).read_text())
    assert places["to"] == "2026-11-05"


def test_merge_index_primary_wins_and_places_follow_the_newest_day():
    from holding_index import merge_index
    a = {"days": ["d1", "d3"], "files": {"d1": "a1", "d3": "a3"}, "places": "pa",
         "areas": {"x": {"name": "X", "days": {"d1": [1], "d3": [3]}, "images": {}}}}
    b = {"days": ["d1", "d2"], "files": {"d1": "b1", "d2": "b2"}, "places": "pb",
         "areas": {"x": {"name": "X", "days": {"d1": [10], "d2": [20]}, "images": {}}}}
    m = merge_index(a, b)
    assert m["days"] == ["d1", "d2", "d3"] and m["files"] == {"d1": "a1", "d2": "b2", "d3": "a3"}
    assert m["areas"]["x"]["days"] == {"d1": [1], "d2": [20], "d3": [3]} and m["places"] == "pa"
    b["days"].append("d4")
    b["files"]["d4"] = "b4"
    assert merge_index(a, b)["places"] == "pb"   # the secondary has the newest day


def test_load_flights_keeps_where_each_flight_went_next(tmp_path):
    # two tables whose flight ids overlap: next_flight must be resolved within its own table, before renumbering
    from holding_web import load_flights
    a = pd.DataFrame(dict(flight_id=[0, 1], icao=["x", "x"], callsign=["AAL1", "AAL1"], t0=[100.0, 5000.0],
                          t1=[4000.0, 9000.0], origin=["ORD", "BOS"], dest=["BOS", "JFK"], type="A320", category="A3",
                          next_flight=pd.array([1, pd.NA], dtype="Int64")))
    b = pd.DataFrame(dict(flight_id=[0, 1], icao=["y", "y"], callsign=["UAL2", "UAL3"], t0=[200.0, 6000.0],
                          t1=[3000.0, 7000.0], origin=["SFO", "SEA"], dest=["SEA", "SFO"], type="B738", category="A3",
                          next_flight=pd.array([pd.NA, pd.NA], dtype="Int64")))
    old = a.drop(columns="next_flight").assign(icao="z")   # a table from before flights.py linked flights
    for name, df in (("a", a), ("b", b), ("old", old)):
        df.to_parquet(tmp_path / f"{name}.parquet")
    f = load_flights([tmp_path / "a.parquet", tmp_path / "b.parquet", tmp_path / "old.parquet"])
    then = dict(zip(zip(f["icao"], f["t0"]), f["then"]))
    assert then[("x", 100.0)] == "JFK" and pd.isna(then[("y", 200.0)]) and pd.isna(then[("z", 100.0)])
    assert f["flight_id"].is_unique
