# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = ["numpy", "pandas", "pyarrow>=17", "pyproj", "pillow", "orjson"]
# ///
"""Export one day of traces for the browser player in web/: projected, thinned, in hourly binary chunks.

Usage:
    uv run scripts/export_web.py parquet/2026-11-12-us parquet/2026-11-13-us --day 2026-11-12 \\
        --flights analysis/flights.parquet -o web/data/2026-11-12-us
    python3 web/serve.py        # then open http://localhost:8800/?data=2026-11-12-us

The folder above the output (web/data) gets an index.json listing every export, for the player's menu, and a
basemap-<view>.json.gz shared by every export of that view (written once; --basemap-only rewrites it alone):
coastline (Natural Earth 50m), US state lines, runways near the top --airports airports by passengers or by
freight (US, neasia; passengers only in Europe) and their IATA labels, every runway in the region (OpenStreetMap, thinned
at 20 m), and the whole-degree grid intersections, in projected metres:
    {"proj", "layers": {"coast"|"states"|"runways"|"runways_all": {"starts": [...], "xy": [x0, y0, x1, y1, ...]}},
     "grid": [x, y, step, east, north, ...],    step 10, 5 or 1: the coarsest whole-degree grid the point lies on;
                                                east, north: the projected directions of the parallel and meridian
                                                there, in tenths of a degree anticlockwise from +x
     "airports": [[code, x, y, rank], ...]}     rank 0 is the busiest, by the better of its two rankings

Points are projected into the view's equal-area projection and each leg is thinned with Douglas-Peucker
(--tolerance metres), so straight cruise collapses to a few vertices while turns and holds keep theirs.
The output folder holds:
    meta.json          view, time window, chunk list and the plane counter (distinct aircraft in the last 90 s,
                       every 30 s); with --partial also partial: true and full_end, the whole day's end
    flights-<h>.json   per flight: origin, dest, airline, type (indexes into the dictionaries beside them), callsign,
                       icao (the aircraft's address); with --links also links: {"regions": [names], "origin" and
                       "dest": [[row, index into regions, t], ...]}, the flights that began in or went on to another
                       region and when they were first or last seen there (whole UTC seconds); if the flights table
                       has next_flight (flights.py), continues: {"next": [[row, airport, t], ...], "prev": [...]}, the
                       flights that carried on under the same callsign after landing (a diversion, a through flight):
                       where the next one went and when it was first seen, or where the previous one came from and
                       when it was last seen
    chunk-NN-<h>.bin.gz  one per --chunk seconds, gzipped, little-endian:
                         uint32 leg_start[L]   first vertex of each leg in this chunk
                         int32  leg_flight[L]  row in flights.json, or -1
                         uint16 x[N], y[N]     position within meta.quant (0..65535)
                         int16  t[N]           seconds after the chunk's t0 (the first vertex of a leg may be the
                                               previous chunk's last, so the segment across the boundary is drawn)
                         uint8  alt[N]         altitude / 200 ft
    ends-<h>.bin.gz    the paths of this day's flights before its start and after its end, for the player's selected
                       flight (with --flights; left out if there are none). As a chunk, but t is int32 seconds
                       after meta.start, negative before it, and a run is one piece of a path: where its leg
                       carries on into the day it repeats the day's own first or last vertex, so the two join.
                       From the folders given and --before, the UTC day before them
    diversions-<h>.json  with --diversions (a CSV from diversions.py): the day's candidate diversions, for the
                       player's /diversions pages: {"flights": [{row, level, reason, origin, expected, dest, landed
                       (UTC seconds), next (row of the flight it continued as, or -1), holds, entered (UTC
                       seconds, when it first came inside its cluster's box), onward_landed (when the flight it
                       continued as landed, or null)}, ...] in order of
                       landing, "clusters": {expected airport: {likely, possible, box (projected metres, round the
                       flights' last hour and their onward flights), start (UTC seconds, an hour before the first
                       landing)}}}
<h> is the start of the file's SHA-1, so a day exported again never mixes with cached copies of its old files
(meta.json lists the names; older exports named them chunk-NN.bin.gz and flights.json).
--links (from link_flights.py) fills in airports seen only in another region's data; --linked-to is the newest UTC
day those links used, kept in meta.json so update_web.py knows when a day's links can still improve.
--partial (the newest day, published as soon as adsb.lol releases its UTC file) stops at the first 00:00 UTC after
the day's start; update_web.py exports the day again whole once the next UTC day is out.
A segment belongs to the chunk of its later vertex; meta.max_seg_s is the longest segment, so the player draws
every chunk that overlaps [T - trail, T + max_seg_s].
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import sys
import time
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.compute as pc
import pyarrow.dataset as pads
import pyarrow.parquet as pq
from pyproj import Transformer

import airports as ap_db
import basemap
import history
import livesite
from flightgeo import VIEWS, extent_for, local_day_window, parse_time, view_and_tz

AIRLINER_CATEGORIES = ["A3", "A4", "A5"]
QUANT_MARGIN = 0.25   # positions are quantised over the view extent widened by this much on each side
COUNTER_STEP = 30     # seconds between plane-counter values
COUNTER_WINDOW = 90   # the counter counts aircraft reporting in this many seconds (as render_movie.py)


def load(paths: list[Path], categories, start, end) -> pd.DataFrame:
    frames = []
    for i, p in enumerate(paths):
        filt = (pc.field("t") >= start) & (pc.field("t") < end)
        if categories:
            filt &= pc.field("category").isin(categories)
        df = pads.dataset(str(p), format="parquet").to_table(
            columns=["leg_id", "icao", "t", "lon", "lat", "alt"], filter=filt).to_pandas()
        df["source"] = p.name
        df["key"] = df["leg_id"] + (i << 44)  # leg_id is only unique within one converter output
        frames.append(df)
    df = pd.concat(frames, ignore_index=True)
    return df.sort_values(["key", "t"], kind="stable").reset_index(drop=True)


def split_outside(x, y, leg, box) -> tuple[np.ndarray, np.ndarray]:
    """(keep mask, new leg numbers): points outside box are dropped and a leg resumes as a new one after them."""
    x0, y0, x1, y1 = box
    inside = (x >= x0) & (x <= x1) & (y >= y0) & (y <= y1)
    new = np.r_[True, (leg[1:] != leg[:-1]) | ~inside[:-1]]
    return inside, np.cumsum(new)


def simplify(x, y, leg, tol: float, max_rounds: int = 200) -> np.ndarray:
    """Douglas-Peucker on every leg at once (points sorted by leg, then time): mask of points to keep.
    Each round finds, for every segment between kept points, its farthest point and keeps it if over tol."""
    n = len(x)
    keep = np.zeros(n, dtype=bool)
    if n == 0:
        return keep
    brk = np.flatnonzero(leg[1:] != leg[:-1])
    keep[0] = keep[-1] = True
    keep[brk] = keep[brk + 1] = True
    idx = np.arange(n)
    for _ in range(max_rounds):
        k = np.flatnonzero(keep)
        seg = np.searchsorted(k, idx, side="right") - 1
        a, b = k[seg], k[np.minimum(seg + 1, len(k) - 1)]
        dx, dy = x[b] - x[a], y[b] - y[a]
        px, py = x - x[a], y - y[a]
        ll = dx * dx + dy * dy
        u = np.clip(np.where(ll > 0, (px * dx + py * dy) / np.where(ll > 0, ll, 1), 0.0), 0.0, 1.0)
        d = np.hypot(px - u * dx, py - u * dy)
        d[keep] = 0.0
        segmax = np.maximum.reduceat(d, k)
        add = (d > tol) & (d == segmax[seg])
        if not add.any():
            break
        keep |= add
    return keep


def counter(icao: np.ndarray, t: np.ndarray, start: float, end: float) -> list[int]:
    """Distinct aircraft reporting in the COUNTER_WINDOW seconds before each COUNTER_STEP tick from start."""
    nbins = int(np.ceil((end - start) / COUNTER_STEP)) + 1
    ac = pd.factorize(icao)[0].astype(np.int64)
    b = np.floor((t - start) / COUNTER_STEP).astype(np.int64)
    pairs = np.unique(ac * nbins + b)
    ac_u, b_u = pairs // nbins, pairs % nbins
    span = COUNTER_WINDOW // COUNTER_STEP
    # a report in bin b counts at ticks b+1 .. b+span (a tick at k*STEP looks back over the previous bins)
    ticks = np.unique(np.concatenate([ac_u * (nbins + span + 1) + b_u + s for s in range(1, span + 1)]))
    counts = np.bincount(ticks % (nbins + span + 1), minlength=nbins + span + 1)[:nbins]
    return counts.astype(int).tolist()


def flight_table(flights: pd.DataFrame) -> dict:
    """Columns as indexes into sorted dictionaries (-1 for unknown)."""
    out = {"n": len(flights), "columns": {}, "dicts": {}}
    airports = sorted(set(flights["origin"].dropna()) | set(flights["dest"].dropna()))
    for name, values, cols in (("airports", airports, ("origin", "dest")),
                               ("airlines", sorted(flights["airline"].dropna().unique()), ("airline",)),
                               ("types", sorted(flights["type"].dropna().unique()), ("type",))):
        pos = {v: i for i, v in enumerate(values)}
        out["dicts"][name] = list(values)
        for c in cols:
            out["columns"][c] = [pos.get(v, -1) if isinstance(v, str) else -1 for v in flights[c]]
    for c in ("callsign", "icao"):
        if c in flights:
            out["columns"][c] = [v if isinstance(v, str) else "" for v in flights[c]]
        else:
            out["columns"][c] = [""] * len(flights)
    if "dest_region" in flights:
        regions = sorted(set(flights["origin_region"].dropna()) | set(flights["dest_region"].dropna()))
        out["links"] = {"regions": regions} | {end: [
            [row, regions.index(r), int(t)]
            for row, (r, t) in enumerate(zip(flights[f"{end}_region"], flights[f"{end}_t"])) if isinstance(r, str)]
            for end in ("origin", "dest")}
    if "next_dest" in flights:
        out["continues"] = {end: [[row, code if isinstance(code, str) else "?", int(t)]
                                  for row, (code, t) in enumerate(zip(flights[f"{end}_{a}"], flights[f"{end}_t"]))
                                  if t == t]
                            for end, a in (("next", "dest"), ("prev", "origin"))}
    return out


def continued(flights: pd.DataFrame, allf: pd.DataFrame) -> pd.DataFrame:
    """flights with next_dest and next_t (when it was first seen), prev_origin and prev_t (when last seen), from the
    whole flights table: the flights each continued as or from, which needn't be in this export."""
    by_id = allf.set_index("flight_id")
    out = flights.copy()
    for end, col, t in (("next", "dest", "t0"), ("prev", "origin", "t1")):
        ids = flights[f"{end}_flight"]
        out[f"{end}_{col}"] = ids.map(by_id[col]).astype(object)
        out[f"{end}_t"] = ids.map(by_id[t]).astype("float64")
    return out


