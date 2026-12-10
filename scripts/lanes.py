# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = ["datashader>=0.16", "numpy", "pandas", "pyarrow>=17", "pyproj", "pillow", "orjson"]
# ///
"""Transcontinental lanes: where coast-to-coast flights cross each meridian, eastbound against westbound.

Usage:
    uv run scripts/flights.py parquet/2026-1[12]-*-us -j 1 -o analysis/flights-us.parquet
    uv run scripts/wind250.py --start 2026-11-12 --end 2026-12-09 -o analysis/lanes/wind250.parquet
    uv run scripts/lanes.py analysis/flights-us.parquet -o analysis/lanes/ --wind analysis/lanes/wind250.parquet
    # maps: eastbound blue, westbound orange, one local day each
    uv run scripts/lanes.py analysis/flights-us.parquet -o analysis/lanes/ --map 2026-11-17 --map 2026-12-08

Flights (airliners, both ends known) between --east and --west airports. Each track's latitude, altitude and
ground speed are interpolated where it first crosses each meridian in --meridians; offset = latitude minus the
city pair's great-circle latitude at that meridian (+ is north), so pairs at different latitudes share a scale.
Per flight the offset is averaged over the cruise crossings (above --min-alt) inside --band; per local day
(--day-start in --tz, by crossing time) the median per direction.

Writes to -o: crossings.parquet (one row per flight and meridian), daily.csv (per local day and direction:
flights, median offset, its IQR, median cruise ground speed; sep = eastbound minus westbound offset;
partial: under half the median day's flights, left out of the summary) and, with
--wind (from wind250.py), the day's westerly wind at 250 hPa on WIND_LON: u_north and u_south (mean over
NORTH_BAND and SOUTH_BAND latitudes, 12-24 UTC), u_diff = north minus south, and pairs.csv: eastbound minus
westbound median latitude per city pair on jet-north (u_diff > JET_NORTH), mixed and jet-south (< JET_SOUTH)
days. --map DAY writes lanes-DAY.png. A summary with correlations goes to stderr.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.dataset as pads

import airports

EAST = ["BOS", "JFK", "LGA", "EWR", "PHL", "BWI", "IAD", "DCA"]
WEST = ["SEA", "PDX", "SFO", "OAK", "SJC", "SMF", "LAX", "BUR", "LGB", "SNA", "ONT", "SAN"]
MERIDIANS = np.arange(-120.0, -74.9, 2.5)
BAND = (-105.0, -85.0)        # meridians averaged per flight: away from both coasts' climbs and descents
MIN_ALT = 25000.0             # a crossing counts only at cruise, ft
MAX_GAP_S = 300.0             # don't interpolate a crossing across a longer gap in the track
AIRLINERS = ("A3", "A4", "A5")
WIND_LON = -95.0
WIND_HOURS = (12, 24)         # UTC hours averaged: daytime, when most transcons are airborne
NORTH_BAND, SOUTH_BAND = (42, 48), (32, 38)
JET_NORTH, JET_SOUTH = 15.0, -30.0   # u_diff thresholds (kt) for pairs.csv
COLOURS = {"E": (0x25, 0x7d, 0xe0), "W": (0xf4, 0x72, 0x30)}   # eastbound blue, westbound orange
MAP_BBOX = (-125.0, 27.0, -66.0, 50.0)


def gc_lat(lat1, lon1, lat2, lon2, lon):
    """Latitude of the great circle through (lat1, lon1) and (lat2, lon2) at longitude lon (degrees)."""
    p1, p2, l1, l2, lo = (np.radians(np.asarray(v, dtype=float)) for v in (lat1, lat2, lon1, lon2, lon))
    return np.degrees(np.arctan((np.tan(p1) * np.sin(l2 - lo) + np.tan(p2) * np.sin(lo - l1)) / np.sin(l2 - l1)))


def crossings(t, lon, lat, alt, gs, meridians=MERIDIANS, max_gap_s=MAX_GAP_S) -> list[tuple]:
    """(meridian, lat, alt, gs, t) where one time-sorted track first crosses each meridian, linearly interpolated;
    meridians the track never crosses, or crosses only across a gap over max_gap_s, are left out."""
    out = []
    for m in meridians:
        s = np.sign(lon - m)
        idx = np.flatnonzero(s[:-1] * s[1:] <= 0)
        if not len(idx):
            continue
        i = idx[0]
        if t[i + 1] - t[i] > max_gap_s:
            continue
        dl = lon[i + 1] - lon[i]
        f = 0.0 if dl == 0 else (m - lon[i]) / dl
        lerp = lambda a: a[i] + f * (a[i + 1] - a[i])  # noqa: E731
        out.append((float(m), lerp(lat), lerp(alt), lerp(gs), lerp(t)))
    return out


def transcon(flights: pd.DataFrame, east=EAST, west=WEST) -> pd.DataFrame:
    """Airliner flights between the two sets of airports, with dir: E (eastbound, from the west) or W."""
    o, d = flights["origin"], flights["dest"]
    keep = flights["category"].isin(AIRLINERS) & ((o.isin(east) & d.isin(west)) | (o.isin(west) & d.isin(east)))
    sel = flights[keep].copy()
    sel["dir"] = np.where(sel["origin"].isin(east), "W", "E")
    return sel


def load_tracks(legs: pd.DataFrame, flight_ids, parquet_dir: Path,
                columns=("t", "lon", "lat", "alt", "gs")) -> pd.DataFrame:
    """Points of the given flights, sorted by flight and time. legs: flights.py's _legs table (source, leg_id,
    flight_id); each source is a folder under parquet_dir."""
    lg = legs[legs["flight_id"].isin(flight_ids)]
    parts = []
    for src, g in lg.groupby("source"):
        ds = pads.dataset(str(Path(parquet_dir) / src), format="parquet")
        tbl = ds.to_table(columns=["leg_id", *columns], filter=pc.field("leg_id").isin(pa.array(g["leg_id"].unique())))
        parts.append(tbl.to_pandas().merge(g[["leg_id", "flight_id"]], on="leg_id").drop(columns="leg_id"))
    if not parts:
        return pd.DataFrame(columns=["flight_id", *columns])
    return pd.concat(parts, ignore_index=True).sort_values(["flight_id", "t"], kind="stable")


def build(flights: pd.DataFrame, legs: pd.DataFrame, parquet_dir: Path, east=EAST, west=WEST,
          meridians=MERIDIANS, coords=None) -> pd.DataFrame:
    """One row per selected flight and meridian crossed. coords(code) -> (lat, lon); default openflights."""
    if coords is None:
        def coords(code):
            info = airports.airport_info(code)
            return (info[2], info[3]) if info else (np.nan, np.nan)
    sel = transcon(flights, east, west)
    pts = load_tracks(legs, sel["flight_id"], parquet_dir)
    rows = []
    for fid, p in pts.groupby("flight_id", sort=False):
        cols = [p[c].to_numpy(np.float64, na_value=np.nan) for c in ("t", "lon", "lat", "alt", "gs")]
        rows += [(fid, *c) for c in crossings(*cols, meridians=meridians)]
    cx = pd.DataFrame(rows, columns=["flight_id", "meridian", "lat", "alt", "gs", "t"])
    cx = cx.merge(sel[["flight_id", "origin", "dest", "dir", "airline", "type"]], on="flight_id")
    ll = {c: coords(c) for c in set(cx["origin"]) | set(cx["dest"])}
    a = np.array([ll[c] for c in cx["origin"]], dtype=float).reshape(-1, 2)
    b = np.array([ll[c] for c in cx["dest"]], dtype=float).reshape(-1, 2)
    cx["gc_lat"] = gc_lat(a[:, 0], a[:, 1], b[:, 0], b[:, 1], cx["meridian"].to_numpy())
    cx["offset"] = cx["lat"] - cx["gc_lat"]
    cx["pair"] = np.where(cx["dir"] == "W", cx["origin"] + "-" + cx["dest"], cx["dest"] + "-" + cx["origin"])
    return cx


def local_day(t, tz: ZoneInfo, day_start: str = "03:00") -> np.ndarray:
    """Local day (YYYY-MM-DD) each UTC time falls in, days starting at day_start."""
    h, m = (int(v) for v in day_start.split(":"))
    lt = pd.to_datetime(np.asarray(t, dtype=float), unit="s", utc=True).tz_convert(tz)
    return (lt.tz_localize(None) - pd.Timedelta(hours=h, minutes=m)).strftime("%Y-%m-%d").to_numpy()


def per_flight(cx: pd.DataFrame, band=BAND, min_alt=MIN_ALT, tz=ZoneInfo("America/New_York"),
               day_start="03:00") -> pd.DataFrame:
    """Each flight's mean offset and latitude, and median ground speed, over its cruise crossings in band."""
    c = cx[(cx["alt"] > min_alt) & cx["meridian"].between(*band)]
    f = c.groupby("flight_id").agg(dir=("dir", "first"), pair=("pair", "first"), t=("t", "median"),
                                   offset=("offset", "mean"), lat=("lat", "mean"), gs=("gs", "median")).reset_index()
    f["day"] = local_day(f["t"], tz, day_start)
    return f


