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


def test_data_workflow_runs_by_hand_only():
    # started by hand or by the dispatcher (dispatcher/), through the same workflow_dispatch
    wf, on = _load(DATA)
    assert set(on) == {"workflow_dispatch"}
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


def test_no_workflow_is_scheduled():
    # GitHub's scheduler never started any workflow here (not even a probe every 15 minutes); the
    # dispatcher starts Update data instead, so a schedule that came back to life would double the runs
    for path in WORKFLOWS.glob("*.yml"):
        _, on = _load(path)
        assert "schedule" not in on, path.name