def apply_links(flights: pd.DataFrame, links: pd.DataFrame, view: str) -> pd.DataFrame:
    """flights with the airports link_flights.py found for this view's flights in other regions, where their own
    table has none, and origin_region, origin_t, dest_region, dest_t (null unless the flight goes on there)."""
    mine = links[links["region"] == view].set_index("flight_id")
    out = flights.copy()
    for end in ("origin", "dest"):
        found = flights["flight_id"].map(mine[end])
        out[end] = flights[end].astype(object).where(flights[end].notna(), found.astype(object))
        out[f"{end}_region"] = flights["flight_id"].map(mine[f"{end}_region"]).astype(object)
        out[f"{end}_t"] = flights["flight_id"].map(mine[f"{end}_t"])
    return out


DIVERSION_LEAD_S = 3600  # a cluster's box covers each diverted flight's last hour, and its page starts this long
                         # before the first landing
MIN_BOX_M = 250_000      # rank_holds.MIN_WIDTH_KM: a cluster's box is at least this wide and high
BOX_PAD = 0.15           # and padded by this share of its size on each side
BOX_REACH_M = 600_000    # and covers only positions this near the expected airport (flights that turned back to a
                         # far-off origin would otherwise stretch it across the continent)


def diversions_table(csv: pd.DataFrame, flights: pd.DataFrame, fid: np.ndarray, x: np.ndarray, y: np.ndarray,
                     t: np.ndarray, day: str | None = None) -> dict:
    """The diversions.py candidates among this export's flights (those of the local day, if given): each matched to
    its row by aircraft and the minute it was first seen, with the row of the flight it continued as (next_flight, else
    the flight on that diversions.py found, onward_min after it landed; -1 if none or not in this export), and when
    that left and landed. Per expected airport, a cluster: how many of each level, a box (projected
    metres) round the flights' last hour and their onward flights near the airport (where the onward flights landed,
    or else the middle of the diversions' landings), and when its page starts (UTC seconds)."""
    rows = pd.Series(np.arange(len(flights)), index=flights["flight_id"].to_numpy())
    if day is not None:
        csv = csv[csv["day"].astype(str) == day]
    minute = pd.to_datetime(csv["t0"], format="%Y-%m-%dT%H:%MZ", utc=True, errors="coerce")
    csv = csv.drop(columns=["t0", "t1", "callsign", "type"], errors="ignore").assign(
        minute=((minute - pd.Timestamp(0, tz="UTC")) // pd.Timedelta(minutes=1)).astype("Int64"))
    f = flights.assign(row=np.arange(len(flights)), minute=(flights["t0"] // 60).astype("int64"))
    m = csv.reset_index(drop=True).reset_index(names="line").merge(
        f[["icao", "minute", "row", "t1", "flight_id", *(["next_flight"] if "next_flight" in f else [])]],
        on=["icao", "minute"]).drop_duplicates("line").drop_duplicates("row").sort_values("t1")
    out = []
    starts = f.set_index("icao")[["t0", "row"]]
    for r in m.itertuples():
        nxt = getattr(r, "next_flight", None)
        nrow = int(rows.get(int(nxt), -1)) if nxt is not None and not pd.isna(nxt) else -1
        wait = getattr(r, "onward_min", None)
        if nrow < 0 and wait is not None and not pd.isna(wait):
            # no continuation (flights.py links only scheduled operators' stops): the flight on diversions.py found,
            # the same aircraft's flight first seen onward_min (rounded) after this one landed
            mine = starts.loc[[r.icao]] if r.icao in starts.index else starts.iloc[:0]
            near = mine[(mine["t0"] - (r.t1 + 60 * float(wait))).abs() <= 90]
            nrow = int(near["row"].iat[0]) if len(near) else -1
        # first seen in the air (diversions.UNSEEN): the flights table may know it from another region (apply_links)
        linked = flights["origin"].iat[int(r.row)] if "origin" in flights else None
        origin = r.origin if isinstance(r.origin, str) else linked if isinstance(linked, str) else "?"
        out.append(dict(row=int(r.row), level=r.level, reason=r.reason, origin=origin, expected=r.expected,
                        dest=r.dest, landed=int(r.t1), next=nrow, holds=int(getattr(r, "holds", 0) or 0),
                        entered=None,
                        onward_left=int(flights["t0"].iat[nrow]) if nrow >= 0 else None,
                        onward_landed=int(flights["t1"].iat[nrow]) if nrow >= 0 else None))
    clusters = {}
    for code in dict.fromkeys(d["expected"] for d in out):
        mine = [d for d in out if d["expected"] == code]
        sel = np.zeros(len(fid), dtype=bool)
        ends, onward_ends = [], []
        for d in mine:
            this = fid == flights["flight_id"].iat[d["row"]]
            sel |= this & (t >= d["landed"] - DIVERSION_LEAD_S) & (t <= d["landed"])
            if this.any():
                i = np.flatnonzero(this)[np.argmax(t[this])]
                ends.append((x[i], y[i]))
            if d["next"] >= 0:
                nxt = fid == flights["flight_id"].iat[d["next"]]
                sel |= nxt
                if nxt.any():
                    i = np.flatnonzero(nxt)[np.argmax(t[nxt])]
                    onward_ends.append((x[i], y[i]))
        if onward_ends or ends:
            ax, ay = np.median(np.array(onward_ends or ends), axis=0)
            sel &= np.hypot(x - ax, y - ay) <= BOX_REACH_M
        box = None
        if sel.any():
            x0, x1, y0, y1 = x[sel].min(), x[sel].max(), y[sel].min(), y[sel].max()
            w, h = max(x1 - x0, 1.0), max(y1 - y0, 1.0)
            pw, ph = max(w * (1 + 2 * BOX_PAD), MIN_BOX_M), max(h * (1 + 2 * BOX_PAD), MIN_BOX_M)
            cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
            box = [round(cx - pw / 2), round(cy - ph / 2), round(cx + pw / 2), round(cy + ph / 2)]
        for d in mine:  # when each first came inside the box: the page starts as the first comes into view
            this = fid == flights["flight_id"].iat[d["row"]]
            if box is not None:
                this &= (x >= box[0]) & (x <= box[2]) & (y >= box[1]) & (y <= box[3]) & (t <= d["landed"])
            d["entered"] = int(t[this].min()) if this.any() else None
        clusters[code] = dict(likely=sum(d["level"] == "likely" for d in mine),
                              possible=sum(d["level"] == "possible" for d in mine),
                              box=box, start=min(d["landed"] for d in mine) - DIVERSION_LEAD_S)
    return dict(flights=out, clusters=clusters)


def chunks(tq, xq, yq, alt, leg, flight, start, chunk_s) -> list[dict]:
    """Split vertices (sorted by leg, then time) into time chunks; each leg's run in a chunk starts with the
    leg's previous vertex, if any, so the segment crossing into the chunk belongs to it."""
    c = np.floor((tq - start) / chunk_s).astype(np.int64)
    first = np.r_[True, leg[1:] != leg[:-1]]
    run_start = ~first & np.r_[False, c[1:] != c[:-1]]
    prev = np.flatnonzero(run_start) - 1          # vertices copied into the next chunk
    rows = np.r_[np.arange(len(tq)), prev]
    chunk_of = np.r_[c, c[prev + 1]]
    order = np.lexsort((tq[rows], leg[rows], chunk_of))
    rows, chunk_of = rows[order], chunk_of[order]
    out = []
    for k in np.unique(chunk_of):
        r = rows[chunk_of == k]
        t0 = start + k * chunk_s
        lg = leg[r]
        ls = np.flatnonzero(np.r_[True, lg[1:] != lg[:-1]])
        rel = np.round(tq[r] - t0)
        assert rel.min() >= -32768 and rel.max() <= 32767, "segment too long for int16 times"
        body = b"".join([ls.astype("<u4").tobytes(), flight[r[ls]].astype("<i4").tobytes(),
                         xq[r].astype("<u2").tobytes(), yq[r].astype("<u2").tobytes(),
                         rel.astype("<i2").tobytes(), alt[r].astype("u1").tobytes()])
        out.append(dict(index=int(k), t0=float(t0), legs=len(ls), vertices=len(r), body=body))
    return out


def path_ends(paths: list[Path], legs: pd.DataFrame, rows: pd.Series, start: float, end: float, categories,
              transformer, quant, tol: float) -> dict | None:
    """The flights' paths outside [start, end): {"runs", "vertices", "body"}, the body an ends file's (docstring), or
    None if there are none. legs: flights.py's _legs table; rows: flight_id -> row in the exported table."""
    legs = legs[legs["flight_id"].isin(rows.index) & ((legs["t0"] < start) | (legs["t1"] >= end))]
    parts = []
    for i, p in enumerate(paths):
        mine = legs[legs["source"] == Path(p).name]
        if mine.empty:
            continue
        filt = pc.field("leg_id").isin(mine["leg_id"].tolist())
        if categories:
            filt &= pc.field("category").isin(categories)
        df = pads.dataset(str(p), format="parquet").to_table(
            columns=["leg_id", "t", "lon", "lat", "alt"], filter=filt).to_pandas()
        df["row"] = df["leg_id"].map(mine.set_index("leg_id")["flight_id"]).map(rows)
        df = df.sort_values(["leg_id", "t"], kind="stable")
        inside = df[(df["t"] >= start) & (df["t"] < end)]
        # each side with the leg's nearest point in the day, which the day keeps too (a leg's ends always are)
        for side, out, near in ((0, df[df["t"] < start], inside.drop_duplicates("leg_id")),
                                (1, df[df["t"] >= end], inside.drop_duplicates("leg_id", keep="last"))):
            both = pd.concat([out, near[near["leg_id"].isin(out["leg_id"])]])
            parts.append(both.assign(key=both["leg_id"] * 2 + side, folder=i))
    df = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()
    if df.empty:
        return None
    df = df.sort_values(["folder", "key", "t"], kind="stable")
    run = df.groupby(["folder", "key"], sort=False).ngroup().to_numpy()
    x, y = (np.asarray(v) for v in transformer.transform(df["lon"].to_numpy(float), df["lat"].to_numpy(float)))
    ok, run = split_outside(x, y, run, quant)
    df, x, y, run = df[ok], x[ok], y[ok], run[ok]
    keep = simplify(x, y, run, tol)
    keep &= np.bincount(run, minlength=1)[run] > 1  # a lone vertex draws nothing
    if not keep.any():
        return None
    df, x, y, run = df[keep], x[keep], y[keep], run[keep]
    first = np.flatnonzero(np.r_[True, run[1:] != run[:-1]])
    body = b"".join([first.astype("<u4").tobytes(), df["row"].to_numpy()[first].astype("<i4").tobytes(),
                     quantise(x, quant[0], quant[2]).astype("<u2").tobytes(),
                     quantise(y, quant[1], quant[3]).astype("<u2").tobytes(),
                     np.round(df["t"].to_numpy(float) - start).astype("<i4").tobytes(),
                     alt200(df["alt"]).astype("u1").tobytes()])
    return dict(runs=len(first), vertices=len(x), body=body)


def quantise(v: np.ndarray, lo: float, hi: float) -> np.ndarray:
    return np.round((v - lo) / (hi - lo) * 65535).astype(np.int64)


def alt200(alt: pd.Series) -> np.ndarray:
    """Altitude in steps of 200 ft, 0 where unknown."""
    return np.clip(np.nan_to_num(alt.to_numpy(np.float64, na_value=np.nan), nan=0.0) / 200, 0, 255).astype(np.int64)


def _lines(lines, transformer, box, tol: float) -> dict:
    """Polylines (lon/lat) projected, cut where they leave box, thinned: {"starts", "xy"} in whole metres."""
    if not lines:
        return {"starts": [], "xy": []}
    lon = np.concatenate([np.asarray(ln, np.float64)[:, 0] for ln in lines])
    lat = np.concatenate([np.asarray(ln, np.float64)[:, 1] for ln in lines])
    leg = np.repeat(np.arange(len(lines)), [len(ln) for ln in lines])
    x, y = (np.asarray(v) for v in transformer.transform(lon, lat))
    inside, leg = split_outside(x, y, leg, box)
    inside &= np.isfinite(x) & np.isfinite(y)
    x, y, leg = x[inside], y[inside], leg[inside]
    keep = simplify(x, y, leg, tol) if tol > 0 else np.ones(len(x), bool)
    x, y, leg = x[keep], y[keep], leg[keep]
    starts = np.flatnonzero(np.r_[True, leg[1:] != leg[:-1]])
    single = np.diff(np.r_[starts, len(leg)]) < 2   # a lone vertex draws nothing
    drop = np.isin(np.arange(len(leg)), starts[single])
    x, y, leg = x[~drop], y[~drop], leg[~drop]
    starts = np.flatnonzero(np.r_[True, leg[1:] != leg[:-1]]) if len(leg) else np.array([], int)
    xy = np.round(np.column_stack([x, y])).astype(np.int64).ravel()
    return {"starts": starts.tolist(), "xy": xy.tolist()}


def basemap_airports(view: dict, n: int) -> list[tuple[str, float, float, int]]:
    """(code, lat, lon, rank): the top n by passengers and, where there is a freight ranking (US, neasia), the top
    n by freight; rank is the better of the two positions, so MEM and SDF rank with ATL and ORD."""
    w, s, e, nn = view["bbox"]
    region = ap_db.region_for((w + e) / 2, (s + nn) / 2)
    best: dict[str, tuple] = {}
    for by in ("passengers", "freight") if region in ap_db.FREIGHT_REGIONS else ("passengers",):
        for i, a in enumerate(ap_db.major_airports(region, n=n, by=by)):
            if a.code not in best or i < best[a.code][3]:
                best[a.code] = (a.code, a.lat, a.lon, i)
    return sorted(best.values(), key=lambda r: (r[3], r[0]))


GRID_STEPS = (10, 5, 1)   # degrees: the grid's intersections, each tagged with the coarsest step it lies on


def grid_points(lonlat, transformer, box) -> list[int]:
    """Whole-degree intersections inside box, projected: flat [x, y, step, east, north, ...]: metres, step 10, 5
    or 1, and the directions east and north take there on the map (tenths of a degree anticlockwise from +x), so
    the player can draw each cross along the parallel and meridian rather than square to the screen."""
    w, s, e, n = lonlat
    lon, lat = np.meshgrid(np.arange(np.ceil(w), np.floor(e) + 1),
                           np.arange(np.ceil(max(s, -89)), np.floor(min(n, 89)) + 1))
    lon, lat = lon.ravel(), lat.ravel()
    step = np.ones(len(lon), np.int64)
    for k in GRID_STEPS[::-1]:
        step[(lon % k == 0) & (lat % k == 0)] = k
    x, y = (np.asarray(v, float) for v in transformer.transform(lon, lat))

    def heading(dlon, dlat):  # direction of a small step from each point, by central difference
        x0, y0 = (np.asarray(v, float) for v in transformer.transform(lon - dlon, lat - dlat))
        x1, y1 = (np.asarray(v, float) for v in transformer.transform(lon + dlon, lat + dlat))
        return np.round(np.degrees(np.arctan2(y1 - y0, x1 - x0)) * 10) % 3600

    east, north = heading(0.01, 0), heading(0, 0.01)
    ok = np.isfinite(x) & np.isfinite(y) & (x >= box[0]) & (x <= box[2]) & (y >= box[1]) & (y <= box[3])
    ok &= np.isfinite(east) & np.isfinite(north)
    return np.column_stack([np.round(x[ok]), np.round(y[ok]), step[ok], east[ok], north[ok]]
                           ).astype(np.int64).ravel().tolist()


def export_basemap(path: Path, view: dict, transformer, box, n_airports: int, runway_km: float = 6.0) -> None:
    w, s, e, n = view["bbox"]
    lonlat = (w - 0.5 * (e - w), s - 0.5 * (n - s), e + 0.5 * (e - w), n + 0.5 * (n - s))
    coast = []
    if basemap.LAND_50M.exists():
        for poly in basemap.topo_features(basemap.LAND_50M, "land"):
            for ring in poly:
                if basemap._bbox_hits(ring, lonlat, 0):
                    coast.append(list(ring) + [ring[0]])
    else:
        print(f"warning: {basemap.LAND_50M} not found; no coastline", file=sys.stderr)
    # No state lines: without national borders beside them, Washington's ran on north into Canada (the countries
    # file is coarser than the states one). The layer stays, empty, so the player reads it as before.
    states: list = []
    airports = basemap_airports(view, n_airports)
    near = [(c, la, lo) for c, la, lo, _ in airports]
    every = basemap.runways(lonlat)
    rw = [ln for ln in every if basemap._near_any(ln, near, runway_km)]
    ax, ay = transformer.transform([a[2] for a in airports], [a[1] for a in airports])
    out = dict(proj=view["proj"], layers=dict(coast=_lines(coast, transformer, box, 100.0),
                                               states=_lines(states, transformer, box, 100.0),
                                               runways=_lines(rw, transformer, box, 0.0),
                                               runways_all=_lines(every, transformer, box, 20.0)),
               grid=grid_points(lonlat, transformer, box),
               airports=[[c, round(float(x)), round(float(y)), r] for (c, _, _, r), x, y in zip(airports, ax, ay)])
    path.write_bytes(gzip.compress(json.dumps(out, separators=(",", ":")).encode(), 9))
    L = out["layers"]
    print(f"basemap: {sum(len(v['xy']) // 2 for v in L.values()):,} vertices, {len(airports)} airports, "
          f"{len(L['runways']['starts'])} major and {len(L['runways_all']['starts'])} runway lines, "
          f"{len(out['grid']) // 5} grid points, {path.stat().st_size / 1e6:.1f} MB -> {path}", file=sys.stderr)


HISTORY_COLUMNS = ["callsign", "airline", "category", "region", "origin", "dest", "t0"]


def write_history(table: Path, region: str, day: str, root: Path) -> None:
    """root/history-<region>-<day>.csv.gz: the whole day's routes (history.py), for the days after it to be judged by.
    Not for a partial day, nor from a table without the columns (an old or hand-made one)."""
    if not set(HISTORY_COLUMNS) <= set(pq.read_schema(table).names):
        return
    c = history.day_counts(pd.read_parquet(table, columns=HISTORY_COLUMNS))
    d = date.fromisoformat(day)
    history.write(c[c["day"] == d], root / history.file_name(region, d))


def update_index(root: Path) -> None:
    """root/index.json lists every export in root (folders with a meta.json), and the partial ones, for the
    player's menu and for update_web.py."""
    (root / "index.json").write_text(json.dumps(livesite.index_doc(root)))


def partial_end(start: float, end: float) -> float:
    """Where a partial day stops: the first 00:00 UTC after start (the end of the newest UTC day file), or end."""
    return min(end, (start // 86400 + 1) * 86400)


def content_name(stem: str, data: bytes, ext: str) -> str:
    """stem-<first 10 hex of the SHA-1>.ext: a re-exported file changes name, so no cache can mix old and new."""
    return f"{stem}-{hashlib.sha1(data).hexdigest()[:10]}{ext}"


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("parquet", type=Path, nargs="+", help="Parquet directories from traces_to_parquet.py")
    ap.add_argument("-o", "--out", type=Path, required=True, help="output folder, e.g. web/data/2026-11-12-us")
    ap.add_argument("--view", choices=sorted(VIEWS), default="us", help="preset area (default us)")
    ap.add_argument("--flights", type=Path, help="flights table from flights.py (its _legs table must be beside it)")
    ap.add_argument("--before", type=Path, help="Parquet directory of the UTC day before the first, for the paths of "
                                                "flights already in the air at the start (goes with --flights)")
    ap.add_argument("--links", type=Path, help="links table from link_flights.py (goes with --flights)")
    ap.add_argument("--diversions", type=Path, help="CSV from diversions.py (goes with --flights): writes "
                    "diversions-<h>.json for the player's /diversions pages")
    ap.add_argument("--linked-to", metavar="DATE", help="newest UTC day the links used, recorded in meta.json")
    ap.add_argument("--day", help="local date (YYYY-MM-DD), from --day-start to the same time next day")
    ap.add_argument("--day-start", default="03:00", help="local start time for --day (default 03:00)")
    ap.add_argument("--partial", action="store_true",
                    help="with --day: stop at the first 00:00 UTC (the newest UTC day released so far) and mark "
                         "the export partial, to be exported again whole once the next UTC day is out")
    ap.add_argument("--start", help="UTC start time, ISO format; ignored with --day")
    ap.add_argument("--end", help="UTC end time, ISO format; ignored with --day")
    ap.add_argument("--categories", default=",".join(AIRLINER_CATEGORIES),
                    help="comma-separated ADS-B categories, or 'all' (default A3,A4,A5)")
    ap.add_argument("--tolerance", type=float, default=250.0,
                    help="Douglas-Peucker tolerance, metres (default 250: about 1/10 px of the whole-US view)")
    ap.add_argument("--chunk", type=int, default=3600, help="seconds per chunk file (default 3600)")
    ap.add_argument("--airports", type=int, default=50,
                    help="runways and labels for the top N airports by passengers or freight (default 50)")
    ap.add_argument("--basemap-only", action="store_true",
                    help="(re)write the output folder's parent basemap-<view>.json.gz and nothing else")
    ap.add_argument("--no-basemap", action="store_true", help="don't write the basemap if it is missing")
    opts = ap.parse_args(argv)
    if opts.links and not opts.flights:
        ap.error("--links goes with --flights")
    if opts.diversions and not opts.flights:
        ap.error("--diversions goes with --flights")

    view, tz = view_and_tz(opts.view, None, None)
    transformer = Transformer.from_crs("EPSG:4326", view["proj"], always_xy=True)
    extent = extent_for(view, transformer)
    w, h = extent[2] - extent[0], extent[3] - extent[1]
    quant = (extent[0] - QUANT_MARGIN * w, extent[1] - QUANT_MARGIN * h,
             extent[2] + QUANT_MARGIN * w, extent[3] + QUANT_MARGIN * h)
    bm_path = opts.out.parent / f"basemap-{opts.view}.json.gz"
    if opts.basemap_only or (not opts.no_basemap and not bm_path.exists()):
        bm_path.parent.mkdir(parents=True, exist_ok=True)
        export_basemap(bm_path, view, transformer, quant, opts.airports)
        if opts.basemap_only:
            return
    if opts.day:
        start, full_end = local_day_window(opts.day, opts.day_start, tz)
        end = partial_end(start, full_end) if opts.partial else full_end
    elif opts.partial:
        ap.error("--partial goes with --day")
    elif opts.start and opts.end:
        start, end = parse_time(opts.start), parse_time(opts.end)
    else:
        ap.error("pass --day, or --start and --end")
    categories = None if opts.categories == "all" else [c.strip() for c in opts.categories.split(",") if c.strip()]
    t0 = time.time()

    def log(msg):
        print(f"{msg}  ({time.time() - t0:.0f}s)", file=sys.stderr)

    df = load(opts.parquet, categories, start, end)
    if df.empty:
        sys.exit("no points match the filters")
    log(f"loaded {len(df):,} points, {df['key'].nunique():,} legs")
    counts = counter(df["icao"].to_numpy(), df["t"].to_numpy(), start, end)

    x, y = transformer.transform(df["lon"].to_numpy(np.float64), df["lat"].to_numpy(np.float64))
    x, y = np.asarray(x), np.asarray(y)
    inside, leg = split_outside(x, y, df["key"].to_numpy(), quant)
    keep = np.zeros(len(x), dtype=bool)
    keep[inside] = simplify(x[inside], y[inside], leg[inside], opts.tolerance)
    log(f"thinned to {keep.sum():,} vertices ({keep.sum() / len(x):.1%})")

    # flight row per point: (source, converter leg_id) -> flight_id -> row in the exported table
    flight = np.full(len(df), -1, dtype=np.int64)
    flights = ends = div = None
    if opts.flights:
        legs_path = opts.flights.with_name(opts.flights.stem + "_legs.parquet")
        timed = {"t0", "t1"} <= set(pq.read_schema(legs_path).names)
        legs_map = pd.read_parquet(legs_path, columns=["source", "leg_id", "flight_id", *(["t0", "t1"] if timed else [])])
        pts = df[["source", "leg_id"]].merge(legs_map[["source", "leg_id", "flight_id"]], on=["source", "leg_id"], how="left")
        fid = pts["flight_id"].to_numpy(np.float64, na_value=np.nan)
        used = np.unique(fid[keep & np.isfinite(fid)]).astype(np.int64)
        columns = ["flight_id", "origin", "dest", "airline", "type", "callsign", "icao", "t0", "t1", "next_flight",
                   "prev_flight"]
        have = pq.read_schema(opts.flights).names
        allf = pd.read_parquet(opts.flights, columns=[c for c in columns if c in have])
        flights = allf.set_index("flight_id").loc[used].reset_index()
        if "next_flight" in flights:
            flights = continued(flights, allf)
        if opts.links:
            flights = apply_links(flights, pd.read_parquet(opts.links), opts.view)
        row = pd.Series(np.arange(len(used)), index=used)
        ok = np.isfinite(fid)
        flight[ok] = row.reindex(fid[ok].astype(np.int64)).fillna(-1).to_numpy(np.int64)
        log(f"{len(flights):,} flights; {(flight[keep] >= 0).mean():.1%} of vertices belong to one")
        if opts.diversions:
            div = diversions_table(pd.read_csv(opts.diversions), flights, fid, x, y, df["t"].to_numpy(), opts.day)
            log(f"{len(div['flights']):,} diversions, at {len(div['clusters'])} expected airports")
        if timed:
            ends = path_ends([*([opts.before] if opts.before else []), *opts.parquet], legs_map, row, start, end,
                             categories, transformer, quant, opts.tolerance)
            log(f"path ends: {ends['runs'] if ends else 0:,} runs, {ends['vertices'] if ends else 0:,} vertices")

    sel = keep
    tq, lg = df["t"].to_numpy()[sel], leg[sel]
    xq, yq = quantise(x[sel], quant[0], quant[2]), quantise(y[sel], quant[1], quant[3])
    alt = alt200(df["alt"][sel])
    same = lg[1:] == lg[:-1]
    max_seg = float(np.max(np.diff(tq)[same])) if same.any() else 0.0

    out = opts.out
    out.mkdir(parents=True, exist_ok=True)
    # meta.json first: it names the files about to go, and a folder without one counts as unfinished
    for old in [out / "meta.json", *out.glob("chunk-*.bin.gz"), *out.glob("flights*.json"),
                *out.glob("ends-*.bin.gz"), *out.glob("diversions-*.json")]:
        old.unlink(missing_ok=True)
    parts = chunks(tq, xq, yq, alt, lg, flight[sel], start, opts.chunk)
    chunk_meta, total = [], 0
    for p in parts:
        data = gzip.compress(p["body"], 6, mtime=0)  # no timestamp: the same chunk keeps the same name
        name = content_name(f"chunk-{p['index']:02d}", data, ".bin.gz")
        (out / name).write_bytes(data)
        total += len(data)
        chunk_meta.append(dict(file=name, t0=p["t0"], legs=p["legs"], vertices=p["vertices"], bytes=len(data)))
    flights_name = None
    if flights is not None:
        data = json.dumps(flight_table(flights), separators=(",", ":")).encode()
        flights_name = content_name("flights", data, ".json")
        (out / flights_name).write_bytes(data)
    meta = dict(version=1, view=opts.view, proj=view["proj"], extent=extent, quant=quant, tz=str(tz),
                start=start, end=end, chunk_s=opts.chunk, max_seg_s=max_seg, tolerance_m=opts.tolerance,
                categories=categories, chunks=chunk_meta, flights=flights_name,
                counter=dict(t0=start, step=COUNTER_STEP, window=COUNTER_WINDOW, counts=counts),
                sources=[p.name for p in opts.parquet])
    if opts.partial:
        meta.update(partial=True, full_end=full_end)
    if ends:
        data = gzip.compress(ends["body"], 6, mtime=0)
        name = content_name("ends", data, ".bin.gz")
        (out / name).write_bytes(data)
        meta["ends"] = dict(file=name, runs=ends["runs"], vertices=ends["vertices"], bytes=len(data))
    if div is not None:
        data = json.dumps(div, separators=(",", ":")).encode()
        meta["diversions"] = content_name("diversions", data, ".json")
        (out / meta["diversions"]).write_bytes(data)
    if opts.linked_to:
        meta["linked_to"] = opts.linked_to
    (out / "meta.json").write_text(json.dumps(meta, separators=(",", ":")))
    if opts.flights and opts.day and not opts.partial:
        write_history(opts.flights, opts.view, opts.day, out.parent)
    update_index(out.parent)
    log(f"wrote {len(parts)} chunks, {total / 1e6:.1f} MB, to {out}")


if __name__ == "__main__":
    main()
