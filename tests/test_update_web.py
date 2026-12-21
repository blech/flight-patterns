from datetime import date, timedelta


def days(a, b):
    a, b = date.fromisoformat(a), date.fromisoformat(b)
    return {a + timedelta(days=k) for k in range((b - a).days + 1)}


def full(ds):
    return [(d, False) for d in sorted(ds)]


def test_to_export_completes_days_and_starts_the_newest_partial():
    from update_web import to_export
    converted = days("2026-11-12", "2026-11-30")
    assert to_export(converted, days("2026-11-12", "2026-11-27"), set()) == \
        full(days("2026-11-28", "2026-11-29")) + [(date(2026, 11, 30), True)]


def test_to_export_completes_a_partial_day_once_the_next_utc_day_is_in():
    from update_web import to_export
    converted = days("2026-11-12", "2026-11-30")
    assert to_export(converted, days("2026-11-12", "2026-11-28"), {date(2026, 11, 29)}) == \
        [(date(2026, 11, 29), False), (date(2026, 11, 30), True)]


def test_to_export_leaves_a_partial_day_alone_until_the_next_utc_day():
    from update_web import to_export
    assert to_export(days("2026-11-12", "2026-11-30"), days("2026-11-12", "2026-11-29"), {date(2026, 11, 30)}) == []


def test_to_export_fills_gaps():
    from update_web import to_export
    converted = days("2026-11-12", "2026-11-16")
    done = {date(2026, 11, 12), date(2026, 11, 14), date(2026, 11, 16)}
    assert to_export(converted, done, set()) == full([date(2026, 11, 13), date(2026, 11, 15)])


def test_exported_days_reads_partial_from_meta(tmp_path):
    import json
    from update_web import exported_days
    for name, meta in [("2026-11-12-us", {"linked_to": "2026-11-13"}), ("2026-11-13-us", {"partial": True}), ("2026-11-13-europe", {})]:
        (tmp_path / name).mkdir()
        (tmp_path / name / "meta.json").write_text(json.dumps(meta))
    (tmp_path / "2026-11-14-us").mkdir()  # died part way: no meta.json
    assert exported_days(tmp_path, "us") == (
        {date(2026, 11, 12)}, {date(2026, 11, 13)}, {date(2026, 11, 12): date(2026, 11, 13)})


def test_dated_dirs_with_marker(tmp_path):
    from update_web import dated_dirs
    for name in ["2026-11-12-us", "2026-11-13-us", "2026-11-12-europe", "basemap-us"]:
        (tmp_path / name).mkdir()
    (tmp_path / "2026-11-12-us" / "meta.json").write_text("{}")
    assert dated_dirs(tmp_path, "us") == {date(2026, 11, 12), date(2026, 11, 13)}
    assert dated_dirs(tmp_path, "us", "meta.json") == {date(2026, 11, 12)}


def test_plan_live_nightly():
    # 12-08 went up partial yesterday; 12-09 is out now: complete 12-08, start 12-09
    from update_web import plan_live
    p = plan_live({"us": days("2026-11-12", "2026-12-08")}, {"us": {date(2026, 12, 8)}}, date(2026, 12, 9),
                  ["us"], None, 14, False)
    assert p == {"us": [(date(2026, 12, 8), False), (date(2026, 12, 9), True)]}


def test_plan_live_first_run_after_switching_to_partial_days():
    # everything published is complete, up to the day before the newest that can be complete
    from update_web import plan_live
    p = plan_live({"us": days("2026-11-12", "2026-12-07")}, {}, date(2026, 12, 9), ["us"], None, 14, False)
    assert p == {"us": [(date(2026, 12, 8), False), (date(2026, 12, 9), True)]}


def test_plan_live_leaves_a_partial_day_until_the_next_utc_day():
    from update_web import plan_live
    p = plan_live({"us": days("2026-11-12", "2026-12-09")}, {"us": {date(2026, 12, 9)}}, date(2026, 12, 9),
                  ["us"], None, 14, False)
    assert p == {"us": []}


def test_plan_live_skips_a_region_with_nothing_published():
    from update_web import plan_live
    assert plan_live({}, {}, date(2026, 12, 9), ["asia"], None, 14, False) == {"asia": []}


def test_plan_live_backfill_skips_complete_days_unless_forced():
    from update_web import plan_live
    pub = {"us": {date(2026, 11, 3)}}
    rng = (date(2026, 11, 1), date(2026, 11, 4))
    assert plan_live(pub, {}, date(2026, 12, 9), ["us"], rng, 14, False)["us"] == \
        full([date(2026, 11, 1), date(2026, 11, 2), date(2026, 11, 4)])
    assert len(plan_live(pub, {}, date(2026, 12, 9), ["us"], rng, 14, True)["us"]) == 4


