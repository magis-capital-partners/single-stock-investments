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


def test_heartbeat_publication_never_stages_hydrated_content(tmp_path):
    bare, repo = tmp_path / "remote", tmp_path / "runner"
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()
    repo.mkdir()
    git("init", "--bare", "-b", "main", str(bare))
    git("init", "-b", "main")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.org")
    git("remote", "add", "origin", str(bare))
    receipts = repo / "_system/data/lane_receipts"
    receipts.mkdir(parents=True)
    (repo/"dashboard.json").write_text("public")
    state = repo / health.STATE_REL
    state.write_text("{}")
    git("add", ".")
    git("commit", "-m", "base")
    git("push", "origin", "main")
    (repo/"dashboard.json").write_text("private")
    (receipts/"market-close.json").write_text("{}")
    for stage in ["pending", "complete"]:
        state.write_text(json.dumps({"validation": stage}))
        subprocess.run(["bash", str(ROOT / "_system/scripts/push_health_receipts.sh")], check=True, cwd=repo,
                       env={**os.environ, "RUNNER_TEMP": tmp_path.as_posix()})
        assert git("show", "origin/main:dashboard.json") == "public"
        assert json.loads(git("show", "origin/main:" + health.STATE_REL.as_posix()))["validation"] == stage
        assert (repo/"dashboard.json").read_text() == "private"
