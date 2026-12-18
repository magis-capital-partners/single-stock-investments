from __future__ import annotations

import json
from pathlib import Path

import pytest

from _system.scripts import build_cloudflare_pages_site as builder
from _system.scripts import validate_dashboard_data as validator


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_oversized_kpi_publication_keeps_all_observations(tmp_path, monkeypatch):
    source, output = tmp_path / "dashboard", tmp_path / "site"
    _write_json(source / "data/core.json", {"tickers": []})
    _write_json(source / "data/insights/manifest.json", {})
    (source / "index.html").write_text("<!doctype html>")
    doc = {"by_ticker": {"AAA": [{"text": "KPI   trend", "value": 3}] * 2500}}
    rel = "data/kpi_trends.json"
    original = json.dumps(doc, indent=4).encode()
    (source / rel).write_bytes(original)
    monkeypatch.setattr(builder, "ROOT", tmp_path)
    builder.build(source, output, 100_000)
    assert (output / rel).stat().st_size < 100_000 < len(original)
    assert (source / rel).read_bytes() == original
    assert json.loads((output / rel).read_bytes()) == doc


def test_pages_uses_compact_ticker_size_without_changing_the_source(tmp_path, monkeypatch):
    source = tmp_path / "dashboard"
    output = tmp_path / "site"
    ticker = Path("data/tickers/TEST.json")
    payload = {"ticker": "TEST", "detail": [[0]] * 120_000, "note": "Keep \n  this text"}
    _write_json(source / "data/core.json", {"tickers": ["TEST"]})
    _write_json(source / "data/insights/manifest.json", {})
    _write_json(source / ticker, payload)
    (source / "index.html").write_text("<!doctype html>", encoding="utf-8")
    pretty = json.dumps(payload, indent=2).encode()
    (source / ticker).write_bytes(pretty)
    assert len(pretty) > 2_000_000
    monkeypatch.setattr(builder, "ROOT", tmp_path)
    monkeypatch.setattr(builder, "DEFAULT_SOURCE", source)

    builder.build(source, output)

    assert (source / ticker).read_bytes() == pretty
    assert (output / ticker).stat().st_size <= 2_000_000
    assert json.loads((output / ticker).read_bytes()) == payload
    assert not validator.ticker_shard_exceeds_budget(source / ticker, deploy_only=True)
    assert validator.ticker_shard_exceeds_budget(source / ticker, deploy_only=False)

    _write_json(source / ticker, {"ticker": "TEST", "detail": "a" * 2_000_000})
    assert validator.ticker_shard_exceeds_budget(source / ticker, deploy_only=True)
    with pytest.raises(RuntimeError, match="Ticker shard exceeds 2.0 MB"):
        builder.build(source, output)


def test_private_sleeve_snapshots_are_never_deployed(tmp_path: Path, monkeypatch) -> None:
    source = tmp_path / "dashboard"
    output = tmp_path / "site"
    source.mkdir()
    (source / "index.html").write_text("<!doctype html>", encoding="utf-8")
    _write_json(source / "data" / "core.json", {"tickers": ["TEST"]})
    _write_json(source / "data" / "tickers" / "TEST.json", {"ticker": "TEST"})
    _write_json(source / "data" / "insights" / "manifest.json", {"schema": 1})
    _write_json(source / "data" / "sleeves_drew.json", {"positions": [{"ticker": "SECRET"}]})
    _write_json(source / "data" / "sleeves_michael.json", {"positions": [{"ticker": "SECRET"}]})
    _write_json(source / "data" / "sleeves_future_owner.json", {"positions": [{"ticker": "SECRET"}]})
    _write_json(source / "data" / "portfolio" / "latest.json", {"positions": [{"ticker": "SECRET"}]})
    (source / "original.pdf").write_bytes(b"private original")
    (source / "extract.txt").write_text("private extract", encoding="utf-8")
    _write_json(source / "data" / "dashboard_data.json", {"tickers": ["TEST"]})
    _write_json(source / "data" / "insights.json", {"events": []})

    monkeypatch.setattr(builder, "ROOT", tmp_path)
    monkeypatch.setattr(builder, "DEFAULT_SOURCE", source)
    report = builder.build(source, output)

    assert not (output / "data" / "sleeves_drew.json").exists()
    assert not (output / "data" / "sleeves_michael.json").exists()
    assert not (output / "data" / "sleeves_future_owner.json").exists()
    assert not (output / "data" / "portfolio" / "latest.json").exists()
    reasons = {row["path"]: row["reason"] for row in report["excluded"]}
    assert reasons["data/sleeves_drew.json"] == "private account artifact"
    assert reasons["data/sleeves_michael.json"] == "private account artifact"
    assert not (output / "original.pdf").exists()
    assert not (output / "extract.txt").exists()
    assert not (output / "data" / "dashboard_data.json").exists()
    assert not (output / "data" / "insights.json").exists()
    assert (output / "data" / "insights" / "manifest.json").is_file()
    assert json.loads((output / "_routes.json").read_text()) == {"version": 1, "include": ["/*"], "exclude": []}
    assert "public, max-age" not in (output / "_headers").read_text()


