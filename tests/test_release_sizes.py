from datetime import date

from test_releases import D, history, url, fake_probe


def test_table_flags_the_thin_staging_day(capsys):
    import release_sizes
    sizes = history({url(D, "staging", "aa"): 1_100_000_000})
    release_sizes.main(["--days", "2026-12-10..2026-12-11"], probe=fake_probe(sizes))
    out = capsys.readouterr().out.splitlines()
    assert out[0].split() == ["day", "prod", "staging", "usual", "verdict"]
    day10, day11 = out[1], out[2]
    assert day10.startswith("2026-12-10") and "3.60 GB (2)" in day10 and "prod" in day10.split()[-1]
    assert day11.startswith("2026-12-11") and "1.10 GB (1)" in day11 and "REFUSED" in day11 and "31%" in day11


def test_default_is_the_week_to_yesterday():
    import release_sizes
    assert release_sizes.default_days(date(2026, 12, 12)) == "2026-12-05..2026-12-11"