def daily(f: pd.DataFrame) -> pd.DataFrame:
    """Per local day: flights, median offset, offset IQR and median ground speed for each direction (_E, _W)."""
    q = lambda p: (lambda x: x.quantile(p))  # noqa: E731
    g = f.groupby(["day", "dir"]).agg(n=("offset", "size"), offset=("offset", "median"),
                                      q25=("offset", q(.25)), q75=("offset", q(.75)), gs=("gs", "median"))
    g["iqr"] = g.pop("q75") - g.pop("q25")
    d = g.unstack("dir")
    d.columns = [f"{a}_{b}" for a, b in d.columns]
    d["sep"] = d["offset_E"] - d["offset_W"]
    d["dgs"] = d["gs_E"] - d["gs_W"]
    total = d["n_E"].fillna(0) + d["n_W"].fillna(0)
    d["partial"] = total < 0.5 * total.median()   # the span's first and last local days come from one UTC file
    return d.reset_index()


def wind_daily(wind: pd.DataFrame, lon=WIND_LON, hours=WIND_HOURS, north=NORTH_BAND, south=SOUTH_BAND) -> pd.DataFrame:
    """Per UTC day (the hours chosen are daytime in the US, so the same as the local day): mean westerly wind at
    the meridian over the north and south latitude bands."""
    w = wind[np.isclose(wind["lon"], lon)]
    dt = pd.to_datetime(w["t"], unit="s", utc=True)
    w = w[(dt.dt.hour >= hours[0]) & (dt.dt.hour < hours[1])].assign(day=dt.dt.strftime("%Y-%m-%d"))
    band = lambda b: w[w["lat"].between(*b)].groupby("day")["u"].mean()  # noqa: E731
    out = pd.DataFrame({"u_north": band(north), "u_south": band(south)})
    out["u_diff"] = out["u_north"] - out["u_south"]
    return out.reset_index()


