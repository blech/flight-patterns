"""The published site, read over plain HTTP (stdlib only): its address and its list of exports."""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path

SITE_URL = "https://patterns.husk.org"
USER_AGENT = "flight-patterns-update"


def fetch(url: str, timeout: float = 60) -> bytes:
    """GET url; raises urllib.error.HTTPError on anything but 200."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def live_doc(base: str = SITE_URL) -> dict:
    """The live data/index.json: "datasets", its export names; "partial", the set of them that stop at 00:00 UTC; and
    "linked", {name: the newest UTC day its links to other regions used}. All empty if the site has none yet."""
    try:
        data = json.loads(fetch(f"{base}/data/index.json"))
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        data = []
    if not isinstance(data, dict):
        data = {"datasets": data}
    return {"datasets": [n if isinstance(n, str) else n["name"] for n in data["datasets"]],
            "partial": set(data.get("partial", [])), "linked": dict(data.get("linked", {}))}


def holding_days(region: str, base: str = SITE_URL) -> set:
    """The local days (dates) the live holding index of a region has processed; empty if it has none yet."""
    from datetime import date
    try:
        doc = json.loads(fetch(f"{base}/data/holding/{region}/index.json"))
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        return set()
    return {date.fromisoformat(d) for d in doc.get("days", [])}


def live_listing(base: str = SITE_URL) -> tuple[list[str], set[str]]:
    """Export names the live data/index.json lists, and those of them still partial (([], set()) if the site has
    none yet)."""
    doc = live_doc(base)
    return doc["datasets"], doc["partial"]


def live_index(base: str = SITE_URL) -> list[str]:
    """Export names the live data/index.json lists ([] if the site has none yet)."""
    return live_listing(base)[0]


def index_doc(root: Path) -> dict:
    """The index.json for a folder of exports: every folder with a meta.json, those whose meta says the day is partial
    (it stops at 00:00 UTC until the next UTC day is released), how far each linked day is linked (if any is), and
    the days with a diversions file (for the diversions pages' calendar; if any have one)."""
    names, partial, linked, diversions = [], [], {}, []
    for meta in sorted(root.glob("*/meta.json")):
        names.append(meta.parent.name)
        try:
            doc = json.loads(meta.read_text())
            if doc.get("partial"):
                partial.append(meta.parent.name)
            if doc.get("linked_to"):
                linked[meta.parent.name] = doc["linked_to"]
            if doc.get("diversions"):
                diversions.append(meta.parent.name)
        except (ValueError, OSError):
            pass
    return ({"datasets": names, "partial": partial} | ({"linked": linked} if linked else {})
            | ({"diversions": diversions} if diversions else {}))
