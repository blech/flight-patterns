import hashlib
import json

import pytest


def test_merge_takes_page_files_only_from_local():
    from deploy_web import merge
    live = {"/about/index.html": "a", "/netlify.toml": "b", "/data/2026-12-01-us/meta.json": "m1"}
    local = {"/about.html": "x", "/_headers": "h"}
    assert merge(local, live, set()) == {"/about.html": "x", "/_headers": "h", "/data/2026-12-01-us/meta.json": "m1"}


def test_merge_local_data_wins_and_remove_drops_a_day():
    from deploy_web import merge
    live = {"/data/d1-us/meta.json": "old", "/data/d2-us/meta.json": "m2", "/data/d2-us/chunk-00.bin.gz": "c2"}
    local = {"/data/d1-us/meta.json": "new"}
    assert merge(local, live, {"d2-us"}) == {"/data/d1-us/meta.json": "new"}


def test_merge_leaves_out_both_index_files():
    from deploy_web import merge
    out = merge({"/data/index.json": "l"}, {"/data/index.json": "r", "/data/basemap-us.json.gz": "b"}, set())
    assert out == {"/data/basemap-us.json.gz": "b"}


def test_index_names_need_meta():
    from deploy_web import index_names
    assert index_names({"/data/a-us/meta.json": "1", "/data/b-us/chunk-00.bin.gz": "2", "/meta.json": "3"}) == ["a-us"]


def test_deploy_refuses_to_drop_live_days():
    from deploy_web import check_kept
    with pytest.raises(SystemExit, match="d2-us"):
        check_kept(["d1-us", "d2-us"], ["d1-us"], set())
    check_kept(["d1-us", "d2-us"], ["d1-us"], {"d2-us"})  # removed on purpose: fine


def test_local_files_skip_dev_files_and_follow_symlinks(tmp_path):
    from deploy_web import local_files
    web, fonts = tmp_path / "web", tmp_path / "fonts"
    (web / "data" / "d-us").mkdir(parents=True)
    fonts.mkdir()
    (fonts / "F.ttf").write_bytes(b"f")
    (web / "fonts").symlink_to(fonts)
    for name in ("index.html", "serve.py", ".DS_Store", "data/index.json", "data/d-us/meta.json"):
        (web / name).write_text("x")
    (web / "__pycache__").mkdir()
    (web / "__pycache__" / "a.pyc").write_bytes(b"")
    assert sorted(local_files(web)) == ["/data/d-us/meta.json", "/fonts/F.ttf", "/index.html"]


class FakeClient:
    def __init__(self, required):
        self.required, self.uploads, self.created, self.waited = required, [], None, None

    def create_deploy(self, files, draft):
        self.created = (files, draft)
        return {"id": "D", "required": self.required}

    def upload(self, deploy_id, path, data):
        self.uploads.append((deploy_id, path, data))

    def wait(self, deploy_id):
        self.waited = deploy_id
        return {"id": deploy_id, "state": "ready", "deploy_ssl_url": "https://x"}


def test_deploy_uploads_each_required_sha_once(tmp_path):
    from deploy_web import deploy
    a = tmp_path / "a"
    a.write_bytes(b"same")
    files = {"/a": "s1", "/b": "s1", "/c": "s2"}
    blobs = {"/a": a, "/b": a, "/c": b"other"}
    client = FakeClient(["s1"])
    out = deploy(client, files, blobs, draft=True)
    assert client.created == (files, True)
    assert len(client.uploads) == 1 and client.uploads[0][0] == "D" and client.uploads[0][2] == b"same"
    assert client.waited == "D" and out["state"] == "ready"


def test_deploy_stops_when_netlify_wants_a_file_it_cannot_have():
    from deploy_web import deploy
    with pytest.raises(SystemExit, match="s9"):
        deploy(FakeClient(["s9"]), {"/a": "s1"}, {"/a": b"x"}, draft=True)


