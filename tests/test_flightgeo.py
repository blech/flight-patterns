import io
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pytest
from PIL import Image

from fixtures import nyc_fixture

GOLDEN = Path(__file__).parent / "golden"


def run_main(module, argv, monkeypatch):
    monkeypatch.setattr(sys, "argv", [module.__name__ + ".py", *argv])
    module.main()


class FakeFFmpeg:
    def __init__(self, cmd, stdin=None):
        self.stdin = io.BytesIO()
        self.stdin.close = lambda: None
        size = cmd[cmd.index("-s") + 1]
        self.w, self.h = (int(v) for v in size.split("x"))
        FakeFFmpeg.last = self

    def wait(self):
        return 0

    def frames(self):
        raw = np.frombuffer(self.stdin.getvalue(), dtype=np.uint8)
        return raw.reshape(-1, self.h, self.w, 3)


def still_array(tmp_path, monkeypatch, extra=()):
    import render_still
    pq = nyc_fixture(tmp_path / "p")
    out = tmp_path / "s.png"
    run_main(render_still, [str(pq), "-o", str(out), "--view", "us", "--width", "400", *extra], monkeypatch)
    return np.asarray(Image.open(out).convert("RGB"))


def movie_frames(tmp_path, monkeypatch, extra=()):
    import render_movie
    pq = nyc_fixture(tmp_path / "p")
    monkeypatch.setattr(render_movie.subprocess, "Popen", FakeFFmpeg)
    run_main(render_movie, [str(pq), "-o", str(tmp_path / "m.mp4"), "--width", "320", "--step", "60", *extra],
             monkeypatch)
    return FakeFFmpeg.last.frames()


def check_golden(name, arr):
    path = GOLDEN / name
    if not path.exists():
        np.save(path, arr)
        pytest.skip(f"wrote golden {name}")
    assert np.array_equal(np.load(path), arr)


def test_still_view_output_unchanged(tmp_path, monkeypatch):
    check_golden("still_us.npy", still_array(tmp_path, monkeypatch))


def test_movie_frame_unchanged(tmp_path, monkeypatch):
    check_golden("movie_us_f3.npy", movie_frames(tmp_path, monkeypatch)[3])


def test_local_day_window_dst():
    from flightgeo import local_day_window
    # DST ends 2026-11-01 02:00 New York, so the local day starting 31 Oct 03:00 lasts 25 h
    s, e = local_day_window("2026-10-31", "03:00", ZoneInfo("America/New_York"))
    assert e - s == 90000


def test_bbox_view_centre():
    from flightgeo import bbox_view
    v = bbox_view((-75.0, 40.0, -73.0, 41.0))
    assert "+lat_0=40.5" in v["proj"] and "+lon_0=-74" in v["proj"]
    assert v["bbox"] == (-75.0, 40.0, -73.0, 41.0) and v["tz"] is None


@pytest.mark.parametrize("s", ["1,2,3", "5,0,1,1", "0,5,1,1"])
def test_parse_bbox_rejects(s):
    from flightgeo import parse_bbox
    with pytest.raises(ValueError):
        parse_bbox(s)


def test_metres_per_pixel_us():
    from flightgeo import VIEWS, metres_per_pixel
    assert 6000 < metres_per_pixel(VIEWS["us"], 960) < 7500  # ~6,500 km wide
