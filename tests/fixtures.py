"""Synthetic flight data for tests: Parquet in the converter's schema, racetracks and straight legs."""
from __future__ import annotations

import math
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from traces_to_parquet import SCHEMA

KM_PER_DEG = 111.32


def _row(leg_id, icao, t, lat, lon, alt, track, category="A3", callsign="TST1"):
    return dict(leg_id=leg_id, icao=icao, t=float(t), lon=float(lon), lat=float(lat), alt=alt, gs=230.0,
                track=None if track is None else float(track % 360), on_ground=False, callsign=callsign,
                category=category, type="A320", reg="N1")


def write_parquet(dirpath: Path, rows: list[dict]) -> Path:
    dirpath = Path(dirpath)
    dirpath.mkdir(parents=True, exist_ok=True)
    cols = {name: [r[name] for r in rows] for name in SCHEMA.names}
    pq.write_table(pa.Table.from_pydict(cols, schema=SCHEMA), dirpath / "part-00.parquet")
    return dirpath


def path_rows(points, t0, step_s, leg_id, icao, alt, **kw):
    """points: list of (x_km, y_km, heading_deg) around an origin; converted to rows at lat0/lon0 given in kw."""
    lat0, lon0 = kw.pop("lat0"), kw.pop("lon0")
    no_track = kw.pop("no_track", False)
    out = []
    for k, (x, y, h) in enumerate(points):
        lat = lat0 + y / KM_PER_DEG
        lon = lon0 + x / (KM_PER_DEG * math.cos(math.radians(lat0)))
        out.append(_row(leg_id, icao, t0 + k * step_s, lat, lon, alt, None if no_track else h, **kw))
    return out


def racetrack_points(circuits, period_s=240, step_s=4, speed_kmh=426, direction="R"):
    """Standard hold: straight, 180° turn, straight, 180° turn; one circuit takes period_s."""
    v = speed_kmh / 3600  # km/s
    quarter = period_s / 4
    straight = v * quarter
    r = straight / math.pi
    sign = 1 if direction == "R" else -1
    pts = []
    n = int(circuits * period_s / step_s)
    for k in range(n + 1):
        s = (k * step_s) % period_s
        c = int(k * step_s // period_s)
        if s < quarter:            # northbound straight on x=0
            x, y, h = 0.0, v * s, 0.0
        elif s < 2 * quarter:      # turn (right: through east)
            a = (s - quarter) / quarter * math.pi
            x, y, h = sign * (r - r * math.cos(a)), straight + r * math.sin(a), sign * math.degrees(a)
        elif s < 3 * quarter:      # southbound straight on x = ±2r
            x, y, h = sign * 2 * r, straight - v * (s - 2 * quarter), 180.0
        else:                      # turn back
            a = (s - 3 * quarter) / quarter * math.pi
            x, y, h = sign * (r + r * math.cos(a)), -r * math.sin(a), 180 + sign * math.degrees(a)
        if k == n and c == circuits:
            x, y, h = 0.0, 0.0, 0.0
        pts.append((x, y, h))
    return pts


def racetrack(t0, lat, lon, alt, circuits, period_s=240, step_s=4, leg_id=1, icao="a00001", direction="R",
              lead_km=20.0, **kw):
    """A leg flying in from the south, holding `circuits` times near (lat, lon), then leaving north-east."""
    v = 426 / 3600
    pts = [(0.0, -lead_km + v * k * step_s, 0.0) for k in range(int(lead_km / v / step_s))]
    pts += racetrack_points(circuits, period_s, step_s, direction=direction)
    end = pts[-1]
    pts += [(end[0] + v * k * step_s * 0.707, end[1] + v * k * step_s * 0.707, 45.0) for k in range(1, 60)]
    return path_rows(pts, t0, step_s, leg_id, icao, alt, lat0=lat, lon0=lon, **kw)


def straight(t0, lat0, lon0, lat1, lon1, minutes, step_s=4, leg_id=2, icao="a00002", alt=35000, **kw):
    n = int(minutes * 60 / step_s)
    h = math.degrees(math.atan2((lon1 - lon0) * math.cos(math.radians(lat0)), lat1 - lat0)) % 360
    return [_row(leg_id, icao, t0 + k * step_s, lat0 + (lat1 - lat0) * k / n, lon0 + (lon1 - lon0) * k / n, alt, h,
                 **kw) for k in range(n + 1)]


T_NYC = 1763002800.0  # 2025-11-13 03:00 UTC (22:00 EST on the 12th)
JFK = (40.64, -73.78)


def nyc_fixture(dirpath: Path) -> Path:
    rows = racetrack(T_NYC, 40.9, -73.6, 12000, 3, leg_id=1, icao="a00001")
    rows += racetrack(T_NYC + 60, 40.9, -73.6, 13000, 3, leg_id=3, icao="a00003")
    rows += straight(T_NYC, 40.64, -73.78, 42.36, -71.0, 40, leg_id=2, icao="a00002")
    return write_parquet(dirpath, rows)


def write_trace(day_dir: Path, icao: str, base: float, points: list[tuple], reg="N1", typ="A320") -> Path:
    """A readsb trace_full file: points are (dt, lat, lon, alt, gs, track[, details])."""
    import gzip
    import json
    rows = []
    for k, p in enumerate(points):
        dt, lat, lon, alt, gs, track = p[:6]
        details = p[6] if len(p) > 6 else ({"flight": "TST1    ", "category": "A3"} if k == 0 else None)
        rows.append([dt, lat, lon, alt, gs, track, 0, 0, details])
    d = Path(day_dir) / "traces" / icao[-2:]
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"trace_full_{icao}.json"
    path.write_bytes(gzip.compress(json.dumps({"icao": icao, "timestamp": base, "r": reg, "t": typ,
                                               "trace": rows}).encode()))
    return path


def line_points(lat0, lon0, lat1, lon1, n=40, step=10, alt=30000):
    return [(k * step, lat0 + (lat1 - lat0) * k / (n - 1), lon0 + (lon1 - lon0) * k / (n - 1), alt, 450.0, 45.0)
            for k in range(n)]


def two_region_day(day_dir: Path, base: float = 1794528000.0) -> Path:
    """One aircraft over New York, one over London."""
    write_trace(day_dir, "a0000a", base, line_points(40.6, -74.0, 40.9, -73.5))
    write_trace(day_dir, "40000b", base, line_points(51.3, -0.6, 51.6, 0.2))
    return Path(day_dir)
