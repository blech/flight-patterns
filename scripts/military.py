"""Is a flight military (or another state aircraft)? Standard library only; no PEP 723 header (a shared module).

Three signs, any one enough:
    address   the ICAO 24-bit address is in a block a country keeps for its military (the ranges tar1090 uses). The
              US block, ADF7C8-AFFFFF (after the last N-number), also holds other government aircraft (ICE, CBP).
              Checked on 8 Nov - 16 Dec 2026: each block's callsigns are its own air force's (GAF in Germany's, RRR
              in the UK's, CFC in Canada's), no airline's.
    callsign  an air force's ICAO prefix, for state aircraft on civil addresses (AirTanker's Voyagers, TOW).
    type      a type only militaries fly (C-17, KC-135, F-5: contractors' adversary F-5s are on N-numbers).
"""

from __future__ import annotations

import re

RANGES = [(int(a, 16), int(b, 16)) for a, b in (
    ("adf7c8", "afffff"),  # United States
    ("33ff00", "33ffff"),  # Italy
    ("350000", "37ffff"),  # Spain
    ("3aa000", "3affff"), ("3b7000", "3bffff"),  # France
    ("3ea000", "3ebfff"), ("3f4000", "3fbfff"),  # Germany
    ("400000", "40003f"), ("43c000", "43cfff"),  # United Kingdom
    ("444000", "446fff"),  # Austria
    ("44f000", "44ffff"),  # Belgium
    ("457000", "457fff"),  # Bulgaria
    ("45f400", "45f4ff"),  # Denmark
    ("468000", "4683ff"),  # Greece
    ("473c00", "473c0f"),  # Hungary
    ("478100", "4781ff"),  # Norway
    ("480000", "480fff"),  # Netherlands
    ("48d800", "48d87f"),  # Poland
    ("497c00", "497cff"),  # Portugal
    ("498420", "49842f"),  # Czechia
    ("4b7000", "4b7fff"),  # Switzerland
    ("4b8200", "4b82ff"),  # Turkey
    ("c0cdf9", "c3ffff"),  # Canada
)]

CALLSIGNS = frozenset({
    "RCH", "CNV", "PAT", "SAM",          # USAF Air Mobility Command, US Navy, US Army, Special Air Mission
    "RRR", "TOW",                        # RAF, AirTanker (RAF Voyagers)
    "GAF", "GAM", "GNY",                 # German air force, army, navy
    "FAF", "CTM", "FMY", "FNY",          # French air force, its transport command, army, navy
    "IAM", "AME", "BAF", "NAF", "PLF", "DAF", "NOW", "HAF", "CEF", "HUF", "AFP", "SUI", "ASY", "CFC",
})

TYPES = frozenset({
    "C17", "C130", "C30J", "C5M", "A400", "K35R", "K35E", "KC46", "E3TF", "E3CF", "P8", "B52",
    "F5", "F15", "F16", "F18S", "F18H", "F22", "F35", "EUFI", "T38", "TEX2", "V22", "H60", "H64", "H47",
})

_PREFIX = re.compile(r"^([A-Z]{3})\d")


def military_address(icao: str | None) -> bool:
    try:
        x = int(icao, 16)
    except (TypeError, ValueError):
        return False
    return any(a <= x <= b for a, b in RANGES)


def is_military(icao: str | None, callsign: str | None, type_: str | None) -> bool:
    m = _PREFIX.match(callsign.strip()) if isinstance(callsign, str) else None
    return military_address(icao) or bool(m and m.group(1) in CALLSIGNS) or type_ in TYPES


def military_mask(icao, callsign, type_) -> list[bool]:
    """is_military over three equal-length sequences (pandas columns), as a list."""
    return [is_military(i, c, t if isinstance(t, str) else None) for i, c, t in zip(icao, callsign, type_)]
