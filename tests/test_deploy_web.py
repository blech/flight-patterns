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
        build(tmp_path / "web", live, ["a-us", "b-us"], set(), set())


def test_build_accepts_days_of_23_and_25_hours(tmp_path):
    from deploy_web import build
    live = {**_day("a-us", chunks=23), **_day("b-us", chunks=25)}
    _, _, names = build(tmp_path / "web", live, ["a-us", "b-us"], set(), set())
    assert names == ["a-us", "b-us"]


def test_build_leaves_out_local_folders_without_meta(tmp_path):
    # an export that died part way must not overlay a published day's files
    from deploy_web import build
    web = tmp_path / "web"
    (web / "data" / "a-us").mkdir(parents=True)
    (web / "data" / "a-us" / "chunk-00.bin.gz").write_bytes(b"half-written")
    live = _day("a-us")
    files, blobs, _ = build(web, live, ["a-us"], set(), set())
    assert files["/data/a-us/chunk-00.bin.gz"] == "a-us0" and "/data/a-us/chunk-00.bin.gz" not in blobs


def test_build_only_sends_the_named_data(tmp_path):
    # a laptop's stale export of a live day stays out; only the new basemap (and the page) goes up
    from deploy_web import build
    web = tmp_path / "web"
    (web / "data" / "a-us").mkdir(parents=True)
    (web / "index.html").write_text("page")
    (web / "data" / "basemap-neasia.json.gz").write_bytes(b"map")
    (web / "data" / "basemap-us.json.gz").write_bytes(b"old map")
    (web / "data" / "a-us" / "meta.json").write_text("{}")
    for i in range(24):
        (web / "data" / "a-us" / f"chunk-{i:02d}.bin.gz").write_bytes(b"stale")
    live = {**_day("a-us"), "/data/basemap-us.json.gz": "livemap"}
    files, blobs, names = build(web, live, ["a-us"], set(), set(), only={"basemap-neasia.json.gz"})
    assert names == ["a-us"]
    assert files["/data/a-us/chunk-00.bin.gz"] == "a-us0" and "/data/a-us/chunk-00.bin.gz" not in blobs
    assert files["/data/basemap-us.json.gz"] == "livemap"
    assert files["/data/basemap-neasia.json.gz"] == hashlib.sha1(b"map").hexdigest()
    assert files["/index.html"] == hashlib.sha1(b"page").hexdigest()


def test_build_with_no_data_sends_the_page_alone(tmp_path):
    from deploy_web import build
    web = tmp_path / "web"
    (web / "data" / "a-us").mkdir(parents=True)
    (web / "index.html").write_text("page")
    (web / "data" / "a-us" / "meta.json").write_text("{}")
    for i in range(24):
        (web / "data" / "a-us" / f"chunk-{i:02d}.bin.gz").write_bytes(b"stale")
    files, blobs, names = build(web, _day("a-us"), ["a-us"], set(), set(), only=set())
    assert names == ["a-us"] and files["/data/a-us/chunk-00.bin.gz"] == "a-us0"
    assert set(blobs) == {"/index.html", "/data/index.json"}


def test_build_only_stops_on_a_name_with_no_local_file(tmp_path):
    from deploy_web import build
    (tmp_path / "web").mkdir()
    with pytest.raises(SystemExit, match="basemap-neasia"):
        build(tmp_path / "web", _day("a-us"), ["a-us"], set(), set(), only={"basemap-neasia.json.gz"})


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
    files, blobs, names = build(web, live, ["old-us"], set(), set())
    index = json.dumps({"datasets": ["new-us", "old-us"], "partial": []}).encode()
    assert names == ["new-us", "old-us"]
    assert files["/data/index.json"] == hashlib.sha1(index).hexdigest() and blobs["/data/index.json"] == index
    assert files["/index.html"] == hashlib.sha1(b"page").hexdigest()
    assert files["/data/old-us/meta.json"] == "old-usm" and "/data/old-us/meta.json" not in blobs


