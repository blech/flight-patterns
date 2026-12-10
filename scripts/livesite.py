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


def live_listing(base: str = SITE_URL) -> tuple[list[str], set[str]]:
    """Export names the live data/index.json lists, and those of them still partial (([], set()) if the site has
    none yet)."""
    try:
        data = json.loads(fetch(f"{base}/data/index.json"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return [], set()
        raise
    names = data["datasets"] if isinstance(data, dict) else data
    partial = set(data.get("partial", [])) if isinstance(data, dict) else set()
    return [n if isinstance(n, str) else n["name"] for n in names], partial


def live_index(base: str = SITE_URL) -> list[str]:
    """Export names the live data/index.json lists ([] if the site has none yet)."""
    return live_listing(base)[0]


def index_doc(root: Path) -> dict:
    """The index.json for a folder of exports: every folder with a meta.json, and those whose meta says the day
    is partial (it stops at 00:00 UTC until the next UTC day is released)."""
    names, partial = [], []
    for meta in sorted(root.glob("*/meta.json")):
        names.append(meta.parent.name)
        try:
            if json.loads(meta.read_text()).get("partial"):
                partial.append(meta.parent.name)
        except (ValueError, OSError):
            pass
    return {"datasets": names, "partial": partial}
