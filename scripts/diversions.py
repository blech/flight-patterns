# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = ["numpy", "pandas", "pyarrow>=17"]
# ///
"""Flag airline flights that likely diverted: they landed somewhere other than where their callsign usually goes.

Usage:
    uv run scripts/diversions.py analysis/flights-us-2026-11-07-to-2026-12-13.parquet -o analysis/diversions.csv
    uv run scripts/diversions.py analysis/flights-us-*.parquet --days 2026-11-12..2026-11-15 --holds analysis/holds.parquet

Reads flights tables from flights.py (airliners, A3-A5, with an airline callsign). A flight's expected destination is
where flights with its callsign from the same origin (or, for one first seen in the air, such as an international
arrival first seen offshore, from no known origin) went on the --history local days before (03:00 to 03:00 in the
region's time zone), if one airport has at least --min-seen of them and --share of all of them; later days are not
used, so a flight is judged only by what came before it. The end must be an airport (flights.py's `airport` kind):
an ending in a coverage gap, at the region's edge or at 00:00 UTC is unknown, not a diversion.

A flight that landed somewhere other than expected is
    likely    if the same aircraft, under the same callsign, then flew from there to the expected airport within
              --onward hours (reason `returned` if it had landed back at its origin, else `diverted`)
    possible  otherwise, if it landed back at its origin, or at an airport flights with its callsign from that
              origin didn't go to on any other day within --history days either side (`one-off`); an onward flight
              under another callsign is noted in `onward_callsign`
and is not flagged if its callsign also flies there on other days (a schedule change or a varying route).

--holds adds the aircraft's holds (find_loops.py) during the flight. Writes a CSV (-o) and prints a summary by day
and by expected airport, where a cluster (weather, a closure) stands out. Tables may overlap: a flight in several
(the same aircraft leaving within a minute) is kept once, from the first table given.
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

import history as history_files
from history import UNSEEN, local_day  # noqa: F401 (local_day: used here and by callers)

AIRLINERS = ("A3", "A4", "A5")
COLUMNS = ["flight_id", "icao", "callsign", "airline", "category", "type", "region", "origin", "start_kind",
           "dest", "end_kind", "t0", "t1"]


def load(paths: list[Path]) -> pd.DataFrame:
    parts = [pd.read_parquet(p, columns=COLUMNS).assign(table=i) for i, p in enumerate(paths)]
    f = pd.concat(parts, ignore_index=True)
    f = f[f["category"].isin(AIRLINERS) & f["airline"].notna()]
    f = f.assign(minute=(f["t0"] // 60).astype("int64")).sort_values(["table", "t0"])
    f = f.drop_duplicates(["icao", "minute"]).drop(columns=["minute", "table"])
    f["flight_id"] = np.arange(1, len(f) + 1)  # each table numbers its own flights
    return f.reset_index(drop=True)


def _okey(f: pd.DataFrame) -> pd.Series:
    return f["origin"].astype(object).where(f["origin"].notna(), UNSEEN)


def _counts(f: pd.DataFrame, hist: pd.DataFrame | None = None) -> pd.DataFrame:
    """Flights per callsign, origin (UNSEEN if unknown), destination and local day (not back to the origin). With
    hist (history.read), its days come from it instead of f: each file is a whole day, where a flights table's first
    day starts at a UTC midnight."""
    f = f.assign(okey=_okey(f))
    k = f[f["dest"].notna() & (f["okey"] != f["dest"])]
    own = k.groupby(["callsign", "okey", "dest", "day"]).size().rename("n").reset_index()
    if hist is None or hist.empty:
        return own
    h = hist[(hist["airliner"] == 1) & (hist["origin"] != hist["dest"])].rename(columns={"origin": "okey"})
    h = h.groupby(["callsign", "okey", "dest", "day"])["n"].sum().reset_index()
    return pd.concat([own[~own["day"].isin(set(h["day"]))], h], ignore_index=True)


def usual(f: pd.DataFrame, history=14, min_seen=3, share=0.8, hist: pd.DataFrame | None = None) -> pd.DataFrame:
    """expected destination (or None), seen and total, indexed by flight_id, from the --history days before."""
    f = f.assign(day=local_day(f)) if "day" not in f else f
    counts = _counts(f, hist)
    k = f.assign(okey=_okey(f)).loc[f["callsign"].notna(), ["flight_id", "callsign", "okey", "day"]]
    m = k.merge(counts, on=["callsign", "okey"], suffixes=("", "_h"))
    lag = np.array([(a - b).days for a, b in zip(m["day"], m["day_h"])])
    m = m[(lag >= 1) & (lag <= history)]
    by = m.groupby(["flight_id", "dest"])["n"].sum().rename("seen").reset_index()
    by["total"] = by.groupby("flight_id")["seen"].transform("sum")
    top = by.sort_values(["flight_id", "seen"], ascending=[True, False]).drop_duplicates("flight_id")
    top = top.set_index("flight_id").rename(columns={"dest": "expected"})
    ok = (top["seen"] >= min_seen) & (top["seen"] >= share * top["total"])
    top["expected"] = top["expected"].where(ok, None)
    out = top.reindex(f["flight_id"])
    out["expected"] = out["expected"].astype(object).where(out["expected"].notna(), None)
    return out


def _elsewhere(c: pd.DataFrame, counts: pd.DataFrame, history: int) -> np.ndarray:
    """Whether flights with each candidate's callsign from its origin went to its destination on another day
    within history days either side."""
    m = c.assign(okey=_okey(c))[["flight_id", "callsign", "okey", "dest", "day"]].merge(
        counts, on=["callsign", "okey", "dest"], suffixes=("", "_h"))
    gap = np.array([abs((a - b).days) for a, b in zip(m["day"], m["day_h"])])
    hit = set(m.loc[(gap >= 1) & (gap <= history), "flight_id"])
    return c["flight_id"].isin(hit).to_numpy()


def _holds(c: pd.DataFrame, holds: pd.DataFrame) -> pd.DataFrame:
    """Number and minutes of each candidate's holds that began during the flight."""
    h = holds[["icao", "t0", "t1"]].rename(columns={"t0": "h0", "t1": "h1"})
    m = c[["flight_id", "icao", "t0", "t1"]].merge(h, on="icao")
    m = m[(m["h0"] >= m["t0"]) & (m["h0"] <= m["t1"])]
    g = m.assign(minutes=(m["h1"] - m["h0"]) / 60).groupby("flight_id")
    out = pd.DataFrame(dict(holds=g.size(), hold_min=g["minutes"].sum().round().astype("int64")))
    return out.reindex(c["flight_id"]).fillna(0).astype("int64")