def test_merge_replaces_a_reexported_day_whole():
    from deploy_web import merge
    live = {"/data/d1-us/meta.json": "m", "/data/d1-us/chunk-00-aaaa.bin.gz": "a", "/data/d2-us/meta.json": "n"}
    local = {"/data/d1-us/meta.json": "m2", "/data/d1-us/chunk-00-bbbb.bin.gz": "b"}
    assert merge(local, live, set()) == {**local, "/data/d2-us/meta.json": "n"}


def test_check_complete_allows_short_partial_days_and_hashed_names():
    from deploy_web import check_complete
    part = {f"/data/p-us/chunk-{i:02d}-0123456789.bin.gz": str(i) for i in range(16)}
    check_complete(part, ["p-us"], {"p-us"})
    with pytest.raises(SystemExit, match="p-us"):
        check_complete(part, ["p-us"], set())
    short = {f"/data/p-us/chunk-{i:02d}-0123456789.bin.gz": str(i) for i in range(9)}
    with pytest.raises(SystemExit, match="p-us"):   # a short listing of a partial day is still short
        check_complete(short, ["p-us"], {"p-us"})
    # Japan's partial day is 03:00 to 09:00 JST: exactly six hours
    jp = {f"/data/2026-12-10-neasia/chunk-{i:02d}-0123456789.bin.gz": str(i) for i in range(6)}
    check_complete(jp, ["2026-12-10-neasia"], {"2026-12-10-neasia"})
    with pytest.raises(SystemExit, match="neasia"):
        check_complete(dict(list(jp.items())[:5]), ["2026-12-10-neasia"], {"2026-12-10-neasia"})
    whole = {f"/data/c-us/chunk-{i:02d}-0123456789.bin.gz": str(i) for i in range(24)}
    check_complete(whole, ["c-us"], set())


def _local_day(web, name, chunks, partial):
    day = web / "data" / name
    day.mkdir(parents=True)
    (day / "meta.json").write_text(json.dumps({"partial": True} if partial else {}))
    for i in range(chunks):
        (day / f"chunk-{i:02d}-{i:010x}.bin.gz").write_bytes(bytes([i]))


def test_build_never_replaces_a_complete_day_with_a_partial_one(tmp_path, capsys):
    from deploy_web import build
    web = tmp_path / "web"
    _local_day(web, "d-us", 16, partial=True)   # a laptop's stale partial export
    live = _day("d-us")                          # the Action has completed it since
    files, blobs, names = build(web, live, ["d-us"], set(), set())
    assert {p: s for p, s in files.items() if p.startswith("/data/d-us/")} == live
    assert not any(p.startswith("/data/d-us/") for p in blobs)
    assert "d-us" in capsys.readouterr().err
    assert json.loads(blobs["/data/index.json"]) == {"datasets": ["d-us"], "partial": []}


def test_build_completes_a_partial_live_day(tmp_path):
    from deploy_web import build
    web = tmp_path / "web"
    _local_day(web, "d-us", 24, partial=False)
    live = {**_day("d-us", chunks=16)}
    files, blobs, names = build(web, live, ["d-us"], {"d-us"}, set())
    assert sum(p.startswith("/data/d-us/chunk-") for p in files) == 24
    assert "/data/d-us/flights.json" not in files      # the live day's old files are gone
    assert json.loads(blobs["/data/index.json"]) == {"datasets": ["d-us"], "partial": []}


def test_build_index_lists_partial_days(tmp_path):
    from deploy_web import build
    web = tmp_path / "web"
    _local_day(web, "p-us", 16, partial=True)
    live = {**_day("c-us"), **_day("q-us", chunks=17)}  # a summer partial day: 03:00 EDT to 00:00 UTC
    files, blobs, names = build(web, live, ["c-us", "q-us"], {"q-us"}, set())
    assert json.loads(blobs["/data/index.json"]) == {"datasets": ["c-us", "p-us", "q-us"], "partial": ["p-us", "q-us"]}


