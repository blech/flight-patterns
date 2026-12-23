import json


def test_index_doc_lists_how_far_days_are_linked(tmp_path):
    from livesite import index_doc
    for name, meta in (("2026-12-08-us", {"linked_to": "2026-12-09"}), ("2026-12-07-us", {})):
        (tmp_path / name).mkdir()
        (tmp_path / name / "meta.json").write_text(json.dumps(meta))
    assert index_doc(tmp_path) == {"datasets": ["2026-12-07-us", "2026-12-08-us"], "partial": [],
                                   "linked": {"2026-12-08-us": "2026-12-09"}}


def test_live_doc_reads_old_and_new_indexes(monkeypatch):
    import livesite
    doc = {"datasets": ["a-us", "b-us"], "partial": ["b-us"]}
    monkeypatch.setattr(livesite, "fetch", lambda url: json.dumps(doc).encode())
    assert livesite.live_doc("https://x") == {"datasets": ["a-us", "b-us"], "partial": {"b-us"}, "linked": {}}
    doc["linked"] = {"a-us": "2026-12-09"}
    assert livesite.live_doc("https://x")["linked"] == {"a-us": "2026-12-09"}
    assert livesite.live_listing("https://x") == (["a-us", "b-us"], {"b-us"})


def test_live_doc_before_anything_is_published(monkeypatch):
    import urllib.error
    import livesite

    def missing(url):
        raise urllib.error.HTTPError(url, 404, "not found", {}, None)
    monkeypatch.setattr(livesite, "fetch", missing)
    assert livesite.live_doc("https://x") == {"datasets": [], "partial": set(), "linked": {}}


def test_index_doc_lists_days_with_diversions(tmp_path):
    from livesite import index_doc
    for name, meta in (("2026-12-07-us", {"diversions": "diversions-ab.json"}), ("2026-12-08-us", {})):
        (tmp_path / name).mkdir()
        (tmp_path / name / "meta.json").write_text(json.dumps(meta))
    assert index_doc(tmp_path)["diversions"] == ["2026-12-07-us"]


def test_index_doc_lists_days_with_events(tmp_path):
    from livesite import index_doc
    for name, meta in (("2026-12-07-us", {"events": "events-ab.json"}), ("2026-12-08-us", {})):
        (tmp_path / name).mkdir()
        (tmp_path / name / "meta.json").write_text(json.dumps(meta))
    assert index_doc(tmp_path)["events"] == ["2026-12-07-us"]
    assert "events" not in index_doc(tmp_path / "2026-12-08-us")
