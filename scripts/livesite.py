"""The published site, read over plain HTTP (stdlib only): its address and its list of exports."""
from __future__ import annotations

import json
import urllib.error
import urllib.request

SITE_URL = "https://patterns.husk.org"
USER_AGENT = "flight-patterns-update"


def fetch(url: str, timeout: float = 60) -> bytes:
    """GET url; raises urllib.error.HTTPError on anything but 200."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def live_index(base: str = SITE_URL) -> list[str]:
    """Export names the live data/index.json lists ([] if the site has none yet)."""
    try:
        data = json.loads(fetch(f"{base}/data/index.json"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return []
        raise
    names = data["datasets"] if isinstance(data, dict) else data
    return [n if isinstance(n, str) else n["name"] for n in names]
