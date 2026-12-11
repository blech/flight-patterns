from datetime import date, datetime, timedelta, timezone

from logic import decide, release_ready, release_tags

DAY = date(2026, 12, 9)  # D: adsb.lol publishes it early on 2026-12-10 UTC


def utc(s: str) -> datetime:
    """'HH:MM[:SS]' on 2026-12-10, or a full 'YYYY-MM-DDTHH:MM[:SS]', as an aware UTC datetime."""
    if "T" not in s:
        s = "2026-12-10T" + s
    return datetime.fromisoformat(s).replace(tzinfo=timezone.utc)


def stamp(s: str | datetime) -> str:
    d = s if isinstance(s, datetime) else utc(s)
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


def asset(updated: str, state: str = "uploaded") -> dict:
    return {"state": state, "updated_at": stamp(updated)}


def rel(assets: list[dict]) -> dict:
    return {"tag_name": "v2026.12.09-planes-readsb-prod-0", "assets": assets}


def run(created, status: str = "completed", conclusion: str | None = "success", updated=None) -> dict:
    return {"created_at": stamp(created), "updated_at": stamp(updated or created),
            "status": status, "conclusion": conclusion}


READY = rel([asset("03:40"), asset("03:41:24")])           # complete, T = 03:41:24Z
STAGING_READY = rel([asset("03:30")])
PROD_UPLOADING = rel([asset("03:40"), asset("03:41", state="new")])
NOW = utc("04:00")
AFTER = "03:45"
AFTER2 = "04:30"
AFTER2_END = utc("05:00")


def test_release_tags_try_prod_then_staging():
    assert release_tags(date(2026, 12, 9))[:2] == [
        ("adsblol/globe_history_2026", "v2026.12.09-planes-readsb-prod-0"),
        ("adsblol/globe_history_2026", "v2026.12.09-planes-readsb-staging-0")]


def test_release_tags_match_releases_py():
    # the dispatcher can't import scripts/ (only dispatcher/ is deployed), so pin its rule to releases.py's
    import releases
    seen = []
    releases.release(date(2026, 12, 31), probe=lambda url: seen.append(url) or 0)
    tags = {(u.split("/")[3] + "/" + u.split("/")[4], u.split("/")[7]) for u in seen}
    assert tags == set(release_tags(date(2026, 12, 31)))
    assert ("adsblol/globe_history_2027", "v2026.12.31-planes-readsb-prod-0") in tags  # Review Focus 3


def test_release_needs_every_asset_uploaded_and_ten_quiet_minutes():
    now = utc("03:55")
    assert release_ready(rel([asset("03:40"), asset("03:41:24")]), now) == ("ready", utc("03:41:24"))
    assert release_ready(rel([asset("03:40"), asset("03:50")]), now)[0] == "uploading"
    assert release_ready(rel([asset("03:40"), asset("03:41", state="new")]), now)[0] == "uploading"
    assert release_ready({"tag_name": "x"}, now)[0] == "uploading"  # Review Focus 1
    assert release_ready(rel([]), now)[0] == "uploading"


def test_decide_waits_then_dispatches():
    d = decide(DAY, [], [], utc("03:00"))
    assert (d.action, d.state, d.severity, d.late) == ("stop", "waiting", "INFO", False)
    d = decide(DAY, [PROD_UPLOADING], [], NOW)
    assert (d.action, d.state) == ("stop", "uploading")
    d = decide(DAY, [READY], [], NOW)
    assert (d.action, d.state) == ("dispatch", "dispatch")


def test_decide_uses_staging_when_prod_is_incomplete():  # Review Focus 2
    assert decide(DAY, [PROD_UPLOADING, STAGING_READY], [], NOW).action == "dispatch"


def test_decide_counts_only_runs_since_the_release():
    old = run("01:00", conclusion="failure")
    done_before = run("02:00")
    assert decide(DAY, [READY], [old, done_before], NOW).action == "dispatch"


def test_decide_stops_while_a_run_is_going_or_done():
    for r, state in ((run(AFTER, status="queued", conclusion=None), "running"),
                     (run(AFTER, status="in_progress", conclusion=None), "running"),
                     (run(AFTER, status="waiting", conclusion=None), "running"),
                     (run(AFTER), "done")):
        d = decide(DAY, [READY], [r], NOW)
        assert (d.action, d.state, d.severity) == ("stop", state, "INFO"), r


def test_decide_retries_once_then_gives_up():
    one = [run(AFTER, conclusion="failure")]
    assert decide(DAY, [READY], one, NOW).action == "dispatch"
    two = one + [run(AFTER2, conclusion="timed_out", updated=AFTER2_END)]
    d = decide(DAY, [READY], two, AFTER2_END + timedelta(minutes=5))
    assert (d.action, d.state, d.severity, d.late) == ("stop", "giving up", "WARNING", True)
    d = decide(DAY, [READY], two, AFTER2_END + timedelta(hours=2))  # Review Focus 5: one email, not one a tick
    assert (d.action, d.state, d.severity, d.late) == ("stop", "giving up", "INFO", False)


def test_decide_redispatches_cancelled_runs_up_to_five():
    four = [run(AFTER, conclusion="cancelled")] * 4
    assert decide(DAY, [READY], four, NOW).action == "dispatch"
    d = decide(DAY, [READY], four + [run(AFTER, conclusion="cancelled")], NOW)
    assert (d.action, d.state) == ("stop", "giving up")


def test_decide_warns_once_when_adsblol_is_late():
    d = decide(DAY, [], [], utc("12:05"))
    assert (d.state, d.severity, d.late) == ("waiting", "WARNING", True)
    assert decide(DAY, [PROD_UPLOADING], [], utc("12:00")).late is True
    assert decide(DAY, [], [], utc("12:20")).late is False
    assert decide(DAY, [], [], utc("11:55")).late is False
    assert decide(DAY, [], [], utc("2026-12-11T12:05")).late is False  # the day after D only


def test_decide_message_names_the_day_and_state():
    d = decide(DAY, [READY], [], NOW)
    assert "2026-12-09" in d.message and "dispatch" in d.message