def _linked_day(web, name, linked_to):
    _local_day(web, name, 24, partial=False)
    (web / "data" / name / "meta.json").write_text(json.dumps({"linked_to": linked_to} if linked_to else {}))


def test_build_index_lists_linked_days(tmp_path):
    from deploy_web import build
    web = tmp_path / "web"
    _linked_day(web, "a-us", "2026-12-09")
    live = {**_day("b-us"), **_day("c-us")}
    _, blobs, _ = build(web, live, ["b-us", "c-us"], set(), set(), live_linked={"b-us": "2026-12-08"})
    assert json.loads(blobs["/data/index.json"])["linked"] == {"a-us": "2026-12-09", "b-us": "2026-12-08"}


@pytest.mark.parametrize("mine, kept", [(None, True), ("2026-12-08", True), ("2026-12-09", False),
                                        ("2026-12-10", False)])
def test_build_keeps_a_linked_day_over_an_older_copy(tmp_path, capsys, mine, kept):
    from deploy_web import build
    web = tmp_path / "web"
    _linked_day(web, "d-us", mine)
    live = _day("d-us")
    files, blobs, _ = build(web, live, ["d-us"], set(), set(), live_linked={"d-us": "2026-12-09"})
    assert ("/data/d-us/meta.json" not in blobs) == kept
    assert ("d-us" in capsys.readouterr().err) == kept
    assert json.loads(blobs["/data/index.json"])["linked"] == {"d-us": "2026-12-09" if kept else mine}


def test_build_completes_a_linked_partial_day_without_links(tmp_path):
    # links can fail on the run that completes a day: whole still beats partial
    from deploy_web import build
    web = tmp_path / "web"
    _linked_day(web, "d-us", None)
    _, blobs, _ = build(web, _day("d-us", chunks=16), ["d-us"], {"d-us"}, set(), live_linked={"d-us": "2026-12-09"})
    assert json.loads(blobs["/data/index.json"]) == {"datasets": ["d-us"], "partial": []}


def test_build_sends_local_holding_and_keeps_the_live_holding_files(tmp_path):
    # /data/holding/ is not a day: it has no meta.json, and it must neither be dropped nor replaced whole
    import deploy_web
    from deploy_web import build
    assert deploy_web._day("/data/holding/us/index.json") is None
    web = tmp_path / "web"
    (web / "data" / "holding" / "us" / "days").mkdir(parents=True)
    (web / "data" / "holding" / "us" / "index.json").write_text("{new}")
    (web / "data" / "holding" / "us" / "days" / "d2-b.json").write_text("{d2}")
    live = {**_day("a-us"), "/data/holding/us/index.json": "old", "/data/holding/us/days/d1-a.json": "d1"}
    files, blobs, names = build(web, live, ["a-us"], set(), set(), only={"holding"})
    assert names == ["a-us"]
    assert files["/data/holding/us/days/d1-a.json"] == "d1"
    assert "/data/holding/us/days/d2-b.json" in blobs and "/data/holding/us/index.json" in blobs
    assert files["/data/holding/us/index.json"] != "old"


def test_deploy_merges_the_live_holding_index_into_the_local_one(tmp_path):
    # a laptop's index made before the Action published another day must not drop that day
    from deploy_web import merge_live_holding
    local_dir = tmp_path / "web" / "data" / "holding" / "us"
    local_dir.mkdir(parents=True)
    local = {"days": ["d1", "d2"], "files": {"d1": "L1", "d2": "L2"}, "places": "pl",
             "areas": {"x": {"name": "X", "days": {"d1": [1], "d2": [2]}, "images": {}}}}
    live = {"days": ["d1", "d3"], "files": {"d1": "V1", "d3": "V3"}, "places": "pv",
            "areas": {"x": {"name": "X", "days": {"d1": [9], "d3": [3]}, "images": {"d3": "i3"}}}}
    (local_dir / "index.json").write_text(json.dumps(local))
    got = {}

    def fetch(url):
        got[url] = True
        return json.dumps(live).encode()
    merge_live_holding(tmp_path / "web", fetch, "https://site")
    out = json.loads((local_dir / "index.json").read_text())
    assert list(got) == ["https://site/data/holding/us/index.json"]
    assert out["days"] == ["d1", "d2", "d3"] and out["files"]["d1"] == "L1" and out["files"]["d3"] == "V3"
    assert out["areas"]["x"]["images"] == {"d3": "i3"} and out["places"] == "pv"


