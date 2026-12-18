"""Basemap layers drawn under the trails: land and coast, US state lines, runways (needs numpy, pillow, orjson).

Land: Natural Earth via world-atlas TopoJSON; states: us-atlas TopoJSON; both in ../t100/static/globe/vendor/.
Runways: ../airportcity/build/aero.geojsonseq (OSM aeroway features), filtered by box and cached in analysis/runways/.
Without those sibling projects (a GitHub Actions runner), ref/basemap/ stands in: the same TopoJSON files and, per
region, the runways near its top airports (airport_snapshot.py --basemap writes them).
"""
from __future__ import annotations

import json
import math
import sys
from functools import lru_cache
from pathlib import Path

import numpy as np
import orjson
from PIL import Image, ImageDraw, ImageFont

from style import FONT, THEMES

ROOT = Path(__file__).resolve().parent.parent
SNAPSHOT = ROOT / "ref" / "basemap"


def vendor_dir(sibling: Path) -> Path:
    """The TopoJSON folder: the T-100 project's when it is there, else the committed snapshot."""
    return sibling if sibling.exists() else SNAPSHOT


VENDOR = vendor_dir(ROOT.parent / "t100" / "static" / "globe" / "vendor")
LAND_50M, LAND_110M, STATES = VENDOR / "land-50m.json", VENDOR / "land-110m.json", VENDOR / "states-10m.json"
AERO_PATH = ROOT.parent / "airportcity" / "build" / "aero.geojsonseq"
RUNWAY_CACHE = ROOT / "analysis" / "runways"

LAND_FILL, COAST, STATE_LINE, RUNWAY = (8, 10, 9), (28, 36, 32), (26, 31, 29), (106, 106, 106)
LAYERS = ("land", "states", "runways")


def _decode_arcs(topo: dict) -> list[list[tuple[float, float]]]:
    tr = topo.get("transform")
    arcs = []
    for arc in topo["arcs"]:
        if tr:
            (sx, sy), (tx, ty) = tr["scale"], tr["translate"]
            pts, x, y = [], 0, 0
            for dx, dy in arc:
                x += dx
                y += dy
                pts.append((x * sx + tx, y * sy + ty))
        else:
            pts = [(float(a), float(b)) for a, b in arc]
        arcs.append(pts)
    return arcs


def _ring(arcs, idxs):
    out = []
    for k, i in enumerate(idxs):
        pts = arcs[i] if i >= 0 else arcs[~i][::-1]
        out.extend(pts if k == 0 else pts[1:])
    return out


@lru_cache(maxsize=8)
def _topo(path: Path) -> tuple[dict, list]:
    topo = json.loads(Path(path).read_text())
    return topo, _decode_arcs(topo)


def topo_features(path: Path, obj: str) -> list[list[list[tuple[float, float]]]]:
    """Polygons as lists of rings (outer first), lines as one-element lists, all in lon/lat."""
    topo, arcs = _topo(Path(path))
    out = []
    for g in topo["objects"][obj]["geometries"]:
        t, a = g["type"], g.get("arcs")
        if t == "Polygon":
            out.append([_ring(arcs, r) for r in a])
        elif t == "MultiPolygon":
            out.extend([_ring(arcs, r) for r in poly] for poly in a)
        elif t == "LineString":
            out.append([_ring(arcs, a)])
        elif t == "MultiLineString":
            out.extend([_ring(arcs, ln)] for ln in a)
    return out


def state_lines(path: Path = STATES) -> list[list[tuple[float, float]]]:
    """Borders between two states (arcs used by more than one state), without coasts or national borders."""
    topo, arcs = _topo(Path(path))
    uses: dict[int, int] = {}

    def walk(a):
        if isinstance(a, int):
            k = a if a >= 0 else ~a
            uses[k] = uses.get(k, 0) + 1
        else:
            for b in a:
                walk(b)

    for g in topo["objects"]["states"]["geometries"]:
        walk(g.get("arcs", []))
    return [arcs[k] for k, n in uses.items() if n > 1]


def _cache_name(bbox) -> str:
    return "runways_" + "_".join(f"{v:.3f}" for v in bbox) + ".json"


def _snapshot_runways(bbox, snapshot: Path) -> list[list[tuple[float, float]]]:
    w, s, e, n = bbox
    out, seen = [], set()
    for f in sorted(Path(snapshot).glob("runways-*.json")):
        for ln in json.loads(f.read_text()):
            key = tuple(map(tuple, ln))
            if key not in seen and any(w <= x <= e and s <= y <= n for x, y in ln):
                seen.add(key)
                out.append([(float(x), float(y)) for x, y in ln])
    return out