def pair_split(f: pd.DataFrame, days: pd.DataFrame, top: int = 15) -> pd.DataFrame:
    """Eastbound minus westbound median latitude per city pair, by the day's jet regime (needs days.u_diff)."""
    regime = pd.cut(days.set_index("day")["u_diff"], [-np.inf, JET_SOUTH, JET_NORTH, np.inf],
                    labels=["jet_south", "mixed", "jet_north"])
    f = f.assign(regime=f["day"].map(regime)).dropna(subset=["regime"])
    m = f.groupby(["pair", "regime", "dir"], observed=True)["lat"].median().unstack("dir")
    split = (m["E"] - m["W"]).unstack("regime")
    split["flights"] = f.groupby("pair").size()
    return split.sort_values("flights", ascending=False).head(top).reset_index()


def render_map(flights: pd.DataFrame, legs: pd.DataFrame, parquet_dir: Path, day: str, out: Path, width=1600,
               tz=ZoneInfo("America/New_York"), day_start="03:00", east=EAST, west=WEST) -> dict:
    """Light-theme map of one local day's flights (by departure): westbound orange, eastbound blue over it."""
    import datashader as ds
    from PIL import Image, ImageDraw, ImageFont
    from pyproj import Transformer

    from basemap import draw as draw_basemap, draw_labels
    from flightgeo import VIEWS, local_day_window, view_extent
    from render_still import with_breaks
    from style import FONT, THEMES, density_alpha, over

    t0, t1 = local_day_window(day, day_start, tz)
    sel = transcon(flights, east, west)
    sel = sel[(sel["t0"] >= t0) & (sel["t0"] < t1)]
    pts = load_tracks(legs, sel["flight_id"], parquet_dir, columns=("t", "lon", "lat"))
    pts = pts.merge(sel[["flight_id", "dir"]], on="flight_id")
    view = {"bbox": MAP_BBOX, "proj": VIEWS["us"]["proj"]}
    tr = Transformer.from_crs("EPSG:4326", view["proj"], always_xy=True)
    x0, y0, x1, y1 = extent = view_extent(view["bbox"], tr)
    height = int(round(width * (y1 - y0) / (x1 - x0)))
    canvas = ds.Canvas(plot_width=width, plot_height=height, x_range=(x0, x1), y_range=(y0, y1))
    rgb = draw_basemap(["land", "states"], view["bbox"], tr, extent, width, height, theme="light")
    counts = {}
    for d in ("W", "E"):
        p = pts[pts["dir"] == d]
        counts[d] = int(p["flight_id"].nunique())
        if not len(p):
            continue
        x, y = tr.transform(p["lon"].to_numpy(), p["lat"].to_numpy())
        xb, yb = with_breaks(np.asarray(x), np.asarray(y), p["flight_id"].to_numpy())
        count = canvas.line(pd.DataFrame({"x": xb, "y": yb}), "x", "y", agg=ds.count()).to_numpy()[::-1]
        rgb = over(rgb, COLOURS[d], density_alpha(count, 0.35, 0.95))
    img = Image.fromarray(rgb)
    size = max(12, width // 80)
    labels = [(c, *ll[2:4]) for c in east + west if (ll := airports.airport_info(c))]
    draw_labels(img, labels, tr, extent, "light", size)
    dr = ImageDraw.Draw(img)
    font = ImageFont.truetype(str(FONT), size + 2)
    x, y = size, size
    for text, colour in ((day, THEMES["light"]["ink"]), (f"   eastbound {counts['E']}", COLOURS["E"]),
                         (f"   westbound {counts['W']}", COLOURS["W"])):
        dr.text((x, y), text, font=font, fill=colour)
        x += dr.textlength(text, font=font)
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out)
    return counts