def _day(name, chunks=24, flights=True, meta=True):
    files = {f"/data/{name}/chunk-{i:02d}.bin.gz": f"{name}{i}" for i in range(chunks)}
    if flights:
        files[f"/data/{name}/flights.json"] = f"{name}f"
    if meta:
        files[f"/data/{name}/meta.json"] = f"{name}m"
    return files


def test_build_refuses_a_live_day_missing_chunks(tmp_path):
    # a short live listing that kept a day's meta.json but lost some of its chunks must not be published
    from deploy_web import build
    live = {**_day("a-us"), **_day("b-us", chunks=10)}
    with pytest.raises(SystemExit, match="b-us"):
        build(tmp_path / "web", live, ["a-us", "b-us"], set())


def test_build_accepts_days_of_23_and_25_hours(tmp_path):
    from deploy_web import build
    live = {**_day("a-us", chunks=23), **_day("b-us", chunks=25)}
    _, _, names = build(tmp_path / "web", live, ["a-us", "b-us"], set())
    assert names == ["a-us", "b-us"]


def test_build_leaves_out_local_folders_without_meta(tmp_path):
    # an export that died part way must not overlay a published day's files
    from deploy_web import build
    web = tmp_path / "web"
    (web / "data" / "a-us").mkdir(parents=True)
    (web / "data" / "a-us" / "chunk-00.bin.gz").write_bytes(b"half-written")
    live = _day("a-us")
    files, blobs, _ = build(web, live, ["a-us"], set())
    assert files["/data/a-us/chunk-00.bin.gz"] == "a-us0" and "/data/a-us/chunk-00.bin.gz" not in blobs


class SlowNetlify:
    """A Netlify client whose async deploy reports required: [] while still preparing."""

    def __init__(self, states):
        from deploy_web import Netlify
        self.client = Netlify("t", "s")
        self.states = list(states)
        self.client._call = self._call

    def _call(self, method, url, body=None, ctype=None):
        state, required = self.states.pop(0)
        return {"id": "D", "state": state, "required": required}, {}


def test_create_deploy_waits_until_prepared(monkeypatch):
    import deploy_web
    monkeypatch.setattr(deploy_web.time, "sleep", lambda s: None)
    fake = SlowNetlify([("preparing", []), ("preparing", []), ("prepared", ["s1"])])
    assert fake.client.create_deploy({"/a": "s1"}, draft=True)["required"] == ["s1"]


def test_create_deploy_gives_up_when_preparing_never_ends(monkeypatch):
    import deploy_web
    monkeypatch.setattr(deploy_web.time, "sleep", lambda s: None)
    clock = iter(range(0, 10_000, 100))
    monkeypatch.setattr(deploy_web.time, "time", lambda: next(clock))
    fake = SlowNetlify([("preparing", None)] * 200)
    with pytest.raises(SystemExit, match="preparing"):
        fake.client.create_deploy({"/a": "s1"}, draft=True)


def test_build_adds_the_merged_index(tmp_path):
    from deploy_web import build
    web = tmp_path / "web"
    (web / "data" / "new-us").mkdir(parents=True)
    (web / "index.html").write_text("page")
    (web / "data" / "new-us" / "meta.json").write_text("{}")
    for i in range(24):
        (web / "data" / "new-us" / f"chunk-{i:02d}.bin.gz").write_bytes(bytes([i]))
    live = {**_day("old-us"), "/index.html": "stale"}
    files, blobs, names = build(web, live, ["old-us"], set())
    index = json.dumps({"datasets": ["new-us", "old-us"]}).encode()
    assert names == ["new-us", "old-us"]
    assert files["/data/index.json"] == hashlib.sha1(index).hexdigest() and blobs["/data/index.json"] == index
    assert files["/index.html"] == hashlib.sha1(b"page").hexdigest()
    assert files["/data/old-us/meta.json"] == "old-usm" and "/data/old-us/meta.json" not in blobs
