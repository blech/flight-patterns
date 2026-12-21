"""Major airports, city areas and time zones, from the T-100 project's databases (stdlib only).

US: busiest airports by passengers in t100.db `airport_dir_year`, grouped by BTS city market (`airport_market`).
Europe: busiest reporting airports by passengers in t_avia.db `pair_year`, grouped by distance.
Northeast Asia (neasia: Japan and South Korea): ref/neasia-airports.csv, from MLIT's yearly and KAC's monthly
tables (scripts/neasia_airports.py), grouped by distance like Europe.
Coordinates and Olson time zones come from t100.db `openflights_airports`.
Without ../t100, the committed snapshots in ref/ stand in (scripts/airport_snapshot.py).
"""
from __future__ import annotations

import csv
import math
import sqlite3
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import region_config

ROOT = Path(__file__).resolve().parent.parent
T100_SOURCE = ROOT.parent / "t100" / "t100.db"
T_AVIA_SOURCE = ROOT.parent / "t100" / "t_avia.db"
# the parts of both that this project reads, committed for machines without ../t100 (scripts/airport_snapshot.py)
T100_SNAPSHOT = ROOT / "ref" / "t100-snapshot.db"
T_AVIA_SNAPSHOT = ROOT / "ref" / "t_avia-snapshot.db"


def _pick(source: Path, snapshot: Path) -> Path:
    """The full database when it is there, else the committed snapshot."""
    return source if source.exists() else snapshot


T100_DB = _pick(T100_SOURCE, T100_SNAPSHOT)
T_AVIA_DB = _pick(T_AVIA_SOURCE, T_AVIA_SNAPSHOT)
NEASIA_CSV = ROOT / "ref" / "neasia-airports.csv"

# the clip boxes (west, south, east, north) of the regions with an airport ranking, from regions.json
REGION_BBOX = region_config.ranked()
RANKING = {name: region_config.REGIONS[name]["airports"] for name in REGION_BBOX}  # t100, t_avia or neasia
FREIGHT_REGIONS = tuple(r for r in REGION_BBOX if RANKING[r] in region_config.FREIGHT_RANKINGS)  # by="freight"
US_YEAR, EUROPE_YEAR = 2025, 2024  # newest full year in each database (t_avia's 2025 is UK only)


@dataclass
class Airport:
    code: str
    name: str
    lat: float
    lon: float
    tz: str
    area: str
    area_name: str
    region: str
    passengers: int


def connect(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)