def test_plan_live_backfill_completes_partial_days():
    from update_web import plan_live
    pub, part = {"us": {date(2026, 12, 7)}}, {"us": {date(2026, 12, 7)}}
    assert plan_live(pub, part, date(2026, 12, 9), ["us"], (date(2026, 12, 6), date(2026, 12, 7)), 14, False)["us"] == \
        full([date(2026, 12, 6), date(2026, 12, 7)])


def test_plan_live_backfill_makes_the_newest_day_partial():
    from update_web import plan_live
    rng = (date(2026, 12, 7), date(2026, 12, 10))
    assert plan_live({}, {}, date(2026, 12, 9), ["us"], rng, 14, False)["us"] == \
        full([date(2026, 12, 7), date(2026, 12, 8)]) + [(date(2026, 12, 9), True)]


def test_plan_live_retries_a_recent_day_that_failed():
    # 12-05 failed last night while 12-06 and 12-07 went up: the next run must still fill 12-05
    from update_web import plan_live
    pub = days("2026-11-12", "2026-12-07") - {date(2026, 12, 5)}
    assert plan_live({"us": pub}, {}, date(2026, 12, 8), ["us"], None, 14, False)["us"] == \
        [(date(2026, 12, 5), False), (date(2026, 12, 8), True)]


def test_plan_live_looks_back_no_further_than_the_first_published_day():
    from update_web import plan_live
    pub = {date(2026, 12, 6), date(2026, 12, 7)}  # a region published from 12-06 only
    assert plan_live({"us": pub}, {}, date(2026, 12, 8), ["us"], None, 14, False)["us"] == [(date(2026, 12, 8), True)]


def test_plan_live_caps_days():
    from update_web import plan_live
    p = plan_live({"us": {date(2026, 10, 1)}}, {}, date(2026, 12, 9), ["us"], None, 14, False)
    assert p["us"][0] == (date(2026, 10, 2), False) and len(p["us"]) == 14


def test_published_by_region():
    from update_web import published_by_region
    got = published_by_region(["2026-12-06-us", "2026-12-07-us", "2026-12-06-europe", "junk"])
    assert got == {"us": {date(2026, 12, 6), date(2026, 12, 7)}, "europe": {date(2026, 12, 6)}}


def test_deploy_sends_only_this_runs_exports():
    from update_web import deploy_cmd
    assert deploy_cmd("prod", ["2026-12-09-neasia", "basemap-neasia.json.gz"]) == \
        ["uv", "run", "scripts/deploy_web.py", "--prod", "--only", "2026-12-09-neasia", "--only", "basemap-neasia.json.gz"]
    assert deploy_cmd("draft", []) == ["uv", "run", "scripts/deploy_web.py", "--no-data"]
    # holding is written once per batch, and sent once
    assert deploy_cmd("prod", ["a-us", "holding", "b-us", "holding"]) == \
        ["uv", "run", "scripts/deploy_web.py", "--prod", "--only", "a-us", "--only", "holding", "--only", "b-us"]


def test_utc_days_east_and_west_of_greenwich():
    from update_web import utc_days
    d = date(2026, 12, 8)
    assert utc_days("us", d) == [d, date(2026, 12, 9)]
    assert utc_days("europe", d) == [d, date(2026, 12, 9)]
    assert utc_days("europe", date(2026, 7, 8)) == [date(2026, 7, 8), date(2026, 7, 9)]   # BST: 02:00 UTC
    assert utc_days("neasia", d) == [date(2026, 12, 7), d]                               # 03:00 JST = 18:00 UTC


def test_region_time_zones_match_the_views():
    from flightgeo import VIEWS
    from update_web import REGION_TZ, REGIONS
    assert all(REGION_TZ[r] == VIEWS[r]["tz"] for r in REGIONS)


def test_to_export_japan_reads_the_utc_day_before():
    # UTC files to 12-09: local 12-09 (18:00 UTC 12-08 to 18:00 UTC 12-09) is whole; 12-10 starts in 12-09: partial
    from update_web import to_export
    converted = days("2026-12-06", "2026-12-09")
    assert to_export(converted, set(), set(), "neasia") == \
        full(days("2026-12-07", "2026-12-09")) + [(date(2026, 12, 10), True)]
    assert to_export(converted, days("2026-12-07", "2026-12-09"), {date(2026, 12, 10)}, "neasia") == []


def test_plan_live_japan_backfill_and_nightly():
    from update_web import plan_live
    rng = (date(2026, 12, 7), date(2026, 12, 9))
    assert plan_live({}, {}, date(2026, 12, 9), ["neasia"], rng, 14, False)["neasia"] == \
        full(days("2026-12-07", "2026-12-09"))
    p = plan_live({"neasia": days("2026-12-07", "2026-12-09")}, {}, date(2026, 12, 10), ["neasia"], None, 14, False)
    assert p["neasia"] == [(date(2026, 12, 10), False), (date(2026, 12, 11), True)]


