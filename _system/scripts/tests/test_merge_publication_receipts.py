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
