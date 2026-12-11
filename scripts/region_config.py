"""The regions, from regions.json at the repo root: the one place a region is defined (standard library only, so
any script can import it). web/regions.json links to the same file for the player.

Each region, in menu order:
  name, short   the player's label, and an optional shorter one for its region menu (report.py uses short or name)
  clip          (west, south, east, north) the converter keeps (traces_to_parquet.py --region), generous so ocean
                approaches and edge traffic are included; also the box airports.py ranks and finds airports in.
                null: no clipping (world)
  view          (west, south, east, north) the renderers and the player frame (flightgeo.VIEWS)
  proj          the view's equal-area projection, any pyproj CRS string
  tz            the local time zone: clocks, and the local day from 03:00 (renderers, update_web, the player)
  airports      the airport ranking: t100 (US DOT, passengers and freight), t_avia (Eurostat, passengers),
                neasia (ref/neasia-airports.csv, passengers and freight), or null for none
  daily         update_web.py exports it (and the Action publishes it)
Adding a region also needs lines in web/_redirects (tests/test_regions.py checks them).
"""
from __future__ import annotations

import json
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
PATH = ROOT / "regions.json"
RANKINGS = {"t100", "t_avia", "neasia"}
FREIGHT_RANKINGS = {"t100", "neasia"}  # rankings with freight figures (airports.major_airports(by="freight"))
DAY_START = dtime(3, 0)  # export_web's --day-start


def load(path: Path = PATH) -> dict[str, dict]:
    regions = json.loads(path.read_text())
    for name, r in regions.items():
        for key in ("name", "view", "proj", "tz"):
            if key not in r:
                raise ValueError(f"{path.name}: region {name} has no {key}")
        if r.get("airports") not in RANKINGS | {None}:
            raise ValueError(f"{path.name}: region {name}: unknown airports ranking {r['airports']!r}")
        ZoneInfo(r["tz"])  # fails on an unknown zone
        for key in ("clip", "view"):
            if r.get(key) is not None:
                r[key] = tuple(r[key])
    return regions


REGIONS = load()
DAILY = [name for name, r in REGIONS.items() if r.get("daily")]


def clip(name: str) -> tuple[float, float, float, float] | None:
    return REGIONS[name].get("clip")


def tz(name: str) -> str:
    return REGIONS[name]["tz"]


def ranked() -> dict[str, tuple[float, float, float, float]]:
    """The clip box of each region with an airport ranking, in order."""
    return {name: r["clip"] for name, r in REGIONS.items() if r.get("airports") and r.get("clip")}


def partial_hours(name: str, year: int | None = None) -> range:
    """How many hourly chunks a partial day has: from DAY_START local to the next 00:00 UTC, over the year's
    offsets (summer time adds one). 16-17 in the US, 21-22 in the UK, 6 in Japan."""
    zone = ZoneInfo(tz(name))
    year = year or date.today().year
    hours = set()
    for month in range(1, 13):
        start = datetime.combine(date(year, month, 15), DAY_START, tzinfo=zone).astimezone(timezone.utc)
        end = datetime.combine(start.date() + timedelta(days=1), dtime(0), tzinfo=timezone.utc)
        hours.add(round((end - start) / timedelta(hours=1)))
    return range(min(hours), max(hours) + 1)
