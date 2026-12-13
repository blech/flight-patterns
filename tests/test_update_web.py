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


def test_batches_add_a_day_either_side_and_cap_the_run():
    from update_web import batches
    converted = days("2026-11-12", "2026-11-30")
    out = batches(full(days("2026-11-20", "2026-11-29")), converted, 7)
    assert [(r[0][0], r[-1][0], s[0], s[-1]) for r, s in out] == [
        (date(2026, 11, 20), date(2026, 11, 26), date(2026, 11, 19), date(2026, 11, 27)),
        (date(2026, 11, 27), date(2026, 11, 29), date(2026, 11, 26), date(2026, 11, 30)),
    ]


def test_batches_split_at_gaps_and_skip_missing_neighbours():
    from update_web import batches
    converted = days("2026-11-12", "2026-11-14") | days("2026-11-20", "2026-11-21")
    out = batches(full([date(2026, 11, 12), date(2026, 11, 13)]) + [(date(2026, 11, 20), True)], converted, 7)
    assert out == [
        (full([date(2026, 11, 12), date(2026, 11, 13)]), sorted(days("2026-11-12", "2026-11-14"))),
        ([(date(2026, 11, 20), True)], sorted(days("2026-11-20", "2026-11-21"))),
    ]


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


def test_prune_keeps_what_the_next_batch_needs_and_what_was_already_there():
    from update_web import prune
    span = sorted(days("2026-11-19", "2026-11-27"))
    nxt = sorted(days("2026-11-26", "2026-11-30"))
    assert prune(span, nxt, {date(2026, 11, 19)}) == sorted(days("2026-11-20", "2026-11-25"))
    assert prune(nxt, [], set()) == nxt


def test_published_by_region():
    from update_web import published_by_region
    got = published_by_region(["2026-12-06-us", "2026-12-07-us", "2026-12-06-europe", "junk"])
    assert got == {"us": {date(2026, 12, 6), date(2026, 12, 7)}, "europe": {date(2026, 12, 6)}}


def _cmds(monkeypatch, run_days=((date(2026, 12, 7), False),), **kw):
    import types
    import update_web
    cmds = []
    monkeypatch.setattr(update_web, "run", lambda cmd, dry: cmds.append(cmd) or True)
    opts = types.SimpleNamespace(dry_run=True)
    span = sorted(days("2026-12-06", "2026-12-08"))
    update_web.export_batch("us", list(run_days), span, opts, [], **kw)
    return cmds


def _flights_cmds(monkeypatch, **kw):
    return [c for c in _cmds(monkeypatch, **kw) if "scripts/flights.py" in c]


def test_export_batch_partial_day_reads_one_folder(monkeypatch):
    cmds = [c for c in _cmds(monkeypatch, [(date(2026, 12, 7), False), (date(2026, 12, 8), True)])
            if "scripts/export_web.py" in c]
    whole, part = cmds
    assert [a for a in whole if a.startswith("parquet/")] == ["parquet/2026-12-07-us", "parquet/2026-12-08-us"]
    assert "--partial" not in whole
    assert [a for a in part if a.startswith("parquet/")] == ["parquet/2026-12-08-us"] and "--partial" in part


def test_export_batch_reads_one_day_at_a_time_when_asked(monkeypatch):
    # a US day held in memory by flights.py peaks near 10 GB; three at once overflow GitHub's 16 GB runner
    (cmd,) = _flights_cmds(monkeypatch, flights_extra=("-j", "1"))
    assert cmd[-2:] == ["-j", "1"]
    (cmd,) = _flights_cmds(monkeypatch)
    assert "-j" not in cmd


def test_export_batch_returns_what_it_wrote(monkeypatch):
    import types
    import update_web
    monkeypatch.setattr(update_web, "run", lambda cmd, dry: "web/data/2026-12-08-us" not in cmd)  # that export fails
    failed = []
    got = update_web.export_batch("us", [(date(2026, 12, 7), False), (date(2026, 12, 8), True)],
                                  sorted(days("2026-12-06", "2026-12-08")), types.SimpleNamespace(dry_run=False), failed)
    assert got == ["2026-12-07-us"] and failed == ["2026-12-08-us"]


def test_deploy_sends_only_this_runs_exports():
    from update_web import deploy_cmd
    assert deploy_cmd("prod", ["2026-12-09-neasia", "basemap-neasia.json.gz"]) == \
        ["uv", "run", "scripts/deploy_web.py", "--prod", "--only", "2026-12-09-neasia", "--only", "basemap-neasia.json.gz"]
    assert deploy_cmd("draft", []) == ["uv", "run", "scripts/deploy_web.py", "--no-data"]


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


def test_batches_japan_span_the_utc_days_before():
    from update_web import batches
    converted = days("2026-12-01", "2026-12-09")
    ((run, span),) = batches(full(days("2026-12-07", "2026-12-09")), converted, 7, "neasia")
    assert span == sorted(days("2026-12-05", "2026-12-09"))


def test_export_batch_japan_folders(monkeypatch):
    import types
    import update_web
    cmds = []
    monkeypatch.setattr(update_web, "run", lambda cmd, dry: cmds.append(cmd) or True)
    update_web.export_batch("neasia", [(date(2026, 12, 9), False), (date(2026, 12, 10), True)],
                            sorted(days("2026-12-07", "2026-12-09")), types.SimpleNamespace(dry_run=True), [])
    whole, part = [c for c in cmds if "scripts/export_web.py" in c]
    assert [a for a in whole if a.startswith("parquet/")] == ["parquet/2026-12-08-neasia", "parquet/2026-12-09-neasia"]
    assert [a for a in part if a.startswith("parquet/")] == ["parquet/2026-12-09-neasia"] and "--partial" in part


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
