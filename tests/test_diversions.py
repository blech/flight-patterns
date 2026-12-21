import pandas as pd

from diversions import find, local_day, usual

DAY0 = 1794571200.0  # 2026-11-13 12:00 UTC, 07:00 in New York
DAY = 86400.0
HOUR = 3600.0


def flight(day, callsign, origin, dest, icao="a00001", dep_h=0.0, block_h=2.0, end_kind="airport", **kw):
    t0 = DAY0 + day * DAY + dep_h * HOUR
    return dict(icao=icao, callsign=callsign, airline=callsign[:3], category="A3", type="A320", region="us",
                origin=origin, start_kind="airport" if origin else "air", dest=dest,
                end_kind=end_kind if dest else "air", t0=t0, t1=t0 + block_h * HOUR, **kw)


def history(callsign, origin, dest, days=range(-7, 0), **kw):
    return [flight(d, callsign, origin, dest, icao=f"b{abs(d):05d}", **kw) for d in days]


def frame(rows):
    f = pd.DataFrame(rows)
    f.insert(0, "flight_id", range(1, len(f) + 1))
    return f


def test_local_day_starts_at_three():
    f = frame([flight(0, "DAL1", "ATL", "LGA", dep_h=-4.5), flight(0, "DAL1", "ATL", "LGA", dep_h=-5.5)])
    # 02:30 New York on the 13th is still the 12th's day; 01:30 too
    assert [str(d) for d in local_day(f)] == ["2026-11-12", "2026-11-12"]
    f = frame([flight(0, "DAL1", "ATL", "LGA", dep_h=-3.5)])  # 03:30
    assert [str(d) for d in local_day(f)] == ["2026-11-13"]


def test_usual_needs_enough_earlier_days():
    rows = history("DAL1", "ATL", "LGA") + [flight(0, "DAL1", "ATL", "LGA")] \
        + history("DAL2", "ATL", "BOS", days=[-2, -1]) + [flight(0, "DAL2", "ATL", "BOS")]
    f = frame(rows)
    u = usual(f, min_seen=3)
    today = f[f["t0"] >= DAY0 - HOUR]
    assert u.reindex(today["flight_id"])["expected"].tolist() == ["LGA", None]


def test_usual_ignores_later_days_and_mixed_routes():
    rows = history("DAL1", "ATL", "LGA", days=[1, 2, 3, 4]) + [flight(0, "DAL1", "ATL", "LGA")] \
        + history("DAL3", "ATL", "LGA", days=[-6, -5, -4]) + history("DAL3", "ATL", "BOS", days=[-3, -2, -1]) \
        + [flight(0, "DAL3", "ATL", "LGA")]
    f = frame(rows)
    u = usual(f, min_seen=3, share=0.8)
    today = f[(f["t0"] >= DAY0 - HOUR) & (f["t0"] < DAY0 + HOUR)]
    assert u.reindex(today["flight_id"])["expected"].isna().all()


def test_diverted_then_flew_on_is_likely():
    rows = history("JBU272", "FLL", "LGA") + [
        flight(0, "JBU272", "FLL", "ALB", icao="c00001", block_h=3.0),
        flight(0, "JBU272", "ALB", "LGA", icao="c00001", dep_h=5.0, block_h=1.0)]
    d = find(frame(rows), min_seen=3)
    assert d[["callsign", "origin", "expected", "dest", "level"]].values.tolist() == [
        ["JBU272", "FLL", "LGA", "ALB", "likely"]]
    assert d["onward_min"].iloc[0] == 120


def test_return_to_origin_then_flew_on_is_likely():
    rows = history("DAL5", "ATL", "LGA") + [
        flight(0, "DAL5", "ATL", "ATL", icao="c00002", block_h=0.7),
        flight(0, "DAL5", "ATL", "LGA", icao="c00002", dep_h=1.5)]
    d = find(frame(rows), min_seen=3)
    assert d[["dest", "level", "reason"]].values.tolist() == [["ATL", "likely", "returned"]]


