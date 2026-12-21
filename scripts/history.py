# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = ["pandas", "pyarrow>=17"]
# ///
"""Who flew which route on which day: the history the nightly update judges diversions and operators by.

Usage (a back-fill, from flights tables named flights-<region>-<first>-to-<last>.parquet):
    uv run scripts/history.py analysis/flights-us-*.parquet -o web/data
    uv run scripts/history.py analysis/flights-europe-*.parquet -o web/data --days 2026-12-01..2026-12-19

One small file per region and local day (03:00 to 03:00 in the region's time zone), web/data/history-<region>-<date>
.csv.gz, published beside the exports: flights per callsign, airline, origin, destination and whether an airliner
(A3-A5), for flights with an airline callsign and a known destination; an origin not seen (first seen in the air) is
UNSEEN. A US day is about 25,000 rows, 140 KB. diversions.py learns each callsign's usual destination from the 14
days before a flight, and flights.py which operators fly a schedule (operator_scores), so a machine that keeps
nothing between runs (the GitHub Action) needs only the last 15 days' files, which each run then extends.

Only the functions that read or count need pandas (imported in them), so stdlib-only scripts (update_web.py,
deploy_web.py) can use the names and windows.

A back-fill writes each local day a table's name covers (whole: its batch had the UTC days around it) from the newest
such table; days already written are replaced only with --force.
"""

from __future__ import annotations

import argparse
import gzip
import io
import re
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import region_config

if TYPE_CHECKING:
    import pandas as pd

AIRLINERS = ("A3", "A4", "A5")
UNSEEN = "?"  # the origin of a flight first seen in the air: from outside the region (an international arrival,
              # first seen offshore) or out of coverage
COLUMNS = ["callsign", "airline", "origin", "dest", "airliner", "n"]
DAYS = 14         # days before a day that judge it
CUT = 0.4         # an operator flies a schedule if this share of its flights are on routes flown on MIN_DAYS days
MIN_DAYS = 4
MIN_SCORE_DAYS = 7  # fewer days of history than this: operators aren't scored (nothing is MIN_DAYS-repeated)
MIN_FLIGHTS = 20  # fewer flights than this in the window: too few to say, so it counts as scheduled
NAME_RX = re.compile(r"history-([a-z]+)-(\d{4}-\d\d-\d\d)\.csv\.gz$")
TABLE_RX = re.compile(r"flights-([a-z]+)-(\d{4}-\d\d-\d\d)-to-(\d{4}-\d\d-\d\d)\.parquet$")


def local_day(f: pd.DataFrame) -> pd.Series:
    """The local day (export_web's, from 03:00) each flight left in, in its region's time zone."""
    import pandas as pd
    out = pd.Series(index=f.index, dtype=object)
    for region, g in f.groupby("region"):
        t = pd.to_datetime(g["t0"], unit="s", utc=True).dt.tz_convert(region_config.tz(region))
        start = region_config.DAY_START
        out.loc[g.index] = (t - pd.Timedelta(hours=start.hour, minutes=start.minute)).dt.date
    return out


def day_counts(f: pd.DataFrame) -> pd.DataFrame:
    """Flights per local day, callsign, airline, origin (UNSEEN if unknown), destination and airliner (1 or 0), of a
    flights table's flights with an airline callsign and a known destination."""
    import pandas as pd
    f = f[f["airline"].notna() & f["callsign"].notna() & f["dest"].notna()]
    f = f.assign(day=local_day(f), origin=f["origin"].astype(object).where(f["origin"].notna(), UNSEEN),
                 airliner=f["category"].isin(AIRLINERS).astype("int64"))
    c = f.groupby(["day", *COLUMNS[:-1]]).size().rename("n").reset_index()
    return c.astype({"airliner": "int64", "n": "int64"})


def file_name(region: str, day: date) -> str:
    return f"history-{region}-{day.isoformat()}.csv.gz"


def write(counts: pd.DataFrame, path: Path) -> None:
    """One day's counts (any day column is left out: the name says it), sorted and gzipped without a timestamp, so
    the same counts give the same bytes."""
    c = counts[COLUMNS].sort_values(COLUMNS[:-1]).reset_index(drop=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(c.to_csv(index=False).encode(), mtime=0))


