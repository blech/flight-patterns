# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""The /events table's rows: one index per region, web/data/events/<region>/index.json, from events.py's JSON.

    uv run scripts/events_index.py analysis/events-us.json analysis/events-europe.json -o web/data

Each row keeps what the table shows (code, local day, time zone, area names, airports, start and end in UTC
seconds, arrivals by outcome, the departures shortfall to the area and its usual); newest first. Stdlib only.
"""
import argparse
import json
from pathlib import Path


def rows(doc: dict) -> list[dict]:
    """The table's rows of one events.py file, in its order."""
    return [dict(code=e["code"], day=e["day"], tz=e["tz"], areas=e["area_names"], airports=e["airports"],
                 start=e["start"], end=e["end"], arrivals=e["arrivals"],
                 departures=dict(to_short=e["departures"]["to_short"], to_usual=e["departures"]["to_usual"]))
            for e in doc["events"]]


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("events", type=Path, nargs="+", help="events.py output, one per region")
    ap.add_argument("-o", "--out", type=Path, default=Path("web/data"), help="the site's data folder")
    opts = ap.parse_args(argv)
    for p in opts.events:
        doc = json.loads(p.read_text())
        out = opts.out / "events" / doc["region"] / "index.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        evs = sorted(rows(doc), key=lambda r: r["start"], reverse=True)
        out.write_text(json.dumps(dict(region=doc["region"], days=doc["days"], events=evs), separators=(",", ":")))
        print(f"{len(evs)} events: {out}")


if __name__ == "__main__":
    main()