def test_link_day_is_the_next_utc_day_everywhere():
    from update_web import link_day
    for region in ("us", "europe", "neasia"):
        for d in (date(2026, 12, 8), date(2026, 7, 8)):
            assert link_day(region, d) == d + timedelta(days=1)


def to_next(ds):
    """Each day linked as far as it ever needs to be."""
    return {d: d + timedelta(days=1) for d in ds}


def test_plan_live_redoes_japan_once_its_links_can_be_final():
    from update_web import plan_live
    pub = days("2026-12-07", "2026-12-10")
    linked = {"neasia": to_next(days("2026-12-07", "2026-12-08")) | {date(2026, 12, 9): date(2026, 12, 9)}}
    p = plan_live({"neasia": pub}, {"neasia": {date(2026, 12, 10)}}, date(2026, 12, 10), ["neasia"], None, 14,
                  False, linked)
    assert p["neasia"] == [(date(2026, 12, 9), False), (date(2026, 12, 10), False), (date(2026, 12, 11), True)]


def test_plan_live_leaves_japan_until_its_links_can_be_final():
    from update_web import plan_live
    pub = days("2026-12-07", "2026-12-10")  # 12-09 whole, linked as far as the files went; 12-10 is not out yet
    linked = {"neasia": to_next(days("2026-12-07", "2026-12-08")) | {date(2026, 12, 9): date(2026, 12, 9)}}
    assert plan_live({"neasia": pub}, {"neasia": {date(2026, 12, 10)}}, date(2026, 12, 9), ["neasia"], None, 14,
                     False, linked) == {"neasia": []}


def test_plan_live_unlinked_days():
    from update_web import plan_live
    pub, part = {"us": days("2026-11-12", "2026-12-09")}, {"us": {date(2026, 12, 9)}}
    newest, old = date(2026, 12, 9), (date(2026, 11, 12), date(2026, 11, 14))
    whole = days("2026-11-12", "2026-12-08")

    def plan(rng, linked):
        return plan_live(pub, part, newest, ["us"], rng, 14, False, linked)["us"]
    assert plan(None, {}) == full(days("2026-12-02", "2026-12-08"))   # a normal run: the last week
    assert plan(old, {}) == full(days("2026-11-12", "2026-11-14"))    # a back-fill, with no --force
    assert plan(None, {"us": to_next(whole)}) == [] and plan(old, {"us": to_next(whole)}) == []
    # a back-fill cut short carries on with the rest
    assert plan(old, {"us": to_next([date(2026, 11, 12)])}) == full(days("2026-11-13", "2026-11-14"))


def test_to_export_leaves_unmarked_days_alone():
    # a laptop's older exports have no linked_to: the next run must not redo every one of them
    from update_web import to_export
    assert to_export(days("2026-11-12", "2026-11-30"), days("2026-11-12", "2026-11-29"), {date(2026, 11, 30)},
                     "us", {}) == []


def test_to_export_redoes_japan_once_its_links_can_be_final():
    from update_web import to_export
    done, linked = days("2026-12-07", "2026-12-09"), {date(2026, 12, 9): date(2026, 12, 9)}
    assert to_export(days("2026-12-06", "2026-12-09"), done, {date(2026, 12, 10)}, "neasia", linked) == []
    assert to_export(days("2026-12-06", "2026-12-10"), done, {date(2026, 12, 10)}, "neasia", linked) == \
        [(date(2026, 12, 9), False), (date(2026, 12, 10), False), (date(2026, 12, 11), True)]


def test_joint_batches_nightly():
    from update_web import joint_batches
    n = date(2026, 12, 10)
    plan = {"us": [(date(2026, 12, 9), False), (n, True)],
            "neasia": [(date(2026, 12, 9), False), (n, False), (date(2026, 12, 11), True)]}
    assert joint_batches(plan, 4, n) == [(plan, sorted(days("2026-12-07", "2026-12-10")))]


def test_joint_batches_cap_and_split():
    from update_web import joint_batches
    ten = full(days("2026-11-20", "2026-11-29"))
    out = joint_batches({"us": ten, "europe": ten[:4] + [(date(2026, 12, 5), False)]}, 4, date(2026, 12, 10))
    assert [(sorted(t), len(t["us"]) if "us" in t else 0, s[0], s[-1]) for t, s in out] == [
        (["europe", "us"], 4, date(2026, 11, 19), date(2026, 11, 24)),
        (["us"], 4, date(2026, 11, 23), date(2026, 11, 28)),
        (["us"], 2, date(2026, 11, 27), date(2026, 11, 30)),
        (["europe"], 0, date(2026, 12, 4), date(2026, 12, 6)),
    ]
    assert joint_batches({"us": []}, 4, date(2026, 12, 10)) == []


def test_prune_keeps_what_the_next_batch_needs():
    from update_web import prune
    a, b = date(2026, 11, 25), date(2026, 11, 26)
    assert prune({(b, "us"), (a, "us"), (a, "europe")}, [b]) == [(a, "europe"), (a, "us")]
    assert prune({(b, "us")}, []) == [(b, "us")]