def test_asset_versions_are_stamped_from_content(tmp_path: Path) -> None:
    """A hand-written ?v= only changes when someone remembers; a hash cannot go stale.

    insights-viz.js once shipped a fix under a stamp last touched a week
    earlier, so returning browsers kept serving the cached, broken file.
    """
    site = tmp_path / "site"
    site.mkdir()
    (site / "app.js").write_text("console.log(1)", encoding="utf-8")
    (site / "app.css").write_text("body{}", encoding="utf-8")
    (site / "index.html").write_text(
        '<link href="app.css?v=handwritten" rel="stylesheet">'
        '<script src="app.js?v=handwritten"></script>'
        '<script src="https://cdn.example.com/chart.js?v=4.4.1"></script>',
        encoding="utf-8",
    )

    stamped = builder.stamp_asset_versions(site)
    first = (site / "index.html").read_text(encoding="utf-8")

    assert stamped == 2
    assert "?v=handwritten" not in first
    # Remote assets are left exactly as authored.
    assert "https://cdn.example.com/chart.js?v=4.4.1" in first

    # Same bytes, same stamp: caching still works across rebuilds.
    builder.stamp_asset_versions(site)
    assert (site / "index.html").read_text(encoding="utf-8") == first

    # Changed bytes, changed stamp: the fix reaches the browser.
    (site / "app.js").write_text("console.log(2)", encoding="utf-8")
    builder.stamp_asset_versions(site)
    assert (site / "index.html").read_text(encoding="utf-8") != first


def test_published_buyback_histories_are_bundled_and_old_snapshots_are_omitted(tmp_path: Path) -> None:
    site = tmp_path / "site"
    current = "a" * 20
    retired = "b" * 20
    _write_json(site / "data" / "buyback_manifest.json", {"snapshot_id": current})
    first = {"issuer_id": "cik:1", "series": {"actual": [1]}}
    second = {"issuer_id": "cik:2", "series": {"actual": [2]}}
    _write_json(site / "data" / "buyback_snapshots" / current / "companies.json", {"companies": []})
    _write_json(site / "data" / "buyback_snapshots" / current / "details" / "cik_1.json", first)
    _write_json(site / "data" / "buyback_snapshots" / current / "details" / "cik_2.json", second)
    _write_json(site / "data" / "buyback_snapshots" / retired / "companies.json", {"companies": ["retired"]})
    _write_json(site / "data" / "buyback_snapshots" / retired / "details" / "cik_9.json", {"issuer_id": "cik:9"})

    packed = builder.pack_published_buyback_details(site, max_bytes=180)

    assert packed["packed_details"] == 2
    assert packed["detail_bundles"] == 2
    assert packed["omitted_snapshots"] == [retired]
    assert not (site / "data" / "buyback_snapshots" / retired).exists()
    assert not (site / "data" / "buyback_snapshots" / current / "details").exists()
    assert (site / "data" / "buyback_snapshots" / current / "companies.json").is_file()
    mapping = json.loads((site / "data" / "buyback_snapshots" / current / "detail_bundles.json").read_text())
    assert set(mapping) == {
        f"buyback_snapshots/{current}/details/cik_1.json",
        f"buyback_snapshots/{current}/details/cik_2.json",
    }
    restored = {}
    for relative, bundle in mapping.items():
        body = json.loads((site / "data" / bundle).read_text(encoding="utf-8"))
        restored[relative] = body["assets"][relative]
        assert (site / "data" / bundle).stat().st_size <= 180
    assert restored[f"buyback_snapshots/{current}/details/cik_1.json"] == first
    assert restored[f"buyback_snapshots/{current}/details/cik_2.json"] == second


