import importlib.util
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_config_values_match_the_old_constants():
    # the boxes and zones the scripts held before regions.json; the goldens pin the views' rendering too
    import airports
    import flightgeo
    import traces_to_parquet
    import update_web
    assert traces_to_parquet.REGIONS == {"us": (-135.0, 15.0, -55.0, 60.0), "europe": (-30.0, 30.0, 45.0, 72.0),
                                         "neasia": (118.0, 20.0, 155.0, 50.0), "world": None}
    assert airports.REGION_BBOX == {r: b for r, b in traces_to_parquet.REGIONS.items() if b}
    assert airports.FREIGHT_REGIONS == ("us", "neasia")
    assert flightgeo.VIEWS["us"] == {"bbox": (-127.0, 22.0, -64.0, 51.0), "proj": "EPSG:5070",
                                     "tz": "America/New_York"}
    assert flightgeo.VIEWS["world"]["proj"] == "EPSG:8857"
    assert update_web.REGIONS == ["us", "europe", "neasia"]
    assert update_web.REGION_TZ == {"us": "America/New_York", "europe": "Europe/London", "neasia": "Asia/Tokyo"}


def test_views_sit_inside_their_clip_boxes():
    from region_config import REGIONS
    for name, r in REGIONS.items():
        if r.get("clip"):
            (w, s, e, n), (vw, vs, ve, vn) = r["clip"], r["view"]
            assert w <= vw and s <= vs and ve <= e and vn <= n, name


def test_daily_regions_have_what_update_web_needs():
    from region_config import DAILY, REGIONS
    for name in DAILY:
        assert REGIONS[name].get("clip") and REGIONS[name].get("airports"), name


def test_redirects_cover_every_region():
    from region_config import REGIONS
    rules = {tuple(line.split()[:3]) for line in (ROOT / "web" / "_redirects").read_text().splitlines()
             if line and not line.startswith("#")}
    for name in REGIONS:
        assert (f"/{name}", "/index.html", "200") in rules, name
        assert (f"/{name}/*", "/index.html", "200") in rules, name
    assert ("/diversions", "/index.html", "200") in rules
    assert ("/diversions/*", "/index.html", "200") in rules


def test_serve_routes_every_region():
    spec = importlib.util.spec_from_file_location("serve", ROOT / "web" / "serve.py")
    serve = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(serve)
    from region_config import REGIONS
    for name in REGIONS:
        assert serve.ROUTE.match(f"/{name}") and serve.ROUTE.match(f"/{name}/2026-12-10"), name
    assert serve.ROUTE.match("/diversions") and serve.ROUTE.match("/diversions/us/2026-12-10/SFO")
    assert not serve.ROUTE.match("/about/")


def test_web_link_is_the_same_file():
    assert (ROOT / "web" / "regions.json").read_text() == (ROOT / "regions.json").read_text()


def test_partial_hours_from_time_zone():
    from region_config import partial_hours
    assert partial_hours("us", 2026) == range(16, 18)
    assert partial_hours("europe", 2026) == range(21, 23)
    assert partial_hours("neasia", 2026) == range(6, 7)


def test_deploy_partial_chunks_by_region():
    from deploy_web import partial_chunks
    assert partial_chunks("2026-12-10-us") == range(16, 18)
    assert partial_chunks("p-us") == range(16, 18)
    assert partial_chunks("2026-12-10-neasia") == range(6, 7)
    assert partial_chunks("2026-12-10-mars") == range(15, 24)  # a region regions.json doesn't list


def test_holding_pages_are_one_page():
    rules = {tuple(line.split()[:3]) for line in (ROOT / "web" / "_redirects").read_text().splitlines()
             if line and not line.startswith("#")}
    assert ("/holding", "/holding/index.html", "200") in rules
    assert ("/holding/*", "/holding/index.html", "200") in rules
    spec = importlib.util.spec_from_file_location("serve", ROOT / "web" / "serve.py")
    serve = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(serve)
    assert serve.page_for("/holding/us/jfk/2026-11-12") == "/holding/index.html"
    assert serve.page_for("/holding") == "/holding/index.html"
    assert serve.page_for("/us/2026-12-10?x=1") == "/index.html"
    assert serve.page_for("/about/") is None and serve.page_for("/holding.js") is None
