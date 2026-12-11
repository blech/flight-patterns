import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"
DATA = WORKFLOWS / "update-data.yml"
PAGE = WORKFLOWS / "deploy-page.yml"


def _load(path):
    import yaml
    wf = yaml.safe_load(path.read_text())
    return wf, wf.get("on", wf.get(True))  # YAML 1.1 reads a bare `on:` key as True


def _job(path):
    wf, _ = _load(path)
    (job,) = wf["jobs"].values()
    return job


def test_the_old_combined_workflow_is_gone():
    # its schedule never fired; a new file gets a new workflow, whose schedule GitHub registers afresh
    assert not (WORKFLOWS / "update.yml").exists()


def test_data_workflow_runs_on_schedule_or_by_hand_only():
    wf, on = _load(DATA)
    assert set(on) == {"schedule", "workflow_dispatch"}
    assert sorted(c["cron"] for c in on["schedule"]) == ["23 5 * * *", "47 11 * * *", "52 16 * * *"]  # off the hour
    assert set(on["workflow_dispatch"]["inputs"]) == {"days", "regions"}


def test_page_workflow_runs_on_pushes_to_main_touching_the_page():
    wf, on = _load(PAGE)
    assert set(on) == {"push", "workflow_dispatch"}
    assert on["push"]["branches"] == ["main"]
    assert "web/**" in on["push"]["paths"] and "scripts/deploy_web.py" in on["push"]["paths"]


def test_both_deploys_share_one_queue():
    # each deploy merges with the live file list it read at the start; two at once would drop the other's files
    for path in (DATA, PAGE):
        wf, _ = _load(path)
        assert wf["concurrency"] == {"group": "update-web", "cancel-in-progress": False}, path.name


def test_actions_are_pinned_to_commits():
    # setup-uv publishes no floating major tags (no "v10"), so a tag like @v10 fails at "Set up job"
    for path in (DATA, PAGE):
        uses = [s["uses"] for s in _job(path)["steps"] if "uses" in s]
        assert uses and all(re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", u) for u in uses), (path.name, uses)


def test_uv_cache_follows_the_script_headers():
    # dependencies are declared in each script's PEP 723 header; with no requirements file or lock,
    # setup-uv warns that its cache would never be refreshed
    for path in (DATA, PAGE):
        (uv,) = [s for s in _job(path)["steps"] if s.get("uses", "").startswith("astral-sh/setup-uv@")]
        assert uv["with"]["cache-dependency-glob"] == "scripts/*.py", path.name


def test_scripts_exist_and_settings_are_passed():
    expected = {DATA: "update_web.py --live --deploy prod", PAGE: "deploy_web.py --prod"}
    for path, command in expected.items():
        job = _job(path)
        runs = " ".join(s.get("run", "") for s in job["steps"])
        for script in re.findall(r"scripts/[\w.]+\.py", runs):
            assert (ROOT / script).exists(), script
        assert command in runs, path.name
        # the token and site ID live in the repo's "production" environment, which a job sees only if it
        # names it; the site ID isn't secret, so it's a variable there
        assert job["environment"] == "production"
        assert job["env"]["NETLIFY_AUTH_TOKEN"] == "${{ secrets.NETLIFY_AUTH_TOKEN }}"
        assert job["env"]["NETLIFY_SITE_ID"] == "${{ vars.NETLIFY_SITE_ID }}"
    assert _job(DATA)["timeout-minutes"] == 300


def test_schedule_probe_only_prints():
    # temporary: shows whether this repository runs any schedule at all; it needs no secrets and deploys nothing
    probe = WORKFLOWS / "schedule-probe.yml"
    if not probe.exists():
        return
    wf, on = _load(probe)
    assert set(on) == {"schedule"}
    job = _job(probe)
    assert "environment" not in job and "env" not in job
    assert all("uses" not in s for s in job["steps"])
