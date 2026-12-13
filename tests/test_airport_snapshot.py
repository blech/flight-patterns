import sqlite3

import pytest


def _db(path, ddl_rows):
    con = sqlite3.connect(path)
    for ddl, rows in ddl_rows:
        con.execute(ddl)
        if rows:
            n = len(rows[0])
            table = ddl.split()[2]
            con.executemany(f"INSERT INTO {table} VALUES ({','.join('?' * n)})", rows)
    con.commit()
    con.close()


def _sources(tmp_path):
    from airports import EUROPE_YEAR, US_YEAR
    t100, t_avia = tmp_path / "t100.db", tmp_path / "t_avia.db"
    _db(t100, [
        ("CREATE TABLE openflights_airports (iata_code TEXT, name TEXT, city TEXT, latitude REAL, longitude REAL, "
         "tz TEXT, altitude INTEGER, icao_code TEXT)",
         [("ATL", "Hartsfield", "Atlanta", 33.6, -84.4, "America/New_York", 1026, "KATL")]),
        ("CREATE TABLE airport_dir_year (airport TEXT, year INTEGER, passengers_out INTEGER, passengers_in INTEGER, "
         "freight_out INTEGER, freight_in INTEGER)",
         [("ATL", US_YEAR, 1, 1, 0, 0), ("ATL", US_YEAR - 1, 1, 1, 0, 0), ("JFK", US_YEAR, 1, 1, 0, 0)]),
        ("CREATE TABLE airport_market (code TEXT, market_id TEXT)", [("ATL", "M1")]),
        ("CREATE TABLE market_name (market_id TEXT, name TEXT)", [("M1", "Atlanta, GA")]),
        ("CREATE TABLE route_year_totals (origin TEXT, dest TEXT, year INTEGER, deps INTEGER)",
         [("ATL", "JFK", US_YEAR, 5), ("ATL", "BOS", US_YEAR, 0), ("ATL", "LGA", US_YEAR - 1, 5)]),
        ("CREATE TABLE unrelated (x INTEGER)", [(1,)]),
    ])
    _db(t_avia, [
        ("CREATE TABLE pair_year (a TEXT, b TEXT, year INTEGER, passengers INTEGER)",
         [("LHR", "CDG", EUROPE_YEAR, 9), ("LHR", "CDG", EUROPE_YEAR + 1, 9), ("LHR", "AMS", EUROPE_YEAR, 3)]),
        ("CREATE TABLE airport_info (code TEXT, name TEXT, city TEXT, latitude REAL, longitude REAL, reporting INTEGER)",
         [("LHR", "Heathrow", "London", 51.5, -0.45, 1)]),
    ])
    return t100, t_avia


def test_snapshot_keeps_only_the_years_used(tmp_path):
    from airport_snapshot import make_snapshot
    t100, t_avia = _sources(tmp_path)
    out = tmp_path / "ref"
    counts = make_snapshot(t100, t_avia, out)
    assert counts["airport_dir_year"] == 2          # this year's ATL and JFK, not last year's ATL
    assert counts["route_year_totals"] == 1         # this year, with departures
    assert counts["pair_year"] == 2                 # Europe's year only
    assert counts["openflights_airports"] == 1 and counts["airport_info"] == 1
    con = sqlite3.connect(out / "t100-snapshot.db")
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert "unrelated" not in tables
    assert con.execute("SELECT tz, altitude FROM openflights_airports").fetchone() == ("America/New_York", 1026)


def test_snapshot_answers_like_the_full_databases(tmp_path):
    import airports
    import flights
    if not (airports.T100_DB.exists() and airports.T_AVIA_DB.exists()):
        pytest.skip("needs ../t100")
    from airport_snapshot import make_snapshot
    make_snapshot(airports.T100_DB, airports.T_AVIA_DB, tmp_path)
    snap_t100, snap_avia = tmp_path / "t100-snapshot.db", tmp_path / "t_avia-snapshot.db"
    for region in ("us", "europe"):
        full = [a.code for a in airports.major_airports(region)]
        snap = [a.code for a in airports.major_airports(region, snap_t100, snap_avia)]
        assert snap == full
    assert [a.code for a in airports.major_airports("us", snap_t100, snap_avia, by="freight")] == \
        [a.code for a in airports.major_airports("us", by="freight")]
    assert flights.t100_routes(snap_t100) == flights.t100_routes()


def test_airports_fall_back_to_the_snapshot(tmp_path):
    from airports import _pick
    snap = tmp_path / "snap.db"
    snap.write_bytes(b"")
    assert _pick(tmp_path / "missing.db", snap) == snap
    real = tmp_path / "real.db"
    real.write_bytes(b"")
    assert _pick(real, snap) == real


def _pages_sources(tmp_path):
    t100, t_avia = tmp_path / "t100.db", tmp_path / "t_avia.db"
    _db(t100, [("CREATE TABLE airport_dir_year (airport TEXT, year INTEGER)",
                [("JFK", 1990), ("JFK", 2025), ("LHR", 2025), ("SAW", 2024), ("CAT", 2025), ("ATL", 2025)])])
    _db(t_avia, [("CREATE TABLE airport_info (code TEXT, reporting INTEGER, placeholder INTEGER)",
                  [("LHR", 1, 0), ("SAW", 1, 0), ("EGXX", 1, 0), ("JFK", 0, 0), ("ZZZ", 1, 1), ("CAT", 0, 0)])])
    return t100, t_avia


def test_airport_pages(tmp_path):
    """The airports with a page on t100.husk.org: each code once, its European page (reporting airports) preferred."""
    from airport_snapshot import airport_pages
    assert airport_pages(*_pages_sources(tmp_path)) == {
        "europe": "EGXX LHR SAW",   # SAW is Istanbul here, but Marquette, Michigan in T-100
        "t100": "ATL JFK"}          # CAT is New Bight in T-100, Cascais everywhere else


def test_the_committed_airport_pages():
    import json
    from airport_snapshot import AIRPORT_PAGES
    pages = {k: v.split() for k, v in json.loads(AIRPORT_PAGES.read_text()).items()}
    assert set(pages) == {"europe", "t100"}
    assert {"LHR", "CDG", "SAW"} <= set(pages["europe"])
    assert {"JFK", "SFO", "HND", "ICN"} <= set(pages["t100"])
    assert not set(pages["europe"]) & set(pages["t100"])
