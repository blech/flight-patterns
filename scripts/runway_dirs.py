"""Runway directions of an airport from OpenStreetMap (needs orjson).

Each `aeroway=runway` feature in ../airportcity/build/aero.geojsonseq with a two-number `ref` ("10L/28R", "01/19")
gives two directions: its bearing (line end to end; polygon outline: longest side) and the reverse, named by matching
the numbers (tens of degrees, magnetic, so within ~20° of true) to the bearings. Runways sharing a number (28L, 28R)
are one direction, their true headings averaged, and so are parallel runways numbered differently after magnetic
drift (ATL's 08/26, 09/27 and 10/28 become "08+09+10" and "26+27+28"). A one-way runway ("18") gives one direction. A direction is what a flow switch changes: SFO arriving on 28 or 19.
"""
from __future__ import annotations

import json
import math
import re
import sys
from functools import lru_cache
from pathlib import Path

import orjson

ROOT = Path(__file__).resolve().parent.parent
AERO_PATH = ROOT.parent / "airportcity" / "build" / "aero.geojsonseq"
CACHE = ROOT / "analysis" / "runway" / "dirs"
REF = re.compile(r"^\s*(\d{1,2})[LCR]?\s*(?:/\s*(\d{1,2})[LCR]?\s*)?$")  # "10L/28R", or "18" (one-way)
MERGE_DEG = 10.0  # numbers whose headings are this close are one direction (ATL's 08, 09 and 10)


def _km(lat1, lon1, lat2, lon2) -> float:
    k = math.cos(math.radians((lat1 + lat2) / 2))
    return math.hypot((lat2 - lat1) * 111.32, (lon2 - lon1) * 111.32 * k)


def _bearing(a, b) -> float:
    """True bearing from a to b, both (lon, lat), flat-earth (runway scale)."""
    k = math.cos(math.radians((a[1] + b[1]) / 2))
    return math.degrees(math.atan2((b[0] - a[0]) * k, b[1] - a[1])) % 360


@lru_cache(maxsize=2)
def _all_runways(src: Path) -> list[tuple[str, list]]:
    """(ref, centreline as two (lon, lat) ends) of every runway with a ref, read once per process."""
    out = []
    with open(src, "rb") as f:
        for line in f:
            if b'"runway"' not in line:
                continue
            feat = orjson.loads(line.lstrip(b"\x1e"))
            props = feat.get("properties") or {}
            if props.get("aeroway") != "runway" or not REF.match(str(props.get("ref", ""))):
                continue
            geom = feat.get("geometry") or {}
            t, c = geom.get("type"), geom.get("coordinates")
            if t == "LineString" and c and len(c) >= 2:
                ends = [c[0], c[-1]]
            elif t == "Polygon" and c and len(c[0]) >= 3:
                ring = c[0]
                sides = [(ring[i], ring[i + 1]) for i in range(len(ring) - 1)]
                p, q = max(sides, key=lambda s: _km(s[0][1], s[0][0], s[1][1], s[1][0]))
                # the longest side runs along the runway; shift it to the middle of the strip
                cx = sum(v[0] for v in ring[:-1]) / (len(ring) - 1)
                cy = sum(v[1] for v in ring[:-1]) / (len(ring) - 1)
                mx, my = (p[0] + q[0]) / 2, (p[1] + q[1]) / 2
                ends = [[p[0] + cx - mx, p[1] + cy - my], [q[0] + cx - mx, q[1] + cy - my]]
            else:
                continue
            out.append((str(props["ref"]), [[float(v) for v in e[:2]] for e in ends]))
    return out


def _near(lat, lon, src: Path, cache_dir: Path, radius_km: float) -> list[tuple[str, list]]:
    cache = Path(cache_dir) / f"runways_{lat:.3f}_{lon:.3f}_{radius_km:g}.json"
    if cache.exists():
        return [tuple(r) for r in json.loads(cache.read_text())]
    src = Path(src)
    if not src.exists():
        print(f"warning: runway source {src} not found; no runway directions", file=sys.stderr)
        return []
    out = [(ref, ends) for ref, ends in _all_runways(src)
           if min(_km(lat, lon, e[1], e[0]) for e in ends) <= radius_km]
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(out))
    return out


def directions(lat: float, lon: float, src: Path = AERO_PATH, cache_dir: Path = CACHE,
               radius_km: float = 5.0) -> dict[str, float]:
    """{"28": 297.9, "10": 117.9, …}: each runway number near the airport and its true heading."""
    sums: dict[str, list[float]] = {}
    for ref, (a, b) in _near(lat, lon, src, cache_dir, radius_km):
        n1, n2 = REF.match(ref).groups()
        brg = _bearing(a, b)
        off = lambda n, h: abs((int(n) * 10 - h + 180) % 360 - 180)
        if n2 is None:  # one-way: whichever way the number points
            pairs = [(n1, brg if off(n1, brg) <= off(n1, brg + 180) else (brg + 180) % 360)]
        else:  # n1 is the direction whose number is nearer the a->b bearing
            fwd, back = (n1, n2) if off(n1, brg) <= off(n2, brg) else (n2, n1)
            pairs = [(fwd, brg), (back, (brg + 180) % 360)]
        for name, h in pairs:
            s = sums.setdefault(name.zfill(2), [0.0, 0.0, 0])
            s[0] += math.sin(math.radians(h))
            s[1] += math.cos(math.radians(h))
            s[2] += 1
    heads = sorted((math.degrees(math.atan2(s, c)) % 360, k, n) for k, (s, c, n) in sums.items())
    groups: list[list] = []
    for h, k, n in heads:  # sorted by heading: join a number to the group just before it if close
        if groups and abs((h - groups[-1][-1][0] + 180) % 360 - 180) <= MERGE_DEG:
            groups[-1].append((h, k, n))
        else:
            groups.append([(h, k, n)])
    if len(groups) > 1 and abs((groups[0][0][0] - groups[-1][-1][0] + 180) % 360 - 180) <= MERGE_DEG:
        groups[0] = groups.pop() + groups[0]  # across north (35, 36, 01)
    out = {}
    for g in groups:
        sx = sum(n * math.sin(math.radians(h)) for h, _, n in g)
        cx = sum(n * math.cos(math.radians(h)) for h, _, n in g)
        out["+".join(sorted(k for _, k, _ in g))] = round(math.degrees(math.atan2(sx, cx)) % 360, 1)
    return out


def reach_km(lat: float, lon: float, src: Path = AERO_PATH, cache_dir: Path = CACHE,
             radius_km: float = 5.0) -> float:
    """Distance from the airport point to its farthest runway end (0 with no runways)."""
    return max((_km(lat, lon, e[1], e[0]) for _, ends in _near(lat, lon, src, cache_dir, radius_km) for e in ends),
               default=0.0)


def nearest(track: float, dirs: dict[str, float], tol: float = 25.0) -> str | None:
    """The direction a track (degrees true) lines up with, within tol, or None."""
    if track != track or not dirs:
        return None
    name, diff = min(((k, abs((track - h + 180) % 360 - 180)) for k, h in dirs.items()), key=lambda x: x[1])
    return name if diff <= tol else None
