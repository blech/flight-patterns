"""dispatcher/deploy.sh and the alert policies: the values the design pins, checked without Google Cloud."""
import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
D = ROOT / "dispatcher"
SCRIPT = D / "deploy.sh"
FUNCTION_LOGS = 'resource.type="cloud_run_revision" AND resource.labels.service_name="flight-patterns-dispatcher"'


def policy(name):
    return json.loads((D / "alerts" / f"{name}.json").read_text())


def test_script_is_valid_bash_and_executable():
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True)
    assert SCRIPT.stat().st_mode & 0o111


def test_script_pins_the_designed_values():
    s = SCRIPT.read_text()
    for value in ("--no-allow-unauthenticated", "--entry-point=dispatch_update",
                  "--set-secrets=GITHUB_TOKEN=flight-patterns-dispatch-token:latest",
                  '--schedule="*/15 0-12 * * *"', "--time-zone=UTC", "eternal-autumn-110420", "us-west1"):
        assert value in s, value


def test_script_holds_no_email_address():
    # the owner's address comes from ALERT_EMAIL when the script runs
    assert not re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", SCRIPT.read_text().replace("iam.gserviceaccount.com", ""))
    assert "ALERT_EMAIL" in SCRIPT.read_text()


def test_log_alerts_email_at_most_hourly():
    for name in ("errors", "scheduler", "late"):
        p = policy(name)
        assert p["alertStrategy"]["notificationRateLimit"]["period"] == "3600s", name
        assert p["notificationChannels"] == ["__CHANNEL__"], name
        (condition,) = p["conditions"]
        assert "conditionMatchedLog" in condition, name


def test_each_alert_watches_the_right_thing():
    errors = policy("errors")["conditions"][0]["conditionMatchedLog"]["filter"]
    assert FUNCTION_LOGS in errors and "severity>=ERROR" in errors
    scheduler = policy("scheduler")["conditions"][0]["conditionMatchedLog"]["filter"]
    assert 'resource.type="cloud_scheduler_job"' in scheduler and "severity>=ERROR" in scheduler
    assert 'resource.labels.job_id="flight-patterns-dispatch"' in scheduler
    late = policy("late")["conditions"][0]["conditionMatchedLog"]["filter"]
    assert FUNCTION_LOGS in late and 'jsonPayload.marker="fp-dispatch-late"' in late


def test_silence_alert_waits_out_the_night():
    p = policy("silent")
    (condition,) = p["conditions"]
    absent = condition["conditionAbsent"]
    assert 'metric.type="logging.googleapis.com/user/fp_dispatch_ticks"' in absent["filter"]
    assert absent["duration"] == "46800s"  # 13 hours: the longest normal gap is 12:45Z to 00:00Z
    # one series across revisions, so a redeploy doesn't look like silence
    (agg,) = absent["aggregations"]
    assert agg["crossSeriesReducer"] == "REDUCE_SUM" and not agg.get("groupByFields")
    assert p["notificationChannels"] == ["__CHANNEL__"]


def test_tick_metric_counts_the_tick_marker():
    s = SCRIPT.read_text()
    assert "fp_dispatch_ticks" in s and 'jsonPayload.marker=\\"fp-dispatch-tick\\"' in s


def test_only_the_function_is_uploaded():
    ignore = (D / ".gcloudignore").read_text().split()
    for name in ("deploy.sh", "alerts/", "README.md"):
        assert name in ignore
