import numpy as np
import pandas as pd

import runway_clusters as rc

H = 3600.0
DAY = 24 * H


def _sw(airport, mids):
    return pd.DataFrame(dict(airport=airport, change_t0=[m - 300 for m in mids], change_t1=[m + 300 for m in mids]))


def test_quadrant():
    assert [rc.quadrant(d) for d in ["04", "12", "19", "28", "36", "08+09+10"]] == ["NE", "SE", "SW", "NW", "NE", "NE"]


def test_matched_counts_a_within_tolerance():
    a = np.array([0.0, 10 * H, 20 * H])
    b = np.array([0.5 * H, 12.5 * H])
    assert rc.matched(a, b, H) == 1
    assert rc.matched(a, b, 3 * H) == 2
    assert rc.matched(a, np.array([]), H) == 0


def test_pairs_finds_coupled_airports_and_their_lag():
    rng = np.random.default_rng(1)
    t0, t1 = 0.0, 27 * DAY
    a = np.sort(rng.uniform(t0 + DAY, t1 - DAY, 10))
    lonely = np.sort(rng.uniform(t0 + DAY, t1 - DAY, 10))
    sw = pd.concat([_sw("AAA", a), _sw("BBB", a + 20 * 60), _sw("CCC", lonely)])
    pr = rc.pairs(sw, ["AAA", "BBB", "CCC"], t0, t1).set_index(["a", "b"])
    ab = pr.loc[("AAA", "BBB")]
    assert ab["matched_1h"] == 10 and ab["p_1h"] < 0.01 and ab["median_offset_min"] == 20
    assert pr.loc[("BBB", "AAA"), "median_offset_min"] == -20
    assert pr.loc[("AAA", "CCC"), "matched_1h"] < 5


def test_joint_counts_only_quarter_hours_where_all_are_in_an_episode():
    eps = pd.DataFrame(dict(airport=["AAA", "AAA", "BBB"], dir=["28", "19", "30"],
                            t0=[0.0, 10 * H, 0.0], t1=[10 * H, 20 * H, 15 * H]))
    jt = rc.joint(eps, ["AAA", "BBB"], 0.0, 20 * H)
    got = {(r.AAA, r.BBB): r.quarter_hours for r in jt.itertuples()}
    assert got == {("28", "30"): 40, ("19", "30"): 20}


def test_near_pairs_and_coupled_find_the_cluster():
    rng = np.random.default_rng(2)
    t0, t1 = 0.0, 27 * DAY
    a = np.sort(rng.uniform(t0 + DAY, t1 - DAY, 10))
    sw = pd.concat([_sw("AAA", a).assign(lat=51.47, lon=-0.45), _sw("BBB", a + 600).assign(lat=51.15, lon=-0.19),
                    _sw("CCC", np.sort(rng.uniform(t0 + DAY, t1 - DAY, 10))).assign(lat=51.88, lon=0.24),
                    _sw("FAR", a).assign(lat=55.95, lon=-3.37)])
    near = rc.near_pairs(sw, 120, t0, t1)
    assert {frozenset((r.a, r.b)) for r in near.itertuples()} == {
        frozenset(p) for p in [("AAA", "BBB"), ("AAA", "CCC"), ("BBB", "CCC")]}
    assert rc.coupled(near) == [["AAA", "BBB"]]
