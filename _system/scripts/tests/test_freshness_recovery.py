"""Offline release contracts for receipt checkpoints, ownership and restore."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "_system/scripts"))
import supervise_repository_health as health
import private_storage_io as storage
import research_integrity

NOW = datetime(2026, 12, 15, 14, tzinfo=timezone.utc)


def test_heartbeat_preserves_prior_failure_and_limits_until_two_verified_sweeps(tmp_path):
    state = tmp_path / health.STATE_REL
    state.parent.mkdir(parents=True)
    state.write_text(json.dumps({"schema_version": health.STATE_SCHEMA, "checked_at": "2026-12-01T00:00:00Z",
                                 "feeds_stale": ["old"], "dispatch_log": {"old": {"count": 2}}}))
    config = tmp_path / "_system/graph/graph_sources.json"
    config.parent.mkdir(parents=True)
    config.write_text('{"lanes": [], "data_feeds": {}}')
    result = tmp_path / "summary.json"
    result.write_text('{"written": ["market-close"], "unavailable": []}')
    for _ in range(2):  # the vault was unavailable
        health.checkpoint(tmp_path, result, NOW)
        snapshot = json.loads(state.read_text())
        assert snapshot["validation"] == "pending"
        assert snapshot["verified_sweeps"] == 0
        assert snapshot["feeds_stale"] == ["old"]
        assert snapshot["dispatch_log"]["old"]["count"] == 2
    lane = {"lane": {}, "judged": True, "receipt": {"history_complete": True},
            "workflow_state": "active", "in_flight": False}
    for i in range(3):
        supervisor = health.Supervisor(tmp_path, NOW)
        assert supervisor.may_dispatch("market-close", lane)[0] == (i == 2)
        assert not supervisor.may_dispatch("market-close", dict(lane, judged=False))[0]
        assert not supervisor.may_dispatch("market-close", dict(lane, in_flight=True))[0]
        snapshot.update(validation="complete", verified_sweeps=i+1)
        state.write_text(json.dumps(snapshot))
        health.checkpoint(tmp_path, result, NOW)


def test_pipeline_events_select_just_their_own_job(tmp_path):
    workflow = yaml.safe_load((ROOT / ".github/workflows/data-pipeline.yml").read_text(encoding="utf-8"))
    step = next(s for s in workflow["jobs"]["decide"]["steps"] if s.get("id") == "pick")
    for lane, key in [("news", "news"), ("intake-full", "intake_full"), ("world-model", "world_model"),
                      ("activist", "activist")]:
        event = health.P3_LANE_HEALERS["data-pipeline-"+lane]["event_type"]
        output = tmp_path / lane
        subprocess.run(["bash", "-c", step["run"]], check=True,
                       env={**os.environ, "EVENT_NAME": "repository_dispatch",
                            "EVENT_ACTION": event, "SCHEDULE": "", "GITHUB_OUTPUT": output.as_posix()})
        assert [r for r in output.read_text().splitlines() if r.endswith("=true")] == [key+"=true"]


def test_publication_reuses_only_verified_unchanged_immutable_bytes(tmp_path, monkeypatch):
    for name, value in {"GITHUB_ACTIONS": "true", "RUNNER_TEMP": str(tmp_path), "GITHUB_RUN_ID": "42"}.items():
        monkeypatch.setenv(name, value)
    path = tmp_path / "blob"
    path.write_bytes(b"data")
    entry = {"bytes": 4, "sha256": storage.sha(b"data")}
    name = "dashboard-private/objects/" + "a"*64
    args = (tmp_path, name, entry, path)
    assert not storage.verified_immutable(*args)
    assert storage.verified_immutable(*args, record=True)
    assert storage.verified_immutable(*args)
    path.write_bytes(b"edit")
    assert not storage.verified_immutable(*args)
    assert not storage.verified_immutable(tmp_path, "dashboard-private/manifest.json", entry, path, record=True)


def test_review_queue_resolves_verified_versions_and_rejects_missing_rows(monkeypatch):
    import private_dashboard_assets
    for payload in ({"rows": [{"id": "test"}]}, {}, {"rows": [0]}):
        monkeypatch.setattr(private_dashboard_assets, "read_resolved_json", lambda *_: (payload, True))
        research_integrity.review_candidates.cache_clear()
        if payload.get("rows") == [{"id": "test"}]:
            assert research_integrity.review_candidates() == ({"id": "test"},)
        else:
            with pytest.raises(RuntimeError, match="review queue"):
                research_integrity.review_candidates()
    research_integrity.review_candidates.cache_clear()


def test_heartbeat_publication_never_stages_hydrated_content(tmp_path, monkeypatch):
    import base64
    import push_health_receipts as push

    repo = tmp_path / "runner"
    receipts = repo / push.LANES
    receipts.mkdir(parents=True)
    def git(*args):
        subprocess.run(["git", *args], cwd=repo, check=True)
    git("init", "-b", "main")
    state = repo / push.STATE
    state.write_bytes(b"{}")
    (repo/"dashboard.json").write_text("public")
    git("add", ".")
    git("-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "-m", "base")
    (repo/"dashboard.json").write_text("private")
    lane = receipts/"market-close.json"
    lane.write_bytes(b"{}")
    remote = {push.STATE: b"{}"}
    heads = iter(["first", "raced", "pending", "complete", "overlap"])
    commits = []

    def mock_api(query, **args):
        if query == push.HEAD:
            return {"repository": {"ref": {"target": {"oid": next(heads)}}}}
        if query == push.FILES:
            return {"repository": {"supervisor": {"oid": push.blob_id(remote[push.STATE])},
                                   "receipts": {"entries": [
                                       {"name": Path(k).name, "oid": push.blob_id(v), "mode": 33188}
                                       for k, v in remote.items() if k.startswith(push.LANES)]}}}
        assert query == push.PUBLISH
        changes = args["input"]
        assert changes["branch"] == {"repositoryNameWithOwner": "test/repo", "branchName": "main"}
        if changes["expectedHeadOid"] == "first":
            raise RuntimeError("main advanced")
        commits.append(changes["expectedHeadOid"])
        for entry in changes["fileChanges"]["additions"]:
            remote[entry["path"]] = base64.b64decode(entry["contents"])
        return {"createCommitOnBranch": {"commit": {"oid": "published"}}}

    monkeypatch.setattr(push, "api", mock_api)
    monkeypatch.setattr(push.time, "sleep", lambda *_: None)
    def publish():
        push.publish(repo, tmp_path / "checkpoint.json", "test/repo")

    for stage in ["pending", "complete", "complete"]:
        state.write_text(json.dumps({"validation": stage}))
        publish()
        assert set(remote) == {push.STATE, push.LANES + "/market-close.json"}
        assert json.loads(remote[push.STATE])["validation"] == stage
        assert (repo/"dashboard.json").read_text() == "private"
    assert commits == ["raced", "pending"]
    remote[push.STATE] = b'{"newer":true}'
    with pytest.raises(ValueError, match="concurrently"):
        publish()
    lane.unlink()
    with pytest.raises(RuntimeError, match="Incomplete"):
        publish()
