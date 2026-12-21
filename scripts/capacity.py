# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Write web/capacity.json: what each aircraft type can carry, in Work Load Units (1 WLU = a passenger or 100 kg of
cargo), for the player's Capacity colour (web/capacity.js).

Usage:
    uv run scripts/capacity.py            # from ../t100/t100.db; prints the table

From a year of BTS T-100: available payload (passengers, bags and cargo, in pounds) per departure, separately for
passenger and all-cargo flights, each carrier's mean, then the median carrier weighted by departures (so a few
charters, or one airline's odd reporting, don't set it). For a narrowbody that comes out near its seats; a widebody's
hold counts too, and freighters, which have no seats, are on the same scale. Types T-100 doesn't cover are estimates
(ESTIMATES), mostly from makers' maximum payloads.
"""

import argparse
import json
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
YEAR = 2025
LB_PER_WLU = 220.462
MIN_DEPARTURES = 300

# ICAO type designator -> T-100 aircraft types, for passenger and (where they differ) all-cargo flights
TYPES = {
    "A306": ["691"], "A30B": ["690", "691"], "A310": ["692", "693"], "A318": ["318"], "A319": ["698"], "A320": ["694"],
    "A20N": ["722"], "A321": ["699"], "A21N": ["721"], "A332": ["696"], "A333": ["687"], 
    "A339": ["339", "824"], "A343": ["871"], "A346": ["874"], "A359": ["359"], "A35K": ["836"], "A388": ["882"],
    "BCS1": ["723"], "BCS3": ["724"], "B712": ["608"], "B722": ["715"], "B733": ["619"], "B734": ["617"],
    "B735": ["616"], "B736": ["633"], "B737": ["612"], "B738": ["614"], "B739": ["888", "634"], "B38M": ["838"],
    "B39M": ["839"], "B742": ["817"], "B743": ["817"], "B744": ["819", "820"], "B748": ["821"], "B752": ["622"],
    "B753": ["623"], "B762": ["625"], "B763": ["626"], "B764": ["624"], "B772": ["627"], "B77L": ["627", "683"],
    "B773": ["637"], "B77W": ["637"], "B788": ["887"], "B789": ["889"], "B78X": ["837"], "CRJ2": ["629"],
    "CRJ7": ["631"], "CRJ9": ["638"], "CRJX": ["767"], "E135": ["674"], "E145": ["675"], "E170": ["677"],
    "E75L": ["673"], "E75S": ["673"], "E190": ["678"], "DH8C": ["483"], "DH8D": ["482"], "AT45": ["441"],
    "AT46": ["441"], "AT75": ["442"], "AT76": ["442"], "MD11": ["740"], "MD82": ["655"], "MD83": ["655"],
    "MD88": ["655"], "SF34": ["459"], "C208": ["416"], "C130": ["556"],
}
# not in T-100, or too seldom: WLU for a passenger and an all-cargo flight (None: the other one)
ESTIMATES = {
    "A318": (130, None), "A19N": (155, None), "A310": (330, 390), "A337": (None, 470), "A3ST": (None, 470),
    "A338": (430, None), "A342": (400, None), "B37M": (170, None), "B735": (130, 150), "B736": (130, None), "B732": (120, 150),
    "B779": (720, None), "BLCF": (None, 830), "E195": (135, None), "E290": (130, None), "E295": (160, None),
    "CRJX": (115, None), "SU95": (120, None), "AJ27": (100, None), "C919": (185, None), "T204": (210, 270),
    "MD87": (140, None), "DC10": (450, 700), "DC91": (100, 110), "DC93": (120, 150), "DC87": (None, 400),
    "RJ85": (110, None), "RJ1H": (115, None), "B462": (95, 110), "F70": (80, None), "F100": (110, None),
    "IL76": (None, 480), "IL62": (230, None), "IL96": (400, 900), "AN12": (None, 200), "A124": (None, 1200),
    # military transports and tankers, by payload
    "C17": (None, 770), "C5M": (None, 1200), "C30J": (None, 190), "A400": (None, 370), "E390": (None, 260),
    "KC2": (None, 360), "K35R": (None, 380), "C135": (None, 380),
}
# types flown mostly as freighters, and the airlines here that fly them with passengers
FREIGHTERS = {
    "A306": ["IRB", "MNB"], "A30B": ["IRM"], "A337": [], "A3ST": [], "B742": [], "B744": ["DLH", "RAM", "TGW"],
    "B748": ["DLH", "CCA"], "B77L": ["ACA", "AIC", "PIA", "TKM"], "BLCF": [], "MD11": [], "IL76": [], "AN12": [],
    "A124": [], "DC87": [],
}
# airlines whose flights are all cargo, by ICAO code
CARGO_AIRLINES = """FDX UPS GTI CKS ABX ATN GEC CLX ICV DHK BCS NCA PAC WGN CAO AJT CJT BOX CKK CSS CSB CYZ DAE SRR LCO LAE
 AZG AIH ABD ABB NCR MPH KYE ICL TAY SWN SWT VSV MNB SOP HLF YZR CXB MUK NPT GEL KII AMJ AMF NAC TGX AHK BOL OAE LYC
 AAC MAL CNW ESF TPA""".split()


def payload(db, types, cargo: bool) -> int | None:
    marks = ",".join("?" * len(types))
    part = (f"select carrier, departures_performed d, payload p from {{}} where year = {YEAR} and departures_performed > 0"
            f" and payload > 0 and aircraft_type in ({marks}) and aircraft_config = '{2 if cargo else 1}'")
    rows = db.execute(f"select sum(p) / {LB_PER_WLU} / sum(d) w, sum(d) from (" + part.format("t100_domestic")
                      + " union all " + part.format("t100_international") + ") group by carrier order by w",
                      [*types, *types]).fetchall()
    total = sum(d for _, d in rows)
    if total < MIN_DEPARTURES:
        return None
    seen = 0
    for w, d in rows:
        seen += d
        if seen >= total / 2:
            return round(w)


def build(db) -> dict:
    types = {}
    for code in sorted({*TYPES, *ESTIMATES}):
        found = [payload(db, TYPES[code], c) for c in (False, True)] if code in TYPES else [None, None]
        est = ESTIMATES.get(code, (None, None))
        both = [a if a is not None else b for a, b in zip(found, est)]
        if code == "E195":   # T-100's payloads for it are far over what it can lift
            both[0] = est[0]
        pax, cargo = both
        if pax is None and cargo is None:
            print(f"no figure for {code}")
            continue
        types[code] = [pax if pax is not None else cargo, cargo if cargo is not None else pax]
    return {"source": f"BTS T-100 {YEAR}, payload per departure / 100 kg; [passenger, all-cargo] flights",
            "types": types, "freighters": FREIGHTERS, "cargo_airlines": sorted(CARGO_AIRLINES)}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--t100", type=Path, default=ROOT.parent / "t100" / "t100.db")
    ap.add_argument("-o", "--out", type=Path, default=ROOT / "web" / "capacity.json")
    opts = ap.parse_args()
    db = sqlite3.connect(f"file:{opts.t100}?mode=ro", uri=True)
    doc = build(db)
    body = ",\n".join(f'  "{k}": {json.dumps(v)}' for k, v in doc["types"].items())
    rest = {k: v for k, v in doc.items() if k != "types"}
    opts.out.write_text(json.dumps(rest)[:-1] + ',\n "types": {\n' + body + "\n }}\n")
    print("  ".join(f"{k} {p}/{c}" if p != c else f"{k} {p}" for k, (p, c) in doc["types"].items()))


if __name__ == "__main__":
    main()
