"""When to start the Update data workflow: pure decisions, no network.

Every tick looks at yesterday's UTC day D: is adsb.lol's release of it complete, and has an Update data run
started since? See docs/superpowers/specs/2026-12-11-dispatcher-design.md.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

SETTLE = timedelta(minutes=10)  # a release counts once its newest file has been quiet this long
MAX_FAILED = 2                  # runs concluded failure or timed_out before giving up on D
MAX_RUNS = 5                    # runs of any kind (cancelled ones too) before giving up on D
LATE_AT = time(12, 0)           # D still not released at this time (UTC) on D + 1: warn
TICK = timedelta(minutes=15)    # the Scheduler's interval
STUCK = timedelta(hours=2)      # dispatching this long after T with no run since: warn

RUNNING = {"queued", "in_progress", "waiting", "requested", "pending"}
FAILED = {"failure", "timed_out"}


@dataclass(frozen=True)
class Decision:
    action: str    # "dispatch" | "stop"
    state: str     # "waiting" | "uploading" | "running" | "done" | "giving up" | "dispatch"
    severity: str  # "INFO" | "WARNING"
    late: bool     # carries the late marker, so an alert emails the owner
    message: str


def release_tags(day: date) -> list[tuple[str, str]]:
    """(repo, tag) pairs to look up, in order; the same rule as scripts/releases.py."""
    years = [day.year] + ([day.year + 1] if day.month == 12 and day.day >= 20 else [])
    return [(f"adsblol/globe_history_{year}", f"v{day:%Y.%m.%d}-planes-readsb-{kind}-0")
            for year in years for kind in ("prod", "staging")]


def _time(s: str) -> datetime:
    return datetime.fromisoformat(s)


def release_ready(release: dict, now: datetime) -> tuple[str, datetime | None]:
    """("ready", T) once every file is uploaded and the newest has been quiet SETTLE; else ("uploading", None).

    T is the newest file's updated_at: GitHub publishes a release before its parts finish uploading.
    """
    assets = release.get("assets") or []
    if not assets or any(a.get("state") != "uploaded" for a in assets):
        return "uploading", None
    newest = max(_time(a["updated_at"]) for a in assets)
    if now - newest < SETTLE:
        return "uploading", None
    return "ready", newest


def _late_tick(day: date, now: datetime) -> bool:
    start = datetime.combine(day + timedelta(days=1), LATE_AT, tzinfo=now.tzinfo)
    return start <= now < start + TICK


def release_time(releases: list[dict], now: datetime) -> datetime | None:
    """T for D, from the releases of it that exist, or None while none counts as complete.

    With a prod release, only prod counts: the workflow streams prod unless staging is much bigger
    (scripts/releases.py) and stops at prod's first missing part, so dispatching on a complete staging while
    prod uploads would publish a short day. Staging counts only when there is no prod.
    """
    prod = [r for r in releases if "-prod-" in r.get("tag_name", "")]
    ready = [t for state, t in (release_ready(r, now) for r in (prod or releases)) if state == "ready"]
    return min(ready) if ready else None


def decide(day: date, releases: list[dict], runs: list[dict], now: datetime) -> Decision:
    """What to do this tick, from the releases of D that exist and Update data's runs."""
    t = release_time(releases, now)
    if t is None:
        state = "uploading" if releases else "waiting"
        late = _late_tick(day, now)
        note = "; adsb.lol is late" if late else ""
        return Decision("stop", state, "WARNING" if late else "INFO", late, f"{day}: {state}{note}")

    since = [r for r in runs if _time(r["created_at"]) >= t]
    head = f"{day}: released {t:%H:%M:%SZ}, {len(since)} run(s) since"
    if any(r["status"] in RUNNING for r in since):
        return Decision("stop", "running", "INFO", False, f"{head}; running")
    if any(r.get("conclusion") == "success" for r in since):
        return Decision("stop", "done", "INFO", False, f"{head}; done")
    failed = sum(r.get("conclusion") in FAILED for r in since)
    if failed >= MAX_FAILED or len(since) >= MAX_RUNS:
        # warn once: on the tick right after the run that made it give up
        newest = max(_time(r["updated_at"]) for r in since)
        fresh = now - newest < TICK
        return Decision("stop", "giving up", "WARNING" if fresh else "INFO", fresh,
                        f"{head}, {failed} failed; giving up")
    if not since and now - t >= STUCK:
        # released two hours ago and still no run: GitHub may be accepting dispatches that start nothing
        return Decision("dispatch", "dispatch", "WARNING", True,
                        f"{head}; dispatch, but no run has started in {(now - t) // timedelta(minutes=1)} min")
    return Decision("dispatch", "dispatch", "INFO", False, f"{head}, {failed} failed; dispatch")
