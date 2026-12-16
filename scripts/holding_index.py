"""Merging two copies of a holding index.json (standard library only, so deploy_web.py can use it too).

holding_web.py starts from the live index with the local one's extra days (the site is the record); deploy_web.py
sends the local index with the live one's extra days, so a day the Action published while a laptop was working is
never dropped.
"""
from __future__ import annotations

import json


def merge_index(primary: dict | None, secondary: dict | None) -> dict | None:
    """primary, plus the days only secondary has (their rows, images and files). The places file is primary's
    unless secondary has a newer day."""
    if not primary or not secondary:
        return primary or secondary
    out = json.loads(json.dumps(primary))
    extra = [d for d in secondary["days"] if d not in set(primary["days"])]
    out["days"] = sorted(set(primary["days"]) | set(extra))
    for d in extra:
        out["files"][d] = secondary["files"][d]
    for code, area in secondary["areas"].items():
        mine = out["areas"].setdefault(code, {k: v for k, v in area.items() if k not in ("days", "images")}
                                       | {"days": {}, "images": {}})
        mine.setdefault("images", {})
        for d in extra:
            if d in area["days"]:
                mine["days"][d] = area["days"][d]
            if d in area.get("images", {}):
                mine["images"][d] = area["images"][d]
    if secondary["days"] and max(secondary["days"]) > max(primary["days"] or [""]):
        out["places"] = secondary.get("places")
    return out
