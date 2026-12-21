from datetime import date

import pandas as pd

import history
from test_diversions import DAY, DAY0, HOUR, flight, frame


def test_day_counts_group_routes_by_local_day_with_unseen_origins():
    f = frame([flight(0, "DAL1", "ATL", "LGA"), flight(0, "DAL1", "ATL", "LGA", icao="a2", dep_h=3),
               flight(0, "BAW1", None, "JFK"), flight(1, "DAL1", "ATL", "LGA"),
               flight(0, "DAL2", "ATL", None),                      # no destination: nothing to count
               {**flight(0, "EJA1", "PBI", "TEB"), "category": "A2"}])     # not an airliner, kept for operator scores
    c = history.day_counts(f)
    got = {(str(r.day), r.callsign, r.origin, r.dest, r.airliner, r.n) for r in c.itertuples()}
    assert got == {("2026-11-13", "DAL1", "ATL", "LGA", 1, 2), ("2026-11-13", "BAW1", "?", "JFK", 1, 1),
                   ("2026-11-14", "DAL1", "ATL", "LGA", 1, 1), ("2026-11-13", "EJA1", "PBI", "TEB", 0, 1)}
    assert set(c["airline"]) == {"DAL", "BAW", "EJA"}


def test_written_files_read_back_and_are_byte_stable(tmp_path):
    f = frame([flight(0, "DAL1", "ATL", "LGA"), flight(0, "BAW1", None, "JFK")])
    c = history.day_counts(f)
    p = tmp_path / history.file_name("us", date(2026, 11, 13))
    assert p.name == "history-us-2026-11-13.csv.gz"
    history.write(c, p)
    first = p.read_bytes()
    history.write(c.iloc[::-1], p)
    assert p.read_bytes() == first
    back = history.read([p])
    assert list(back.columns) == list(c.columns)
    assert back.sort_values("callsign").reset_index(drop=True).equals(c.sort_values("callsign").reset_index(drop=True))


def test_window_lists_the_days_before_that_exist(tmp_path):
    for d in (1, 5, 13, 14, 15):
        (tmp_path / history.file_name("us", date(2026, 12, d))).write_bytes(b"")
    (tmp_path / history.file_name("europe", date(2026, 12, 14))).write_bytes(b"")
    got = history.window(tmp_path, "us", date(2026, 12, 15), days=14)
    assert [p.name for p in got] == [f"history-us-2026-12-{d:02d}.csv.gz" for d in (1, 5, 13, 14)]


def _days(callsign, origin, dest, days, airline=None, n=1):
    return [dict(day=date(2026, 12, d), callsign=callsign, airline=airline or callsign[:3], origin=origin,
                 dest=dest, airliner=1, n=n) for d in days]


def test_operator_scores_split_scheduled_from_charter():
    rows = (_days("SWA1", "BWI", "MYR", range(1, 15)) + _days("SWA2", "MYR", "BNA", range(1, 15))
            + _days("SWA3", "BWI", "SJU", [3])                                   # a rare route: not repeated
            + [r for d in range(1, 15) for r in _days("EJA149", f"K{d:02d}", f"K{d + 1:02d}", [d])]  # a new hop daily
            + _days("EJA2", "TEB", "PBI", [1, 2, 3, 4]))                         # one repeated charter route
    s = history.operator_scores(pd.DataFrame(rows), min_days=4)
    assert s.loc["SWA", "flights"] == 29 and abs(s.loc["SWA", "score"] - 28 / 29) < 1e-9
    assert s.loc["EJA", "flights"] == 18 and abs(s.loc["EJA", "score"] - 4 / 18) < 1e-9


def test_operator_scores_count_known_ends_only():
    rows = _days("BAW1", "?", "JFK", range(1, 15)) + _days("BAW2", "LHR", "JFK", [1])
    s = history.operator_scores(pd.DataFrame(rows))
    assert s.loc["BAW", "flights"] == 1 and s.loc["BAW", "score"] == 0


def test_scheduled_keeps_operators_with_too_few_flights_to_judge():
    s = pd.DataFrame({"score": [0.9, 0.1, 0.1], "flights": [500, 500, 5]}, index=["SWA", "EJA", "XYZ"])
    assert history.scheduled(s, ["SWA", "EJA", "XYZ", "NEW", None], cut=0.4, min_flights=20) \
        == [True, False, True, True, False]


def test_nearest_takes_the_closest_days_either_side(tmp_path):
    for d in (1, 2, 8, 9, 10, 20):
        (tmp_path / history.file_name("us", date(2026, 11, d))).write_bytes(b"")
    got = history.nearest(tmp_path, "us", date(2026, 11, 9), days=4)
    assert [p.name[-13:-7] for p in got] == ["-11-02", "-11-08", "-11-09", "-11-10"]  # in date order
