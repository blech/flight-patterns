import json
from pathlib import Path

import numpy as np
import pytest

from flightgeo import bbox_view, transformer_for, view_extent

ROOT = Path(__file__).resolve().parent.parent
VENDOR = ROOT.parent / "t100" / "static" / "globe" / "vendor"
AERO = ROOT.parent / "airportcity" / "build" / "aero.geojsonseq"
need_vendor = pytest.mark.skipif(not VENDOR.exists(), reason="../t100 vendor files not present")
need_aero = pytest.mark.skipif(not AERO.exists(), reason="../airportcity aero.geojsonseq not present")


def test_topo_quantized_delta(tmp_path):
    from basemap import topo_features
    topo = {"type": "Topology", "transform": {"scale": [0.5, 0.5], "translate": [10, 20]},
            "arcs": [[[0, 0], [2, 0], [0, 2]], [[4, 4], [-2, 0]]],
            "objects": {"x": {"type": "GeometryCollection",
                              "geometries": [{"type": "Polygon", "arcs": [[0, -2]]},
                                             {"type": "LineString", "arcs": [1]}]}}}
    p = tmp_path / "t.json"
    p.write_text(json.dumps(topo))
    feats = topo_features(p, "x")
    assert feats[0] == [[(10.0, 20.0), (11.0, 20.0), (11.0, 21.0), (12.0, 22.0)]]
    assert feats[1] == [[(12.0, 22.0), (11.0, 22.0)]]


def _contains(ring, x, y):
    inside = False
    for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


@need_vendor
def test_real_land_has_britain():
    from basemap import topo_features
    polys = topo_features(VENDOR / "land-50m.json", "land")
    assert any(_contains(p[0], -1.5, 52.5) for p in polys)


@need_vendor
def test_state_lines_interior_only():
    from basemap import state_lines
    lines = state_lines(VENDOR / "states-10m.json")
    assert max(x for ln in lines for x, _ in ln) < -67.5
    ny_pa = [ln for ln in lines if all(41.9 < y < 42.1 for _, y in ln)
             and max(x for x, _ in ln) - min(x for x, _ in ln) > 2]
    assert ny_pa


@need_aero
def test_runways_jfk(tmp_path):
    from basemap import runways
    bbox = (-73.85, 40.6, -73.74, 40.67)
    rw = runways(bbox, AERO, tmp_path)
    assert len(rw) >= 4
    assert list(tmp_path.glob("*.json"))
    assert runways(bbox, Path("/nonexistent"), tmp_path) == rw  # served from the cache


def _draw(bbox, layers, **kw):
    from basemap import draw
    view = bbox_view(bbox)
    tr = transformer_for(view)
    return draw(layers, bbox, tr, view_extent(bbox, tr), 300, 200, **kw)


@need_vendor
def test_draw_ocean_bbox(tmp_path):
    img = _draw((-40.0, 30.0, -38.0, 31.0), ["land", "states", "runways"], cache_dir=tmp_path)
    assert img.shape == (200, 300, 3) and img.max() == 0


def test_draw_missing_runway_file(tmp_path, capsys):
    img = _draw((-73.85, 40.6, -73.74, 40.67), ["runways"], aero=tmp_path / "missing.geojsonseq",
                cache_dir=tmp_path)
    assert img.max() == 0
    assert "runway" in capsys.readouterr().err


@need_vendor
@need_aero
def test_draw_nyc_layers(tmp_path):
    img = _draw((-74.3, 40.5, -73.6, 40.9), ["land", "states", "runways"], cache_dir=tmp_path)
    assert (img == 0).all(axis=2).any() and (img > 0).any(axis=2).mean() > 0.3  # sea and land both present
