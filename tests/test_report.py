import os
from pathlib import Path

import pandas as pd
import pytest

from fixtures import T_NYC, nyc_fixture

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT.parent / "t100" / "t100.db"


def make_analysis(tmp_path):
    pq = tmp_path / "parquet"
    nyc_fixture(pq / "2025-11-13-us")
    an = tmp_path / "analysis"
    an.mkdir()
    base = dict(region="us", day="2025-11-12", peak_t=T_NYC + 900, t_start=T_NYC + 300, t_end=T_NYC + 1500,
                bbox_w=-74.1, bbox_s=40.5, bbox_e=-73.1, bbox_n=41.3, alt_min=12000.0, alt_max=13000.0,
                tz="America/New_York", lat=40.9, lon=-73.6, place_id=0)
    ev = pd.DataFrame([dict(base, area="31703", area_name="New York, NY", airport="JFK", peak=6, usual_peak=1.0,
                            score=5.0, other_days_above=2, landings="JFK 3 · EWR 1", diverted="BOS 1"),
                       dict(base, area="30721", area_name="Boston, MA", airport="BOS", peak=3, usual_peak=0.0,
                            score=3.0, other_days_above=0, place_id=1)])
    ev.to_csv(an / "events.csv", index=False)
    pl = pd.DataFrame([dict(place_id=0, region="us", lat=40.9, lon=-73.6, airport="JFK", area="31703",
                            area_name="New York, NY", tz="America/New_York", holds=2, aircraft=2, days_with_holds=1,
                            usual_peak=1.0, max_peak=2, max_peak_day="2025-11-12", alt_min=12000, alt_max=13000),
                       dict(place_id=1, region="us", lat=42.5, lon=-70.9, airport="BOS", area="30721",
                            area_name="Boston, MA", tz="America/New_York", holds=1, aircraft=1, days_with_holds=1,
                            usual_peak=0.0, max_peak=1, max_peak_day="2025-11-12", alt_min=9000, alt_max=9000)])
    pl.to_csv(an / "places.csv", index=False)
    pd.DataFrame([dict(icao="a00001", t0=T_NYC + 300, t1=T_NYC + 1300, place_id=0, region="us"),
                  dict(icao="a00003", t0=T_NYC + 360, t1=T_NYC + 1360, place_id=0, region="us")]).to_parquet(
        an / "holds_placed.parquet")
    return an, pq


def test_report_html(tmp_path):
    from report import main
    an, pq = make_analysis(tmp_path)
    out = tmp_path / "report"
    args = ["--analysis", str(an), "--parquet", str(pq), "-o", str(out), "--movies", "1",
            "--runway-cache", str(tmp_path / "rw")]
    main(args)
    html = (out / "index.html").read_text()
    assert "New York, NY" in html and "Boston, MA" in html
    assert "peak 6 aircraft (usual 1)" in html
    assert "Landed: JFK 3 · EWR 1 · diverted: BOS 1" in html
    ny_png = next((out / "events").glob("us-31703-2025-11-12-*.png"))
    ny_mp4 = ny_png.with_suffix(".mp4")
    assert f'<img src="events/{ny_png.name}"' in html
    assert f'<video controls src="events/{ny_mp4.name}"' in html and len(list((out / "events").glob("*.mp4"))) == 1
    assert ny_mp4.stat().st_size > 0
    assert (out / "places" / "us.png").exists()
    from PIL import Image
    assert Image.open(ny_png).size == (1600, 900)
    m = ny_png.stat().st_mtime_ns
    main(args)
    assert ny_png.stat().st_mtime_ns == m


def test_rerank_does_not_reuse_wrong_pictures(tmp_path):
    # renders are keyed by what they show, not by rank: after a re-rank, #1 must not reuse #1's old picture
    from report import main
    an, pq = make_analysis(tmp_path)
    out = tmp_path / "report"
    args = ["--analysis", str(an), "--parquet", str(pq), "-o", str(out), "--movies", "0",
            "--runway-cache", str(tmp_path / "rw")]
    main(args)
    ev = pd.read_csv(an / "events.csv", dtype={"area": str})
    ev.loc[ev.area == "30721", "score"] = 9.0  # Boston now ranks first
    ev.to_csv(an / "events.csv", index=False)
    main(args)
    html = (out / "index.html").read_text()
    first = html[html.index("<h3>1."):html.index("<h3>2.")]
    assert "Boston, MA" in first and 'src="events/us-30721-' in first
