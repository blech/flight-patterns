from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from fixtures import T_NYC, nyc_fixture
from flightgeo import bbox_view
from style import THEMES, alt_colours
from test_highlight import BBOX, HOLDS, lit, patch, pixel


def near(px, colour, tol):
    return int((np.abs(px.astype(int) - np.array(colour, int)).sum(axis=1) <= tol).sum())


def test_light_still(tmp_path):
    from render_still import render
    view = bbox_view(BBOX)
    img = render([nyc_fixture(tmp_path / "p")], view, 600, ["A3"], None, None, holds=HOLDS, theme="light",
                 labels=[("JFK", 40.64, -73.78)])
    h, w = img.shape[:2]
    assert tuple(img[5, w - 5]) == (255, 255, 255)
    leg = patch(img, pixel(view, w, h, 41.9, -71.74), 8)
    leg = leg[leg.sum(axis=1) < 760]
    assert len(leg) and (leg.max(axis=1) - leg.min(axis=1)).max() <= 12          # grey, not coloured
    hold = patch(img, pixel(view, w, h, 40.95, -73.57), 12)
    assert near(hold, alt_colours(np.array([12000.0]), "orange_blue")[0], 90) >= 10
    muted = THEMES["light"]["muted"]
    assert near(patch(img, pixel(view, w, h, 40.64, -73.70), 14), muted, 60) >= 5  # the JFK label


def test_dark_movie_frame(tmp_path):
    from render_movie import frames
    view = bbox_view(BBOX)
    fr = list(frames([nyc_fixture(tmp_path / "p")], view, 600, ZoneInfo("UTC"), ["A3"], T_NYC + 840, T_NYC + 900,
                     exposure=3.0, labels=False, holds=HOLDS, theme="dark"))[-1]
    h, w = fr.shape[:2]
    assert tuple(fr[5, w - 5]) == THEMES["dark"]["bg"]
    hold = patch(fr, pixel(view, w, h, 40.95, -73.57), 12)
    assert near(hold, alt_colours(np.array([12000.0]), "fr24")[0], 90) >= 10


def test_legend_drawn(tmp_path):
    from render_still import render
    view = bbox_view(BBOX)
    img = render([nyc_fixture(tmp_path / "p")], view, 600, ["A3"], None, None, holds=HOLDS, theme="light")
    h, w = img.shape[:2]
    corner = img[int(h * 0.85):, : int(w * 0.35)].reshape(-1, 3)
    assert near(corner, alt_colours(np.array([1000.0]), "orange_blue")[0], 30) >= 10


def test_unthemed_unchanged(tmp_path, monkeypatch):
    from test_flightgeo import check_golden, still_array
    check_golden("still_us.npy", still_array(tmp_path, monkeypatch))
