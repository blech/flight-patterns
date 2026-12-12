# Dispatcher

Starts the Update data workflow (`.github/workflows/update-data.yml`) when adsb.lol has released yesterday's
UTC day, because GitHub's own scheduler never started any workflow in this repository. A Cloud Run function in
the Google Cloud project `eternal-autumn-110420` (`us-west1`), called by Cloud Scheduler every 15 minutes from
00:00 to 12:45 UTC. Design: `docs/superpowers/specs/2026-12-11-dispatcher-design.md`.

Each call: is yesterday's prod release complete (every file uploaded, the newest quiet for 10 minutes)?
Staging is ignored: its copies have come out at a third of prod's size or less. Has an
Update data run started since? If not, start one. Two failed runs, or five runs of any kind, and it gives up
on that day (the next day's run looks back a week anyway).

## Setup

1. **GitHub token.** github.com > Settings > Developer settings > Fine-grained tokens > Generate new token.
   Resource owner `blech`; repository access: only `blech/flight-patterns`; permissions: Actions, read and
   write (Metadata, read, comes with it). Pick an expiry, and note it: when it lapses the dispatcher emails
   (see Alerts).
2. **Store it:**
   `gcloud --project=eternal-autumn-110420 secrets create flight-patterns-dispatch-token --replication-policy=automatic --data-file=-`,
   paste the token, then Ctrl-D.
3. **Deploy:** `ALERT_EMAIL=<your address> dispatcher/deploy.sh`. It enables the APIs, creates the two
   service accounts, deploys the function, creates the schedule, the tick metric, an email notification
   channel and the four alert policies. Run it again after changing anything in `dispatcher/`.
4. **Try it:** `gcloud --project=eternal-autumn-110420 scheduler jobs run flight-patterns-dispatch --location=us-west1`,
   then `gcloud --project=eternal-autumn-110420 functions logs read flight-patterns-dispatcher --gen2 --region=us-west1 --limit=5`.

## Rotating the token

Make a new token as above, then add it as a new version and redeploy so new instances read it:

    gcloud --project=eternal-autumn-110420 secrets versions add flight-patterns-dispatch-token --data-file=-
    ALERT_EMAIL=<your address> dispatcher/deploy.sh

## Alerts

All email the address given to `deploy.sh`, at most once an hour each:

- **error:** the dispatcher couldn't check or start a run (expired token, GitHub down, workflow renamed).
- **scheduled call failing:** Cloud Scheduler couldn't call the function.
- **no checks:** nothing logged for 13 hours (the schedule paused or deleted).
- **updates late:** yesterday not released by 12:00 UTC, two failed runs and the dispatcher gave up, or
  dispatches for two hours with no run starting.

## Logs

One JSON line a call, with `marker` `fp-dispatch-tick` (and `fp-dispatch-late` for the late warning):

    gcloud --project=eternal-autumn-110420 functions logs read flight-patterns-dispatcher --gen2 --region=us-west1 --limit=20
