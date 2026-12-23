import json

from events_index import main, rows


def event(code="SFO", day="2026-11-18", region="us", start=1795500000.0):
    return dict(code=code, day=day, region=region, tz="America/Los_Angeles", areas=["32457"],
                area_names=["San Francisco, CA"], airports=["SFO", "OAK"], start=start, end=start + 7200,
                box=[0, 0, 1, 1], arrivals=dict(total=12, diverted=8, turned_back=1, go_around=2, held=1),
                departures=dict(to_short=40, to_usual=90, from_short=10, from_usual=60),
                flights=[{"icao": "a"}], moments=[[start, "a/1", "go-around", "x", True]], related=[])


def test_rows_keep_only_the_tables_fields():
    r = rows({"region": "us", "events": [event()]})
    assert r == [dict(code="SFO", day="2026-11-18", tz="America/Los_Angeles", areas=["San Francisco, CA"],
                      airports=["SFO", "OAK"], start=1795500000.0, end=1795507200.0,
                      arrivals=dict(total=12, diverted=8, turned_back=1, go_around=2, held=1),
                      departures=dict(to_short=40, to_usual=90))]


def test_main_writes_one_index_per_region_newest_first(tmp_path):
    us = tmp_path / "events-us.json"
    us.write_text(json.dumps({"region": "us", "days": ["2026-11-18", "2026-11-19"],
                              "events": [event(), event("JFK", "2026-11-19", start=1795600000.0)]}))
    eu = tmp_path / "events-europe.json"
    eu.write_text(json.dumps({"region": "europe", "days": ["2026-11-18"],
                              "events": [event("LHR", region="europe")]}))
    main([str(us), str(eu), "-o", str(tmp_path / "web")])
    d = json.loads((tmp_path / "web" / "events" / "us" / "index.json").read_text())
    assert d["region"] == "us" and d["days"] == ["2026-11-18", "2026-11-19"]
    assert [e["code"] for e in d["events"]] == ["JFK", "SFO"]
    assert (tmp_path / "web" / "events" / "europe" / "index.json").exists()
