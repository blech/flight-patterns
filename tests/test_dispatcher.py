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


def rel(assets: list[dict], kind: str = "prod") -> dict:
    return {"tag_name": f"v2026.12.09-planes-readsb-{kind}-0", "assets": assets}


def run(created, status: str = "completed", conclusion: str | None = "success", updated=None) -> dict:
    return {"created_at": stamp(created), "updated_at": stamp(updated or created),
            "status": status, "conclusion": conclusion}


READY = rel([asset("03:40"), asset("03:41:24")])           # complete, T = 03:41:24Z
STAGING_READY = rel([asset("03:30")], kind="staging")
PROD_UPLOADING = rel([asset("03:40"), asset("03:41", state="new")])
NOW = utc("04:00")
AFTER = "03:45"
AFTER2 = "04:30"
AFTER2_END = utc("05:00")


def test_release_tags_are_prod_only():
    # staging copies have come out at a third of prod's size or less (2026-12-12: 0.3-1.1 GB beside ~3.6 GB),
    # so the dispatcher waits for prod; the 12:00Z late warning covers a prod that doesn't come
    assert release_tags(date(2026, 12, 9)) == [("adsblol/globe_history_2026", "v2026.12.09-planes-readsb-prod-0")]


def test_release_tags_match_releases_py():
    # the dispatcher can't import scripts/ (only dispatcher/ is deployed), so pin its rule to releases.py's
    import releases
    seen = []
    releases.release(date(2026, 12, 31), probe=lambda url: seen.append(url) or 0)
    tags = {(u.split("/")[3] + "/" + u.split("/")[4], u.split("/")[7]) for u in seen}
    assert {t for t in tags if "-prod-" in t[1]} == set(release_tags(date(2026, 12, 31)))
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


def test_decide_waits_for_prod_while_it_uploads_even_if_staging_is_ready():  # Review Focus 2; final review
    # the workflow streams prod unless staging is much bigger (releases.py), and stops at prod's first missing
    # part: dispatching on staging alone would publish a short day
    d = decide(DAY, [PROD_UPLOADING, STAGING_READY], [], NOW)
    assert (d.action, d.state) == ("stop", "uploading")


def test_decide_ignores_staging():
    # 2026-12-12 00:03Z: a 1.1 GB staging copy of 12-11 and no prod; the dispatcher started a thin run
    d = decide(DAY, [STAGING_READY], [], NOW)
    assert (d.action, d.state) == ("stop", "waiting")
    d = decide(DAY, [READY, STAGING_READY], [run("03:35", conclusion="failure")], NOW)
    assert d.action == "dispatch" and "03:41:24Z" in d.message  # prod's T


def test_decide_warns_when_a_dispatch_has_had_no_run_for_two_hours():  # final review
    # GitHub accepting dispatches that never start a run would otherwise loop quietly all morning
    d = decide(DAY, [READY], [], utc("05:00"))
    assert (d.action, d.severity, d.late) == ("dispatch", "INFO", False)
    d = decide(DAY, [READY], [], utc("05:45"))
    assert (d.action, d.severity, d.late) == ("dispatch", "WARNING", True)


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


# --- GitHub calls and the entry point (dispatcher/main.py) ---

import io
import json
import urllib.error

import pytest

import main
from main import DispatchError, GitHub, tick

RUNS = "/repos/blech/flight-patterns/actions/workflows/update-data.yml/runs"


class FakeGitHub:
    """Stands in for urllib.request.urlopen: answers by path, records what was asked."""

    def __init__(self):
        self.routes: dict[str, tuple[int, object]] = {}
        self.requested: list[str] = []
        self.posted: list[tuple[str, dict]] = []
        self.failures: list[int] = []   # statuses to answer, once each, before the routes
        self.always: int | None = None

    def release(self, tag, body, repo="adsblol/globe_history_2026"):
        self.routes[f"/repos/{repo}/releases/tags/{tag}"] = (200, body)

    def runs(self, runs):
        self.routes[RUNS] = (200, {"total_count": len(runs), "workflow_runs": runs})

    def runs_status(self, status):
        self.routes[RUNS] = (status, {"message": "Not Found"})

    def fail_all(self, status):
        self.always = status

    def fail_once(self, status):
        self.failures.append(status)

    def open(self, request, timeout=None):
        url = request.full_url
        assert url.startswith("https://api.github.com/")
        path = url[len("https://api.github.com"):]
        self.requested.append(path)
        assert request.get_header("Authorization") == "Bearer t"
        status, body = self.always, {}
        if status is None and self.failures:
            status = self.failures.pop(0)
        if status is None:
            if request.get_method() == "POST":
                self.posted.append((path, json.loads(request.data)))
                status, body = 204, None
            else:
                status, body = self.routes.get(path.split("?")[0], (404, {"message": "Not Found"}))
        if status >= 400:
            raise urllib.error.HTTPError(url, status, "error", {}, io.BytesIO(json.dumps(body).encode()))
        response = io.BytesIO(b"" if body is None else json.dumps(body).encode())
        response.status = status
        return response


