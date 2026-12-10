# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = ["numpy", "pandas", "pyarrow>=17", "matplotlib"]
# ///
"""Do nearby airports switch runway direction together? Compare runway_flow.py's switches and episodes between them.

Usage:
    uv run scripts/runway_flow.py parquet/2026-1[12]-*-us --region us --airports SFO,OAK,SJC,JFK,LGA,EWR \
        -o analysis/runway-clusters
    uv run scripts/runway_clusters.py analysis/runway-clusters --region us \
        --cluster SFO,OAK,SJC --cluster JFK,LGA,EWR --zoom SFO,OAK,SJC@2026-11-12T12:00..2026-11-19T00:00

For each ordered pair in a cluster: how many of A's switches have one of B's within 1, 2 and 3 hours, against what
B's switches shifted by random offsets (at least 8 h) give by chance, and the median offset of B's nearest switch.
For each cluster: the share of quarter-hours in each combination of arrival directions (counting only quarter-hours
in which every airport is in an episode). Both go to stdout and to pairs-<region>.csv / joint-<region>.csv.

--near KM finds clusters instead of (or as well as) naming them: every pair within KM is tested both ways, and
pairs where both beat chance at 2 h (p <= 0.01, at least 3 matched) are joined into clusters.

Writes strips-<region>.png: one row per airport, its episodes coloured by the quadrant its arrivals land toward
(runway numbers on the longer ones), one panel per cluster, in the first airport's local time. --zoom adds one
strip panel for a cluster and a window (local time) with the midpoint of each changeover marked.
"""
from __future__ import annotations

import argparse
import itertools
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

HOURS = (1, 2, 3)
MIN_SHIFT_S = 8 * 3600
SHUFFLES = 500
BIN_S = 900
P_MAX = 0.01      # --near: a pair is coupled when both directions beat chance at 2 h with p at most this
MIN_MATCHED = 3   # ... and at least this many switches matched
# landing quadrant -> colour, hatch. Four hues can't all be told apart under colour-blindness, so the fourth is hatched
QUAD = {"NE": ("#6a4ce2", "////"), "SE": ("#f47230", None), "SW": ("#00b894", None), "NW": ("#257de0", None)}
QUAD_NAMES = {"NE": "toward NE (000–089°)", "SE": "toward SE (090–179°)", "SW": "toward SW (180–269°)",
              "NW": "toward NW (270–359°)"}


