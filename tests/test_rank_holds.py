from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from airports import Airport

NY = ZoneInfo("America/New_York")
JFK = Airport("JFK", "JFK", 40.64, -73.78, "America/New_York", "31703", "New York, NY", "us", 60_000_000)
EWR = Airport("EWR", "EWR", 40.69, -74.17, "America/New_York", "31703", "New York, NY", "us", 50_000_000)
BOS = Airport("BOS", "BOS", 42.36, -71.01, "America/New_York", "30721", "Boston, MA", "us", 40_000_000)
AIRPORTS = [JFK, EWR, BOS]
DAYS = [f"2026-11-{d:02d}" for d in range(12, 21)]  # nine local days


def t(day, hhmm):
    return datetime.fromisoformat(f"{day}T{hhmm}").replace(tzinfo=NY).timestamp()


def hold(icao, t0, minutes, lat=40.9, lon=-73.6, alt=12000):
    return dict(icao=icao, t0=t0, t1=t0 + minutes * 60, lat=lat, lon=lon, alt_min=alt, alt_max=alt, alt_mean=alt,
                radius_km=8.0, turns=2, category="A3", region="us", callsign=icao.upper(), leg_id=1)


def stack(day, hhmm, n, lat=40.9, lon=-73.6, prefix="s", minutes=20):
    return [hold(f"{prefix}{day[-2:]}{k}", t(day, hhmm) + k * 30, minutes, lat, lon, 10000 + 1000 * k)
            for k in range(n)]


def run(rows):
    from rank_holds import daily_peaks, events, places
    holds = pd.DataFrame(rows)
    pl = places(holds, AIRPORTS)
    pk = daily_peaks(holds, pl, DAYS)
    return holds, pl, pk, events(pl, holds, AIRPORTS, DAYS)


def test_peak_counts_distinct_aircraft():
    rows = stack("2026-11-12", "18:00", 3)
    rows.append(hold("s120", t("2026-11-12", "18:25"), 10))  # first aircraft holds again: still one aircraft
    _, _, pk, _ = run(rows)
    assert pk.loc[pk.day == "2026-11-12", "peak"].max() == 3


def test_utc_split_hold_counts_once():
    day = "2026-11-12"
    a = t(day, "18:50")  # 23:50 UTC
    rows = [hold("a1", a, 10), hold("a1", a + 600, 10), hold("a2", a + 300, 2)]
    _, _, pk, _ = run(rows)
    assert pk.loc[pk.day == day, "peak"].max() == 2


def test_local_day_boundary_0300():
    rows = [hold("a1", t("2026-11-13", "02:50"), 5), hold("a2", t("2026-11-13", "03:10"), 5)]
    _, _, pk, _ = run(rows)
    got = pk[pk.peak > 0].set_index("day")["peak"].to_dict()
    assert got == {"2026-11-12": 1, "2026-11-13": 1}


def test_usual_peak_median_with_zero_days():
    _, pl, _, ev = run(stack("2026-11-14", "18:00", 5))
    assert pl.iloc[0].usual_peak == 0 and pl.iloc[0].days_with_holds == 1
    assert ev.iloc[0].usual_peak == 0
    assert ev.iloc[0].score == 5 and ev.iloc[0].peak == 5


def test_routine_place_scores_low():
    rows = []
    for d in DAYS:
        rows += stack(d, "09:00", 14 if d == "2026-11-16" else 10, prefix="r")
    _, pl, _, ev = run(rows)
    assert pl.iloc[0].usual_peak == 10
    assert ev.iloc[0].day == "2026-11-16" and ev.iloc[0].score == 4


def test_one_event_per_area():
    rows = stack("2026-11-12", "18:00", 6, 40.9, -73.6, "a") + stack("2026-11-15", "18:00", 4, 40.2, -74.5, "b")
    rows += stack("2026-11-13", "12:00", 3, 42.6, -70.8, "c")
    _, pl, _, ev = run(rows)
    assert len(pl) == 3
    assert list(ev.area_name) == ["New York, NY", "Boston, MA"]
    ny = ev.iloc[0]
    assert ny.peak == 6 and ny.other_days_above == 1


