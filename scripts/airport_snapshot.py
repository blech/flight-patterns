# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Copy the parts of the T-100 project's databases that airports.py and flights.py read into two small SQLite
files, ref/t100-snapshot.db and ref/t_avia-snapshot.db, committed so a machine without ../t100 (a GitHub Actions
runner) can find flights. Same table and column names as the sources, so no query changes; airports.py uses the
snapshots when ../t100 is absent.

Usage:
    uv run scripts/airport_snapshot.py        # from ../t100/t100.db and t_avia.db into ref/

Re-run when airports.US_YEAR or EUROPE_YEAR moves on.
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import airports

# table -> SELECT from the attached source (src), per database
T100_TABLES = {
    "openflights_airports": "SELECT iata_code, name, city, latitude, longitude, tz, altitude "
                            "FROM src.openflights_airports",
    "airport_dir_year": f"SELECT * FROM src.airport_dir_year WHERE year = {airports.US_YEAR}",
    "airport_market": "SELECT * FROM src.airport_market",
    "market_name": "SELECT * FROM src.market_name",
    "route_year_totals": f"SELECT * FROM src.route_year_totals WHERE year = {airports.US_YEAR} AND deps > 0",
}
T_AVIA_TABLES = {
    "pair_year": f"SELECT * FROM src.pair_year WHERE year = {airports.EUROPE_YEAR}",
    "airport_info": "SELECT * FROM src.airport_info",
}


def _copy(source: Path, target: Path, tables: dict[str, str]) -> dict[str, int]:
    target.unlink(missing_ok=True)
    con = sqlite3.connect(target)
    con.execute("ATTACH DATABASE ? AS src", (str(source),))
    counts = {}
    for name, select in tables.items():
        con.execute(f"CREATE TABLE {name} AS {select}")
        counts[name] = con.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
    con.commit()
    con.execute("DETACH DATABASE src")
    con.execute("VACUUM")
    con.close()
    return counts


def make_snapshot(t100_db: Path, t_avia_db: Path, out_dir: Path) -> dict[str, int]:
    """Write out_dir/t100-snapshot.db and t_avia-snapshot.db; returns rows written per table."""
    out_dir.mkdir(parents=True, exist_ok=True)
    counts = _copy(t100_db, out_dir / airports.T100_SNAPSHOT.name, T100_TABLES)
    counts.update(_copy(t_avia_db, out_dir / airports.T_AVIA_SNAPSHOT.name, T_AVIA_TABLES))
    return counts


def main() -> None:
    src_t100, src_avia = airports.T100_SOURCE, airports.T_AVIA_SOURCE
    if not (src_t100.exists() and src_avia.exists()):
        sys.exit(f"needs {src_t100} and {src_avia}")
    counts = make_snapshot(src_t100, src_avia, airports.T100_SNAPSHOT.parent)
    for name, n in counts.items():
        print(f"{name}: {n:,} rows")
    for p in (airports.T100_SNAPSHOT, airports.T_AVIA_SNAPSHOT):
        print(f"{p.relative_to(airports.ROOT)}: {p.stat().st_size / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