def test_buyback_detail_names_outside_the_reader_pattern_stop_the_build(tmp_path: Path) -> None:
    site = tmp_path / "site"
    current = "c" * 20
    _write_json(site / "data" / "buyback_manifest.json", {"snapshot_id": current})
    (site / "data" / "buyback_snapshots" / current / "details").mkdir(parents=True)
    (site / "data" / "buyback_snapshots" / current / "details" / "notes.txt").write_text("no", encoding="utf-8")

    try:
        builder.pack_published_buyback_details(site)
    except RuntimeError as exc:
        assert "published name pattern" in str(exc)
    else:
        raise AssertionError("unexpected detail names were packed")


def test_stamping_leaves_missing_assets_alone(tmp_path: Path) -> None:
    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text('<script src="gone.js?v=keepme"></script>', encoding="utf-8")
    assert builder.stamp_asset_versions(site) == 0
    assert "?v=keepme" in (site / "index.html").read_text(encoding="utf-8")


def test_oversized_letters_shard_is_slimmed_and_jsonl_histories_ship(tmp_path: Path, monkeypatch) -> None:
    source = tmp_path / "dashboard"
    output = tmp_path / "site"
    source.mkdir()
    (source / "index.html").write_text("<!doctype html>", encoding="utf-8")
    _write_json(source / "data" / "core.json", {"tickers": [{"ticker": "TEST"}]})
    _write_json(source / "data" / "tickers" / "TEST.json", {"ticker": "TEST"})
    _write_json(
        source / "data" / "insights" / "manifest.json",
        {"schema": 1, "shards": {"letters": "data/insights/letters.json", "consensus": "data/insights/consensus.json"}},
    )
    _write_json(source / "data" / "insights" / "consensus.json", {"consensus": []})
    big_text = "x" * 9_000_000
    _write_json(
        source / "data" / "insights" / "letters.json",
        {"letter_index": [{"id": "L1", "fund": "Oakcliff", "quarter": "2026Q3", "summary": "Keep summary", "full_text": big_text}]},
    )
    (source / "data" / "vol_metrics_history.jsonl").write_text('{"session_date":"2026-12-16","vix":15.2}\n', encoding="utf-8")

    monkeypatch.setattr(builder, "ROOT", tmp_path)
    monkeypatch.setattr(builder, "DEFAULT_SOURCE", source)
    builder.build(source, output)

    shipped_letters = json.loads((output / "data" / "insights" / "letters.json").read_text(encoding="utf-8"))
    assert shipped_letters["letter_index"][0]["summary"] == "Keep summary"
    assert "full_text" not in shipped_letters["letter_index"][0]
    assert (output / "data" / "vol_metrics_history.jsonl").is_file()


