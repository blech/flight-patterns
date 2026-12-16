# /// script
# requires-python = ">=3.11"
# dependencies = ["numpy", "pillow", "orjson"]
# ///
"""Copy the parts of the T-100 project's databases that airports.py and flights.py read into two small SQLite
files, ref/t100-snapshot.db and ref/t_avia-snapshot.db, committed so a machine without ../t100 (a GitHub Actions
runner) can find flights. Same table and column names as the sources, so no query changes; airports.py uses the
snapshots when ../t100 is absent. Also writes web/airport-pages.json, the airports with a page on t100.husk.org,
which the player links to.

Usage:
    uv run scripts/airport_snapshot.py        # from ../t100/t100.db and t_avia.db into ref/
    uv run scripts/airport_snapshot.py --pages-only   # just web/airport-pages.json
    uv run scripts/airport_snapshot.py --basemap      # just ref/basemap/: coastlines and runways for stills

Re-run when airports.US_YEAR or EUROPE_YEAR moves on; --pages-only when t100.husk.org has new airports.
"""
from __future__ import annotations

import argparse
import json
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


AIRPORT_PAGES = airports.ROOT / "web" / "airport-pages.json"
# T-100's own codes that are another airport's IATA code: CAT is New Bight in the Bahamas there, Cascais elsewhere
CLASHES = {"CAT"}


def airport_pages(t100_db: Path, t_avia_db: Path) -> dict[str, str]:
    """The codes with a page on t100.husk.org, space-separated: "europe" (/airports/europe/<code>, the airports that
    report to Eurostat or the CAA, with all their flights) and "t100" (/airports/<code>, with flights in T-100, which
    are those to, from or within the US) for the rest. The European page is preferred for its coverage, and because
    T-100 has codes of its own (SAW is Marquette, Michigan)."""
    def codes(db: Path, sql: str) -> set[str]:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            return {r[0] for r in con.execute(sql)}
        finally:
            con.close()

    europe = codes(t_avia_db, "SELECT code FROM airport_info WHERE reporting = 1 AND placeholder = 0 AND code IS NOT NULL")
    t100 = codes(t100_db, "SELECT DISTINCT airport FROM airport_dir_year WHERE airport IS NOT NULL")
    return {"europe": " ".join(sorted(europe)), "t100": " ".join(sorted(t100 - europe - CLASHES))}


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


BASEMAP_REGIONS = ("us", "europe")  # the regions holding_web.py renders stills for
BASEMAP_FILES = ("land-50m.json", "land-110m.json", "states-10m.json")


def basemap_snapshot(out_dir: Path, vendor: Path, aero: Path, near_km: float = 10.0, n: int = 100) -> dict[str, int]:
    """Copy the TopoJSON files basemap.py reads and write runways-<region>.json: every runway line within near_km of
    one of the region's top n airports, coordinates to 5 decimals. Returns lines written per region."""
    import shutil
    import basemap
    import region_config
    out_dir.mkdir(parents=True, exist_ok=True)
    for name in BASEMAP_FILES:
        shutil.copyfile(vendor / name, out_dir / name)
    counts = {}
    for region in BASEMAP_REGIONS:
        near = [(a.code, a.lat, a.lon) for a in airports.major_airports(region, n=n)]
        lines = [ln for ln in basemap.runways(tuple(region_config.REGIONS[region]["clip"]), aero)
                 if basemap._near_any(ln, near, near_km)]
        rounded = [[[round(x, 5), round(y, 5)] for x, y in ln] for ln in lines]
        (out_dir / f"runways-{region}.json").write_text(json.dumps(rounded, separators=(",", ":")))
        counts[region] = len(lines)
    return counts


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pages-only", action="store_true", help="write web/airport-pages.json and not the snapshots")
    ap.add_argument("--basemap", action="store_true", help="write ref/basemap/ (coastlines, runways) and nothing else")
    opts = ap.parse_args()
    if opts.basemap:
        import basemap
        if basemap.VENDOR == basemap.SNAPSHOT or not basemap.AERO_PATH.exists():
            sys.exit("needs ../t100/static/globe/vendor and ../airportcity/build/aero.geojsonseq")
        for region, n in basemap_snapshot(basemap.SNAPSHOT, basemap.VENDOR, basemap.AERO_PATH).items():
            print(f"runways-{region}.json: {n:,} lines")
        return
    src_t100, src_avia = airports.T100_SOURCE, airports.T_AVIA_SOURCE
    if not (src_t100.exists() and src_avia.exists()):
        sys.exit(f"needs {src_t100} and {src_avia}")
    pages = airport_pages(src_t100, src_avia)
    AIRPORT_PAGES.write_text(json.dumps(pages, indent=1) + "\n")
    print(f"{AIRPORT_PAGES.relative_to(airports.ROOT)}: " + ", ".join(f"{len(v.split()):,} {k}" for k, v in pages.items()))
    if opts.pages_only:
        return
    counts = make_snapshot(src_t100, src_avia, airports.T100_SNAPSHOT.parent)
    for name, n in counts.items():
        print(f"{name}: {n:,} rows")
    for p in (airports.T100_SNAPSHOT, airports.T_AVIA_SNAPSHOT):
        print(f"{p.relative_to(airports.ROOT)}: {p.stat().st_size / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