def test_place_without_airport():
    rows = stack("2026-11-12", "18:00", 3, 30.0, -60.0)
    _, pl, _, ev = run(rows)
    assert pl.iloc[0].airport == "30.00,-60.00" and pl.iloc[0].area == "30.00,-60.00"
    assert len(ev) == 1


def test_window_without_landings_is_two_hours():
    _, _, _, ev = run(stack("2026-11-12", "18:00", 4))
    e = ev.iloc[0]
    assert e.t_start == e.peak_t - 3600 and e.t_end == e.peak_t + 3600


def landed(rows, airport, minutes_after=30, cut=False):
    for r in rows:
        r.update(land_t=r["t1"] + minutes_after * 60, land_lat=airport.lat, land_lon=airport.lon, land_alt=400.0,
                 land_cut=cut)
    return rows


def test_window_runs_to_last_landing():
    rows = landed(stack("2026-11-12", "18:00", 3), JFK, 30)
    rows += landed(stack("2026-11-12", "18:00", 1, prefix="late"), BOS, 100)  # a diversion, landing much later
    _, _, _, ev = run(rows)
    e = ev.iloc[0]
    assert e.t_start == e.peak_t - 3600
    assert e.t_end == max(r["land_t"] for r in rows)


def test_window_capped_when_landing_cut():
    rows = landed(stack("2026-11-12", "18:00", 3), JFK, 30, cut=True)
    _, _, _, ev = run(rows)
    assert ev.iloc[0].t_end == ev.iloc[0].peak_t + 3 * 3600


def test_landings_and_diversions_listed():
    rows = landed(stack("2026-11-12", "18:00", 3), JFK) + landed(stack("2026-11-12", "18:00", 1, prefix="d"), EWR)
    rows += landed(stack("2026-11-12", "18:00", 2, prefix="b"), BOS)
    _, _, _, ev = run(rows)
    e = ev.iloc[0]
    assert e.landings == "JFK 3 · EWR 1" and e.diverted == "BOS 2"


def test_place_attributed_to_landing_airport():
    # holds closest to Boston (~60 km), but every aircraft lands at JFK (~220 km): the place belongs to New York
    rows = landed(stack("2026-11-12", "18:00", 3, 41.9, -71.6), JFK, 60)
    _, pl, _, ev = run(rows)
    assert pl.iloc[0].area_name == "New York, NY" and pl.iloc[0].airport == "JFK"
    assert ev.iloc[0].area_name == "New York, NY"


def test_bbox_sixteen_nine_covers_landings():
    from rank_holds import KM_PER_DEG
    import math
    rows = landed(stack("2026-11-12", "18:00", 3, 40.9, -73.6), JFK) + landed(
        stack("2026-11-12", "18:00", 1, 40.9, -73.6, "x"), BOS)
    _, _, _, ev = run(rows)
    e = ev.iloc[0]
    assert e.bbox_w < BOS.lon < e.bbox_e and e.bbox_s < BOS.lat < e.bbox_n
    kx = KM_PER_DEG * math.cos(math.radians((e.bbox_s + e.bbox_n) / 2))
    assert abs((e.bbox_e - e.bbox_w) * kx / ((e.bbox_n - e.bbox_s) * KM_PER_DEG) - 16 / 9) < 0.01


def test_bbox_covers_holds_and_airport():
    _, _, _, ev = run(stack("2026-11-12", "18:00", 4, 40.9, -73.2))
    e = ev.iloc[0]
    assert e.bbox_w < -73.78 < e.bbox_e and e.bbox_s < 40.64 < e.bbox_n  # area's busiest airport, JFK
    assert e.bbox_w < -73.2 < e.bbox_e and e.bbox_s < 40.9 < e.bbox_n


def test_places_do_not_chain():
    # holds every 6 km along a 60 km line must not become one place
    rows = [hold(f"c{k}", t("2026-11-12", "18:00"), 10, 40.5, -74.5 + k * 0.071) for k in range(11)]
    _, pl, _, _ = run(rows)
    assert len(pl) >= 4


def test_cli(tmp_path):
    from rank_holds import main
    pd.DataFrame(stack("2026-11-12", "18:00", 4)).to_parquet(tmp_path / "holds.parquet")
    pytest.importorskip("sqlite3")
    main([str(tmp_path / "holds.parquet"), "--days", "2026-11-12..2026-11-20", "-o", str(tmp_path)])
    ev = pd.read_csv(tmp_path / "events.csv")
    assert len(ev) == 1 and ev.iloc[0].area_name == "New York, NY"
    assert (tmp_path / "places.csv").exists() and (tmp_path / "daily_peaks.csv").exists()