def read(paths: list[Path]) -> pd.DataFrame:
    """Counts from history files, with the day from each name."""
    import pandas as pd
    parts = []
    for p in paths:
        c = pd.read_csv(io.BytesIO(gzip.decompress(p.read_bytes())), dtype={"callsign": str, "airline": str,
                        "origin": str, "dest": str, "airliner": "int64", "n": "int64"}, keep_default_na=False)
        parts.append(c.assign(day=date.fromisoformat(NAME_RX.search(p.name).group(2))))
    if not parts:
        return pd.DataFrame({"day": [], **{k: [] for k in COLUMNS}})
    return pd.concat(parts, ignore_index=True)[["day", *COLUMNS]]


def window(folder: Path, region: str, day: date, days: int = DAYS) -> list[Path]:
    """The history files in folder for the days before day (at most days of them), oldest first."""
    want = [folder / file_name(region, day - timedelta(days=k)) for k in range(days, 0, -1)]
    return [p for p in want if p.exists()]


def nearest(folder: Path, region: str, day: date, days: int = DAYS) -> list[Path]:
    """The region's history files for the days nearest day, either side (and day itself), at most days of them, in
    date order: what operators are scored by, since they don't change with the date, and the first days of a
    back-fill have little before them."""
    have = sorted(folder.glob(f"history-{region}-*.csv.gz"))
    dated = [(abs((date.fromisoformat(m.group(2)) - day).days), p) for p in have if (m := NAME_RX.search(p.name))]
    return sorted(p for _, p in sorted(dated)[:days])


def operator_scores(counts: pd.DataFrame, min_days: int = MIN_DAYS) -> pd.DataFrame:
    """Per airline: flights with both ends known, and the share of them on a callsign and route flown on at least
    min_days of the days given. Scheduled operators score 0.8-0.97; NetJets, Flexjet and military airlift under 0.15."""
    import pandas as pd
    k = counts[(counts["origin"] != UNSEEN) & (counts["airline"] != "")]
    days = k.groupby(["callsign", "origin", "dest"])["day"].transform("nunique")
    g = k.assign(rep=k["n"].where(days >= min_days, 0)).groupby("airline")
    return pd.DataFrame({"flights": g["n"].sum(), "score": g["rep"].sum() / g["n"].sum()})


def scheduled(scores: pd.DataFrame, airlines, cut: float = CUT, min_flights: int = MIN_FLIGHTS) -> list[bool]:
    """Whether each airline flies a schedule: scores at least cut, or has too few flights to say (or none: a new
    operator). No airline (an N-number callsign) is not."""
    out = []
    for a in airlines:
        if not isinstance(a, str) or not a:
            out.append(False)
        elif a not in scores.index or scores.at[a, "flights"] < min_flights:
            out.append(True)
        else:
            out.append(bool(scores.at[a, "score"] >= cut))
    return out


def table_days(path: Path) -> tuple[str, date, date] | None:
    m = TABLE_RX.search(path.name)
    return (m.group(1), date.fromisoformat(m.group(2)), date.fromisoformat(m.group(3))) if m else None


def backfill(tables: list[Path], out: Path, first: date | None = None, last: date | None = None,
             force: bool = False) -> list[Path]:
    """Write each region's local days the tables' names cover, each from the newest table (by mtime) covering it."""
    import pandas as pd
    best: dict[tuple[str, date], Path] = {}
    for t in sorted((t for t in tables if table_days(t)), key=lambda t: t.stat().st_mtime):
        region, a, b = table_days(t)
        for k in range((b - a).days + 1):
            d = a + timedelta(days=k)
            if (first is None or d >= first) and (last is None or d <= last):
                best[(region, d)] = t
    todo = {k: t for k, t in best.items() if force or not (out / file_name(*k)).exists()}
    written = []
    for t in sorted(set(todo.values())):
        c = day_counts(pd.read_parquet(t, columns=["callsign", "airline", "category", "region", "origin", "dest", "t0"]))
        for (region, d), src in sorted(todo.items()):
            if src == t:
                p = out / file_name(region, d)
                write(c[c["day"] == d], p)
                written.append(p)
    return written


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("tables", type=Path, nargs="+", help="flights tables, flights-<region>-<first>-to-<last>.parquet")
    ap.add_argument("-o", "--out", type=Path, required=True, help="folder for the history files (web/data)")
    ap.add_argument("--days", help="only these local days, A..B")
    ap.add_argument("--force", action="store_true", help="replace history files already written")
    opts = ap.parse_args(argv)
    first = last = None
    if opts.days:
        a, _, b = opts.days.partition("..")
        first, last = date.fromisoformat(a), date.fromisoformat(b or a)
    written = backfill(opts.tables, opts.out, first, last, opts.force)
    print(f"wrote {len(written)} history files to {opts.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