def summary(days: pd.DataFrame) -> str:
    """Text summary over the whole days (partial ones left out)."""
    days = days[~days["partial"]]
    out = [f"{len(days)} days, flights E {int(days['n_E'].sum()):,} W {int(days['n_W'].sum()):,}",
           f"median offset from great circle, deg: E {days['offset_E'].median():+.2f}  W {days['offset_W'].median():+.2f}"
           f"  (day-to-day sd E {days['offset_E'].std():.2f} W {days['offset_W'].std():.2f};"
           f" mean within-day IQR E {days['iqr_E'].mean():.2f} W {days['iqr_W'].mean():.2f})",
           f"E-W separation: {days['sep'].min():+.2f} to {days['sep'].max():+.2f} deg;"
           f" E-W ground speed {days['dgs'].min():.0f} to {days['dgs'].max():.0f} kt"]
    if "u_diff" in days:
        d = days.dropna(subset=["u_diff", "sep"])
        r = lambda a, b: np.corrcoef(d[a], d[b])[0, 1]  # noqa: E731
        out.append(f"r(sep, u_diff) {r('sep', 'u_diff'):.2f}   r(offset_E, u_diff) {r('offset_E', 'u_diff'):.2f}"
                   f"   r(offset_W, u_diff) {r('offset_W', 'u_diff'):.2f}   r(dgs, u_north+u_south) "
                   f"{np.corrcoef(d['dgs'], d['u_north'] + d['u_south'])[0, 1]:.2f}")
    return "\n".join(out)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("flights", type=Path, help="flights table from flights.py (its _legs table beside it)")
    ap.add_argument("-o", "--out", type=Path, required=True, help="output folder")
    ap.add_argument("--parquet-dir", type=Path, default=Path("parquet"), help="folder holding the Parquet folders "
                                                                               "the legs table names (default parquet)")
    ap.add_argument("--east", default=",".join(EAST), help="east-coast airports, comma list")
    ap.add_argument("--west", default=",".join(WEST), help="west-coast airports, comma list")
    ap.add_argument("--wind", type=Path, help="250 hPa wind table from wind250.py")
    ap.add_argument("--map", action="append", default=[], metavar="DAY", help="also draw this local day (repeatable)")
    ap.add_argument("--width", type=int, default=1600, help="map width, px (default 1600)")
    ap.add_argument("--tz", default="America/New_York", help="time zone of the local day (default America/New_York)")
    ap.add_argument("--day-start", default="03:00", help="local day start (default 03:00)")
    opts = ap.parse_args()
    east, west, tz = opts.east.split(","), opts.west.split(","), ZoneInfo(opts.tz)
    flights = pd.read_parquet(opts.flights)
    legs = pd.read_parquet(opts.flights.with_name(opts.flights.stem + "_legs.parquet"),
                           columns=["source", "leg_id", "flight_id"])
    opts.out.mkdir(parents=True, exist_ok=True)
    cx = build(flights, legs, opts.parquet_dir, east, west)
    cx.to_parquet(opts.out / "crossings.parquet", index=False)
    f = per_flight(cx, tz=tz, day_start=opts.day_start)
    days = daily(f)
    if opts.wind:
        days = days.merge(wind_daily(pd.read_parquet(opts.wind)), on="day", how="left")
        pair_split(f, days).to_csv(opts.out / "pairs.csv", index=False, float_format="%.2f")
    days.to_csv(opts.out / "daily.csv", index=False, float_format="%.2f")
    print(f"{cx['flight_id'].nunique():,} flights, {len(cx):,} crossings -> {opts.out}", file=sys.stderr)
    print(summary(days), file=sys.stderr)
    for day in opts.map:
        n = render_map(flights, legs, opts.parquet_dir, day, opts.out / f"lanes-{day}.png", opts.width, tz,
                       opts.day_start, east, west)
        print(f"lanes-{day}.png: eastbound {n['E']}, westbound {n['W']}", file=sys.stderr)


if __name__ == "__main__":
    main()