def test_oversized_profiles_and_tickers_shards_compact_under_limit(tmp_path: Path, monkeypatch) -> None:
    source = tmp_path / "dashboard"
    output = tmp_path / "site"
    source.mkdir()
    (source / "index.html").write_text("<!doctype html>", encoding="utf-8")
    _write_json(source / "data" / "core.json", {"tickers": [{"ticker": "CPRT"}]})
    _write_json(source / "data" / "tickers" / "CPRT.json", {"ticker": "CPRT"})
    _write_json(
        source / "data" / "insights" / "manifest.json",
        {
            "schema": 1,
            "shards": {
                "profiles": "data/insights/profiles.json",
                "tickers": "data/insights/tickers.json",
            },
        },
    )
    long_essay = "y" * 15_000
    _write_json(
        source / "data" / "insights" / "profiles.json",
        {
            "fund_profiles": {
                "oakcliff": {
                    "fund_id": "oakcliff",
                    "fund": "Oakcliff",
                    "letters": [
                        {"quarter": "2026Q3", "lead_summary": "Latest summary", "positions": [{"ticker": "CPRT", "action": "added", "commentary": long_essay}]},
                        {"quarter": "2026Q2", "lead_summary": long_essay, "risks": [long_essay], "positions": [{"ticker": "CPRT", "action": "held", "thesis": long_essay}]},
                    ],
                }
            }
        },
    )
    _write_json(
        source / "data" / "insights" / "tickers.json",
        {
            "by_ticker": {
                "CPRT": [
                    {"title": "Insider buy", "claim": long_essay, "as_of": f"2026-10-{d:02d}", "materiality_components": {"raw": long_essay}}
                    for d in range(1, 30)
                ]
            },
            "ticker_discussants": {"CPRT": ["Oakcliff"]},
        },
    )

    monkeypatch.setattr(builder, "ROOT", tmp_path)
    monkeypatch.setattr(builder, "DEFAULT_SOURCE", source)
    builder.build(source, output, max_file_bytes=40_000)

    prof = json.loads((output / "data" / "insights" / "profiles.json").read_text(encoding="utf-8"))
    assert prof["fund_profiles"]["oakcliff"]["letters"][0]["lead_summary"] == "Latest summary"
    assert "risks" not in prof["fund_profiles"]["oakcliff"]["letters"][1]
    assert len(prof["fund_profiles"]["oakcliff"]["letters"][1]["positions"][0]["commentary"]) <= 220
    tk_doc = json.loads((output / "data" / "insights" / "tickers.json").read_text(encoding="utf-8"))
    assert len(tk_doc["by_ticker"]["CPRT"]) <= 15
    assert tk_doc["ticker_discussants"]["CPRT"] == ["Oakcliff"]




def test_coverage_bundles_reproduce_every_packet_byte_and_remain_private(tmp_path):
    from _system.scripts.validate_portfolio_private_boundary import validate

    directory = tmp_path / "data/shorts_coverage_packets"
    directory.mkdir(parents=True)
    files = {c + "0" * 21 + ".json": ('{ "key":"\\u0061", "value": 1.00, "tag":"' + c + '"}\r\n').encode()
             for c in ("ab1", "ab2", "de1")}
    for name, raw in files.items():
        (directory / name).write_bytes(raw)
    assert builder.pack_coverage_packets(tmp_path) == {"packets": 3, "bundles": 2}
    assert not list(directory.glob("*.json"))
    root = tmp_path / "data/shorts_coverage_bundles"
    for name, raw in files.items():
        payload = json.loads((root / (name[:2] + ".json")).read_bytes())
        assert payload[name].encode() == raw
    assert validate(tmp_path, ("ab1",))


def test_pack_failure_preserves_unpacked_packets(tmp_path):
    directory = tmp_path / "data/shorts_coverage_packets"
    directory.mkdir(parents=True)
    paths = [directory / (c * 24 + ".json") for c in ("a", "b")]
    paths[0].write_bytes(b"{}")
    paths[1].write_bytes(b'{"long": "' + b"a" * 100 + b'"}')
    with pytest.raises(ValueError, match="exceeds"):
        builder.pack_coverage_packets(tmp_path, max_bytes=60)
    assert all(path.exists() for path in paths)