REGIONS = ("us", "europe", "neasia")
D7, D8, D9, D10 = (date(2026, 12, k) for k in (7, 8, 9, 10))
SPAN = [D7, D8, D9, D10]


def _opts(**kw):
    import types
    return types.SimpleNamespace(**(dict(dry_run=False, batch=None, no_fetch=False, days=None, max_days=14,
                                         force=False) | kw))


def _folders(root, pairs):
    for d, region in pairs:
        (root / "parquet" / f"{d}-{region}").mkdir(parents=True, exist_ok=True)


def _runner(monkeypatch, root, fails=lambda cmd: False):
    """A stand-in for running the scripts in root: records each command, and makes the folders a stream would."""
    import re
    import update_web
    cmds = []

    def run(cmd, dry):
        cmds.append(cmd)
        if fails(cmd):
            return False
        if "--stream" in cmd:
            (d,) = re.findall(r"^\d{4}-\d\d-\d\d$", " ".join(cmd[cmd.index("--stream") + 1:][:1]))
            _folders(root, [(d, cmd[i + 1]) for i, a in enumerate(cmd) if a == "--region"])
        return True
    monkeypatch.setattr(update_web, "run", run)
    monkeypatch.setattr(update_web, "ROOT", root)
    if not hasattr(update_web.fetch_history, "stub"):  # never the live site from a test
        stub = lambda region, name: None  # noqa: E731
        stub.stub = True
        monkeypatch.setattr(update_web, "fetch_history", stub)
    return cmds


def _script(cmd):
    return cmd[2].split("/")[-1]


def _of(cmds, script):
    return [c for c in cmds if _script(c) == script]


def _after(cmd, flag):
    return cmd[cmd.index(flag) + 1] if flag in cmd else None


def _parquet(cmd):
    """The positional Parquet folders of an export (not --before's)."""
    return [a for i, a in enumerate(cmd) if a.startswith("parquet/") and cmd[i - 1] != "--before"]


NIGHTLY = {"us": [(D9, False), (D10, True)], "europe": [(D9, False), (D10, True)],
           "neasia": [(D9, False), (D10, False), (date(2026, 12, 11), True)]}


def _batch(monkeypatch, root, todo=NIGHTLY, missing=(), fails=lambda cmd: False, opts_kw=None, **kw):
    import update_web
    _folders(root, [(d, r) for d in SPAN for r in REGIONS if (d, r) not in missing])
    cmds, failed = _runner(monkeypatch, root, fails), []
    return update_web.run_batch(todo, SPAN, _opts(**(opts_kw or {})), failed, **kw), cmds, failed


def test_run_batch_order(monkeypatch, tmp_path):
    exported, cmds, failed = _batch(monkeypatch, tmp_path)
    # a whole US and Europe day each gets holding_web.py after its export
    assert [_script(c) for c in cmds] == ["flights.py"] * 3 + ["link_flights.py"] + \
        ["export_web.py", "holding_web.py", "export_web.py"] * 2 + ["export_web.py"] * 3
    tables = [f"analysis/flights-{r}-2026-12-07-to-2026-12-10.parquet" for r in REGIONS]
    assert [_after(c, "-o") for c in _of(cmds, "flights.py")] == tables
    (link,) = _of(cmds, "link_flights.py")
    links = "analysis/links-2026-12-07-to-2026-12-10.parquet"
    assert [a for a in link if a in tables] == tables and _after(link, "-o") == links
    for c in _of(cmds, "export_web.py"):
        assert _after(c, "--links") == links and _after(c, "--linked-to") == "2026-12-10"
        assert _after(c, "--flights") == f"analysis/flights-{_after(c, '--view')}-2026-12-07-to-2026-12-10.parquet"
    assert failed == [] and exported == ["2026-12-09-us", "2026-12-10-us", "2026-12-09-europe", "2026-12-10-europe",
                                         "2026-12-09-neasia", "2026-12-10-neasia", "2026-12-11-neasia", "holding"]


def test_run_batch_reads_each_days_folders(monkeypatch, tmp_path):
    _, cmds, _ = _batch(monkeypatch, tmp_path)
    got = {_after(c, "-o"): (_parquet(c), _after(c, "--before"), "--partial" in c) for c in _of(cmds, "export_web.py")}
    assert got["web/data/2026-12-09-us"] == (["parquet/2026-12-09-us", "parquet/2026-12-10-us"],
                                             "parquet/2026-12-08-us", False)
    assert got["web/data/2026-12-10-us"] == (["parquet/2026-12-10-us"], "parquet/2026-12-09-us", True)
    assert got["web/data/2026-12-09-neasia"] == (["parquet/2026-12-08-neasia", "parquet/2026-12-09-neasia"],
                                                 "parquet/2026-12-07-neasia", False)
    assert got["web/data/2026-12-11-neasia"] == (["parquet/2026-12-10-neasia"], "parquet/2026-12-09-neasia", True)


