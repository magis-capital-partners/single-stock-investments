import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import merge_publication_receipts as receipts


def manifest(**entries):
    return {"schema_version": 1, "publication_format": "metadata-only-v1",
            "assets": entries, "repository_assets": {}}


def asset(revision, public=b"{}"):
    return {"public_sha256": hashlib.sha256(public).hexdigest(), "private_sha256": revision*64}


def test_overlap_is_not_decided_by_clock_or_git_order():
    old, first, second = (manifest(core=asset(k)) for k in "abc")
    assert receipts.merge(old, first, first) == (first, {})
    assert receipts.merge(old, first, old) == (first, {})
    with pytest.raises(ValueError, match="Competing private revisions"):
        receipts.merge(old, first, second)
    with pytest.raises(ValueError, match="remove"):
        receipts.merge(old, first, manifest())
    with pytest.raises(ValueError, match="Invalid publication"):
        receipts.merge(old, old, manifest(core=asset("bad")))
    with pytest.raises(ValueError, match="path"):
        receipts.merge(old, old, manifest(core=asset("c"), **{"../bad": asset("d")}))


def test_rebase_uses_staged_redaction_and_keeps_both_generations(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    def git(*args):
        subprocess.run(["git", *args], check=True)
    git("init", "-b", "main")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.org")
    path = Path(receipts.MANIFEST)
    path.parent.mkdir()
    def commit(label, payload):
        path.write_text(json.dumps(payload))
        git("add", ".")
        git("commit", "-m", label)
    commit("base", manifest(core=asset("a")))
    git("switch", "-c", "publisher")
    public = path.parent / "new.json"
    public.write_bytes(b"{}")
    commit("incoming", manifest(core=asset("a"), **{"new.json": asset("c")}))
    git("switch", "main")
    commit("upstream", manifest(core=asset("b")))
    git("switch", "publisher")
    assert subprocess.run(["git", "rebase", "main"]).returncode
    public.write_text("not redacted")
    git("add", "dashboard/new.json")
    with pytest.raises(ValueError, match="Redacted content"):
        receipts.resolve()
    public.write_bytes(b"{}")
    git("add", "dashboard/new.json")
    public.write_text("private local copy")
    receipts.resolve()
    assert json.loads(path.read_text()) == manifest(core=asset("b"), **{"new.json": asset("c")})
    assert public.read_text() == "private local copy"


def test_rebase_combines_only_verified_independent_media_updates(tmp_path, monkeypatch):
    from migrate_dashboard_sources import public_snapshot
    monkeypatch.chdir(tmp_path)
    key = "data/insights/manifest.json"
    def git(*args):
        subprocess.run(["git", *args], check=True, capture_output=True)
    git("init", "-b", "main")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.org")
    folder = Path("dashboard/data/insights")
    folder.mkdir(parents=True)
    objects = {}
    def save_private(doc, indent=None):
        raw = json.dumps(doc, indent=indent).encode()
        digest = hashlib.sha256(raw).hexdigest()
        objects["dashboard-private/objects/" + digest] = raw
        return digest

    class Store:
        def snapshot(self):
            return "commit", dict(objects)

        def restore(self, name, *, records=None):
            return objects[name]

        def publish(self, files, *, expected):
            assert expected == objects
            objects.update(files)

    base = {"generated_at": "2026-12-15", "event_count": 1, "video_count": 1, "letter_count": 5,
            "source_health": {"videos": {"items": 1}, "filings": {"items": 1}},
            "provenance": {"event_triage_summary": {"retained_event_count": 1}},
            "shards": {"videos": "data/insights/videos.json"}}
    marker = json.dumps(public_snapshot(base)).encode()
    (folder / "manifest.json").write_bytes(marker)
    (folder / "videos.json").write_bytes(b'{"video_index":[{}]}')
    path = Path(receipts.MANIFEST)

    def commit(label, data, events):
        current = asset("a", marker)
        current["private_sha256"] = save_private(data, indent=2 if label == "upstream" else None)
        path.write_text(json.dumps(manifest(**{key: current, "data/insights/events.json": asset(events)})))
        (folder / "events.json").write_bytes(b"{}")
        git("add", ".")
        git("commit", "-m", label)

    commit("base", base, "a")
    git("switch", "-c", "intake")
    incoming = {**base, "generated_at": "2026-12-16", "event_count": 17, "letter_count": 9,
                "provenance": {"event_triage_summary": {"retained_event_count": 17}}}
    commit("intake", incoming, "b")
    git("switch", "main")
    (folder / "videos.json").write_bytes(b'{"video_index":[{},{}]}')
    upstream = {**base, "video_count": 2, "source_health": {**base["source_health"],
                "videos": {"items": 2, "note": "private health notes"}}}
    commit("upstream", upstream, "a")
    git("switch", "intake")
    assert subprocess.run(["git", "rebase", "main"]).returncode
    conflicted = path.read_bytes()
    store = Store()
    with monkeypatch.context() as m:
        m.setattr(store, "restore", lambda *a, **kw: b"corrupt")
        with pytest.raises(RuntimeError, match="hash mismatch"):
            receipts.resolve(storage=store)
        assert path.read_bytes() == conflicted
    with monkeypatch.context() as m:
        m.setattr(store, "publish", lambda *a, **kw: None)
        with pytest.raises((KeyError, RuntimeError)):
            receipts.resolve(storage=store)
        assert path.read_bytes() == conflicted
    receipts.resolve(storage=store)
    receipt = json.loads(path.read_bytes())["assets"]
    raw = objects["dashboard-private/objects/" + receipt[key]["private_sha256"]]
    assert hashlib.sha256(raw).hexdigest() == receipt[key]["private_sha256"]
    assert json.loads(raw) == {**incoming, "video_count": 2, "source_health": upstream["source_health"]}
    assert receipt["data/insights/events.json"] == asset("b")
    assert (folder / "manifest.json").read_bytes() == marker
    assert b"private health notes" not in path.read_bytes()
    git("add", receipts.MANIFEST)
    git("-c", "core.editor=true", "rebase", "--continue")


def test_media_patch_refuses_unrelated_edits_or_a_stub():
    base = {"source_health": {"videos": {"items": 3}}, "event_count": 4,
            "provenance": {"event_triage_summary": {"retained_event_count": 4}}}
    incoming = {**base, "letter_count": 6}
    media = {"videos": True, "podcasts": False}
    with pytest.raises(ValueError, match="non-media"):
        receipts.patch_media(base, {**base, "event_count": 21}, incoming, media)
    with pytest.raises(ValueError, match="incomplete"):
        receipts.patch_media(base, base, {}, media)
    assert receipts.patch_media(base, json.loads(json.dumps(base, indent=2)), incoming, media) == incoming


def test_old_sealed_video_publisher_has_new_index_but_unchanged_manifest():
    previous = {"video_count": 1, "source_health": {"videos": {"items": 1}}, "event_count": 135}
    index = {"video_index": [{"has_analysis": True, "claim_count": 2}, {"has_analysis": False}],
             "generated_at": "2026-12-16T04:04:49Z"}
    def read(path):
        assert path == ":0:dashboard/data/insights/videos.json"
        return json.dumps(index)
    with pytest.raises(ValueError, match="media count"):
        receipts.verified_indexes(previous, {"videos": True}, read, legacy=False)
    updated = receipts.verified_indexes(previous, {"videos": True}, read, legacy=True)
    assert updated["video_count"] == 2 and updated["event_count"] == 135
    assert updated["source_health"]["videos"]["items"] == 2
    assert updated["source_health"]["videos"]["with_analysis"] == 1
    assert updated["source_health"]["videos"]["claims"] == 2
    assert previous["video_count"] == 1


def test_legacy_podcast_metadata_follows_the_verified_index():
    previous = {"episode_count": 1, "event_count": 3,
                "source_health": {"podcasts": {"items": 1, "transcript_count": 1}}}
    index = {"generated_at": "2026-12-16T08:46:55Z", "episode_count": 2,
             "podcast_index": [{"has_analysis": True, "claim_count": 3}, {}]}
    def read(path):
        assert path == ":0:dashboard/data/insights/podcasts.json"
        return json.dumps(index)
    updated = receipts.verified_indexes(previous, {"podcasts": True}, read, legacy=True)
    health = updated["source_health"]["podcasts"]
    assert updated["event_count"] == 3
    assert updated["episode_count"] == health["items"] == health["episode_count"] == 2
    assert health["with_analysis"] == 1
    assert health["claims"] == 3
    assert "transcript_count" not in health
    index["episode_count"] = 3
    with pytest.raises(ValueError, match="episode count"):
        receipts.verified_indexes(previous, {"podcasts": True}, read, legacy=True)
