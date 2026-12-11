# Dispatcher Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A Google Cloud function, called every 15 minutes from 00:00 to 12:45Z, that starts the Update data workflow once per complete adsb.lol release, and emails the owner whenever updates stop.

**Architecture:** `dispatcher/logic.py` holds pure functions (which release tags to try, whether a release is complete, what to do given the release and the workflow's runs); `dispatcher/main.py` does the GitHub HTTP calls, logging and the HTTP entry point; `dispatcher/deploy.sh` and `dispatcher/alerts/` set up Google Cloud. The repo's workflows lose their dead schedules.

**Tech Stack:** Python 3.13 standard library (`urllib`, `json`, `datetime`), `functions-framework` (deploy only), Cloud Run functions (2nd gen), Cloud Scheduler, Secret Manager, Cloud Logging and Monitoring, `gcloud`.

**Spec:** `docs/superpowers/specs/2026-12-11-dispatcher-design.md`

## Global Constraints

- Project `eternal-autumn-110420`, region `us-west1`; the function is private (`--no-allow-unauthenticated`).
- Schedule `*/15 0-12 * * *` (00:00–12:45Z), time zone UTC.
- Repository `blech/flight-patterns`, workflow file `update-data.yml`, ref `main`, no inputs.
- adsb.lol tags: `v{D:%Y.%m.%d}-planes-readsb-{prod|staging}-0` in `adsblol/globe_history_{Y}`; days from 20 December also try Y+1 (as `scripts/releases.py`).
- A release is complete when it has at least one asset, every asset has `state: "uploaded"`, and the newest asset `updated_at` is at least 10 minutes before now; T is that newest `updated_at`.
- Give up on D after 2 runs concluded `failure` or `timed_out`, or after 5 runs of any kind created at or after T.
- Late warning: D has no complete release on the first tick at or after 12:00Z (12:00–12:14Z).
- Secret `flight-patterns-dispatch-token`, reaching the function as env `GITHUB_TOKEN`. The owner's email address never goes into the repository.
- Every alert emails at most once an hour per policy.
- `dispatcher/` must not import from `scripts/` (only `dispatcher/` is deployed).

## Review Focus

1. A release whose JSON has no `assets` key or an empty list (just created, nothing uploaded): "uploading" or "waiting", never a crash or a dispatch. (Task 1 test.)
2. Prod incomplete but staging complete: wait for prod (final review; it was "use whichever is complete", which could publish a short day); prod missing and staging present: use staging. (Task 1 test.)
3. 31 December: the release is in next year's repo; the lookup must try `globe_history_{Y+1}` and not report "waiting" for ever. (Task 1 test.)
4. The workflow file missing or renamed (404 on the runs list): an ERROR (alert 1), not a quiet "waiting". (Task 2 test.)
5. "Giving up" must email once, not every 15 minutes until midnight: it is a WARNING only on the tick where the newest run that counted finished within the last 15 minutes; otherwise INFO. (Task 1 test.)

---

### Task 1: The decision (`dispatcher/logic.py`)

**Files:**
- Create: `dispatcher/logic.py`
- Test: `tests/test_dispatcher.py`
- Modify: `tests/conftest.py` (add `ROOT / "dispatcher"` to `sys.path`)

**Interfaces:**
- Produces:
  - `release_tags(day: date) -> list[tuple[str, str]]`: `(repo, tag)` pairs in order to try, e.g. `("adsblol/globe_history_2026", "v2026.12.09-planes-readsb-prod-0")`; for each year, prod then staging.
  - `release_ready(release: dict, now: datetime) -> tuple[str, datetime | None]`: `("ready", T)` or `("uploading", None)`; `release` is GitHub's release JSON.
  - `@dataclass(frozen=True) class Decision: action: str  # "dispatch" | "stop"; state: str  # "waiting" | "uploading" | "running" | "done" | "giving up" | "dispatch"; severity: str  # "INFO" | "WARNING"; late: bool; message: str`
  - `decide(day: date, releases: list[dict], runs: list[dict], now: datetime) -> Decision`: `releases` are the release JSONs that exist (any order, may be empty); `runs` are workflow-run JSONs (`created_at`, `updated_at`, `status`, `conclusion`).
  - Constants `SETTLE = timedelta(minutes=10)`, `MAX_FAILED = 2`, `MAX_RUNS = 5`, `LATE_AT = time(12, 0)`, `TICK = timedelta(minutes=15)`.

- [ ] **Step 1: Write the failing tests** in `tests/test_dispatcher.py` (helpers `rel(assets)`, `asset(updated, state="uploaded")`, `run(created, status="completed", conclusion="success", updated=None)` build the JSON; times are UTC `datetime`s):

```python
def test_release_tags_try_prod_then_staging():
    assert release_tags(date(2026, 12, 9))[:2] == [
        ("adsblol/globe_history_2026", "v2026.12.09-planes-readsb-prod-0"),
        ("adsblol/globe_history_2026", "v2026.12.09-planes-readsb-staging-0")]

def test_release_tags_match_releases_py():
    import releases
    seen = []
    releases.release(date(2026, 12, 31), probe=lambda url: seen.append(url) or 0)
    tags = {(u.split("/")[3] + "/" + u.split("/")[4], u.split("/")[7]) for u in seen}
    assert tags == set(release_tags(date(2026, 12, 31)))  # includes globe_history_2027

def test_release_needs_every_asset_uploaded_and_ten_quiet_minutes():
    now = utc("2026-12-10T03:55")
    assert release_ready(rel([asset("03:40"), asset("03:41:24")]), now) == ("ready", utc("2026-12-10T03:41:24"))
    assert release_ready(rel([asset("03:40"), asset("03:50")]), now)[0] == "uploading"
    assert release_ready(rel([asset("03:40"), asset("03:41", state="new")]), now)[0] == "uploading"
    assert release_ready({"tag_name": "x"}, now)[0] == "uploading"           # Review Focus 1
    assert release_ready(rel([]), now)[0] == "uploading"

def test_decide_waits_then_dispatches():
    d = decide(DAY, [], [], utc("2026-12-10T03:00"))
    assert (d.action, d.state, d.severity, d.late) == ("stop", "waiting", "INFO", False)
    d = decide(DAY, [READY], [], NOW)
    assert (d.action, d.state) == ("dispatch", "dispatch")

def test_decide_uses_staging_when_prod_is_incomplete():               # Review Focus 2
    assert decide(DAY, [PROD_UPLOADING, STAGING_READY], [], NOW).action == "dispatch"

def test_decide_counts_only_runs_since_the_release():
    old = run("2026-12-10T01:00", conclusion="failure")
    assert decide(DAY, [READY], [old], NOW).action == "dispatch"

def test_decide_stops_while_a_run_is_going_or_done():
    for r in (run(AFTER, status="queued", conclusion=None), run(AFTER, status="in_progress", conclusion=None),
              run(AFTER, status="waiting", conclusion=None), run(AFTER)):
        assert decide(DAY, [READY], [r], NOW).action == "stop"

def test_decide_retries_once_then_gives_up():
    one = [run(AFTER, conclusion="failure")]
    assert decide(DAY, [READY], one, NOW).action == "dispatch"
    two = one + [run(AFTER2, conclusion="timed_out", updated=AFTER2_END)]
    d = decide(DAY, [READY], two, AFTER2_END + timedelta(minutes=5))
    assert (d.action, d.state, d.severity, d.late) == ("stop", "giving up", "WARNING", True)
    d = decide(DAY, [READY], two, AFTER2_END + timedelta(hours=2))            # Review Focus 5
    assert (d.state, d.severity, d.late) == ("giving up", "INFO", False)

def test_decide_redispatches_cancelled_runs_up_to_five():
    four = [run(AFTER, conclusion="cancelled")] * 4
    assert decide(DAY, [READY], four, NOW).action == "dispatch"
    assert decide(DAY, [READY], four + [run(AFTER, conclusion="cancelled")], NOW).state == "giving up"

def test_decide_warns_once_when_adsblol_is_late():
    assert decide(DAY, [], [], utc("2026-12-10T12:05")).late is True
    assert decide(DAY, [], [], utc("2026-12-10T12:05")).severity == "WARNING"
    assert decide(DAY, [], [], utc("2026-12-10T12:20")).late is False
    assert decide(DAY, [], [], utc("2026-12-10T11:55")).late is False
```

Fixtures: `DAY = date(2026, 12, 9)`; `READY` and `STAGING_READY` complete with T = 03:41:24Z on 12-10; `PROD_UPLOADING` has an asset in state `"new"`; `NOW = utc("2026-12-10T04:00")`; `AFTER`, `AFTER2` are run creation times after T; `AFTER2_END` that run's `updated_at`.

- [ ] **Step 2: Run to verify they fail**

Run: `tests/run.sh -k dispatcher`
Expected: FAIL (`ModuleNotFoundError: No module named 'logic'`)

- [ ] **Step 3: Implement `dispatcher/logic.py`** with the interfaces above. `decide`: with no ready release, stop "waiting" (or "uploading" if some release exists), `late` and WARNING only when `now.time()` is in `[LATE_AT, LATE_AT + TICK)` on the day after D. With a ready release, T is the earliest ready T; runs are those with `created_at >= T`; order of checks: any not completed → "running"; any `conclusion == "success"` → "done"; count of `failure`/`timed_out` ≥ `MAX_FAILED` or total ≥ `MAX_RUNS` → "giving up" (WARNING and `late=True` only if the newest counted run's `updated_at` is within `TICK` of now); else dispatch. Parse GitHub times with `datetime.fromisoformat` (it accepts `Z` in 3.11+). `message` is one human line naming D, the state, and T or the run counts.

- [ ] **Step 4: Run to verify they pass**

Run: `tests/run.sh -k dispatcher`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add dispatcher/logic.py tests/test_dispatcher.py tests/conftest.py
git commit -m "Dispatcher: decide when to start Update data"
```

### Task 2: GitHub calls, logging and the entry point (`dispatcher/main.py`)

**Files:**
- Create: `dispatcher/main.py`, `dispatcher/requirements.txt` (`functions-framework==3.*`)
- Test: `tests/test_dispatcher.py`

**Interfaces:**
- Consumes: `release_tags`, `decide`, `Decision` from Task 1.
- Produces:
  - `class GitHub: __init__(self, token: str, opener=urllib.request.urlopen)`; `get(path: str) -> dict | None` (None on 404 only); `post(path: str, body: dict) -> None`. Base `https://api.github.com`, headers `Authorization: Bearer …`, `Accept: application/vnd.github+json`, `X-GitHub-Api-Version: 2022-11-28`, `User-Agent: flight-patterns-dispatcher`. A 5xx is retried once; then, and on 401/403, raises `DispatchError`.
  - `class DispatchError(Exception)`.
  - `tick(gh: GitHub, now: datetime) -> Decision`: looks up every tag from `release_tags(now.date() - 1 day)` (`/repos/{repo}/releases/tags/{tag}`), lists runs (`/repos/blech/flight-patterns/actions/workflows/update-data.yml/runs?created=>={T}&per_page=100`, only when a release is ready; a 404 here raises `DispatchError`), and on "dispatch" posts `/repos/blech/flight-patterns/actions/workflows/update-data.yml/dispatches` with `{"ref": "main"}`.
  - `log(severity: str, message: str, **fields) -> None`: one JSON line on stdout, `{"severity": …, "message": …, "marker": …, …}` (Cloud Logging reads `severity` from JSON). Marker constants `TICK_MARKER = "fp-dispatch-tick"` on every tick, `LATE_MARKER = "fp-dispatch-late"` when `decision.late`.
  - `@functions_framework.http def dispatch_update(request) -> tuple[str, int]`: reads `GITHUB_TOKEN`, runs `tick`, logs, answers `(message, 200)`; on `DispatchError` or any other exception logs ERROR and answers `(message, 500)`. Import `functions_framework` inside a `try` so tests run without it.

- [ ] **Step 1: Write the failing tests** with a fake opener (a dict from URL to `(status, json)`, recording requests):

```python
def test_tick_dispatches_when_ready_and_no_runs(fake):
    fake.release("v2026.12.09-planes-readsb-prod-0", READY); fake.runs([])
    d = tick(GitHub("t", fake.open), NOW)
    assert d.state == "dispatch"
    assert fake.posted == [("/repos/blech/flight-patterns/actions/workflows/update-data.yml/dispatches", {"ref": "main"})]

def test_tick_does_not_list_runs_while_waiting(fake):
    assert tick(GitHub("t", fake.open), NOW).state == "waiting"
    assert not any("/actions/" in u for u in fake.requested)

def test_missing_workflow_is_an_error(fake):                          # Review Focus 4
    fake.release("v2026.12.09-planes-readsb-prod-0", READY); fake.runs_status(404)
    with pytest.raises(DispatchError):
        tick(GitHub("t", fake.open), NOW)

def test_auth_failure_is_an_error_and_5xx_is_retried_once(fake):
    fake.fail_all(401)
    with pytest.raises(DispatchError): GitHub("t", fake.open).get("/x")
    fake.fail_once(502)
    assert GitHub("t", fake.open).get("/x") is not None

def test_entry_point_answers_500_and_logs_error(monkeypatch, capsys, fake):
    fake.fail_all(401); monkeypatch.setenv("GITHUB_TOKEN", "t")
    monkeypatch.setattr(main, "_opener", fake.open)
    body, code = main.dispatch_update(None)
    line = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert code == 500 and line["severity"] == "ERROR" and line["marker"] == "fp-dispatch-tick"

def test_late_decision_carries_the_late_marker(monkeypatch, capsys, fake):
    monkeypatch.setenv("GITHUB_TOKEN", "t"); monkeypatch.setattr(main, "_opener", fake.open)
    monkeypatch.setattr(main, "_now", lambda: utc("2026-12-10T12:03"))
    assert main.dispatch_update(None)[1] == 200
    lines = [json.loads(l) for l in capsys.readouterr().out.splitlines()]
    assert {l["marker"] for l in lines} == {"fp-dispatch-tick", "fp-dispatch-late"}
```

(`main._opener` and `main._now` are module-level seams the entry point uses.)

- [ ] **Step 2: Run to verify they fail**

Run: `tests/run.sh -k dispatcher`
Expected: the new tests fail (`No module named 'main'`); Task 1's pass.

- [ ] **Step 3: Implement `dispatcher/main.py`** with the interfaces above. A late or giving-up decision logs two lines: the tick line (INFO) and a WARNING line with `LATE_MARKER`; an ERROR logs one line with `TICK_MARKER` (so ticks are still counted for the absence alert) at ERROR.

- [ ] **Step 4: Run to verify they pass**

Run: `tests/run.sh -k dispatcher`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add dispatcher/main.py dispatcher/requirements.txt tests/test_dispatcher.py
git commit -m "Dispatcher: GitHub calls, logging and the function entry point"
```

### Task 3: Google Cloud setup (`dispatcher/deploy.sh`, `dispatcher/alerts/`)

**Files:**
- Create: `dispatcher/deploy.sh` (executable), `dispatcher/alerts/errors.json`, `dispatcher/alerts/scheduler.json`, `dispatcher/alerts/silent.json`, `dispatcher/alerts/late.json`, `dispatcher/README.md`
- Test: `tests/test_dispatcher_deploy.py`

**Interfaces:**
- Consumes: the entry point name `dispatch_update` and markers `fp-dispatch-tick`, `fp-dispatch-late` from Task 2.
- Produces: resources (names the builder may change, but consistently in the script, alerts and README): function `flight-patterns-dispatcher`; service accounts `fp-dispatcher` (runs the function; `roles/secretmanager.secretAccessor` on the secret only) and `fp-dispatch-invoker` (`roles/run.invoker` on the function's service only); Scheduler job `flight-patterns-dispatch`; log-based metric `fp_dispatch_ticks` (filter: the function's logs with `jsonPayload.marker="fp-dispatch-tick"`).

- [ ] **Step 1: Write the failing tests:** `bash -n dispatcher/deploy.sh` succeeds; the script contains `--no-allow-unauthenticated`, `--entry-point=dispatch_update`, `--set-secrets=GITHUB_TOKEN=flight-patterns-dispatch-token:latest`, `--schedule="*/15 0-12 * * *"`, `--time-zone=UTC`, `eternal-autumn-110420`, `us-west1`; it contains no `@` email address; each `alerts/*.json` parses, has `notificationRateLimit.period == "3600s"` where it is a log-match condition, and `silent.json` is a metric-absence condition on `fp_dispatch_ticks` with `duration == "46800s"` (13 hours: the longest normal gap is 12:45Z to 00:00Z); `errors.json` matches `severity>=ERROR` from the function, `scheduler.json` matches `resource.type="cloud_scheduler_job"` and `severity>=ERROR`, `late.json` matches `jsonPayload.marker="fp-dispatch-late"`.

- [ ] **Step 2: Run to verify they fail**

Run: `tests/run.sh -k dispatcher_deploy`
Expected: FAIL (files missing).

- [ ] **Step 3: Write the script and alert files.** `deploy.sh` is idempotent (create-or-update each resource), `set -euo pipefail`, takes the owner's email as `ALERT_EMAIL` from the environment (refusing to run without it) to create or reuse one email notification channel, fills the channel name into the alert files with `sed` into a temporary copy, and ends by printing the function URL and `gcloud scheduler jobs run flight-patterns-dispatch --location=us-west1` as the way to try a tick. It does not create the secret: it checks it exists and, if not, prints the `gcloud secrets create flight-patterns-dispatch-token --replication-policy=automatic --data-file=-` command and stops. Check the alpha/beta monitoring flags with `gcloud … --help` before relying on them. `dispatcher/README.md`: the token (fine-grained, `blech/flight-patterns` only, Actions read and write, expiry), creating the secret, running `ALERT_EMAIL=… dispatcher/deploy.sh`, rotating the token (add a secret version, then run the script again so new instances read it), and reading logs.

- [ ] **Step 4: Run to verify they pass**

Run: `tests/run.sh -k dispatcher`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add dispatcher/ tests/test_dispatcher_deploy.py
git commit -m "Dispatcher: Google Cloud setup and the four alerts"
```

### Task 4: Retire GitHub's schedule; documentation

**Files:**
- Delete: `.github/workflows/schedule-probe.yml`
- Modify: `.github/workflows/update-data.yml` (remove the `schedule` block and its comment; header comment says the dispatcher starts it), `tests/test_workflow.py`, `CLAUDE.md`

- [ ] **Step 1: Change the tests:** in `tests/test_workflow.py`, `test_data_workflow_runs_on_schedule_or_by_hand_only` becomes `test_data_workflow_runs_by_hand_only` asserting `set(on) == {"workflow_dispatch"}` and the same inputs; `test_schedule_probe_only_prints` becomes `test_no_workflow_is_scheduled` asserting no file in `.github/workflows/` has a `schedule` trigger.

- [ ] **Step 2: Run to verify they fail**

Run: `tests/run.sh -k workflow`
Expected: the two changed tests fail.

- [ ] **Step 3: Make the changes.** CLAUDE.md: in the GitHub Actions note, Update data runs by hand or when the dispatcher starts it (GitHub's scheduler never started any workflow in this repo, not even a probe every 15 minutes); add a `dispatcher/` bullet after it: what `decide` does (complete release = all assets uploaded and 10 quiet minutes; runs since T; 2 failures or 5 runs gives up; cancelled re-dispatched), where it runs (Cloud Run function in `eternal-autumn-110420`/`us-west1`, Scheduler every 15 minutes from 00:00 to 12:45 UTC), the token and its expiry, the four alerts, and `dispatcher/README.md` for setup.

- [ ] **Step 4: Run the full suite**

Run: `tests/run.sh`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add -A .github/workflows tests/test_workflow.py CLAUDE.md
git commit -m "Workflows: no schedules; the dispatcher starts Update data"
```

### After the plan (the owner, not the implementer)

Create the token and the secret, run `ALERT_EMAIL=… dispatcher/deploy.sh`, try one tick with `gcloud scheduler jobs run`, check its log line, then merge and push. The order doesn't matter: GitHub's schedules never fired, so Task 4 removes nothing that was working.