def quadrant(direction: str) -> str:
    """'28' -> 'NW'; a merged direction ('08+09+10') by its first number."""
    return ["NE", "SE", "SW", "NW"][int(direction.split("+")[0]) * 10 % 360 // 90]


def midpoints(sw: pd.DataFrame, airport: str) -> np.ndarray:
    s = sw[sw["airport"] == airport]
    return ((s["change_t0"] + s["change_t1"]) / 2).to_numpy(float)


def matched(a: np.ndarray, b: np.ndarray, tol_s: float) -> int:
    """How many of a have some b within tol_s."""
    if not len(a) or not len(b):
        return 0
    return int((np.abs(a[:, None] - b[None, :]).min(1) <= tol_s).sum())


def by_chance(a: np.ndarray, b: np.ndarray, tol_s: float, t0: float, t1: float, rng, n: int = SHUFFLES) -> np.ndarray:
    """matched(a, b) with b shifted circularly through [t0, t1) by n random offsets of at least MIN_SHIFT_S."""
    span = t1 - t0
    shifts = rng.uniform(MIN_SHIFT_S, span - MIN_SHIFT_S, n)
    return np.array([matched(a, t0 + (b - t0 + s) % span, tol_s) for s in shifts])


def pairs(sw: pd.DataFrame, cluster: list[str], t0: float, t1: float, seed: int = 0) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    rows = []
    for a_ap, b_ap in itertools.permutations(cluster, 2):
        a, b = midpoints(sw, a_ap), midpoints(sw, b_ap)
        row = dict(a=a_ap, b=b_ap, n_a=len(a), n_b=len(b))
        for h in HOURS:
            m = matched(a, b, h * 3600)
            null = by_chance(a, b, h * 3600, t0, t1, rng)
            row[f"matched_{h}h"] = m
            row[f"chance_{h}h"] = round(float(null.mean()), 2)
            row[f"p_{h}h"] = round(float((null >= m).mean()), 3)
        if len(a) and len(b):
            d = b[None, :] - a[:, None]
            near = d[np.arange(len(a)), np.abs(d).argmin(1)]
            near = near[np.abs(near) <= max(HOURS) * 3600]
            row["median_offset_min"] = round(float(np.median(near)) / 60) if len(near) else None
        else:
            row["median_offset_min"] = None
        rows.append(row)
    return pd.DataFrame(rows)


def states(eps: pd.DataFrame, airport: str, bins: np.ndarray) -> np.ndarray:
    """The episode direction each quarter-hour starting at bins is in, or None."""
    out = np.full(len(bins), None, object)
    for r in eps[eps["airport"] == airport].itertuples():
        out[(bins >= r.t0) & (bins < r.t1)] = r.dir
    return out


def joint(eps: pd.DataFrame, cluster: list[str], t0: float, t1: float) -> pd.DataFrame:
    bins = np.arange(t0, t1, BIN_S)
    st = pd.DataFrame({ap: states(eps, ap, bins) for ap in cluster}).dropna()
    out = st.value_counts().rename("quarter_hours").reset_index()
    out["share"] = (out["quarter_hours"] / max(len(st), 1)).round(4)
    return out


def _km(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = np.radians(lat1), np.radians(lat2)
    h = np.sin((p2 - p1) / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(np.radians(lon2 - lon1) / 2) ** 2
    return float(6371.0 * 2 * np.arcsin(np.sqrt(h)))


def near_pairs(sw: pd.DataFrame, km: float, t0: float, t1: float, seed: int = 0) -> pd.DataFrame:
    """pairs() for every two airports with switches within km of each other, both ways, with their distance."""
    at = sw.groupby("airport")[["lat", "lon"]].first()
    rows = []
    for a, b in itertools.combinations(sorted(at.index), 2):
        d = _km(at.at[a, "lat"], at.at[a, "lon"], at.at[b, "lat"], at.at[b, "lon"])
        if d <= km:
            rows.append(pairs(sw, [a, b], t0, t1, seed).assign(km=round(d)))
    return pd.concat(rows, ignore_index=True) if rows else pd.DataFrame()


def coupled(pr: pd.DataFrame, p_max: float = P_MAX, min_matched: int = MIN_MATCHED) -> list[list[str]]:
    """Clusters: connected airports, joined where both directions of a pair beat chance at 2 h (p <= p_max) with at
    least min_matched switches matched. Busiest-first order isn't known here, so airports come alphabetically."""
    ok = pr[(pr["p_2h"] <= p_max) & (pr["matched_2h"] >= min_matched)]
    both = {frozenset((r.a, r.b)) for r in ok.itertuples()
            if ((ok["a"] == r.b) & (ok["b"] == r.a)).any()}
    parent: dict[str, str] = {}

    def find(x):
        while parent.setdefault(x, x) != x:
            x = parent[x]
        return x
    for e in both:
        a, b = sorted(e)
        parent[find(b)] = find(a)
    groups: dict[str, list[str]] = {}
    for x in parent:
        groups.setdefault(find(x), []).append(x)
    return sorted((sorted(g) for g in groups.values()), key=lambda g: (-len(g), g))


def _strip(ax, eps, aps, tz, lo, hi, label_s, sw=None):
    import matplotlib.dates as mdates

    def local(t):
        return datetime.fromtimestamp(t, tz).replace(tzinfo=None)

    for row, ap in enumerate(aps):
        y = len(aps) - 1 - row
        for r in eps[eps["airport"] == ap].itertuples():
            a, b = local(r.t0), local(r.t1)
            colour, hatch = QUAD[quadrant(r.dir)]
            ax.barh(y, b - a, left=a, height=0.72, color=colour, hatch=hatch, edgecolor="white", linewidth=1)
            m = a + (b - a) / 2
            if r.t1 - r.t0 >= label_s and lo < m < hi:
                ax.text(m, y, r.dir.replace("+", "/"), ha="center", va="center", fontsize=8.5, color="white",
                        fontweight="bold")
        if sw is not None:
            for t in midpoints(sw, ap):
                lt = local(t)
                if lo < lt < hi:
                    ax.text(lt, y + 0.42, lt.strftime("%H:%M"), ha="center", va="bottom", fontsize=7.5,
                            color="#666666")
    ax.set_yticks(range(len(aps)), aps[::-1], fontsize=11)
    ax.set_ylim(-0.6, len(aps) - 0.4 + (0.35 if sw is not None else 0))
    ax.set_xlim(lo, hi)
    if (hi - lo).days > 10:
        ax.xaxis.set_major_locator(mdates.DayLocator())
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%-d\n%b"))
        ax.grid(axis="x", color="#dddddd", linewidth=0.6)
    else:
        ax.xaxis.set_major_locator(mdates.HourLocator(byhour=[0]))
        ax.xaxis.set_minor_locator(mdates.HourLocator(byhour=[6, 12, 18]))
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%a %-d %b"))
        ax.grid(axis="x", which="major", color="#cccccc", linewidth=0.8)
        ax.grid(axis="x", which="minor", color="#eeeeee", linewidth=0.6)
    ax.tick_params(axis="x", labelsize=8.5, length=0)
    ax.set_axisbelow(True)
    for s in ax.spines.values():
        s.set_visible(False)


def draw(eps: pd.DataFrame, sw: pd.DataFrame, clusters: list[list[str]], zones: dict[str, str],
         zooms: list[tuple[list[str], datetime, datetime]], out: Path, note: str) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Patch

    panels = [(c, None) for c in clusters] + [(c, (lo, hi)) for c, lo, hi in zooms]
    heights = [len(c) + (0.6 if z else 0) for c, z in panels]
    fig, axes = plt.subplots(len(panels), 1, figsize=(18, 0.62 * sum(heights) + 0.75 * len(panels) + 0.6), dpi=110,
                             gridspec_kw=dict(height_ratios=heights), squeeze=False)
    t0, t1 = eps["t0"].min(), eps["t1"].max()
    for ax, (aps, window) in zip(axes[:, 0], panels):
        tz = ZoneInfo(zones[aps[0]])
        place = zones[aps[0]]
        if window is None:
            lo = datetime.fromtimestamp(t0, tz).replace(tzinfo=None)
            hi = datetime.fromtimestamp(t1, tz).replace(tzinfo=None)
            _strip(ax, eps, aps, tz, lo, hi, 9 * 3600)
            ax.set_title(f"{'/'.join(aps)}: arrival runway direction by episode (local time, {place})",
                         loc="left", fontsize=11, color="#191919")
        else:
            lo, hi = window
            _strip(ax, eps, aps, tz, lo, hi, 3 * 3600, sw)
            ax.set_title(f"{'/'.join(aps)}, {lo:%-d %b %H:%M} – {hi:%-d %b %H:%M}: arrival direction, with the midpoint"
                         f" of each changeover (local time, {place})", loc="left", fontsize=11, color="#191919")
    fig.legend(handles=[Patch(facecolor=QUAD[q][0], hatch=QUAD[q][1], edgecolor="white", label=QUAD_NAMES[q])
                        for q in QUAD], loc="lower center", ncol=4, frameon=False, fontsize=9,
               bbox_to_anchor=(0.5, 0.2 / fig.get_figheight()))
    fig.text(0.01, 0.05 / fig.get_figheight(), note, fontsize=8, color="#666666")
    fig.tight_layout(rect=(0, 0.6 / fig.get_figheight(), 1, 1))
    fig.savefig(out)
    plt.close(fig)


def _zoom(s: str) -> tuple[list[str], datetime, datetime]:
    aps, window = s.split("@")
    lo, hi = window.split("..")
    return [x.strip().upper() for x in aps.split(",")], datetime.fromisoformat(lo), datetime.fromisoformat(hi)


def main(argv=None) -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("dir", type=Path, help="runway_flow.py's output folder")
    p.add_argument("--region", required=True)
    p.add_argument("--cluster", action="append", default=[], help="comma-separated IATA codes; repeat per cluster")
    p.add_argument("--near", type=float, metavar="KM",
                   help="test every pair of airports within KM; coupled pairs (near-<region>.csv) form the clusters")
    p.add_argument("--zoom", action="append", default=[], help="CODES@START..END in the first airport's local time")
    p.add_argument("-o", "--out", type=Path, help="output folder (default: the input folder)")
    a = p.parse_args(argv)
    out = a.out or a.dir
    out.mkdir(parents=True, exist_ok=True)

    eps = pd.read_csv(a.dir / f"episodes-{a.region}.csv", dtype={"dir": str})
    sw = pd.read_csv(a.dir / f"switches-{a.region}.csv", dtype={"from_dir": str, "to_dir": str})
    eps["dir"] = eps["dir"].str.zfill(2)
    clusters = [[x.strip().upper() for x in c.split(",")] for c in a.cluster]
    t0, t1 = float(eps["t0"].min()), float(eps["t1"].max())
    if a.near:
        near = near_pairs(sw, a.near, t0, t1)
        near.to_csv(out / f"near-{a.region}.csv", index=False)
        found = coupled(near)
        print(f"{len(near) // 2} pairs within {a.near:g} km; coupled: "
              f"{'; '.join('/'.join(c) for c in found) or 'none'}\n")
        clusters += [c for c in found if set(c) not in [set(k) for k in clusters]]
    if not clusters:
        raise SystemExit("no clusters: give --cluster, or --near KM")
    zooms = [_zoom(z) for z in a.zoom]
    missing = sorted({ap for c in clusters + [z[0] for z in zooms] for ap in c} - set(eps["airport"]))
    if missing:
        raise SystemExit(f"no episodes for {', '.join(missing)}: run runway_flow.py with --airports including them")
    zones = dict(zip(sw["airport"], sw["tz"]))

    all_pairs, all_joint = [], []
    for c in clusters:
        pr = pairs(sw, c, t0, t1)
        jt = joint(eps, c, t0, t1)
        print(pr.to_string(index=False), "\n")
        print(f"{'/'.join(c)}: joint arrival directions over {int(jt['quarter_hours'].sum())} quarter-hours")
        print(jt.head(10).to_string(index=False), "\n")
        all_pairs.append(pr.assign(cluster="/".join(c)))
        all_joint.append(pd.DataFrame(dict(cluster="/".join(c), dirs=jt[c].agg("/".join, axis=1),
                                           quarter_hours=jt["quarter_hours"], share=jt["share"])))
    pd.concat(all_pairs).to_csv(out / f"pairs-{a.region}.csv", index=False)
    pd.concat(all_joint).to_csv(out / f"joint-{a.region}.csv", index=False)

    first = datetime.fromtimestamp(t0, ZoneInfo("UTC"))
    last = datetime.fromtimestamp(t1, ZoneInfo("UTC"))
    note = ("Gaps: no direction held ≥ 75% for ≥ 1 h with ≥ 8 arrivals (changeovers, nights). "
            f"adsb.lol, airliners only, {first:%-d %b} – {last:%-d %b %Y}.")
    draw(eps, sw, clusters, zones, zooms, out / f"strips-{a.region}.png", note)
    print(f"-> {out}")


if __name__ == "__main__":
    main()
