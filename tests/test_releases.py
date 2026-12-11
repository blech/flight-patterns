import io
import tarfile
from datetime import date

import pytest

def url(day, kind, part, year=None):
    tag = f"v{day:%Y.%m.%d}-planes-readsb-{kind}-0"
    return f"https://github.com/adsblol/globe_history_{year or day.year}/releases/download/{tag}/{tag}.tar.{part}"


def fake_probe(sizes):
    return lambda u: sizes.get(u, 0)


def test_release_prod():
    from releases import release
    d = date(2026, 11, 16)
    tag, urls, size = release(d, probe=fake_probe({url(d, "prod", "aa"): 2000, url(d, "prod", "ab"): 1000,
                                                  url(d, "staging", "aa"): 2900}))
    assert tag == "v2026.11.16-planes-readsb-prod-0" and size == 3000
    assert urls == [url(d, "prod", "aa"), url(d, "prod", "ab")]


def test_release_staging_bigger():
    from releases import release
    d = date(2026, 11, 16)
    tag, _, size = release(d, probe=fake_probe({url(d, "prod", "aa"): 1000, url(d, "staging", "aa"): 1200}))
    assert tag.endswith("staging-0") and size == 1200


def test_release_new_years_eve_in_next_repo():
    from releases import release
    d = date(2025, 12, 31)  # adsb.lol publishes it in globe_history_2026
    tag, urls, size = release(d, probe=fake_probe({url(d, "prod", "aa", 2026): 1000}))
    assert tag == "v2025.12.31-planes-readsb-prod-0" and "globe_history_2026" in urls[0] and size == 1000


def test_release_prefers_own_year():
    from releases import release
    d = date(2025, 12, 29)  # in both repos
    _, urls, _ = release(d, probe=fake_probe({url(d, "prod", "aa"): 1000, url(d, "prod", "aa", 2026): 1000}))
    assert "globe_history_2025" in urls[0]


def test_release_missing():
    from releases import release
    assert release(date(2026, 11, 16), probe=fake_probe({})) is None


def test_newest_published_skips_today_and_gaps():
    from releases import newest_published
    sizes = {url(date(2026, 11, d), "prod", "aa"): 10 for d in (17, 19)}
    assert newest_published(date(2026, 11, 21), probe=fake_probe(sizes)) == date(2026, 11, 19)
    assert newest_published(date(2026, 11, 21), probe=fake_probe({})) is None


def test_parse_days_range():
    from releases import parse_days
    assert parse_days("2026-11-16..2026-11-18") == [date(2026, 11, 16), date(2026, 11, 17), date(2026, 11, 18)]
    assert parse_days("2026-11-16") == [date(2026, 11, 16)]


def make_tar_parts(tmp_path, names, cut=None):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for n in names:
            data = n.encode() * 50
            info = tarfile.TarInfo(n)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    raw = buf.getvalue()
    a, b = tmp_path / "x.tar.aa", tmp_path / "x.tar.ab"
    cut = len(raw) // 2 if cut is None else cut
    a.write_bytes(raw[:cut])
    b.write_bytes(raw[cut:])
    return [a.as_uri(), b.as_uri()]


def test_stream_local_tar(tmp_path):
    from releases import stream_traces
    names = ["./traces/aa/trace_full_aaaaaa.json", "./traces/ab/trace_full_bbbbab.json", "./heatmap/00.bin.ttf",
             "./traces/aa/trace_recent_aaaaaa.json"]
    got = list(stream_traces(make_tar_parts(tmp_path, names)))
    assert [n for n, _ in got] == names[:2]
    assert got[0][1] == names[0].encode() * 50


def test_stream_truncated_raises(tmp_path):
    from releases import stream_traces
    # cut in the middle of the second file's data (a cut between files looks like a clean end; the converter's
    # minimum trace count catches that)
    urls = make_tar_parts(tmp_path, ["./traces/aa/trace_full_aaaaaa.json"] * 3, cut=512 * 6 + 700)
    with pytest.raises(RuntimeError):
        list(stream_traces(urls[:1]))


def test_stream_spliced_parts_raise(tmp_path):
    # part .aa arrives cut short but .ab arrives whole: tarfile sees a clean end, curl exits 0 for the last URL;
    # only the byte count against the release size catches it
    from releases import stream_traces
    names = [f"./traces/aa/trace_full_{k:06x}.json" for k in range(30)]
    urls = make_tar_parts(tmp_path, names)
    a = tmp_path / "x.tar.aa"
    full = a.stat().st_size + (tmp_path / "x.tar.ab").stat().st_size
    a.write_bytes(a.read_bytes()[:a.stat().st_size // 2])
    with pytest.raises(RuntimeError, match="bytes"):
        list(stream_traces(urls, expected_size=full))


def test_stream_full_size_passes(tmp_path):
    from releases import stream_traces
    names = [f"./traces/aa/trace_full_{k:06x}.json" for k in range(5)]
    urls = make_tar_parts(tmp_path, names)
    full = sum((tmp_path / f"x.tar.{p}").stat().st_size for p in ("aa", "ab"))
    assert len(list(stream_traces(urls, expected_size=full))) == 5