def test_run_batch_reads_one_day_at_a_time_when_asked(monkeypatch, tmp_path):
    # a US day held in memory by flights.py peaks near 10 GB; three at once overflow GitHub's 16 GB runner
    _, cmds, _ = _batch(monkeypatch, tmp_path, extra=("--no-basemap",), flights_extra=("-j", "1"))
    assert all(c[-2:] == ["-j", "1"] for c in _of(cmds, "flights.py"))
    assert all("--no-basemap" in c and "-j" not in c for c in _of(cmds, "export_web.py"))


def test_run_batch_one_failed_table(monkeypatch, tmp_path):
    exported, cmds, failed = _batch(monkeypatch, tmp_path,
                                    fails=lambda c: _script(c) == "flights.py" and "europe" in " ".join(c))
    assert failed == ["2026-12-09-europe (flights)", "2026-12-10-europe (flights)"]
    exports = _of(cmds, "export_web.py")
    assert {_after(c, "--view") for c in exports} == {"us", "neasia"} and len(exported) == 6 and exported[-1] == "holding"
    assert all("--links" in c and "--linked-to" not in c for c in exports)


def test_run_batch_failed_table_of_a_region_not_exported(monkeypatch, tmp_path):
    exported, cmds, failed = _batch(monkeypatch, tmp_path, {"us": [(D9, False)]},
                                    fails=lambda c: _script(c) == "flights.py" and "europe" in " ".join(c))
    assert exported == ["2026-12-09-us", "holding"] and len(failed) == 1 and "europe" in failed[0]


def test_run_batch_failed_link(monkeypatch, tmp_path):
    exported, cmds, failed = _batch(monkeypatch, tmp_path, fails=lambda c: _script(c) == "link_flights.py")
    assert len(exported) == 8 and len(failed) == 1 and "links" in failed[0]
    assert not any("--links" in c or "--linked-to" in c for c in _of(cmds, "export_web.py"))


def test_run_batch_linked_to_needs_every_folder(monkeypatch, tmp_path):
    _, cmds, failed = _batch(monkeypatch, tmp_path, {"us": [(D9, False)]}, missing=[(D8, "neasia")])
    (c,) = _of(cmds, "export_web.py")
    assert "--links" in c and "--linked-to" not in c and failed == []


def test_run_batch_skips_a_day_without_its_own_folders(monkeypatch, tmp_path):
    exported, _, failed = _batch(monkeypatch, tmp_path, missing=[(D10, "us")])
    assert failed == ["2026-12-09-us (no data)", "2026-12-10-us (no data)"] and len(exported) == 6


def test_run_batch_region_filter(monkeypatch, tmp_path):
    exported, cmds, _ = _batch(monkeypatch, tmp_path, {"us": [(D9, False)]})
    assert len(_of(cmds, "flights.py")) == 3 and exported == ["2026-12-09-us", "holding"]


def test_run_batch_returns_what_it_wrote(monkeypatch, tmp_path):
    exported, _, failed = _batch(monkeypatch, tmp_path, {"us": [(D9, False), (D10, True)]},
                                 fails=lambda c: "web/data/2026-12-10-us" in c)
    assert exported == ["2026-12-09-us", "holding"] and failed == ["2026-12-10-us"]


def test_stream_batch_only_missing_regions(monkeypatch, tmp_path):
    from update_web import stream_batch
    _folders(tmp_path, [(D7, r) for r in REGIONS] + [(D8, "us")])
    cmds, failed = _runner(monkeypatch, tmp_path), []
    wrote = stream_batch([D7, D8, D9], _opts(), failed)
    regions = {_after(c, "--stream"): [c[i + 1] for i, a in enumerate(c) if a == "--region"] for c in cmds}
    assert regions == {"2026-12-08": ["europe", "neasia"], "2026-12-09": list(REGIONS)} and failed == []
    assert wrote == {(D8, "europe"), (D8, "neasia")} | {(D9, r) for r in REGIONS}


def test_stream_batch_carries_on_after_a_failed_day(monkeypatch, tmp_path):
    from update_web import stream_batch
    failed = []
    _runner(monkeypatch, tmp_path, lambda c: "2026-12-08" in c)
    assert {d for d, _ in stream_batch([D8, D9], _opts(), failed)} == {D9} and failed == ["2026-12-08 (fetch)"]


def _live(monkeypatch, root, newest, doc, **kw):
    import livesite
    import releases
    import update_web
    cmds, failed = _runner(monkeypatch, root), []
    monkeypatch.setattr(livesite, "live_doc", lambda: doc)
    monkeypatch.setattr(livesite, "holding_days", lambda region: kw.pop("holding", {}).get(region, set()))
    monkeypatch.setattr(releases, "newest_published", lambda today: newest)
    regions = kw.pop("regions", list(REGIONS))
    return update_web.live_run(_opts(**kw), regions, failed), cmds, failed


