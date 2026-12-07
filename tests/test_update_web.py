from datetime import date, timedelta


def days(a, b):
    a, b = date.fromisoformat(a), date.fromisoformat(b)
    return {a + timedelta(days=k) for k in range((b - a).days + 1)}


def test_to_export_needs_the_next_utc_day():
    from update_web import to_export
    converted = days("2026-11-12", "2026-11-30")
    exported = days("2026-11-12", "2026-11-27")
    # 11-30 waits for 12-01
    assert to_export(converted, exported) == sorted(days("2026-11-28", "2026-11-29"))


def test_to_export_fills_gaps():
    from update_web import to_export
    converted = days("2026-11-12", "2026-11-16")
    assert to_export(converted, {date(2026, 11, 12), date(2026, 11, 14)}) == [date(2026, 11, 13), date(2026, 11, 15)]


def test_batches_add_a_day_either_side_and_cap_the_run():
    from update_web import batches
    converted = days("2026-11-12", "2026-11-30")
    out = batches(sorted(days("2026-11-20", "2026-11-29")), converted, 7)
    assert [(r[0], r[-1], s[0], s[-1]) for r, s in out] == [
        (date(2026, 11, 20), date(2026, 11, 26), date(2026, 11, 19), date(2026, 11, 27)),
        (date(2026, 11, 27), date(2026, 11, 29), date(2026, 11, 26), date(2026, 11, 30)),
    ]


def test_batches_split_at_gaps_and_skip_missing_neighbours():
    from update_web import batches
    converted = days("2026-11-12", "2026-11-14") | days("2026-11-20", "2026-11-21")
    out = batches([date(2026, 11, 12), date(2026, 11, 13), date(2026, 11, 20)], converted, 7)
    assert out == [
        ([date(2026, 11, 12), date(2026, 11, 13)], sorted(days("2026-11-12", "2026-11-14"))),
        ([date(2026, 11, 20)], sorted(days("2026-11-20", "2026-11-21"))),
    ]


def test_dated_dirs_with_marker(tmp_path):
    from update_web import dated_dirs
    for name in ["2026-11-12-us", "2026-11-13-us", "2026-11-12-europe", "basemap-us"]:
        (tmp_path / name).mkdir()
    (tmp_path / "2026-11-12-us" / "meta.json").write_text("{}")
    assert dated_dirs(tmp_path, "us") == {date(2026, 11, 12), date(2026, 11, 13)}
    assert dated_dirs(tmp_path, "us", "meta.json") == {date(2026, 11, 12)}
