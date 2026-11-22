"""Shared geography helpers for the render and analysis scripts (needs numpy, pyproj)."""
from __future__ import annotations

from datetime import date, datetime, time as dtime, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np
from pyproj import Transformer

# view: (west, south, east, north) of the framed area; proj: target CRS; tz: default clock/day time zone.
VIEWS = {
    "us": {"bbox": (-127.0, 22.0, -64.0, 51.0), "proj": "EPSG:5070", "tz": "America/New_York"},  # CONUS Albers
    "europe": {"bbox": (-15.0, 34.0, 35.0, 64.0), "proj": "EPSG:3035", "tz": "Europe/London"},  # ETRS89 LAEA
    "world": {"bbox": (-180.0, -60.0, 180.0, 80.0), "proj": "EPSG:8857", "tz": "UTC"},  # Equal Earth
}


def parse_time(s: str | None) -> float | None:
    if s is None:
        return None
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def local_day_window(day: str, day_start: str, tz: ZoneInfo) -> tuple[float, float]:
    """One local day starting at day_start (e.g. 03:00), as UTC unix seconds.
    Built from local wall-clock times so it stays at the same hour across DST changes."""
    d = date.fromisoformat(day)
    h, m = (int(v) for v in day_start.split(":"))
    start = datetime.combine(d, dtime(h, m), tzinfo=tz)
    end = datetime.combine(d + timedelta(days=1), dtime(h, m), tzinfo=tz)
    return start.timestamp(), end.timestamp()


def view_extent(bbox, transformer) -> tuple[float, float, float, float]:
    """Projected envelope of the bbox edges (densified, since edges curve)."""
    w, s, e, n = bbox
    k = 200
    lons = np.concatenate([np.linspace(w, e, k), np.full(k, e), np.linspace(e, w, k), np.full(k, w)])
    lats = np.concatenate([np.full(k, s), np.linspace(s, n, k), np.full(k, n), np.linspace(n, s, k)])
    xs, ys = transformer.transform(lons, lats)
    return float(np.min(xs)), float(np.min(ys)), float(np.max(xs)), float(np.max(ys))


def parse_bbox(s: str) -> tuple[float, float, float, float]:
    """'W,S,E,N' in degrees."""
    try:
        v = tuple(float(x) for x in s.split(","))
    except ValueError:
        raise ValueError(f"bbox must be four numbers W,S,E,N: {s!r}") from None
    if len(v) != 4 or not (v[0] < v[2] and v[1] < v[3]):
        raise ValueError(f"bbox must be W,S,E,N with W<E and S<N: {s!r}")
    return v


def bbox_view(bbox: tuple[float, float, float, float]) -> dict:
    """A view framing bbox, in a Lambert azimuthal equal-area projection centred on it."""
    w, s, e, n = bbox
    lat0, lon0 = (s + n) / 2, (w + e) / 2
    return {"bbox": tuple(bbox), "proj": f"+proj=laea +lat_0={lat0:g} +lon_0={lon0:g} +datum=WGS84 +units=m",
            "tz": None}


def transformer_for(view: dict) -> Transformer:
    return Transformer.from_crs("EPSG:4326", view["proj"], always_xy=True)


def metres_per_pixel(view: dict, width: int) -> float:
    x0, _, x1, _ = view_extent(view["bbox"], transformer_for(view))
    return (x1 - x0) / width
