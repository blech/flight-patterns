from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from fixtures import T_NYC, nyc_fixture, racetrack, write_parquet
from test_flightgeo import movie_frames

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT.parent / "t100" / "t100.db"
AERO = ROOT.parent / "airportcity" / "build" / "aero.geojsonseq"
HOLD = (40.9, -73.6)
BBOX = (HOLD[1] - 0.5, HOLD[0] - 0.4, HOLD[1] + 0.5, HOLD[0] + 0.4)


def still(paths, bbox=BBOX, **kw):
    from flightgeo import bbox_view
    from render_still import render
    return render(paths, bbox_view(bbox), 300, ["A3"], None, None, **kw)


def test_bbox_still_shows_hold(tmp_path):
    img = still([nyc_fixture(tmp_path / "p")]).sum(axis=2)
    h, w = img.shape
    centre = img[h // 4: 3 * h // 4, w // 4: 3 * w // 4]
    assert centre.max() > 0
    for corner in (img[:10, :10], img[:10, -10:], img[-10:, :10], img[-10:, -10:]):
        assert corner.max() == 0


def test_bbox_movie_exposure_matches_us(tmp_path, monkeypatch):
    bbox = ",".join(str(v) for v in BBOX)
    zoomed = movie_frames(tmp_path, monkeypatch, [f"--bbox={bbox}", "--no-labels", "--start", "2025-11-13T03:10",
                                                  "--end", "2025-11-13T03:12"])
    us = movie_frames(tmp_path, monkeypatch, ["--no-labels", "--start", "2025-11-13T03:10",
                                              "--end", "2025-11-13T03:12"])
    assert zoomed[0].max() >= 0.5 * us[0].max() > 0


@pytest.mark.skipif(not DB.exists(), reason="../t100/t100.db not present")
def test_bbox_tz_los_angeles():
    from flightgeo import view_and_tz
    view, tz = view_and_tz(None, "-118.6,33.7,-118.2,34.1", None, DB)
    assert tz.key == "America/Los_Angeles" and view["bbox"] == (-118.6, 33.7, -118.2, 34.1)
    assert view_and_tz("us", None, None, DB)[1].key == "America/New_York"
    assert view_and_tz(None, "-118.6,33.7,-118.2,34.1", "UTC", DB)[1].key == "UTC"


@pytest.mark.skipif(not AERO.exists(), reason="../airportcity aero extract not present")
def test_basemap_under_trails(tmp_path):
    from basemap import draw
    from flightgeo import bbox_view, transformer_for, view_extent
    p = [nyc_fixture(tmp_path / "p")]
    bbox = (-74.0, 40.5, -73.5, 41.0)
    trails = still(p, bbox)
    view = bbox_view(bbox)
    tr = transformer_for(view)
    h, w = trails.shape[:2]
    base = draw(["runways"], bbox, tr, view_extent(bbox, tr), w, h, cache_dir=tmp_path)
    both = still(p, bbox, basemap=["runways"], cache_dir=tmp_path)
    assert base.max() > 0 and trails.max() > 0
    assert np.array_equal(both, np.maximum(base, trails))


def test_spans_filter(tmp_path):
    p = [nyc_fixture(tmp_path / "all")]
    only = [write_parquet(tmp_path / "one", racetrack(T_NYC, *HOLD, 12000, 3, leg_id=1, icao="a00001"))]
    spans = pd.DataFrame({"icao": ["a00001"], "t0": [T_NYC - 1], "t1": [T_NYC + 99999]})
    bbox = (-74.5, 40.3, -70.8, 42.6)  # includes the straight NYC-BOS leg
    assert np.array_equal(still(p, bbox, spans=spans), still(only, bbox))
    assert not np.array_equal(still(p, bbox), still(only, bbox))