def km_between(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 6371.0088 * 2 * math.asin(min(1.0, math.sqrt(a)))


@lru_cache(maxsize=4)
def _openflights(t100_db: Path) -> dict[str, tuple]:
    con = connect(t100_db)
    rows = con.execute("SELECT iata_code, name, city, latitude, longitude, tz FROM openflights_airports "
                       "WHERE iata_code IS NOT NULL AND iata_code NOT IN ('', '\\N') "
                       "AND tz IS NOT NULL AND tz NOT IN ('', '\\N')").fetchall()
    con.close()
    return {r[0]: r[1:] for r in rows}


@lru_cache(maxsize=4)
def _elevations(t100_db: Path) -> dict[str, float]:
    """Field elevation in feet of each openflights airport (0 where unknown)."""
    con = connect(t100_db)
    rows = con.execute("SELECT iata_code, altitude FROM openflights_airports "
                       "WHERE iata_code IS NOT NULL AND iata_code NOT IN ('', '\\N')").fetchall()
    con.close()
    return {c: float(a) if isinstance(a, (int, float)) else 0.0 for c, a in rows}


@lru_cache(maxsize=None)
def field_elevations(t100_db: Path | None = None) -> dict[str, float]:
    """Field elevation in feet of each openflights airport by IATA code (0 where unknown)."""
    return _elevations(t100_db or T100_DB)


def _busiest_us(t100_db: Path, by: str = "passengers") -> list[tuple[str, int]]:
    col = {"passengers": "passengers", "freight": "freight"}[by]
    con = connect(t100_db)
    rows = con.execute(f"SELECT airport, COALESCE({col}_out, 0) + COALESCE({col}_in, 0) AS p "
                       "FROM airport_dir_year WHERE year = ? ORDER BY p DESC", (US_YEAR,)).fetchall()
    con.close()
    return rows


def _busiest_europe(t_avia_db: Path) -> list[tuple[str, int]]:
    con = connect(t_avia_db)
    rows = con.execute(
        "SELECT x, SUM(p) AS s FROM ("
        " SELECT a AS x, passengers AS p FROM pair_year WHERE year = ?"
        " UNION ALL SELECT b, passengers FROM pair_year WHERE year = ?)"
        " WHERE x IN (SELECT code FROM airport_info WHERE reporting = 1)"
        " GROUP BY x ORDER BY s DESC", (EUROPE_YEAR, EUROPE_YEAR)).fetchall()
    con.close()
    return rows


def _busiest_neasia(by: str = "passengers", path: Path = NEASIA_CSV) -> list[tuple[str, int]]:
    col = {"passengers": "passengers", "freight": "cargo_t"}[by]
    with path.open(encoding="utf-8") as f:
        rows = [(r["code"], int(r[col] or 0)) for r in csv.DictReader(f)]
    return sorted(rows, key=lambda r: -r[1])


def region_for(lon: float, lat: float) -> str:
    """The region whose box holds a point: the first of REGION_BBOX, else the US west of 30°W and Europe east."""
    for region, (w, s, e, n) in REGION_BBOX.items():
        if w <= lon <= e and s <= lat <= n:
            return region
    return "us" if lon < -30 else "europe"


def _t_avia_coords(t_avia_db: Path) -> dict[str, tuple]:
    con = connect(t_avia_db)
    rows = con.execute("SELECT code, name, city, latitude, longitude FROM airport_info "
                       "WHERE latitude IS NOT NULL AND longitude IS NOT NULL").fetchall()
    con.close()
    return {r[0]: r[1:] for r in rows}


def _us_markets(t100_db: Path) -> dict[str, tuple[str, str]]:
    con = connect(t100_db)
    rows = con.execute("SELECT a.code, a.market_id, m.name FROM airport_market a "
                       "LEFT JOIN market_name m ON m.market_id = a.market_id").fetchall()
    con.close()
    return {code: (mid, name) for code, mid, name in rows}


def major_airports(region: str, t100_db: Path = T100_DB, t_avia_db: Path = T_AVIA_DB, n: int = 100,
                   europe_area_km: float = 60.0, by: str = "passengers") -> list[Airport]:
    """The n busiest airports in a region, busiest first. by="freight" ranks US and neasia airports by freight
    instead (Europe has passengers only); Airport.passengers then holds the freight figure."""
    of = _openflights(t100_db)
    w, s, e, nn = REGION_BBOX[region]
    ranking = RANKING[region]
    if ranking == "t100":
        ranked = _busiest_us(t100_db, by)
    elif ranking == "neasia":
        ranked = _busiest_neasia(by)
    else:
        ranked = _busiest_europe(t_avia_db)
    extra = _t_avia_coords(t_avia_db) if ranking == "t_avia" else {}
    out: list[Airport] = []
    missing = []
    for code, pax in ranked:
        if code in of:
            name, city, lat, lon, tz = of[code]
        elif code in extra:  # newer airports openflights lacks (IST, BER)
            name, city, lat, lon = extra[code]
            tz = tz_near(lat, lon, t100_db)
            of = {**of, code: (name, city, lat, lon, tz)}
        else:
            missing.append(code)
            continue
        if not (w <= lon <= e and s <= lat <= nn):
            continue
        out.append(Airport(code, name, lat, lon, tz, "", "", region, int(pax or 0)))
        if len(out) == n:
            break
    if missing:
        print(f"warning: no coordinates or time zone for {', '.join(missing[:10])}"
              f"{' …' if len(missing) > 10 else ''}; skipped", file=sys.stderr)

    if ranking == "t100":  # BTS city markets
        markets = _us_markets(t100_db)
        for a in out:
            a.area, a.area_name = markets.get(a.code, (a.code, of[a.code][1]))
            a.area_name = a.area_name or of[a.code][1]
    else:
        # single-linkage groups within europe_area_km (also neasia: Tokyo's HND and NRT are 58 km apart); out is busiest first, so a group's first member names it
        parent = list(range(len(out)))

        def find(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        for i in range(len(out)):
            for j in range(i + 1, len(out)):
                if km_between(out[i].lat, out[i].lon, out[j].lat, out[j].lon) <= europe_area_km:
                    ri, rj = find(i), find(j)
                    if ri != rj:
                        parent[max(ri, rj)] = min(ri, rj)
        for i, a in enumerate(out):
            head = out[find(i)]
            a.area, a.area_name = head.code, of[head.code][1]
    return out


def nearest(airports: list[Airport], lat: float, lon: float, max_km: float = 150) -> tuple[Airport | None, float]:
    best, best_km = None, math.inf
    for a in airports:
        d = km_between(lat, lon, a.lat, a.lon)
        if d < best_km:
            best, best_km = a, d
    return (best, best_km) if best_km <= max_km else (None, best_km)


def tz_near(lat: float, lon: float, t100_db: Path = T100_DB) -> str:
    """Time zone of the openflights airport nearest a point (for framing a box with no named airport)."""
    best, best_km = "UTC", math.inf
    for _, _, alat, alon, tz in _openflights(t100_db).values():
        if abs(alat - lat) > 5:
            continue
        d = km_between(lat, lon, alat, alon)
        if d < best_km:
            best, best_km = tz, d
    return best


LANDING_CELL = 0.1  # degrees: airports bucketed so a lookup checks only nearby cells


@lru_cache(maxsize=4)
def _airport_grid(t100_db: Path) -> dict[tuple[int, int], list[tuple[str, float, float]]]:
    grid: dict[tuple[int, int], list] = {}
    for code, (_, _, lat, lon, _) in _openflights(t100_db).items():
        grid.setdefault((int(lat // LANDING_CELL), int(lon // LANDING_CELL)), []).append((code, lat, lon))
    return grid


def landing_codes(lats, lons, alts, airports: list[Airport], t100_db: Path = T100_DB, max_km: float = 10.0,
                  max_alt: float = 2000.0) -> list[str | None]:
    """landing_code for many leg ends at once (cached by rounded position)."""
    cache: dict[tuple, str | None] = {}
    out = []
    for la, lo, al in zip(lats, lons, alts):
        if la != la or lo != lo:
            out.append(None)
            continue
        k = (round(la, 3), round(lo, 3), None if al != al else float(al))
        if k not in cache:
            cache[k] = landing_code(la, lo, al, airports, t100_db, max_km, max_alt)
        out.append(cache[k])
    return out


def landing_code(lat: float, lon: float, alt: float, airports: list[Airport], t100_db: Path = T100_DB,
                 max_km: float = 10.0, max_alt: float = 2000.0) -> str | None:
    """The airport a leg ended at: the nearest within max_km that the aircraft was no more than max_alt feet above
    (field elevation from openflights, so Denver and Aspen count), or any if it reported no altitude.
    Major airports are tried first, then every openflights airport."""
    elev = _elevations(Path(t100_db)) if Path(t100_db).exists() else {}

    def low(code: str) -> bool:
        return not (alt == alt and alt > elev.get(code, 0.0) + max_alt)

    ap, km = nearest([a for a in airports if low(a.code)], lat, lon, max_km)
    if ap is not None:
        return ap.code
    if not elev or (alt == alt and alt > max(elev.values()) + max_alt):
        return None
    grid = _airport_grid(Path(t100_db))
    reach = int(max_km / (111.0 * LANDING_CELL * max(math.cos(math.radians(lat)), 0.1))) + 1
    cy, cx = int(lat // LANDING_CELL), int(lon // LANDING_CELL)
    best, best_km = None, max_km
    for dy in range(-reach, reach + 1):
        for dx in range(-reach, reach + 1):
            for c, a, o in grid.get((cy + dy, cx + dx), ()):
                if not low(c):
                    continue
                d = km_between(lat, lon, a, o)
                if d <= best_km:
                    best, best_km = c, d
    return best


def airport_info(code: str, t100_db: Path = T100_DB) -> tuple | None:
    """(name, city, lat, lon, tz) of any openflights airport, or None."""
    if not Path(t100_db).exists():
        return None
    return _openflights(Path(t100_db)).get(code)


def airports_for_view(view: dict, n: int, t100_db: Path = T100_DB, t_avia_db: Path = T_AVIA_DB) -> list[tuple]:
    """(code, lat, lon) of the top n airports of the region a view is in (region_for its centre)."""
    w, s, e, nn = view["bbox"]
    region = region_for((w + e) / 2, (s + nn) / 2)
    return [(a.code, a.lat, a.lon) for a in major_airports(region, t100_db, t_avia_db, n)]
