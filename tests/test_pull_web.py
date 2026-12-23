import json


def test_missing_days_ignores_folders_without_meta(tmp_path):
    from pull_web import missing_days
    (tmp_path / "a-us").mkdir()
    (tmp_path / "a-us" / "meta.json").write_text("{}")
    (tmp_path / "b-us").mkdir()  # an interrupted earlier pull
    assert missing_days(["a-us", "b-us", "c-us"], tmp_path) == ["b-us", "c-us"]


def _site(meta):
    files = {"https://x/data/d-us/meta.json": json.dumps(meta).encode(),
             "https://x/data/d-us/flights.json": b"F"}
    for c in meta["chunks"]:
        files[f"https://x/data/d-us/{c['file']}"] = c["file"].encode()
    got = []

    def fetch(url):
        got.append(url)
        return files[url]
    return files, fetch, got


def test_pull_day_follows_meta_chunks(tmp_path):
    from pull_web import pull_day
    meta = {"chunks": [{"file": f"chunk-{i:02d}.bin.gz"} for i in range(25)], "flights": "flights.json"}
    files, fetch, got = _site(meta)
    n = pull_day("https://x", "d-us", tmp_path, fetch)
    day = tmp_path / "d-us"
    assert len(list(day.iterdir())) == 27
    assert (day / "chunk-24.bin.gz").read_bytes() == b"chunk-24.bin.gz"
    assert json.loads((day / "meta.json").read_text()) == meta
    assert n == sum(len(v) for v in files.values())


def test_pull_day_writes_meta_last(tmp_path):
    import pytest
    from pull_web import pull_day
    meta = {"chunks": [{"file": "chunk-00.bin.gz"}, {"file": "chunk-01.bin.gz"}], "flights": "flights.json"}
    files, fetch, _ = _site(meta)
    del files["https://x/data/d-us/chunk-01.bin.gz"]
    with pytest.raises(KeyError):
        pull_day("https://x", "d-us", tmp_path, fetch)
    assert not (tmp_path / "d-us" / "meta.json").exists()  # so the day still counts as missing


def test_write_index_lists_folders_with_meta(tmp_path):
    from pull_web import write_index
    for name, meta in (("b-us", True), ("a-eu", True), ("c-us", False)):
        (tmp_path / name).mkdir()
        if meta:
            (tmp_path / name / "meta.json").write_text("{}")
    write_index(tmp_path)
    assert json.loads((tmp_path / "index.json").read_text()) == {"datasets": ["a-eu", "b-us"], "partial": []}


def test_missing_days_include_local_partial_days_completed_since(tmp_path):
    from pull_web import missing_days
    for name, meta in (("a-us", {"partial": True}), ("b-us", {}), ("d-us", {"partial": True})):
        (tmp_path / name).mkdir()
        (tmp_path / name / "meta.json").write_text(json.dumps(meta))
    # a-us is complete on the site now; d-us is still partial there
    assert missing_days(["a-us", "b-us", "c-us", "d-us"], tmp_path, {"d-us"}) == ["a-us", "c-us"]


def test_pull_day_replaces_an_older_copy(tmp_path):
    from pull_web import pull_day
    old = tmp_path / "d-us"
    old.mkdir()
    for f in ("chunk-00-aaaaaaaaaa.bin.gz", "flights-aaaaaaaaaa.json", "meta.json"):
        (old / f).write_text("old")
    meta = {"chunks": [{"file": "chunk-00-bbbbbbbbbb.bin.gz"}], "flights": "flights.json"}
    _, fetch, _ = _site(meta)
    pull_day("https://x", "d-us", tmp_path, fetch)
    assert sorted(p.name for p in old.iterdir()) == ["chunk-00-bbbbbbbbbb.bin.gz", "flights.json", "meta.json"]


def test_pull_day_brings_the_path_ends(tmp_path):
    from pull_web import pull_day
    old = tmp_path / "d-us"
    old.mkdir()
    (old / "ends-aaaaaaaaaa.bin.gz").write_text("old")
    meta = {"chunks": [], "flights": "flights.json", "ends": {"file": "ends-bbbbbbbbbb.bin.gz"}}
    files, fetch, _ = _site(meta)
    files["https://x/data/d-us/ends-bbbbbbbbbb.bin.gz"] = b"E"
    pull_day("https://x", "d-us", tmp_path, fetch)
    assert sorted(p.name for p in old.iterdir()) == ["ends-bbbbbbbbbb.bin.gz", "flights.json", "meta.json"]


def test_pull_day_brings_the_events(tmp_path):
    from pull_web import pull_day
    old = tmp_path / "d-us"
    old.mkdir()
    (old / "events-aaaaaaaaaa.json").write_text("old")
    meta = {"chunks": [], "flights": "flights.json", "events": "events-bbbbbbbbbb.json"}
    files, fetch, _ = _site(meta)
    files["https://x/data/d-us/events-bbbbbbbbbb.json"] = b"{}"
    pull_day("https://x", "d-us", tmp_path, fetch)
    assert sorted(p.name for p in old.iterdir()) == ["events-bbbbbbbbbb.json", "flights.json", "meta.json"]