@pytest.fixture
def fake():
    return FakeGitHub()


def test_tick_dispatches_when_ready_and_no_runs(fake):
    fake.release("v2026.12.09-planes-readsb-prod-0", READY)
    fake.runs([])
    d = tick(GitHub("t", fake.open), NOW)
    assert d.state == "dispatch"
    assert fake.posted == [("/repos/blech/flight-patterns/actions/workflows/update-data.yml/dispatches",
                            {"ref": "main"})]
    (runs_url,) = [u for u in fake.requested if u.startswith(RUNS)]
    assert "created=%3E%3D2026-12-10T03%3A41%3A24Z" in runs_url  # runs since T only


def test_tick_does_not_dispatch_while_a_run_is_going(fake):
    fake.release("v2026.12.09-planes-readsb-prod-0", READY)
    fake.runs([run(AFTER, status="in_progress", conclusion=None)])
    assert tick(GitHub("t", fake.open), NOW).state == "running"
    assert fake.posted == []


def test_tick_does_not_list_runs_while_waiting(fake):
    assert tick(GitHub("t", fake.open), NOW).state == "waiting"
    assert not any("/actions/" in u for u in fake.requested)
    assert fake.posted == []


def test_missing_workflow_is_an_error(fake):  # Review Focus 4
    fake.release("v2026.12.09-planes-readsb-prod-0", READY)
    fake.runs_status(404)
    with pytest.raises(DispatchError):
        tick(GitHub("t", fake.open), NOW)


def test_auth_failure_is_an_error(fake):
    fake.fail_all(401)
    with pytest.raises(DispatchError):
        GitHub("t", fake.open).get("/x")


def test_server_errors_are_retried_once(fake):
    fake.routes["/x"] = (200, {"ok": True})
    fake.fail_once(502)
    assert GitHub("t", fake.open).get("/x") == {"ok": True}
    fake.fail_once(502)
    fake.fail_once(503)
    with pytest.raises(DispatchError):
        GitHub("t", fake.open).get("/x")


def _lines(capsys):
    return [json.loads(line) for line in capsys.readouterr().out.splitlines()]


def test_entry_point_answers_500_and_logs_error(monkeypatch, capsys, fake):
    fake.fail_all(401)
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    monkeypatch.setattr(main, "_opener", fake.open)
    monkeypatch.setattr(main, "_now", lambda: NOW)
    body, code = main.dispatch_update(None)
    (line,) = _lines(capsys)
    assert code == 500 and line["severity"] == "ERROR" and line["marker"] == "fp-dispatch-tick"


def test_entry_point_logs_one_info_line_a_tick(monkeypatch, capsys, fake):
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    monkeypatch.setattr(main, "_opener", fake.open)
    monkeypatch.setattr(main, "_now", lambda: NOW)
    body, code = main.dispatch_update(None)
    (line,) = _lines(capsys)
    assert code == 200 and line["severity"] == "INFO" and line["marker"] == "fp-dispatch-tick"
    assert "waiting" in body and "2026-12-09" in line["message"]


def test_late_decision_carries_the_late_marker(monkeypatch, capsys, fake):
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    monkeypatch.setattr(main, "_opener", fake.open)
    monkeypatch.setattr(main, "_now", lambda: utc("12:03"))
    assert main.dispatch_update(None)[1] == 200
    lines = _lines(capsys)
    assert {line["marker"] for line in lines} == {"fp-dispatch-tick", "fp-dispatch-late"}
    assert [line["severity"] for line in lines if line["marker"] == "fp-dispatch-late"] == ["WARNING"]


def test_missing_token_is_an_error(monkeypatch, capsys):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    assert main.dispatch_update(None)[1] == 500
    assert _lines(capsys)[-1]["severity"] == "ERROR"


def test_tick_lists_runs_from_the_same_release_time_as_decide(fake):  # final review
    fake.release("v2026.12.09-planes-readsb-prod-0", PROD_UPLOADING)
    fake.release("v2026.12.09-planes-readsb-staging-0", STAGING_READY)
    assert tick(GitHub("t", fake.open), NOW).state == "uploading"
    assert not any("/actions/" in u for u in fake.requested)  # nothing ready by decide's rule
