"""The letter-only publish job has no ticker trees to rebuild."""
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build_dashboard_shards as shards


@pytest.fixture
def release(tmp_path, monkeypatch):
    import check_media_analysis_freshness
    import refresh_research_integrity

    monkeypatch.setattr(check_media_analysis_freshness, "note_observed_counts", lambda *_: None)
    monkeypatch.setattr(refresh_research_integrity, "reconcile_insight_payload", lambda doc: doc)
    data = tmp_path / "data"
    (data / "insights").mkdir(parents=True)
    doc = dict(generated_at="2026-12-15T16:00:00Z", source_health={"letters": {"items": 1}},
               provenance={"event_triage_summary": {}}, letter_count=1, letter_index=[{"id": 1}],
               events=[], events_by_ticker={}, fund_registry=[{}], consensus={"ok": 1},
               fund_profiles={"a": {}}, by_ticker={"T": []}, ticker_discussants={"T": []})
    (data / "insights.json").write_text(json.dumps(doc))
    return data, doc


def test_letter_only_build_writes_a_consistent_generation_and_leaves_media_alone(release):
    data, doc = release
    media = data / "insights/podcasts.json"
    media.write_text('{"generated_at":"2026-12-14T00:00:00Z"}')
    shards.publish_letter_insights(data)
    for name in ("manifest", "letters", "registry", "consensus", "profiles", "tickers", "events"):
        value = json.loads((data / "insights" / f"{name}.json").read_text())
        assert value["generated_at"] == doc["generated_at"]
    assert json.loads(media.read_text())["generated_at"] == "2026-12-14T00:00:00Z"
    assert not (data / "core.json").exists()
    assert not (data / "tickers").exists()


def test_incomplete_or_older_insights_cannot_replace_current_shards(release):
    data, doc = release
    letters = data / "insights/letters.json"
    letters.write_text('{"generated_at":"2026-12-16T00:00:00Z"}')
    with pytest.raises(ValueError, match="regress"):
        shards.publish_letter_insights(data)
    doc["letter_count"] = 3
    (data / "insights.json").write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="count"):
        shards.publish_letter_insights(data)
    assert json.loads(letters.read_text())["generated_at"] == "2026-12-16T00:00:00Z"
    assert not (data / "insights/manifest.json").exists()


def test_sparse_publication_selects_the_letter_writer():
    workflow = (Path(__file__).resolve().parents[3] / ".github/workflows/letter-backfill.yml").read_text(encoding="utf-8")
    assert "python _system/scripts/build_dashboard_shards.py --publish-letter-insights" in workflow