def find(f: pd.DataFrame, history=14, min_seen=3, share=0.8, onward_h=12.0,
         holds: pd.DataFrame | None = None, hist: pd.DataFrame | None = None) -> pd.DataFrame:
    """Candidate diversions, one row each (see the module docstring)."""
    f = f.assign(day=local_day(f)).sort_values(["icao", "t0"]).reset_index(drop=True)
    exp = usual(f, history, min_seen, share, hist)
    f["expected"], f["seen"], f["total"] = (exp[c].to_numpy() for c in ("expected", "seen", "total"))
    nxt = f.groupby("icao").shift(-1)
    for col in ("origin", "dest", "callsign", "t0"):
        f[f"next_{col}"] = nxt[col]
    c = f[f["expected"].notna() & f["dest"].notna() & (f["dest"] != f["expected"])].copy()
    if c.empty:
        return c.assign(level=[], reason=[])
    wait = (c["next_t0"] - c["t1"]) / 60
    onward = (c["next_origin"] == c["dest"]) & (c["next_dest"] == c["expected"]) & (wait <= onward_h * 60)
    returned = (c["dest"] == c["origin"]).to_numpy()
    elsewhere = _elsewhere(c, _counts(f, hist), history)
    likely = (onward & (c["next_callsign"] == c["callsign"])).to_numpy()
    c["level"] = np.where(likely, "likely", np.where(returned | ~elsewhere, "possible", None))
    c["reason"] = np.where(returned, "returned", np.where(likely, "diverted", "one-off"))
    c["onward_min"] = wait.where(onward).round().astype("Int64")
    c["onward_callsign"] = c["next_callsign"].where(onward)
    c = c[c["level"].notna()].copy()
    if holds is not None:
        c = c.join(_holds(c, holds).reset_index(drop=True).set_index(c.index))
    cols = ["day", "level", "reason", "callsign", "icao", "type", "origin", "expected", "dest", "seen", "total",
            "t0", "t1", "onward_min", "onward_callsign"] + (["holds", "hold_min"] if holds is not None else [])
    return c.sort_values(["day", "t1"])[cols].reset_index(drop=True)


