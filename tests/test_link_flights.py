import pandas as pd
import pytest

LHR, SFO = (51.47, -0.45), (37.62, -122.38)
H = 3600.0
COLUMNS = ["region", "flight_id", "origin", "origin_region", "origin_t", "dest", "dest_region", "dest_t"]


def fl(region, fid, t0, t1, frm, to, origin=None, dest=None, icao="406b49", callsign="VIR19Z", **kw):
    return dict(region=region, flight_id=fid, icao=icao, callsign=callsign, t0=t0, t1=t1, lat0=frm[0], lon0=frm[1],
                lat1=to[0], lon1=to[1], origin=origin, dest=dest,
                start_kind="airport" if origin else "air", end_kind="airport" if dest else "air") | kw


EU = fl("europe", 1, 0, 2.5 * H, LHR, (62.0, -25.0), origin="LHR")
US = fl("us", 1, 7.4 * H, 10.4 * H, (58.0, -100.0), SFO, dest="SFO")


def linked(*rows):
    from link_flights import link
    return link(pd.DataFrame(list(rows)))


def test_links_both_ways():
    out = linked(US, EU).set_index("region")  # whatever order the rows come in
    assert len(out) == 2 and set(out["origin"]) == {"LHR"} and set(out["dest"]) == {"SFO"}
    eu, us = out.loc["europe"], out.loc["us"]
    assert eu["dest_region"] == "us" and eu["dest_t"] == 10.4 * H
    assert pd.isna(eu["origin_region"]) and pd.isna(eu["origin_t"])
    assert us["origin_region"] == "europe" and us["origin_t"] == 0
    assert pd.isna(us["dest_region"]) and pd.isna(us["dest_t"])


def later(hours):
    return US | dict(t0=(2.5 + hours) * H, t1=(5.5 + hours) * H)


@pytest.mark.parametrize("rows", [
    (EU, US | dict(callsign="VIR20")),
    (EU | dict(callsign=None), US | dict(callsign=None)),
    (EU, US | dict(icao="406c39")),
    (EU, US | dict(region="europe", flight_id=2)),
    (EU | dict(end_kind="airport", dest="KEF"), US),
    (EU, US | dict(start_kind="airport", origin="YYZ")),
    (EU, later(0.5)),    # too fast
    (EU, later(12)),     # too slow: it landed somewhere
    (EU,),
], ids=["callsign", "no-callsign", "icao", "region", "landed", "departed", "fast", "slow", "alone"])
def test_no_link(rows):
    out = linked(*rows)
    assert len(out) == 0 and list(out.columns) == COLUMNS


@pytest.mark.parametrize("hours, n", [(15.9, 2), (16.1, 0)])
def test_gap_limit(hours, n):
    far = later(hours) | dict(lat0=-20.0, lon0=-60.0)  # 9,600 km away: about 600 km/h either way
    assert len(linked(EU, far)) == n


def test_chain_of_three():
    a = fl("europe", 4, 0, 3 * H, (45.63, 8.72), (55.0, 44.0), origin="MXP", callsign="BOX704")
    b = fl("neasia", 5, 8.9 * H, 11 * H, (48.0, 119.0), (49.0, 154.0), callsign="BOX704")
    c = fl("us", 6, 16.6 * H, 20 * H, (55.0, -134.0), (39.05, -84.66), dest="CVG", callsign="BOX704")
    out = linked(a, b, c).set_index("region")
    assert len(out) == 3 and set(out["origin"]) == {"MXP"} and set(out["dest"]) == {"CVG"}
    mid = out.loc["neasia"]
    assert (mid["origin_region"], mid["origin_t"]) == ("europe", 0)
    assert (mid["dest_region"], mid["dest_t"]) == ("us", 20 * H)
    assert out.loc["europe"]["dest_region"] == "us"


def test_out_and_back_is_dropped():
    # AMS to the Caribbean and home under one callsign, its landing there unseen
    a = fl("europe", 1, 0, 3 * H, (52.31, 4.76), (50.0, -29.0), origin="AMS", callsign="KLM787")
    b = fl("us", 1, 6.7 * H, 14 * H, (30.0, -56.0), (30.0, -56.0), callsign="KLM787")
    c = fl("europe", 2, 17.7 * H, 21 * H, (50.0, -29.0), (52.31, 4.76), dest="AMS", callsign="KLM787")
    assert len(linked(a, b)) == 2  # each gap would link by itself
    assert len(linked(a, b, c)) == 0


def test_unknown_far_airport_still_links():
    out = linked(EU, US | dict(dest=None, end_kind="low")).set_index("region")
    assert pd.isna(out.loc["europe", "dest"]) and out.loc["europe", "dest_region"] == "us"


def test_two_aircraft_make_two_chains():
    out = linked(EU, US, EU | dict(icao="868078", flight_id=8, origin="CDG"), US | dict(icao="868078", flight_id=9))
    got = {(r.region, r.flight_id): r.origin for r in out.itertuples()}
    assert got == {("europe", 1): "LHR", ("us", 1): "LHR", ("europe", 8): "CDG", ("us", 9): "CDG"}


def tables(tmp_path, name, flight, legs):
    """A flights table without positions, and its _legs table with them."""
    pos = ("lat0", "lon0", "lat1", "lon1")
    pd.DataFrame([{k: v for k, v in flight.items() if k not in pos}]).to_parquet(tmp_path / f"{name}.parquet")
    pd.DataFrame(legs).to_parquet(tmp_path / f"{name}_legs.parquet")
    return tmp_path / f"{name}.parquet"


def leg(flight, t0, t1, frm, to):
    return dict(flight_id=flight["flight_id"], t0=t0, t1=t1, lat0=frm[0], lon0=frm[1], lat1=to[0], lon1=to[1])


def test_read_flights_takes_outer_positions(tmp_path):
    from link_flights import read_flights
    path = tables(tmp_path, "eu", EU, [leg(EU, 1.5 * H, 2.5 * H, (56.0, -9.0), (62.0, -25.0)),
                                       leg(EU, 0, H, LHR, (55.0, -8.0))])
    (f,) = read_flights(path).itertuples()
    assert (f.lat0, f.lon0) == LHR and (f.lat1, f.lon1) == (62.0, -25.0)


def test_main_writes_the_links(tmp_path):
    from link_flights import main
    a = tables(tmp_path, "eu", EU, [leg(EU, 0, 2.5 * H, LHR, (62.0, -25.0))])
    b = tables(tmp_path, "us", US, [leg(US, 7.4 * H, 10.4 * H, (58.0, -100.0), SFO)])
    main([str(a), str(b), "-o", str(tmp_path / "out" / "links.parquet")])
    out = pd.read_parquet(tmp_path / "out" / "links.parquet")
    assert list(out.columns) == COLUMNS and sorted(out["region"]) == ["europe", "us"]
    main([str(a), "-o", str(tmp_path / "none.parquet")])  # nothing to link: an empty table, with the columns
    assert list(pd.read_parquet(tmp_path / "none.parquet").columns) == COLUMNS