def test_live_run_keeps_folders_that_were_there(monkeypatch, tmp_path):
    there = {(date(2026, 11, 20), "us"), (date(2026, 11, 23), "europe")}
    _folders(tmp_path, there)
    doc = {"datasets": [], "partial": set(), "linked": {}}
    exported, cmds, failed = _live(monkeypatch, tmp_path, D10, doc, days="2026-11-21..2026-11-26")
    assert len([e for e in exported if e != "holding"]) == 18 and "holding" in exported and failed == []
    assert {p.name for p in (tmp_path / "parquet").iterdir()} == {f"{d}-{r}" for d, r in there}
    streamed = [_after(c, "--stream") for c in _of(cmds, "traces_to_parquet.py")]
    assert len(streamed) == len(set(streamed)) == 9   # 11-19 to 11-27: the second batch reuses the first's last days


def test_live_run_nightly(monkeypatch, tmp_path):
    names = [f"{d}-{r}" for r in REGIONS for d in sorted(days("2026-12-06", "2026-12-09"))] + ["2026-12-10-neasia"]
    linked = {n: str(date.fromisoformat(n[:10]) + timedelta(days=1)) for n in names} | {"2026-12-09-neasia": "2026-12-09"}
    doc = {"datasets": names, "partial": {"2026-12-09-us", "2026-12-09-europe", "2026-12-10-neasia"}, "linked": linked}
    exported, cmds, _ = _live(monkeypatch, tmp_path, D10, doc)
    assert exported == ["2026-12-09-us", "2026-12-10-us", "2026-12-09-europe", "2026-12-10-europe",
                        "2026-12-09-neasia", "2026-12-10-neasia", "2026-12-11-neasia", "holding"]
    assert [_after(c, "--stream") for c in _of(cmds, "traces_to_parquet.py")] == [str(d) for d in SPAN]
    assert list((tmp_path / "parquet").iterdir()) == []


def test_live_run_streams_every_region_for_one(monkeypatch, tmp_path):
    doc = {"datasets": [], "partial": set(), "linked": {}}
    exported, cmds, _ = _live(monkeypatch, tmp_path, D10, doc, days="2026-12-08..2026-12-08", regions=["us"])
    assert exported == ["2026-12-08-us", "holding"]
    assert all([c[i + 1] for i, a in enumerate(c) if a == "--region"] == list(REGIONS)
               for c in _of(cmds, "traces_to_parquet.py"))


def test_laptop_run_links_regions_and_deletes_nothing(monkeypatch, tmp_path):
    import update_web
    _folders(tmp_path, [(d, r) for d in SPAN for r in REGIONS])
    cmds, failed = _runner(monkeypatch, tmp_path), []
    exported = update_web.laptop_run(_opts(), ["us"], failed)
    fetch = cmds[0]
    assert "--stream-new" in fetch and [fetch[i + 1] for i, a in enumerate(fetch) if a == "--region"] == list(REGIONS)
    assert exported == ["2026-12-07-us", "2026-12-08-us", "2026-12-09-us", "2026-12-10-us", "holding"] and failed == []
    assert len(_of(cmds, "link_flights.py")) == 1 and len(list((tmp_path / "parquet").iterdir())) == 12


def test_flights_table_is_reused_only_if_newer_than_its_parquet(monkeypatch, tmp_path):
    # a day that was missing in the middle of the span, then filled in, leaves the table's name the same
    import os
    import update_web
    _folders(tmp_path, [(D7, "us"), (D8, "us")])
    cmds, folders = _runner(monkeypatch, tmp_path), [tmp_path / "parquet" / f"{d}-us" for d in (D7, D8)]
    table = tmp_path / "analysis" / "flights-us-2026-12-07-to-2026-12-08.parquet"
    table.parent.mkdir()
    table.write_text("")
    for p in folders:
        os.utime(p, (1000, 1000))
    assert update_web.flights_table("us", folders, _opts(), ()) == table and cmds == []
    os.utime(table, (500, 500))
    assert update_web.flights_table("us", folders, _opts(), ()) == table and len(cmds) == 1


def test_run_batch_runs_holding_for_whole_days_only(monkeypatch, tmp_path):
    exported, cmds, failed = _batch(monkeypatch, tmp_path)
    holding = _of(cmds, "holding_web.py")
    assert [(_after(c, "--region"), _after(c, "--day")) for c in holding] == [("us", "2026-12-09"),
                                                                              ("europe", "2026-12-09")]
    us = holding[0]
    assert _after(us, "--flights") == "analysis/flights-us-2026-12-07-to-2026-12-10.parquet"
    assert us[us.index("--parquet") + 1:us.index("--parquet") + 3] == ["parquet/2026-12-09-us", "parquet/2026-12-10-us"]
    assert exported[-1] == "holding" and exported.count("holding") == 1 and failed == []