def test_event_counts_whole_area():
    # two fixes 40 km apart in the New York area, three aircraft at each at the same time: a stack of six
    rows = stack("2026-11-12", "18:00", 3, 40.9, -73.6, "a") + stack("2026-11-12", "18:00", 3, 40.2, -74.5, "b")
    _, pl, _, ev = run(rows)
    assert len(pl) == 2 and len(ev) == 1
    assert ev.iloc[0].peak == 6 and ev.iloc[0].area_name == "New York, NY"


def test_cli_creates_output_folder(tmp_path):
    from rank_holds import main
    pytest.importorskip("sqlite3")
    pd.DataFrame(stack("2026-11-12", "18:00", 4)).to_parquet(tmp_path / "holds.parquet")
    out = tmp_path / "new" / "folder"
    main([str(tmp_path / "holds.parquet"), "--days", "2026-11-12..2026-11-20", "-o", str(out)])
    assert (out / "events.csv").exists() and (out / "area_peaks.csv").exists()


def test_places_scale_to_many_holds():
    # --categories all over many days gives hundreds of thousands of holds; clustering and landing lookups must
    # stay vectorised (each hold landing away from a major airport used to scan every openflights airport)
    import time
    import numpy as np
    from rank_holds import places
    rng = np.random.default_rng(1)
    n = 20000
    lat = rng.uniform(30, 45, n)
    lon = rng.uniform(-120, -75, n)
    holds = pd.DataFrame(dict(icao=[f"x{k}" for k in range(n)], t0=1.7e9 + rng.uniform(0, 8e5, n), lat=lat, lon=lon,
                              alt_min=9000.0, alt_max=9000.0, region="us", category="A1",
                              land_lat=lat + 0.2, land_lon=lon + 0.2, land_alt=500.0, land_cut=False))
    holds["t1"] = holds.t0 + 600
    holds["land_t"] = holds.t1 + 600
    start = time.time()
    pl = places(holds, AIRPORTS)
    assert time.time() - start < 20
    assert len(pl) > 1000


def test_far_landing_not_attributed():
    # a cruise-level loop 1,900 km from where its aircraft later landed is not that airport's holding fix
    rows = landed(stack("2026-11-12", "18:00", 2, 45.3, -60.0), JFK, 180)
    _, pl, _, _ = run(rows)
    assert pl.iloc[0].area == "45.30,-60.00"


def test_bbox_at_least_250_km_wide():
    import math
    from rank_holds import KM_PER_DEG
    rows = landed(stack("2026-11-12", "18:00", 3, 40.66, -73.8), JFK, 20)  # compact: holds right by JFK
    _, _, _, ev = run(rows)
    e = ev.iloc[0]
    kx = KM_PER_DEG * math.cos(math.radians((e.bbox_s + e.bbox_n) / 2))
    assert (e.bbox_e - e.bbox_w) * kx >= 249.9


def test_event_window_follows_holders_to_landing():
    from rank_holds import event_window
    peak = t("2026-11-12", "18:10")
    rows = []
    for k, ac in enumerate("abc"):
        h = hold(ac, t("2026-11-12", "18:00") + k * 60, 20)
        h.update(land_t=t("2026-11-12", f"19:{k * 5:02d}"), land_lat=40.64, land_lon=-73.78, land_code="JFK",
                 land_area="31703", land_cut=False)
        rows.append(h)
    w = pd.DataFrame(rows)
    ev = event_window(w, peak, (40.64, -73.78), "31703")
    assert ev["t_start"] == peak - 3600
    assert ev["t_end"] == t("2026-11-12", "19:10")
    assert ev["bbox_w"] < -73.78 < ev["bbox_e"] and ev["bbox_s"] < 40.64 < ev["bbox_n"]
    assert ev["bbox_w"] < -73.6 < ev["bbox_e"] and ev["bbox_s"] < 40.9 < ev["bbox_n"]
    assert ev["landings"] == {"JFK": 3} and ev["diverted"] == {}