def summary(d: pd.DataFrame, top=12) -> str:
    if d.empty:
        return "no candidates"
    out = []
    n = d.pivot_table(index="day", columns="level", values="icao", aggfunc="size", fill_value=0)
    out.append("by local day:\n" + n.to_string())
    lk = d[d["level"] == "likely"]
    cl = lk.groupby(["day", "expected"]).agg(n=("icao", "size"), to=("dest", lambda s: ", ".join(
        f"{k} {v}" if v > 1 else k for k, v in s.value_counts().items())))
    cl = cl[cl["n"] >= 3].sort_values("n", ascending=False).head(top)
    out.append("biggest clusters of likely diversions, by day and expected airport:\n"
               + (cl.to_string() if len(cl) else "(none of 3 or more)"))
    return "\n\n".join(out)


def parse_days(spec: str) -> tuple[date, date]:
    a, _, b = spec.partition("..")
    return date.fromisoformat(a), date.fromisoformat(b or a)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("flights", type=Path, nargs="+", help="flights tables from flights.py")
    ap.add_argument("-o", "--out", type=Path, help="CSV of candidates")
    ap.add_argument("--days", help="local days to report, A..B (default: all but the first --min-seen days, which have too "
                    "little before them)")
    ap.add_argument("--history", type=int, default=14, help="local days before a flight to learn from (default 14)")
    ap.add_argument("--min-seen", type=int, default=3, help="flights needed to the usual airport (default 3)")
    ap.add_argument("--share", type=float, default=0.8, help="share of them that went there (default 0.8)")
    ap.add_argument("--onward", type=float, default=12.0, help="hours to fly on to the usual airport (default 12)")
    ap.add_argument("--holds", type=Path, help="holds table from find_loops.py")
    ap.add_argument("--history-files", type=Path, nargs="+", default=[], metavar="FILE",
                    help="history files (history.py) for the days before the tables': a day in both comes from its file")
    opts = ap.parse_args(argv)

    f = load(opts.flights)
    holds = pd.read_parquet(opts.holds, columns=["icao", "t0", "t1"]) if opts.holds else None
    hist = history_files.read(opts.history_files) if opts.history_files else None
    d = find(f, opts.history, opts.min_seen, opts.share, opts.onward, holds, hist)
    days = sorted(set(local_day(f)))
    first, last = parse_days(opts.days) if opts.days else (days[0] + timedelta(days=0 if hist is not None else opts.min_seen), days[-1])
    d = d[(d["day"] >= first) & (d["day"] <= last)]
    print(f"{len(f):,} airline flights; {len(d):,} candidates on {first}..{last}", file=sys.stderr)
    print(summary(d), file=sys.stderr)
    if opts.out:
        opts.out.parent.mkdir(parents=True, exist_ok=True)
        d.assign(t0=pd.to_datetime(d["t0"], unit="s", utc=True).dt.strftime("%Y-%m-%dT%H:%MZ"),
                 t1=pd.to_datetime(d["t1"], unit="s", utc=True).dt.strftime("%Y-%m-%dT%H:%MZ")).to_csv(opts.out, index=False)
        print(f"wrote {opts.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