def runways(bbox, src: Path = AERO_PATH, cache_dir: Path = RUNWAY_CACHE,
            snapshot: Path | None = None) -> list[list[tuple[float, float]]]:
    """Runway centrelines (or outlines) with any vertex inside bbox. Without src, the committed snapshot's runways
    (only those near each region's top airports)."""
    cache = Path(cache_dir) / _cache_name(bbox)
    if cache.exists():
        return [[tuple(p) for p in ln] for ln in json.loads(cache.read_text())]
    src = Path(src)
    if not src.exists():
        snapshot = SNAPSHOT if snapshot is None else snapshot
        if list(Path(snapshot).glob("runways-*.json")):
            return _snapshot_runways(bbox, snapshot)
        print(f"warning: runway source {src} not found; drawing no runways", file=sys.stderr)
        return []
    w, s, e, n = bbox
    out = []
    with src.open("rb") as f:
        for line in f:
            if b'"runway"' not in line:
                continue
            feat = orjson.loads(line.lstrip(b"\x1e"))
            if (feat.get("properties") or {}).get("aeroway") != "runway":
                continue
            geom = feat.get("geometry") or {}
            t, c = geom.get("type"), geom.get("coordinates")
            parts = {"LineString": [c], "MultiLineString": c, "Polygon": c[:1] if c else [],
                     "MultiPolygon": [p[0] for p in c] if c else []}.get(t, [])
            for ln in parts:
                if any(w <= x <= e and s <= y <= n for x, y in ln):
                    out.append([(float(x), float(y)) for x, y in ln])
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(out))
    return out


def _bbox_hits(ring, bbox, margin):
    w, s, e, n = bbox
    xs = [p[0] for p in ring]
    ys = [p[1] for p in ring]
    return max(xs) >= w - margin and min(xs) <= e + margin and max(ys) >= s - margin and min(ys) <= n + margin


