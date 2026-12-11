#!/usr/bin/env bash
# Set up (or bring up to date) the dispatcher on Google Cloud: the function, its schedule and its alerts.
# Safe to run again: each resource is created if missing and updated if present.
#
#   ALERT_EMAIL=<your address> dispatcher/deploy.sh
#
# Needs: gcloud, signed in with rights on the project; the secret flight-patterns-dispatch-token
# (see dispatcher/README.md). The email address is only used to make the alerts' notification channel.
set -euo pipefail

PROJECT=eternal-autumn-110420
REGION=us-west1
FUNCTION=flight-patterns-dispatcher
JOB=flight-patterns-dispatch
SECRET=flight-patterns-dispatch-token
METRIC=fp_dispatch_ticks
RUNNER=fp-dispatcher            # service account the function runs as: reads the secret, nothing else
INVOKER=fp-dispatch-invoker     # service account Cloud Scheduler calls the function as
HERE="$(cd "$(dirname "$0")" && pwd)"

: "${ALERT_EMAIL:?set ALERT_EMAIL to the address the alerts should email}"
gc() { gcloud --project="$PROJECT" --quiet "$@"; }
sa() { echo "$1@$PROJECT.iam.gserviceaccount.com"; }

echo "== APIs"
gc services enable cloudfunctions.googleapis.com run.googleapis.com cloudbuild.googleapis.com \
  artifactregistry.googleapis.com cloudscheduler.googleapis.com secretmanager.googleapis.com \
  logging.googleapis.com monitoring.googleapis.com iam.googleapis.com

echo "== secret"
if ! gc secrets describe "$SECRET" >/dev/null 2>&1; then
  cat >&2 <<EOF
The secret $SECRET doesn't exist yet. Create the GitHub token (dispatcher/README.md), then:
  gcloud --project=$PROJECT secrets create $SECRET --replication-policy=automatic --data-file=-
paste the token, press Ctrl-D, and run this script again.
EOF
  exit 1
fi

echo "== service accounts"
for account in "$RUNNER" "$INVOKER"; do
  gc iam service-accounts describe "$(sa "$account")" >/dev/null 2>&1 ||
    gc iam service-accounts create "$account" --display-name="Flight Patterns dispatcher ($account)"
done
gc secrets add-iam-policy-binding "$SECRET" --member="serviceAccount:$(sa "$RUNNER")" \
  --role=roles/secretmanager.secretAccessor >/dev/null

echo "== function"
gc functions deploy "$FUNCTION" --gen2 --region="$REGION" --runtime=python313 --source="$HERE" \
  --entry-point=dispatch_update --trigger-http --no-allow-unauthenticated \
  --service-account="$(sa "$RUNNER")" \
  --set-secrets=GITHUB_TOKEN=flight-patterns-dispatch-token:latest \
  --memory=256Mi --timeout=120s --max-instances=1
URL="$(gc functions describe "$FUNCTION" --gen2 --region="$REGION" --format='value(serviceConfig.uri)')"
gc run services add-iam-policy-binding "$FUNCTION" --region="$REGION" \
  --member="serviceAccount:$(sa "$INVOKER")" --role=roles/run.invoker >/dev/null

echo "== schedule"
schedule=(--location="$REGION" --schedule="*/15 0-12 * * *" --time-zone=UTC --uri="$URL" --http-method=POST
          --oidc-service-account-email="$(sa "$INVOKER")" --oidc-token-audience="$URL")
if gc scheduler jobs describe "$JOB" --location="$REGION" >/dev/null 2>&1; then
  gc scheduler jobs update http "$JOB" "${schedule[@]}"
else
  gc scheduler jobs create http "$JOB" "${schedule[@]}"
fi

echo "== tick metric"
ticks="resource.type=\"cloud_run_revision\" AND resource.labels.service_name=\"$FUNCTION\" AND jsonPayload.marker=\"fp-dispatch-tick\""
if gc logging metrics describe "$METRIC" >/dev/null 2>&1; then
  gc logging metrics update "$METRIC" --log-filter="$ticks"
else
  gc logging metrics create "$METRIC" --description="Dispatcher checks (one per call)" --log-filter="$ticks"
fi

echo "== notification channel"
# the monitoring channel commands are only in gcloud's beta component, so this uses the REST API
api="https://monitoring.googleapis.com/v3/projects/$PROJECT/notificationChannels"
auth="Authorization: Bearer $(gcloud auth print-access-token)"
CHANNEL="$(curl -sfS -H "$auth" "$api" | python3 -c '
import json, sys
email = sys.argv[1]
for c in json.load(sys.stdin).get("notificationChannels", []):
    if c.get("type") == "email" and c.get("labels", {}).get("email_address") == email:
        print(c["name"]); break' "$ALERT_EMAIL")"
if [ -z "$CHANNEL" ]; then
  CHANNEL="$(python3 -c 'import json, sys; print(json.dumps({"type": "email",
      "displayName": "Flight Patterns dispatcher", "labels": {"email_address": sys.argv[1]}}))' "$ALERT_EMAIL" |
    curl -sfS -H "$auth" -H "Content-Type: application/json" -d @- "$api" |
    python3 -c 'import json, sys; print(json.load(sys.stdin)["name"])')"
fi

echo "== alerts"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
for file in "$HERE"/alerts/*.json; do
  sed "s|__CHANNEL__|$CHANNEL|" "$file" > "$tmp/policy.json"
  title="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["displayName"])' "$tmp/policy.json")"
  existing="$(gc monitoring policies list --filter="displayName=\"$title\"" --format='value(name)' | head -1)"
  if [ -n "$existing" ]; then
    gc monitoring policies update "$existing" --policy-from-file="$tmp/policy.json" >/dev/null
  else
    gc monitoring policies create --policy-from-file="$tmp/policy.json" >/dev/null
  fi
  echo "  $title"
done

cat <<EOF

Deployed: $URL
Try one check now:  gcloud --project=$PROJECT scheduler jobs run $JOB --location=$REGION
Then read its log:  gcloud --project=$PROJECT functions logs read $FUNCTION --gen2 --region=$REGION --limit=5
EOF
