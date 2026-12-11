# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = ["numpy", "pandas", "pyarrow>=17", "pyproj"]
# ///
"""Add hourly 250 hPa (about FL340) wind to player exports, for the jet stream layer.

Usage:
    uv run scripts/export_wind.py web/data/2026-12-08-us
    uv run scripts/export_wind.py web/data/2026-1[12]-*-us        # a month at once: about 3,400 calls

Fetches Open-Meteo's historical forecast (no key; https://open-meteo.com, CC BY 4.0) on a --step degree grid over
the view's box (widened by --pad degrees) for every UTC date the exports span, caching each date in --cache
(<cache>/250hPa-<date>-<step>.parquet), then resamples it into each export's projection and writes beside its chunks:
    wind-<h>.bin.gz   int8, hours x ny x nx x 2 (x, y): wind along the projection's x and y axes, so an arrow drawn
                      on the map points the way the air moves; knots = value / 127 * meta.wind.scale
and adds to its meta.json:
    "wind": {"file", "t0" (UTC s of the first hour), "step" (3600), "hours", "nx", "ny",
             "box" [x0, y0, x1, y1] (projected metres, the export's quant box; ny rows of nx cells, cell values at
             the cells' centres), "scale", "level", "source"}
The field fades to calm over the outer --pad of the fetched box, so the edge of the data doesn't show as a line.
Open-Meteo's free API allows 600 calls a minute and 5,000 an hour, a call being one point for up to 14 days: the
dates missing from the cache are fetched a run of consecutive dates per request, throttled. A 1.5° grid over the
US is about 1,100 points, so a fortnight takes about two minutes.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import math
import sys
import time
import urllib.error
import urllib.request
from datetime import date as Date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
from pyproj import Transformer

from flightgeo import VIEWS
from wind250 import to_table, url

LEVEL = 250
SCALE_KT = 254.0       # int8 127 = this many knots (2 kt steps)
CELL_M = 75_000        # projected cell size
BATCH = 100            # points per request
CALLS_PER_MIN = 500    # under Open-Meteo's 600


def span(meta: dict) -> tuple[float, float]:
    """The whole hours covering an export (a partial day's whole day)."""
    return (math.floor(meta["start"] / 3600) * 3600.0, math.ceil(meta.get("full_end", meta["end"]) / 3600) * 3600.0)


def utc_dates(start: float, end: float) -> list[str]:
    d0 = datetime.fromtimestamp(start, timezone.utc).date()
    d1 = datetime.fromtimestamp(end, timezone.utc).date()
    return [(d0 + timedelta(days=i)).isoformat() for i in range((d1 - d0).days + 1)]


def runs(dates) -> list[tuple[str, str]]:
    """ISO dates as sorted (first, last) runs of consecutive days."""
    out: list[tuple[str, str]] = []
    for d in sorted(set(dates)):
        if out and (Date.fromisoformat(d) - Date.fromisoformat(out[-1][1])).days == 1:
            out[-1] = (out[-1][0], d)
        else:
            out.append((d, d))
    return out


def grid(bbox, step: float, pad: float) -> tuple[np.ndarray, np.ndarray]:
    """Latitudes and longitudes of the fetch grid: the box widened by pad, on multiples of step."""
    w, s, e, n = bbox
    lons = np.arange(math.floor((w - pad) / step) * step, e + pad + step / 2, step)
    lats = np.arange(math.floor((s - pad) / step) * step, n + pad + step / 2, step)
    return np.round(lats, 4), np.round(lons, 4)


def fetch(first: str, last: str, lats: np.ndarray, lons: np.ndarray, log=print) -> pd.DataFrame:
    """UTC dates first..last on the grid, as wind250.to_table's long table: BATCH points a request, throttled to
    CALLS_PER_MIN (each point counts once per 14 days), waiting out a 429."""
    pts = [(float(la), float(lo)) for la in lats for lo in lons]
    weight = math.ceil(((Date.fromisoformat(last) - Date.fromisoformat(first)).days + 1) / 14)
    parts = []
    for i in range(0, len(pts), BATCH):
        b = pts[i:i + BATCH]
        la, lo = [p[0] for p in b], [p[1] for p in b]
        t0 = time.time()
        for attempt in range(5):
            try:
                with urllib.request.urlopen(url(la, lo, first, last), timeout=300) as r:
                    doc = json.load(r)
                break
            except urllib.error.HTTPError as e:
                if e.code != 429 or attempt == 4:
                    raise
                log("  rate limited; waiting 65 s")
                time.sleep(65)
        if isinstance(doc, dict) and doc.get("error"):
            sys.exit(f"Open-Meteo: {doc.get('reason')}")
        parts.append(to_table(doc, la, lo))
        log(f"  {first}..{last}: {min(i + BATCH, len(pts))}/{len(pts)} points")
        if i + BATCH < len(pts):
            time.sleep(max(0.0, len(b) * weight * 60 / CALLS_PER_MIN - (time.time() - t0)))
    return pd.concat(parts, ignore_index=True)


def cache_path(cache: Path, date: str, step: float) -> Path:
    return cache / f"{LEVEL}hPa-{date}-{step:g}.parquet"


def load_grid(dates, lats, lons, step: float, cache: Path | None, log=print) -> pd.DataFrame:
    """The grid for these UTC dates: from the cache, the rest fetched a run of consecutive dates at a time."""
    have = {}
    for d in dates:
        if cache and cache_path(cache, d, step).exists():
            have[d] = pd.read_parquet(cache_path(cache, d, step))
    for first, last in runs(d for d in dates if d not in have):
        df = fetch(first, last, lats, lons, log)
        day = pd.to_datetime(df["t"], unit="s", utc=True).dt.strftime("%Y-%m-%d")
        for d, part in df.groupby(day):
            have[d] = part.reset_index(drop=True)
            if cache:
                cache.mkdir(parents=True, exist_ok=True)
                have[d].to_parquet(cache_path(cache, d, step), index=False)
    return pd.concat([have[d] for d in dates if d in have], ignore_index=True)


def cube(df: pd.DataFrame, lats, lons, hours) -> tuple[np.ndarray, np.ndarray]:
    """u, v as arrays [hour, lat, lon] (knots); missing values 0."""
    t = df["t"].to_numpy()
    i = np.searchsorted(hours, t)
    j = np.searchsorted(lats, np.round(df["lat"].to_numpy(), 4))
    k = np.searchsorted(lons, np.round(df["lon"].to_numpy(), 4))
    ok = (i < len(hours)) & (hours[np.minimum(i, len(hours) - 1)] == t) & (j < len(lats)) & (k < len(lons))
    u = np.zeros((len(hours), len(lats), len(lons)))
    v = np.zeros_like(u)
    u[i[ok], j[ok], k[ok]] = np.nan_to_num(df["u"].to_numpy()[ok])
    v[i[ok], j[ok], k[ok]] = np.nan_to_num(df["v"].to_numpy()[ok])
    return u, v


def bilinear(a: np.ndarray, fy: np.ndarray, fx: np.ndarray) -> np.ndarray:
    """a[..., ny, nx] at fractional indices (fy, fx), each clipped into the grid."""
    ny, nx = a.shape[-2:]
    fy, fx = np.clip(fy, 0, ny - 1), np.clip(fx, 0, nx - 1)
    y0, x0 = np.minimum(fy.astype(int), ny - 2), np.minimum(fx.astype(int), nx - 2)
    wy, wx = fy - y0, fx - x0
    return (a[..., y0, x0] * (1 - wy) * (1 - wx) + a[..., y0, x0 + 1] * (1 - wy) * wx
            + a[..., y0 + 1, x0] * wy * (1 - wx) + a[..., y0 + 1, x0 + 1] * wy * wx)


def resample(u, v, lats, lons, proj: str, box, pad: float, cell: float = CELL_M):
    """The lat/lon cubes on a regular grid of cells over the projected box, as components along the projection's
    x and y axes, faded to calm over the outer pad degrees of the fetched grid. Returns wx, wy [hour, ny, nx]."""
    nx = max(2, round((box[2] - box[0]) / cell))
    ny = max(2, round((box[3] - box[1]) / cell))
    xs = box[0] + (np.arange(nx) + 0.5) * (box[2] - box[0]) / nx
    ys = box[1] + (np.arange(ny) + 0.5) * (box[3] - box[1]) / ny
    X, Y = np.meshgrid(xs, ys)
    inv = Transformer.from_crs(proj, "EPSG:4326", always_xy=True)
    fwd = Transformer.from_crs("EPSG:4326", proj, always_xy=True)
    lo, la = (np.asarray(a) for a in inv.transform(X, Y))
    fx = (lo - lons[0]) / (lons[1] - lons[0])
    fy = (la - lats[0]) / (lats[1] - lats[0])
    uu, vv = bilinear(u, fy, fx), bilinear(v, fy, fx)
    # the projected directions of east and north at each cell
    d = 0.1
    ex, ey = (np.asarray(a) for a in fwd.transform(lo + d, la))
    nx_, ny_ = (np.asarray(a) for a in fwd.transform(lo, la + d))
    ex, ey, nx_, ny_ = ex - X, ey - Y, nx_ - X, ny_ - Y
    el, nl = np.hypot(ex, ey), np.hypot(nx_, ny_)
    wx = uu * ex / el + vv * nx_ / nl
    wy = uu * ey / el + vv * ny_ / nl
    # smoothstep from calm at the fetched grid's edge to full strength pad degrees in
    edge = np.minimum.reduce([lo - lons[0], lons[-1] - lo, la - lats[0], lats[-1] - la]) / max(pad, 1e-9)
    taper = np.clip(edge, 0, 1)
    taper = taper * taper * (3 - 2 * taper)
    return wx * taper, wy * taper


def export(folder: Path, step: float, pad: float, cache: Path | None, log=print) -> dict:
    """Write folder's wind file and add "wind" to its meta.json."""
    meta_path = folder / "meta.json"
    meta = json.loads(meta_path.read_text())
    t0, t1 = span(meta)
    hours = np.arange(t0, t1 + 1, 3600, dtype=np.float64)
    lats, lons = grid(VIEWS[meta["view"]]["bbox"], step, pad)
    df = load_grid(utc_dates(t0, t1), lats, lons, step, cache, log)
    u, v = cube(df, lats, lons, hours)
    box = meta["quant"]
    wx, wy = resample(u, v, lats, lons, meta["proj"], box, pad)
    ny, nx = wx.shape[1:]
    q = np.clip(np.round(np.stack([wx, wy], axis=-1) / SCALE_KT * 127), -127, 127).astype(np.int8)
    data = gzip.compress(q.tobytes(), 6, mtime=0)
    name = f"wind-{hashlib.sha1(data).hexdigest()[:10]}.bin.gz"
    for old in folder.glob("wind-*.bin.gz"):
        old.unlink()
    (folder / name).write_bytes(data)
    meta["wind"] = dict(file=name, t0=t0, step=3600, hours=len(hours), nx=int(nx), ny=int(ny), box=list(box),
                        scale=SCALE_KT, level=LEVEL, source=f"Open-Meteo historical forecast, {step:g}° grid")
    meta_path.write_text(json.dumps(meta, separators=(",", ":")))
    log(f"{folder.name}: {len(hours)} hours, {nx}x{ny} cells, {len(data) / 1e3:.0f} kB, "
        f"max {np.hypot(wx, wy).max():.0f} kt")
    return meta["wind"]


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("exports", type=Path, nargs="+", help="export folders from export_web.py")
    ap.add_argument("--step", type=float, default=1.5, help="fetch grid spacing, degrees (default 1.5)")
    ap.add_argument("--pad", type=float, default=4.0,
                    help="widen the view's box by this many degrees; the field fades out over it (default 4)")
    ap.add_argument("--cache", default="analysis/wind", help="folder for fetched dates (default analysis/wind; "
                                                             "'' for none)")
    opts = ap.parse_args(argv)
    cache = Path(opts.cache) if opts.cache else None
    log = lambda m: print(m, file=sys.stderr)  # noqa: E731
    metas = {f: json.loads((f / "meta.json").read_text()) for f in opts.exports}
    # every UTC date any export needs, fetched up front so consecutive days share requests (one view at a time)
    for view in sorted({m["view"] for m in metas.values()}):
        dates = sorted({d for m in metas.values() if m["view"] == view for d in utc_dates(*span(m))})
        load_grid(dates, *grid(VIEWS[view]["bbox"], opts.step, opts.pad), opts.step, cache, log)
    for folder in opts.exports:
        export(folder, opts.step, opts.pad, cache, log)


if __name__ == "__main__":
    main()
