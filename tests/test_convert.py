import pandas as pd
import pytest

from fixtures import two_region_day


def read(d):
    return pd.read_parquet(d)


def test_two_regions_one_pass(tmp_path):
    from traces_to_parquet import main
    day = two_region_day(tmp_path / "day")
    main([str(day), "-o", f"{tmp_path}/out-{{region}}", "--region", "us", "--region", "europe", "-j", "1"])
    us, eu = read(tmp_path / "out-us"), read(tmp_path / "out-europe")
    assert set(us.icao) == {"a0000a"} and len(us) == 40
    assert set(eu.icao) == {"40000b"} and len(eu) == 40


def test_single_region_unchanged(tmp_path):
    from traces_to_parquet import main
    day = two_region_day(tmp_path / "day")
    main([str(day), "-o", str(tmp_path / "out"), "-j", "1"])  # default region us, plain output folder
    us = read(tmp_path / "out")
    assert set(us.icao) == {"a0000a"} and len(us) == 40
    assert us.callsign.iloc[0] == "TST1" and us.category.iloc[0] == "A3"


def test_several_regions_need_pattern(tmp_path):
    from traces_to_parquet import main
    day = two_region_day(tmp_path / "day")
    with pytest.raises(SystemExit):
        main([str(day), "-o", str(tmp_path / "out"), "--region", "us", "--region", "europe"])


# ---- stream mode -------------------------------------------------------------------------------------------------
from datetime import date

from fixtures import two_region_day


def fake_stream(tmp_path, n_extra=0, fail_after=None):
    """Trace members as the release stream would yield them."""
    day = two_region_day(tmp_path / "src")
    items = [(f"./traces/{p.parent.name}/{p.name}", p.read_bytes()) for p in sorted(day.glob("traces/*/*.json"))]
    items += [(f"./traces/zz/trace_full_{k:06x}.json", items[0][1]) for k in range(n_extra)]

    def stream(urls, expected_size=None):
        for k, it in enumerate(items):
            if fail_after is not None and k >= fail_after:
                raise RuntimeError("download failed (curl exit 18)")
            yield it
    return stream


ASKED: list[bool] = []  # allow_small, per releases.release call


@pytest.fixture
def stream_env(tmp_path, monkeypatch):
    import releases
    published = {date(2026, 11, d) for d in (15, 16, 17)}
    ASKED.clear()
    monkeypatch.setattr(releases, "release",
                        lambda d, probe=None, allow_small=False: ASKED.append(allow_small) or
                        ((f"v{d}", [f"https://x/{d}.tar.aa"], 100) if d in published else None))
    monkeypatch.setattr(releases, "newest_published", lambda today, probe=None, back=7: max(published))
    monkeypatch.setattr(releases, "stream_traces", fake_stream(tmp_path))
    return tmp_path


def stream_args(tmp, *extra):
    return ["-o", f"{tmp}/pq/{{date}}-{{region}}", "--region", "us", "--region", "europe", "-j", "1",
            "--min-traces", "1", "--retry-pause", "0", *extra]


def test_stream_writes_both_regions(stream_env):
    from traces_to_parquet import main
    main(["--stream", "2026-11-16", *stream_args(stream_env)])
    assert set(read(stream_env / "pq/2026-11-16-us").icao) == {"a0000a"}
    assert set(read(stream_env / "pq/2026-11-16-europe").icao) == {"40000b"}
    assert not list((stream_env / "pq").glob("*.tmp-*"))


def test_stream_refuses_small_releases_unless_allowed(stream_env):
    # releases.release treats a release far under the usual size as not published; --allow-small overrides
    from traces_to_parquet import main
    main(["--stream", "2026-11-16", *stream_args(stream_env)])
    main(["--stream", "2026-11-16", "--force", "--allow-small", *stream_args(stream_env)])
    assert ASKED == [False, True]


def test_stream_cut_short_leaves_nothing(stream_env, monkeypatch):
    import releases
    from traces_to_parquet import main
    monkeypatch.setattr(releases, "stream_traces", fake_stream(stream_env / "s2", n_extra=10, fail_after=5))
    with pytest.raises(SystemExit) as e:
        main(["--stream", "2026-11-16", *stream_args(stream_env)])
    assert e.value.code == 1
    assert not (stream_env / "pq").exists() or not list((stream_env / "pq").iterdir())


def test_min_traces_guard(stream_env):
    from traces_to_parquet import main
    args = stream_args(stream_env)
    args[args.index("--min-traces") + 1] = "10"
    with pytest.raises(SystemExit):
        main(["--stream", "2026-11-16", *args])
    assert not (stream_env / "pq").exists() or not list((stream_env / "pq").iterdir())


def test_stream_new_skips_unpublished(stream_env):
    from traces_to_parquet import main
    for r in ("us", "europe"):
        (stream_env / f"pq/2026-11-15-{r}").mkdir(parents=True)
    (stream_env / "pq/2026-11-16-us").mkdir()  # europe missing: 16 still counts as not done
    main(["--stream-new", *stream_args(stream_env, "--force")])
    names = sorted(p.name for p in (stream_env / "pq").iterdir())
    assert names == ["2026-11-15-europe", "2026-11-15-us", "2026-11-16-europe", "2026-11-16-us",
                     "2026-11-17-europe", "2026-11-17-us"]
    assert list((stream_env / "pq/2026-11-17-us").glob("*.parquet"))


def test_stream_new_nothing_new(stream_env, capsys):
    from traces_to_parquet import main
    for r in ("us", "europe"):
        (stream_env / f"pq/2026-11-17-{r}").mkdir(parents=True)
    main(["--stream-new", *stream_args(stream_env)])
    assert "nothing new" in capsys.readouterr().err


def test_existing_day_skipped_without_force(stream_env, capsys):
    from traces_to_parquet import main
    main(["--stream", "2026-11-16", *stream_args(stream_env)])
    first = read(stream_env / "pq/2026-11-16-us")
    main(["--stream", "2026-11-16", *stream_args(stream_env)])
    assert "already converted" in capsys.readouterr().err
    main(["--stream", "2026-11-16", *stream_args(stream_env, "--force")])
    assert read(stream_env / "pq/2026-11-16-us").equals(first)
    assert not list((stream_env / "pq").glob("*.old-*"))


def test_stale_temp_folders_removed(stream_env):
    # left behind by a run killed with a signal (its pid is in the name)
    from traces_to_parquet import main
    for name in ("2026-11-16-us.tmp-999", "2026-11-16-europe.old-999"):
        (stream_env / "pq" / name).mkdir(parents=True)
        (stream_env / "pq" / name / "part-0000.parquet").write_bytes(b"partial")
    main(["--stream", "2026-11-16", *stream_args(stream_env)])
    assert sorted(p.name for p in (stream_env / "pq").iterdir()) == ["2026-11-16-europe", "2026-11-16-us"]


def test_sigterm_raises_systemexit():
    import signal
    from traces_to_parquet import exit_on_signal
    with exit_on_signal():
        with pytest.raises(SystemExit):
            signal.raise_signal(signal.SIGTERM)