def test_build_leaves_out_local_days_before_the_sites_first_unless_named(tmp_path, capsys):
    # the site starts its coverage on a Monday; a laptop's earlier exports stay local unless asked for by name
    from deploy_web import build
    web = tmp_path / "web"
    for name in ("2026-11-07-us", "2026-11-09-us", "2026-11-07-neasia"):
        _local_day(web, name, 24, partial=False)
    live = _day("2026-11-09-us")
    files, blobs, names = build(web, live, ["2026-11-09-us"], set(), set())
    assert names == ["2026-11-07-neasia", "2026-11-09-us"]  # no neasia live: nothing to start from
    assert "2026-11-07-us" in capsys.readouterr().err
    files, blobs, names = build(web, live, ["2026-11-09-us"], set(), set(), only={"2026-11-07-us"})
    assert names == ["2026-11-07-us", "2026-11-09-us"]


def test_build_index_lists_days_with_a_diversions_file(tmp_path):
    # from the deploy's own files, so a day the Action re-exported without one drops out of the list
    from deploy_web import build
    web = tmp_path / "web"
    _local_day(web, "a-us", 24, partial=False)
    (web / "data" / "a-us" / "diversions-0a1b2c3d4e.json").write_text("{}")
    live = {**_day("b-us"), "/data/b-us/diversions-1234567890.json": "x", **_day("c-us")}
    _, blobs, _ = build(web, live, ["b-us", "c-us"], set(), set())
    assert json.loads(blobs["/data/index.json"])["diversions"] == ["a-us", "b-us"]
    for f in (web / "data" / "a-us").glob("diversions-*"):  # exported again, without diversions
        f.unlink()
    _, blobs, _ = build(web, live, ["b-us", "c-us"], set(), set())
    assert json.loads(blobs["/data/index.json"])["diversions"] == ["b-us"]


@pytest.mark.parametrize("mine, sent", [("2026-11-25", False), ("2026-11-27", True), ("2026-11-28", True)])
def test_build_sends_a_day_with_final_links_over_one_linked_further(tmp_path, capsys, mine, sent):
    # links can't change after the next UTC day, so a later linked_to only says how the site's days were batched
    from deploy_web import build
    web = tmp_path / "web"
    name = "2026-11-26-us"
    _linked_day(web, name, mine)
    _, blobs, _ = build(web, _day(name), [name], set(), set(), live_linked={name: "2026-11-29"})
    assert (f"/data/{name}/meta.json" in blobs) == sent
    assert (name in capsys.readouterr().err) != sent


def test_history_files_go_like_basemaps_and_published_ones_stay(tmp_path):
    from deploy_web import build
    web = tmp_path / "web"
    _local_day(web, "2026-12-14-us", 24, partial=False)
    (web / "data" / "history-us-2026-12-14.csv.gz").write_bytes(b"h14")
    live = {**_day("2026-12-13-us"), "/data/history-us-2026-12-13.csv.gz": "x"}
    files, blobs, names = build(web, live, ["2026-12-13-us"], set(), set())
    assert {"/data/history-us-2026-12-13.csv.gz", "/data/history-us-2026-12-14.csv.gz"} <= set(files)
    assert "/data/history-us-2026-12-14.csv.gz" in blobs and names == ["2026-12-13-us", "2026-12-14-us"]
    files, blobs, _ = build(web, live, ["2026-12-13-us"], set(), set(), only={"history-us-2026-12-14.csv.gz"})
    assert set(p for p in blobs if p != "/data/index.json") == {"/data/history-us-2026-12-14.csv.gz"}