def test_one_off_airport_without_onward_flight_is_possible():
    rows = history("UAL9", "DEN", "IAD") + [flight(0, "UAL9", "DEN", "PIT", icao="c00003")]
    d = find(frame(rows), min_seen=3)
    assert d[["dest", "level", "reason"]].values.tolist() == [["PIT", "possible", "one-off"]]


def test_schedule_change_is_not_flagged():
    # the callsign flies to SFO from now on: a new route, not a diversion
    rows = history("UAL1887", "DEN", "IAD") + history("UAL1887", "DEN", "SFO", days=[0, 1, 2, 3])
    assert find(frame(rows), min_seen=3).empty


def test_unknown_or_cut_ending_is_not_flagged():
    rows = history("DAL1", "ATL", "LGA") + [
        flight(0, "DAL1", "ATL", None, icao="c00004"),
        flight(0, "DAL1", "ATL", None, icao="c00005", end_kind="cut")]
    assert find(frame(rows), min_seen=3).empty


def test_holds_are_counted():
    rows = history("JBU272", "FLL", "LGA") + [
        flight(0, "JBU272", "FLL", "ALB", icao="c00001", block_h=3.0),
        flight(0, "JBU272", "ALB", "LGA", icao="c00001", dep_h=5.0, block_h=1.0)]
    holds = pd.DataFrame(dict(icao=["c00001", "c00001", "zzzzzz"], t0=[DAY0 + 2 * HOUR, DAY0 + 9 * HOUR, DAY0],
                              t1=[DAY0 + 2.3 * HOUR, DAY0 + 9.2 * HOUR, DAY0 + HOUR]))
    d = find(frame(rows), min_seen=3, holds=holds)
    assert d["holds"].tolist() == [1]
    assert d["hold_min"].tolist() == [18]


def test_flight_from_outside_the_region_is_judged_by_its_callsign():
    # BAW117 is first seen offshore (no origin), lands at JFK most days; one day at BOS, then on to JFK
    rows = history("BAW117", None, "JFK") + [
        flight(0, "BAW117", None, "BOS", icao="c00002", block_h=1.0),
        flight(0, "BAW117", "BOS", "JFK", icao="c00002", dep_h=3.0, block_h=1.0)]
    d = find(frame(rows), min_seen=3)
    assert d[["callsign", "expected", "dest", "level", "reason"]].values.tolist() == [
        ["BAW117", "JFK", "BOS", "likely", "diverted"]]
    assert d["origin"].isna().all()


def _history_files(tmp_path, rows):
    import history
    f = frame(rows)
    c = history.day_counts(f.assign(category="A3"))
    paths = []
    for day, g in c.groupby("day"):
        p = tmp_path / history.file_name("us", day)
        history.write(g, p)
        paths.append(p)
    return history.read(paths)


def test_history_files_stand_in_for_the_earlier_tables(tmp_path):
    past = history("DAL1", "ATL", "LGA") + history("DAL2", "ATL", "BOS", days=range(-14, -7))
    today = [flight(0, "DAL1", "ATL", "PHL", icao="c1"), flight(0, "DAL1", "PHL", "LGA", icao="c1", dep_h=4),
             flight(0, "DAL2", "ATL", "BOS", icao="c2")]
    whole = find(frame(past + today))
    alone = find(frame(today), hist=_history_files(tmp_path, past))
    assert len(whole) == 1 and whole.to_dict("records") == alone.to_dict("records")
    assert find(frame(today)).empty  # nothing to judge by without them


def test_a_day_in_both_the_history_and_the_table_counts_once(tmp_path):
    # the table's first day is cut short (it starts at a UTC midnight): one of the day's three flights; the file has all
    whole_day = [flight(-1, "DAL1", "ATL", "LGA", icao=f"b{k}", dep_h=k) for k in range(3)]
    today = [flight(0, "DAL1", "ATL", "PHL", icao="c1"), flight(0, "DAL1", "PHL", "LGA", icao="c1", dep_h=4)]
    hist = _history_files(tmp_path, whole_day)
    table = frame(whole_day[2:] + today)
    assert len(find(table, min_seen=3, hist=hist)) == 1
    assert find(table, min_seen=4, hist=hist).empty  # 3 seen, not 4
    assert find(table, min_seen=3).empty             # the table alone has one
