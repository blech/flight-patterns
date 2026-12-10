"""Shared geography helpers for the render and analysis scripts (needs numpy, pandas, pyproj)."""
from __future__ import annotations

import math
from datetime import date, datetime, time as dtime, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from pyproj import Transformer

# view: (west, south, east, north) of the framed area; proj: target CRS; tz: default clock/day time zone.
VIEWS = {
    "us": {"bbox": (-127.0, 22.0, -64.0, 51.0), "proj": "EPSG:5070", "tz": "America/New_York"},  # CONUS Albers
    "europe": {"bbox": (-15.0, 34.0, 35.0, 64.0), "proj": "EPSG:3035", "tz": "Europe/London"},  # ETRS89 LAEA
    # Japan and South Korea, one time zone (UTC+9); Lambert azimuthal equal-area centred on the box
    "neasia": {"bbox": (123.0, 24.0, 146.0, 46.0), "proj": "+proj=laea +lat_0=35 +lon_0=134.5 +datum=WGS84 +units=m",
               "tz": "Asia/Tokyo"},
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


def bbox_view(bbox: tuple[float, float, float, float], aspect: float | None = None) -> dict:
    """A view framing bbox, in a Lambert azimuthal equal-area projection centred on it; with aspect (width / height,
    e.g. 16/9), the frame is widened or heightened around the box to exactly that shape."""
    w, s, e, n = bbox
    lat0, lon0 = (s + n) / 2, (w + e) / 2
    return {"bbox": tuple(bbox), "proj": f"+proj=laea +lat_0={lat0:g} +lon_0={lon0:g} +datum=WGS84 +units=m",
            "tz": None, "aspect": aspect}


def extent_for(view: dict, transformer) -> tuple[float, float, float, float]:
    """The projected extent a render covers: the view's box, widened to its aspect if it has one."""
    x0, y0, x1, y1 = view_extent(view["bbox"], transformer)
    aspect = view.get("aspect")
    if aspect:
        cx, cy, w, h = (x0 + x1) / 2, (y0 + y1) / 2, x1 - x0, y1 - y0
        w, h = max(w, h * aspect), max(h, w / aspect)
        h = w / aspect
        x0, x1, y0, y1 = cx - w / 2, cx + w / 2, cy - h / 2, cy + h / 2
    return x0, y0, x1, y1


def parse_aspect(s: str | None) -> float | None:
    """'16:9' -> 1.777…"""
    if not s:
        return None
    a, _, b = s.partition(":")
    return float(a) / float(b)


def transformer_for(view: dict) -> Transformer:
    return Transformer.from_crs("EPSG:4326", view["proj"], always_xy=True)


def metres_per_pixel(view: dict, width: int) -> float:
    x0, _, x1, _ = view_extent(view["bbox"], transformer_for(view))
    return (x1 - x0) / width


def view_and_tz(view_name: str | None, bbox: str | None, tz_name: str | None, t100_db=None) -> tuple[dict, ZoneInfo]:
    """The view for --view or --bbox, and the time zone for its clock and --day: --tz if given, else the view's,
    else (for a box) that of the airport nearest its centre."""
    if bbox:
        view = bbox_view(parse_bbox(bbox))
    else:
        view = VIEWS[view_name or "us"]
    if tz_name:
        return view, ZoneInfo(tz_name)
    if view["tz"]:
        return view, ZoneInfo(view["tz"])
    from airports import T100_DB, tz_near
    w, s, e, n = view["bbox"]
    return view, ZoneInfo(tz_near((s + n) / 2, (w + e) / 2, t100_db or T100_DB))


def exposure_scale(view: dict, width: int, is_bbox: bool) -> float:
    """Multiplier for the movie's --exposure. Smaller pixels collect fewer position reports each: the preset views
    scale by width (tuned at 960 px); a --bbox scales by ground resolution relative to the us view at 960 px, so a
    given --exposure looks alike at any zoom."""
    if not is_bbox:
        return width / 960
    # Square root, not linear: a zoomed box over a busy area overlaps many tracks per pixel anyway, and the linear
    # ratio (~20x for New York) saturated every track to white.
    return math.sqrt(metres_per_pixel(VIEWS["us"], 960) / metres_per_pixel(view, width))


def hold_mask(icao, t, holds) -> np.ndarray:
    """True for points whose aircraft is inside one of its holds (holds: DataFrame with icao, t0, t1)."""
    if holds is None or len(holds) == 0:
        return np.zeros(len(t), dtype=bool)
    return span_mask(icao, t, holds["icao"], holds["t0"], holds["t1"])


def after_hold_mask(icao, t, holds) -> np.ndarray:
    """True for points between leaving a hold and landing (holds with land_t), excluding points while holding."""
    if holds is None or len(holds) == 0 or "land_t" not in holds:
        return np.zeros(len(t), dtype=bool)
    h = holds[holds["land_t"].notna()]
    return span_mask(icao, t, h["icao"], h["t1"], h["land_t"]) & ~hold_mask(icao, t, holds)


def span_mask(icao, t, span_icao, span_t0, span_t1) -> np.ndarray:
    """True for points of an aircraft inside one of its [t0, t1] spans."""
    icao = np.asarray(icao, dtype=object)
    t = np.asarray(t, dtype=float)
    mask = np.zeros(len(t), dtype=bool)
    if len(span_icao) == 0 or len(t) == 0:
        return mask
    codes, uniq = pd.factorize(icao)
    order = np.lexsort((t, codes))
    sc, st = codes[order], t[order]
    lo = np.searchsorted(sc, np.arange(len(uniq)), side="left")
    hi = np.searchsorted(sc, np.arange(len(uniq)), side="right")
    index = {k: i for i, k in enumerate(uniq)}
    hit = np.zeros(len(t), dtype=bool)
    for ic, t0, t1 in zip(span_icao, span_t0, span_t1):
        k = index.get(ic)
        if k is None:
            continue
        a, b = lo[k], hi[k]
        i = a + np.searchsorted(st[a:b], t0, side="left")
        j = a + np.searchsorted(st[a:b], t1, side="right")
        hit[i:j] = True
    mask[order] = hit
    return mask