def test_run_batch_reports_a_failed_holding_day(monkeypatch, tmp_path):
    exported, _, failed = _batch(monkeypatch, tmp_path, {"us": [(D9, False)]},
                                 fails=lambda c: "holding_web.py" in " ".join(c))
    assert exported == ["2026-12-09-us"] and failed == ["2026-12-09-us (holding)"]


def test_holding_regions_match():
    import holding_web
    import update_web
    assert update_web.HOLDING_REGIONS == holding_web.HOLDING_REGIONS


def test_plan_live_redoes_whole_days_missing_from_holding():
    # a day whose export went up but whose holding_web.py failed is exported again, so holding gets another go
    from update_web import plan_live
    pub = {r: days("2026-11-12", "2026-12-09") for r in ("us", "neasia")}
    whole = days("2026-11-12", "2026-12-08")
    linked = {r: to_next(whole) for r in ("us", "neasia")}

    def plan(holding):
        return plan_live(pub, {}, date(2026, 12, 9), ["us", "neasia"], None, 14, False, linked, holding)
    japan = [(date(2026, 12, 10), True)]   # its newest partial day, as ever: Japan has no holding
    assert plan({"us": set(whole) - {date(2026, 12, 5)}}) == {"us": [(date(2026, 12, 5), False)], "neasia": japan}
    # a region with no holding published yet is left to a back-fill; regions without holding aren't affected
    assert plan({"us": set(), "neasia": {date(2026, 12, 1)}}) == {"us": [], "neasia": japan}


def test_laptop_days_range_skips_finished_days_unless_forced():
    from update_web import laptop_days
    converted = days("2026-12-01", "2026-12-10")
    complete = days("2026-12-01", "2026-12-08")
    linked = {d: d + timedelta(days=1) for d in complete}  # final links
    linked[date(2026, 12, 8)] = date(2026, 12, 8)          # not final yet
    rng = (date(2026, 12, 6), date(2026, 12, 10))
    assert laptop_days(converted, complete, set(), "us", linked, rng, False) == \
        [(date(2026, 12, 8), False), (date(2026, 12, 9), False), (date(2026, 12, 10), True)]
    assert laptop_days(converted, complete, set(), "us", linked, rng, True) == \
        [(date(2026, 12, d), False) for d in (6, 7, 8, 9)] + [(date(2026, 12, 10), True)]


def test_laptop_run_with_days_redoes_them(monkeypatch, tmp_path):
    import json
    import update_web
    _folders(tmp_path, [(d, r) for d in SPAN for r in REGIONS])
    for d in SPAN[:3]:
        out = tmp_path / "web" / "data" / f"{d}-us"
        out.mkdir(parents=True)
        (out / "meta.json").write_text(json.dumps({"linked_to": str(d + timedelta(days=1))}))
    cmds, failed = _runner(monkeypatch, tmp_path), []
    rng = f"{SPAN[0]}..{SPAN[1]}"
    assert update_web.laptop_run(_opts(no_fetch=True, days=rng), ["us"], failed) == []
    assert update_web.laptop_run(_opts(no_fetch=True, days=rng, force=True), ["us"], failed) == \
        [f"{SPAN[0]}-us", f"{SPAN[1]}-us", "holding"]


def test_flights_table_rebuilt_once_a_run_when_asked(monkeypatch, tmp_path):
    import update_web
    _folders(tmp_path, [(D7, "us"), (D8, "us")])
    cmds, folders = _runner(monkeypatch, tmp_path), [tmp_path / "parquet" / f"{d}-us" for d in (D7, D8)]
    table = tmp_path / "analysis" / "flights-us-2026-12-07-to-2026-12-08.parquet"
    table.parent.mkdir()
    table.write_text("")  # newer than its Parquet, so it would be reused
    opts = _opts(rebuild=True)
    assert update_web.flights_table("us", folders, opts, ()) == table and len(cmds) == 1
    assert update_web.flights_table("us", folders, opts, ()) == table and len(cmds) == 1  # once a run


def _history(root, region, days):
    import history
    for d in days:
        p = root / "web" / "data" / history.file_name(region, d)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"")


