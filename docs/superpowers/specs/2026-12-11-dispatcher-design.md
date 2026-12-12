# Dispatcher: start the update when adsb.lol releases a day

Status: for the owner's approval (2026-12-11).

## Why

The site's data comes from `.github/workflows/update-data.yml` (Update data), which runs
`update_web.py --live --deploy prod`. Its `schedule` trigger has never fired. Neither did the original combined
`update.yml`, not even after disabling and re-enabling it, and neither did `schedule-probe.yml`, a workflow that
only prints the time every 15 minutes: in two hours after it reached `main` it ran zero times. Pushes and manual
runs (`workflow_dispatch`) work every time. So GitHub's scheduler is not starting anything in this repository,
and nothing in our files explains it.

The fix is to start the same workflow from outside GitHub, through the API call a manual run uses. Doing that
from a small program also lets it start the run when the day is actually available: adsb.lol publishes a UTC
day around 03:00Z, sometimes nearer 05:00Z, so a fixed time is either early (nothing to do) or late (the site
waits). Checking every 15 minutes updates the site within about a quarter of an hour of each release.

## Goals

- Start Update data once per adsb.lol release, soon after it appears.
- No state to keep: every decision comes from GitHub (the release, the workflow's runs).
- Retry a failed run, a little, without looping.
- Cost nothing at this scale, on the Google Cloud project the owner already uses.
- When the dispatcher itself breaks (most likely an expired token), say so somewhere the owner will see.

## Non-goals

- Doing the update itself outside GitHub Actions. The runner, its memory limits and the deploy stay as they are.
- Deciding which days to export. `update_web.py --live` already plans that from the live site (lookback,
  partial days, regions); the dispatcher only decides *whether to start a run now*.
- Back-fills. They stay manual (`workflow_dispatch` inputs `days`, `regions`).
- Fixing GitHub's scheduler.

## Anti-goals

- Starting runs in a loop: a run that fails for good (say, an expired Netlify token) must not be restarted
  every 15 minutes all morning.
- Two update runs at once. (They would queue anyway, on the `update-web` concurrency group, but each would then
  redo the other's work.)
- A dispatcher that fails silently: no runs and no message looks the same as a quiet day.

## Approaches considered

1. **Google Cloud: Cloud Scheduler calls a Cloud Run function every 15 minutes** (chosen). The owner already has
   a Google Cloud project (`eternal-autumn-110420`, default region `us-west1`). Free at this volume: Cloud
   Scheduler gives 3 jobs free per billing account, Cloud Run functions have a large free allowance, Secret
   Manager's free tier covers ~3,000 secret reads a month. Reliable timing.
2. **Cloudflare Worker with a cron trigger.** Equally reliable and a little simpler, but the owner has no
   Cloudflare setup to build on.
3. **launchd on the owner's Mac** running `gh workflow run`. Least setup, but only while the Mac is awake.

The owner picked Google Cloud.

## Design

### The decision, every 15 minutes

Let D be yesterday in UTC (the day adsb.lol publishes next).

1. **Is D released?** Look up D's release in adsb.lol's GitHub repository through the API:
   `GET /repos/adsblol/globe_history_{Y}/releases/tags/v{D:%Y.%m.%d}-planes-readsb-prod-0`.
   Y is D's year; for days from 20 December, also try Y+1 (31 December is only in the next year's repo), the same
   rule as `scripts/releases.py`. Prod only. If none exists: stop ("waiting for D").
   **A release counts only once its files are all up** (builder check, my call): `published_at` comes a few
   minutes before the parts finish uploading (12-09: published 03:38:44Z, `.tar.ab` done 03:41:24Z), and a run
   started in between would stream a short archive, since `releases.release()` stops at the first missing part.
   So: every asset has `state: uploaded`, at least one asset exists, and the newest asset's `updated_at` is at
   least 10 minutes old; otherwise stop ("D still uploading"). T, below, is that newest `updated_at`. This costs at most one extra tick.
   **Staging is ignored** (amended 2026-12-12). The first version used staging when there was no prod; at
   00:03Z on 2026-12-12 staging copies of three days appeared at 0.3-1.1 GB beside ~3.6 GB prods, and the
   dispatcher started a run on the 1.1 GB copy of 12-11 (cancelled before it deployed). A prod that doesn't
   come trips the 12:00Z late warning. Separately, `scripts/releases.py` now refuses any release, prod or
   staging, under 60% of the median prod size of the week before (`scripts/release_sizes.py` shows the sizes).
2. **Has a run already started since it appeared?** List Update data's runs created at or after T:
   `GET /repos/blech/flight-patterns/actions/workflows/update-data.yml/runs?created=>=T`.
   Any run, however started (dispatcher, manual, a scheduler that comes back to life), counts.
   - Any run queued, waiting, in progress or successful: stop ("done" or "running").
   - Two or more with conclusion `failure` (or `timed_out`): stop ("giving up on D"). GitHub has already
     emailed the owner about each.
   - **Cancelled runs don't count as failures** (builder check, my call): `update-data.yml` and `deploy-page.yml`
     share the concurrency group `update-web`, and GitHub keeps one pending run per group, so a push to `main`
     can cancel a dispatched run that was waiting. They are dispatched again, but at most 5 runs of any kind
     are started after T (a cap against loops whatever the cause): at 5, stop ("giving up on D").
   - Otherwise: start one. If T is two hours old or more and no run has been seen since, the dispatch also
     logs a WARNING with the late marker (final review): GitHub accepting dispatches that never start a run
     would otherwise go round quietly all morning.
3. **Start a run:** `POST /repos/blech/flight-patterns/actions/workflows/update-data.yml/dispatches` with
   `{"ref": "main"}` and no inputs (the usual run).

Each tick logs one line: D, what it found, and what it did. Only yesterday is considered: an older day whose
run failed twice stays given up, and the next day's run picks it up anyway through `update_web.py`'s 7-day
lookback.

### Pieces

- **Code**, in the repo under `dispatcher/`: `main.py` (HTTP entry point for Cloud Run functions, Python, using
  `functions-framework`) and `requirements.txt`. The decision is a pure function of (today, release lookups,
  run list) so it can be tested without the network; HTTP is the standard library (`urllib`). It does not import
  `scripts/` (the function deploys only `dispatcher/`), so the tag rule is written again there; a test pins it
  against `releases.py`.
- **Tests:** `tests/test_dispatcher.py`, run by `tests/run.sh` with the rest.
- **The function:** Cloud Run function (2nd gen), private (no unauthenticated calls), in `us-west1`, with its
  own service account that may read one secret and nothing else.
- **The schedule:** a Cloud Scheduler job, `*/15 0-12 * * *` in UTC (00:00 to 12:45Z), calling the function with
  an OIDC token from a second service account that may invoke it. The window covers adsb.lol's usual 03:00–05:00Z,
  retries, and the 12:00Z late warning (owner's decision; checking all day was cheap but bought nothing). A
  release after 12:45Z is not dispatched for itself: the next tick looks at the next day, and that day's run
  picks D up through `update_web.py`'s 7-day lookback (the late warning will have fired at 12:00Z).
- **The token:** a GitHub fine-grained personal access token, resource owner `blech`, repository access limited
  to `blech/flight-patterns`, permission Actions: read and write (Metadata: read comes with it). Fine-grained
  tokens can read public repositories such as adsb.lol's. It lives in Secret Manager as
  `flight-patterns-dispatch-token` and reaches the function as an environment variable. It expires; the owner
  sets the expiry.
- **Setup:** `dispatcher/deploy.sh`, a short script of idempotent `gcloud` commands (enable the APIs, create
  the two service accounts and their roles, deploy the function, create or update the Scheduler job). The owner
  creates the token and stores it (`gcloud secrets create … --data-file=-`), then runs the script. Nothing is
  deployed from GitHub Actions.
- **Errors and alerts.** The owner will move on to other projects and stop watching the site, so every way
  the updates can stop must send an email, including ones the owner can't fix (owner's decision). Four Cloud
  Monitoring alert policies, each emailing the owner through one email notification channel, at most once
  an hour per policy:
  1. **The dispatcher's own errors:** an error it can't get past (401 or 403 from GitHub, any 5xx after one
     retry) is logged at ERROR and the function answers 500. Alert on ERROR entries from the function.
  2. **The scheduled call failing:** Cloud Scheduler can't reach or authenticate to the function, or gets a
     500. Alert on the job's failed attempts (Cloud Scheduler's own log entries, not the function's).
  3. **No checks at all:** the job is paused or deleted, or the function is never called. Every tick logs a
     line with a fixed marker; a log-based metric counts them, and the alert fires when it sees none for
     13 hours (the longest normal gap is 11¼ hours, 12:45Z to 00:00Z).
  4. **adsb.lol is late:** D still has no complete release at 12:00Z (about 9 hours after its usual time). The
     tick at or after 12:00Z that still finds none logs one WARNING line with a second fixed marker, at most
     once a day (only the first tick at or after 12:00Z writes it, i.e. 12:00–12:14Z); an alert on that
     marker emails the owner. A release that turns up later is still dispatched as usual.
  "Giving up on D" is also logged at WARNING with the same late-day marker, so it emails too, in addition to
  GitHub's own failure emails; only on the tick after the run that made it give up finished (that run's
  `updated_at` within the last 15 minutes), so it emails once rather than every tick until midnight (plan's
  refinement). Other states ("waiting", "uploading", "running", "done") are
  INFO and answer 200.

### Changes in the repository

- Delete `.github/workflows/schedule-probe.yml` (it has answered).
- Remove the `schedule` block from `update-data.yml`, keeping `workflow_dispatch`, so nothing depends on GitHub's
  scheduler and a scheduler that comes back can't add a second daily pattern. Update `tests/test_workflow.py`.
- CLAUDE.md: the GitHub Actions note says runs are started by the dispatcher; a new short note on `dispatcher/`
  (what it decides, where it runs, the token and its expiry, how to redeploy).
- `README.md` setup section, if it describes the schedule.

## Constraints

- GitHub API: authenticated, 5,000 requests an hour; the dispatcher makes at most about five a tick.
- `workflow_dispatch` returns 204 with no run id, so a run started this tick is only seen on the next tick's list.
  At 15 minutes apart that is not a race.
- Run timestamps and `published_at` are UTC ISO 8601; compare as datetimes.

## Left to the builder

- The function's and job's names, and the service accounts' names.
- Python version (3.12 or 3.13, whichever Cloud Run functions offers as current).
- The exact log wording.
- Whether `deploy.sh` also creates the alert policies and the notification channel, or prints the console
  steps for them (the owner's email address goes into the channel, not into the repository).
