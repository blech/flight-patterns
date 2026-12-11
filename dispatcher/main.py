"""Cloud Run function: start Update data once adsb.lol has released yesterday's UTC day.

Cloud Scheduler calls dispatch_update every 15 minutes from 00:00 to 12:45 UTC. Each call logs one JSON line
(Cloud Logging reads its severity) carrying TICK_MARKER, which the "no checks" alert counts; a late release or
giving up adds a WARNING line with LATE_MARKER. Errors answer 500 so Cloud Scheduler records the failure too.
The decision itself is in logic.py. Setup: dispatcher/README.md.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

from logic import Decision, decide, release_ready, release_tags

try:
    import functions_framework
    _http = functions_framework.http
except ImportError:  # tests run without it
    def _http(fn):
        return fn

API = "https://api.github.com"
REPO = "blech/flight-patterns"
WORKFLOW = f"/repos/{REPO}/actions/workflows/update-data.yml"
TICK_MARKER = "fp-dispatch-tick"
LATE_MARKER = "fp-dispatch-late"

_opener = urllib.request.urlopen


def _now() -> datetime:
    return datetime.now(timezone.utc)


class DispatchError(Exception):
    """Something the dispatcher can't get past: the owner needs to know."""


class GitHub:
    def __init__(self, token: str, opener=urllib.request.urlopen):
        self.token = token
        self.opener = opener

    def _call(self, method: str, path: str, body: dict | None = None):
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(API + path, data=data, method=method, headers={
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "flight-patterns-dispatcher",
            **({"Content-Type": "application/json"} if data else {}),
        })
        for attempt in (1, 2):
            try:
                with self.opener(request, timeout=30) as response:
                    raw = response.read()
                    return json.loads(raw) if raw else None
            except urllib.error.HTTPError as e:
                if e.code == 404 and method == "GET":
                    return None
                if e.code >= 500 and attempt == 1:
                    continue
                raise DispatchError(f"GitHub {method} {path}: {e.code}") from e
            except urllib.error.URLError as e:
                if attempt == 1:
                    continue
                raise DispatchError(f"GitHub {method} {path}: {e.reason}") from e

    def get(self, path: str) -> dict | None:
        """The JSON at path, or None if GitHub answers 404."""
        return self._call("GET", path)

    def post(self, path: str, body: dict) -> None:
        self._call("POST", path, body)


def tick(gh: GitHub, now: datetime) -> Decision:
    """Look at yesterday's release and Update data's runs since; start a run if that is the decision."""
    day = now.date() - timedelta(days=1)
    releases = [r for r in (gh.get(f"/repos/{repo}/releases/tags/{tag}") for repo, tag in release_tags(day))
                if r is not None]
    ready = [t for state, t in (release_ready(r, now) for r in releases) if state == "ready"]
    runs = []
    if ready:
        since = urllib.parse.quote(">=" + min(ready).strftime("%Y-%m-%dT%H:%M:%SZ"), safe="")
        listing = gh.get(f"{WORKFLOW}/runs?created={since}&per_page=100")
        if listing is None:
            raise DispatchError(f"{WORKFLOW} not found: was update-data.yml renamed?")
        runs = listing.get("workflow_runs", [])
    decision = decide(day, releases, runs, now)
    if decision.action == "dispatch":
        gh.post(f"{WORKFLOW}/dispatches", {"ref": "main"})
    return decision


def log(severity: str, message: str, **fields) -> None:
    print(json.dumps({"severity": severity, "message": message, **fields}), flush=True)


@_http
def dispatch_update(request) -> tuple[str, int]:
    try:
        token = os.environ.get("GITHUB_TOKEN", "").strip()
        if not token:
            raise DispatchError("GITHUB_TOKEN is not set (secret flight-patterns-dispatch-token)")
        decision = tick(GitHub(token, _opener), _now())
    except Exception as e:  # anything unexpected must reach the owner too
        log("ERROR", f"dispatcher failed: {e}", marker=TICK_MARKER)
        return f"error: {e}", 500
    log("INFO", decision.message, marker=TICK_MARKER, state=decision.state, action=decision.action)
    if decision.late:
        log(decision.severity, decision.message, marker=LATE_MARKER, state=decision.state)
    return decision.message, 200
