import pandas as pd

from diversion_renders import cluster, flight_groups

H = 3600.0
T = 1795003200.0  # 2026-11-18 12:00 UTC


def test_cluster_keeps_likely_and_onward_ones():
    div = pd.DataFrame(dict(day="2026-11-18", expected=["SFO", "SFO", "SFO", "LAX"],
                            level=["likely", "possible", "possible", "likely"], onward_min=[120, 90, None, 60],
                            icao=["a1", "a2", "a3", "a4"], t0="2026-11-18T12:00Z", t1="2026-11-18T14:00Z"))
    d = cluster(div, "2026-11-18", "SFO")
    assert d["icao"].tolist() == ["a1", "a2"]
    assert d["t0"].iloc[0] == T - 60 and d["t1"].iloc[0] == T + 2 * H + 60


def test_flight_groups():
    r = pd.Series(dict(icao="a1", callsign="UAL1", origin="DEN", dest="FAT", t0=T, t1=T + 2 * H, onward_min=120))
    flights = pd.DataFrame(dict(
        icao=["b8", "a1", "a1", "a1"], callsign=["UAL1", "UAL1", "UAL1", "UAL7"],
        origin=["DEN", "DEN", "FAT", "SFO"], dest=["SFO", "FAT", "SFO", "LAX"],
        t0=[T - 86400, T, T + 4 * H, T + 7 * H], t1=[T - 86400 + 2 * H, T + 2 * H, T + 5 * H, T + 8 * H]))
    g = flight_groups(r, flights, "SFO")
    assert g[["group", "icao", "label"]].values.tolist() == [["diverted", "a1", "DEN to FAT"],
                                                            ["onward", "a1", "FAT to SFO"]]
    assert g["t0"].iloc[1] == T + 4 * H - 60
    no_onward = flight_groups(pd.Series({**r.to_dict(), "onward_min": None}), flights, "SFO")
    assert no_onward["group"].tolist() == ["diverted"]