def test_run_batch_judges_by_the_history_before_it(monkeypatch, tmp_path):
    import update_web
    # the 14 days before the first day exported, D9: 25 Nov to 8 Dec (23 Nov is too early)
    _history(tmp_path, "us", [D9 - timedelta(days=k) for k in (3, 4, 14, 16)])
    (tmp_path / "analysis").mkdir()
    (tmp_path / "analysis" / "flights-us-2026-11-20-to-2026-12-06.parquet").write_text("")  # no longer read
    monkeypatch.setattr(update_web, "fetch_history", lambda region, name: None)
    _folders(tmp_path, [(d, r) for d in SPAN for r in REGIONS])
    cmds, failed = _runner(monkeypatch, tmp_path), []
    update_web.run_batch(NIGHTLY, SPAN, _opts(diversions=True), failed)
    assert [_script(c) for c in cmds if _script(c) != "holding_web.py"] == \
        ["flights.py"] * 3 + ["link_flights.py"] + ["diversions.py"] * 3 + ["export_web.py"] * 7
    assert len(_of(cmds, "holding_web.py")) == 2   # the whole US and Europe days
    files = ["web/data/history-us-2026-11-25.csv.gz", "web/data/history-us-2026-12-05.csv.gz",
             "web/data/history-us-2026-12-06.csv.gz"]
    us_flights = next(c for c in _of(cmds, "flights.py") if "us" in _after(c, "-o"))
    # operators by the nearest days, any side: here all four, 23 Nov too
    assert us_flights[us_flights.index("--history-files") + 1:][:4] == ["web/data/history-us-2026-11-23.csv.gz", *files]
    div = {_after(c, "-o"): c for c in _of(cmds, "diversions.py")}
    us = div["analysis/diversions-us-2026-12-09-to-2026-12-10.csv"]
    assert [a for a in us if a.endswith(".parquet")] == ["analysis/flights-us-2026-12-07-to-2026-12-10.parquet"]
    assert us[us.index("--history-files") + 1:][:3] == files and _after(us, "--days") == "2026-12-09..2026-12-10"
    assert "--history-files" not in div["analysis/diversions-europe-2026-12-09-to-2026-12-10.csv"]  # none to give
    for c in _of(cmds, "export_web.py"):
        assert _after(c, "--diversions") == f"analysis/diversions-{_after(c, '--view')}-" + \
            ("2026-12-09-to-2026-12-11" if _after(c, "--view") == "neasia" else "2026-12-09-to-2026-12-10") + ".csv"


def test_history_missing_here_is_fetched_from_the_site_and_a_short_one_is_noted(monkeypatch, tmp_path, capsys):
    import history
    import update_web
    monkeypatch.setattr(update_web, "ROOT", tmp_path)
    _history(tmp_path, "us", [D7 - timedelta(days=1)])
    asked = []

    def fetch(region, name):
        asked.append(name)
        return b"x" if name == history.file_name("us", D7 - timedelta(days=2)) else None
    monkeypatch.setattr(update_web, "fetch_history", fetch)
    got = update_web.history_window("us", D7, _opts())
    assert len(asked) == 13 and got == ["web/data/history-us-2026-12-05.csv.gz", "web/data/history-us-2026-12-06.csv.gz"]
    assert (tmp_path / "web" / "data" / "history-us-2026-12-05.csv.gz").read_bytes() == b"x"
    assert "2 of 14 days" in capsys.readouterr().err
    assert update_web.history_window("us", D7, _opts(dry_run=True)) == got and len(asked) == 13  # no fetching


def test_run_batch_sends_the_history_its_whole_days_wrote(monkeypatch, tmp_path):
    import update_web
    monkeypatch.setattr(update_web, "fetch_history", lambda region, name: None)
    _history(tmp_path, "us", [D9, D10])  # as export_web.py writes for a whole day (the stand-in doesn't)
    exported, _, _ = _batch(monkeypatch, tmp_path)
    assert "history-us-2026-12-09.csv.gz" in exported and "history-us-2026-12-10.csv.gz" not in exported  # partial


def test_run_batch_exports_without_diversions_if_they_fail(monkeypatch, tmp_path):
    exported, cmds, failed = _batch(monkeypatch, tmp_path, fails=lambda c: _script(c) == "diversions.py",
                                    opts_kw=dict(diversions=True))
    assert len(exported) == 8 and exported[-1] == "holding"
    assert all("--diversions" not in c for c in _of(cmds, "export_web.py"))
    assert failed == ["diversions us", "diversions europe", "diversions neasia"]


def test_operators_are_scored_by_the_nearest_days_and_diversions_by_those_before(monkeypatch, tmp_path):
    _history(tmp_path, "us", [D9 - timedelta(days=1), D9 + timedelta(days=3)])  # a back-fill: days after exist
    _, cmds, _ = _batch(monkeypatch, tmp_path, opts_kw=dict(diversions=True))
    fl = next(c for c in _of(cmds, "flights.py") if "us" in _after(c, "-o"))
    dv = next(c for c in _of(cmds, "diversions.py") if "us" in _after(c, "-o"))
    assert fl[fl.index("--history-files") + 1:][:2] == ["web/data/history-us-2026-12-08.csv.gz",
                                                        "web/data/history-us-2026-12-12.csv.gz"]
    assert dv[dv.index("--history-files") + 1] == "web/data/history-us-2026-12-08.csv.gz"
    assert "web/data/history-us-2026-12-12.csv.gz" not in dv
