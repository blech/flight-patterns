import pandas as pd

from diversion_renders import cluster, overlay_groups

H = 3600.0
T = 1795003200.0  # 2026-11-18 12:00 UTC


def test_cluster_keeps_likely_and_onward_ones():
    div = pd.DataFrame(dict(day="2026-11-18", expected=["SFO", "SFO", "SFO", "LAX"],
                            level=["likely", "possible", "possible", "likely"], onward_min=[120, 90, None, 60],
                            icao=["a1", "a2", "a3", "a4"], t0="2026-11-18T12:00Z", t1="2026-11-18T14:00Z"))
    d = cluster(div, "2026-11-18", "SFO")
    assert d["icao"].tolist() == ["a1", "a2"]
    assert d["t0"].iloc[0] == T - 60 and d["t1"].iloc[0] == T + 2 * H + 60


def test_overlay_groups():
    d = pd.DataFrame(dict(icao=["a1"], callsign=["UAL1"], origin=["DEN"], dest=["FAT"], t0=[T], t1=[T + 2 * H]))
    flights = pd.DataFrame(dict(
        icao=["b9", "b8", "a1", "a1", "a1"], callsign=["UAL1", "UAL1", "UAL1", "UAL1", "UAL7"],
        origin=["DEN", "DEN", "DEN", "FAT", "SFO"], dest=["SFO", "SFO", "FAT", "SFO", "LAX"],
        t0=[T - 2 * 86400, T - 86400, T, T + 4 * H, T + 7 * H], t1=[T - 2 * 86400 + 2 * H, T - 86400 + 2 * H,
                                                                     T + 2 * H, T + 5 * H, T + 8 * H]))
    g = overlay_groups(d, flights, "SFO")
    assert g[["group", "icao"]].values.tolist() == [["diverted", "a1"], ["onward", "a1"], ["usual", "b8"]]
    assert g.loc[g["group"] == "onward", "t0"].iloc[0] == T + 4 * H - 60
