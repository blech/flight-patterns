import math

import numpy as np
import pandas as pd

from fixtures import T_NYC, nyc_fixture
from flightgeo import VIEWS, bbox_view, metres_per_pixel, transformer_for, view_extent

BBOX = (-74.5, 40.3, -70.8, 42.6)  # the racetracks near 40.9,-73.6 and the straight leg towards Boston
HOLDS = pd.DataFrame({"icao": ["a00001", "a00003"], "t0": [T_NYC + 300, T_NYC + 360],
                      "t1": [T_NYC + 1260, T_NYC + 1320]})


def pixel(view, width, height, lat, lon):
    tr = transformer_for(view)
    x0, y0, x1, y1 = view_extent(view["bbox"], tr)
    x, y = tr.transform(lon, lat)
    return int((y1 - y) / (y1 - y0) * height), int((x - x0) / (x1 - x0) * width)


def patch(img, rc, r=6):
    return img[max(rc[0] - r, 0):rc[0] + r, max(rc[1] - r, 0):rc[1] + r].reshape(-1, 3).astype(int)


def test_hold_mask():
    from flightgeo import hold_mask
    icao = np.array(["a00001", "a00001", "a00001", "a00002", "a00003"])
    t = np.array([T_NYC, T_NYC + 400, T_NYC + 2000, T_NYC + 400, T_NYC + 400])
    assert hold_mask(icao, t, HOLDS).tolist() == [False, True, False, False, True]
    assert hold_mask(icao, t, HOLDS.iloc[0:0]).tolist() == [False] * 5


def lit(px):
    return px[px.sum(axis=1) > 0]


def amber(px):
    return int((px[:, 0] > px[:, 2] + 20).sum())


def test_still_holds_amber(tmp_path):
    from render_still import render
    view = bbox_view(BBOX)
    img = render([nyc_fixture(tmp_path / "p")], view, 600, ["A3"], None, None, holds=HOLDS)
    h, w = img.shape[:2]
    hold_px = lit(patch(img, pixel(view, w, h, 40.95, -73.57), 12))
    leg_px = lit(patch(img, pixel(view, w, h, 41.9, -71.74), 8))  # on the straight NYC-BOS leg
    assert amber(hold_px) >= 10
    assert len(leg_px) and amber(leg_px) == 0


def test_movie_holds_amber(tmp_path):
    from render_movie import frames
    from zoneinfo import ZoneInfo
    view = bbox_view(BBOX)
    fr = list(frames([nyc_fixture(tmp_path / "p")], view, 600, ZoneInfo("UTC"), ["A3"], T_NYC + 840, T_NYC + 900,
                     exposure=3.0, labels=False, holds=HOLDS))[-1]
    h, w = fr.shape[:2]
    assert amber(lit(patch(fr, pixel(view, w, h, 40.95, -73.57), 12))) >= 10
    assert amber(lit(patch(fr, pixel(view, w, h, 40.75, -73.75), 12))) == 0  # the straight leg near JFK


def test_bbox_exposure_sqrt():
    from flightgeo import exposure_scale
    v = bbox_view((-74.1, 40.5, -73.1, 41.3))
    ratio = metres_per_pixel(VIEWS["us"], 960) / metres_per_pixel(v, 960)
    assert math.isclose(exposure_scale(v, 960, True), math.sqrt(ratio))
    assert exposure_scale(VIEWS["us"], 1920, False) == 2.0


def test_extent_for_exact_aspect(tmp_path):
    from flightgeo import extent_for
    from render_movie import frame_size
    from render_still import render
    v = bbox_view((-74.1, 40.5, -73.1, 41.3), aspect=16 / 9)
    x0, y0, x1, y1 = extent_for(v, transformer_for(v))
    assert math.isclose((x1 - x0) / (y1 - y0), 16 / 9)
    assert frame_size(v, 960) == (960, 540)
    assert render([nyc_fixture(tmp_path / "p")], v, 1600, ["A3"], None, None).shape == (900, 1600, 3)
    v43 = bbox_view((-74.1, 40.5, -73.1, 41.3), aspect=4 / 3)
    assert frame_size(v43, 960) == (960, 720)


def test_span_mask():
    from flightgeo import span_mask
    icao = np.array(["a", "a", "b"])
    t = np.array([5.0, 15.0, 15.0])
    assert span_mask(icao, t, ["a"], [10.0], [20.0]).tolist() == [False, True, False]


def gold(px):
    return int(((px[:, 1] > 0.8 * px[:, 0]) & (px[:, 0] > px[:, 2] + 20)).sum())


def test_still_after_hold_gold(tmp_path):
    from render_still import render
    view = bbox_view(BBOX)
    # a00001's circuits end about 890 s after T_NYC; then it flies north-east for 4 minutes (~28 km)
    holds = pd.DataFrame({"icao": ["a00001"], "t0": [T_NYC + 170], "t1": [T_NYC + 890], "land_t": [T_NYC + 1200]})
    img = render([nyc_fixture(tmp_path / "p")], view, 600, ["A3"], None, None, holds=holds)
    h, w = img.shape[:2]
    exit_px = lit(patch(img, pixel(view, w, h, 41.04, -73.42), 8))
    assert gold(exit_px) >= 5
    deep_amber = int(((exit_px[:, 1] < 0.75 * exit_px[:, 0]) & (exit_px[:, 0] > exit_px[:, 2] + 20)).sum())
    assert deep_amber == 0


def test_single_after_hold_track_visible(tmp_path):
    # one aircraft, one pass: the gold track must not shade to near-black
    from render_still import render
    view = bbox_view(BBOX)
    holds = pd.DataFrame({"icao": ["a00001"], "t0": [T_NYC + 170], "t1": [T_NYC + 890], "land_t": [T_NYC + 1200]})
    img = render([nyc_fixture(tmp_path / "p")], view, 600, ["A3"], None, None, holds=holds)
    h, w = img.shape[:2]
    exit_px = lit(patch(img, pixel(view, w, h, 41.04, -73.42), 8))
    assert exit_px[:, 0].max() >= 120


def test_highlight_palettes_start_bright():
    # log shading puts a pixel crossed once at the palette's first colour; for amber and gold that must be visible
    from render_still import HIGHLIGHT
    for name in ("amber", "gold"):
        first = HIGHLIGHT[name][0]
        assert int(first[1:3], 16) >= 120, name
