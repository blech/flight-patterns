import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "update.yml"


def _load():
    import yaml
    wf = yaml.safe_load(WORKFLOW.read_text())
    return wf, wf.get("on", wf.get(True))  # YAML 1.1 reads a bare `on:` key as True


def test_workflow_triggers():
    wf, on = _load()
    assert on["push"]["branches"] == ["main"]
    assert "web/**" in on["push"]["paths"] and "scripts/deploy_web.py" in on["push"]["paths"]
    assert sorted(c["cron"] for c in on["schedule"]) == ["23 5 * * *", "47 11 * * *", "52 16 * * *"]  # off the hour, when GitHub drops scheduled runs under load
    assert set(on["workflow_dispatch"]["inputs"]) == {"days", "regions"}
    assert wf["concurrency"]["group"] == "update-web" and wf["concurrency"]["cancel-in-progress"] is False


def test_workflow_actions_are_pinned_to_commits():
    # setup-uv publishes no floating major tags (no "v10"), so a tag like @v10 fails at "Set up job"
    wf, _ = _load()
    (job,) = wf["jobs"].values()
    uses = [s["uses"] for s in job["steps"] if "uses" in s]
    assert uses and all(re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", u) for u in uses), uses


def test_workflow_uv_cache_follows_the_script_headers():
    # dependencies are declared in each script's PEP 723 header; with no requirements file or lock,
    # setup-uv warns that its cache would never be refreshed
    wf, _ = _load()
    (job,) = wf["jobs"].values()
    (uv,) = [s for s in job["steps"] if s.get("uses", "").startswith("astral-sh/setup-uv@")]
    assert uv["with"]["cache-dependency-glob"] == "scripts/*.py"


def test_workflow_scripts_exist_and_secrets_are_passed():
    wf, _ = _load()
    (job,) = wf["jobs"].values()
    assert job["timeout-minutes"] == 300
    runs = " ".join(s.get("run", "") for s in job["steps"])
    for script in re.findall(r"scripts/[\w.]+\.py", runs):
        assert (ROOT / script).exists(), script
    assert "update_web.py --live" in runs and "deploy_web.py --prod" in runs
    # the token and site ID live in the repo's "production" environment, which a job sees only if it names it;
    # the site ID isn't secret, so it's a variable there
    assert job["environment"] == "production"
    assert job["env"]["NETLIFY_AUTH_TOKEN"] == "${{ secrets.NETLIFY_AUTH_TOKEN }}"
    assert job["env"]["NETLIFY_SITE_ID"] == "${{ vars.NETLIFY_SITE_ID }}"