def _near_any(ln, airports, km: float) -> bool:
    x, y = ln[len(ln) // 2]
    k = math.cos(math.radians(y))
    return any(math.hypot((lat - y) * 111.32, (lon - x) * 111.32 * k) <= km for _, lat, lon in airports)


def draw(layers, bbox, transformer, extent, width: int, height: int, *, aero: Path = AERO_PATH,
         cache_dir: Path = RUNWAY_CACHE, land_path: Path | None = None, states_path: Path = STATES,
         theme: str | None = None, airports=None, runway_km: float = 6.0) -> np.ndarray:
    """The basemap as an HxWx3 uint8 image in the render's projection.
    theme ("light"/"dark", from style.THEMES): theme background, coastline and state lines in the line colour (no
    land fill), runways in ink. airports [(code, lat, lon)]: draw only runways within runway_km of one of them."""
    x0, y0, x1, y1 = extent
    th = THEMES[theme] if theme else None
    land_fill, coast, state_line, runway = (None, th["line"], th["line"], th["ink"]) if th else \
        (LAND_FILL, COAST, STATE_LINE, RUNWAY)
    img = Image.new("RGB", (width, height), th["bg"] if th else (0, 0, 0))
    d = ImageDraw.Draw(img)
    margin = max(bbox[2] - bbox[0], bbox[3] - bbox[1]) * 0.5

    def px(pts):
        xs, ys = transformer.transform([p[0] for p in pts], [p[1] for p in pts])
        xs = (np.asarray(xs) - x0) / (x1 - x0) * width
        ys = (y1 - np.asarray(ys)) / (y1 - y0) * height
        ok = np.isfinite(xs) & np.isfinite(ys)
        return list(zip(xs[ok].tolist(), ys[ok].tolist()))

    if "land" in layers:
        path = land_path or (LAND_50M if bbox[2] - bbox[0] < 20 else LAND_110M)
        if path.exists():
            for poly in topo_features(path, "land"):
                if not _bbox_hits(poly[0], bbox, margin):
                    continue
                outer = px(poly[0])
                if len(outer) >= 3:
                    if land_fill:
                        d.polygon(outer, fill=land_fill, outline=coast)
                    else:
                        d.line(outer + outer[:1], fill=coast, width=1)
                for hole in poly[1:]:
                    h = px(hole)
                    if len(h) >= 3:
                        if land_fill:
                            d.polygon(h, fill=(0, 0, 0), outline=coast)
                        else:
                            d.line(h + h[:1], fill=coast, width=1)
        else:
            print(f"warning: land file {path} not found", file=sys.stderr)
    if "states" in layers:
        if Path(states_path).exists():
            for ln in state_lines(states_path):
                if _bbox_hits(ln, bbox, margin):
                    p = px(ln)
                    if len(p) >= 2:
                        d.line(p, fill=state_line, width=1)
        else:
            print(f"warning: states file {states_path} not found", file=sys.stderr)
    if "runways" in layers:
        m_per_px = (x1 - x0) / width
        lw = 2 if 100 / m_per_px >= 2 else 1
        for ln in runways(bbox, aero, cache_dir):
            if airports is not None and not _near_any(ln, airports, runway_km):
                continue
            p = px(ln)
            if len(p) >= 2:
                d.line(p, fill=runway, width=lw)
    return np.asarray(img)


def draw_labels(img: Image.Image, labels, transformer, extent, theme: str, size: int) -> list[tuple]:
    """IATA codes in B612 Mono beside their airports, in the theme's muted colour with a halo of the background.
    Each label tries the right, left, above and below of its point and is skipped if all four collide.
    Returns the boxes drawn."""
    th = THEMES[theme]
    font = ImageFont.truetype(str(FONT), size)
    d = ImageDraw.Draw(img)
    x0, y0, x1, y1 = extent
    w, h = img.size
    placed: list[tuple] = []
    halo = max(2, size // 6)
    for code, lat, lon in labels:
        X, Y = transformer.transform(lon, lat)
        u, v = (X - x0) / (x1 - x0) * w, (y1 - Y) / (y1 - y0) * h
        if not (0 <= u < w and 0 <= v < h):
            continue
        l, t, r, b = d.textbbox((0, 0), code, font=font)
        tw, tht = r - l, b - t
        gap = size // 2
        for ox, oy in ((gap, -tht / 2), (-gap - tw, -tht / 2), (-tw / 2, -gap - tht), (-tw / 2, gap)):
            box = (u + ox - halo, v + oy - halo, u + ox + tw + halo, v + oy + tht + halo)
            if any(not (box[2] <= q[0] or q[2] <= box[0] or box[3] <= q[1] or q[3] <= box[1]) for q in placed):
                continue
            d.text((u + ox - l, v + oy - t), code, font=font, fill=th["muted"], stroke_width=halo,
                   stroke_fill=th["bg"])
            placed.append(box)
            break
    return placed


def parse_layers(s: str | None) -> list[str]:
    if not s:
        return []
    layers = [v.strip() for v in s.split(",") if v.strip()]
    bad = [v for v in layers if v not in LAYERS]
    if bad:
        raise ValueError(f"unknown basemap layer(s) {', '.join(bad)}; choose from {', '.join(LAYERS)}")
    return layers


def draw_key(img: Image.Image, items: list[tuple[str, tuple]], theme: str, size: int) -> None:
    """A key of coloured strokes and labels [(label, rgb)] in the bottom-left corner, in B612 Mono."""
    th = THEMES[theme]
    d = ImageDraw.Draw(img)
    font = ImageFont.truetype(str(FONT), max(10, int(size * 0.8)))
    halo = max(1, size // 8)
    step = int(size * 1.4)
    x0, y = size, img.size[1] - size - step * len(items)
    for label, colour in items:
        d.line([(x0, y + step // 2), (x0 + size * 2, y + step // 2)], fill=tuple(int(v) for v in colour),
               width=max(3, size // 4))
        d.text((x0 + size * 2 + size // 2, y + step // 2), label, font=font, fill=th["ink"], anchor="lm",
               stroke_width=halo, stroke_fill=th["bg"])
        y += step


def draw_title(img: Image.Image, title: str, theme: str, size: int) -> None:
    """A title in the top-left corner, in B612 Mono, in the theme's ink with a halo of the background."""
    th = THEMES[theme]
    d = ImageDraw.Draw(img)
    font = ImageFont.truetype(str(FONT), int(size * 1.2))
    d.text((size, size), title, font=font, fill=th["ink"], stroke_width=max(1, size // 6), stroke_fill=th["bg"])


def draw_legend(img: Image.Image, scale: str, theme: str, size: int) -> None:
    """A small altitude bar in the bottom-left corner, labelled in B612 Mono."""
    from style import alt_colours, legend_range
    th = THEMES[theme]
    w, h = img.size
    lo, hi = legend_range(scale)
    bar_w, bar_h = max(120, w // 6), max(6, size // 2)
    x0, y0 = size, h - size * 3
    cols = alt_colours(np.linspace(lo, hi, bar_w), scale)
    d = ImageDraw.Draw(img)
    for i, c in enumerate(cols):
        d.line([(x0 + i, y0), (x0 + i, y0 + bar_h)], fill=tuple(int(v) for v in c))
    font = ImageFont.truetype(str(FONT), max(10, int(size * 0.8)))
    halo = max(1, size // 8)
    d.text((x0, y0 + bar_h + 3), f"{lo:,.0f} ft", font=font, fill=th["muted"], stroke_width=halo, stroke_fill=th["bg"])
    d.text((x0 + bar_w, y0 + bar_h + 3), f"{hi:,.0f} ft", font=font, fill=th["muted"], anchor="ra",
           stroke_width=halo, stroke_fill=th["bg"])
