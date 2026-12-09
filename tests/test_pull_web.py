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
    assert json.loads((tmp_path / "index.json").read_text()) == {"datasets": ["a-eu", "b-us"]}
