"""A retained ticker does not give the successor its predecessor's financials."""
import json
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import autonomous_compounders as ac
import build_completed_valuations_index as index
import refresh_shared_forecasts as publisher


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def test_successor_cannot_inherit_a_report_even_during_an_outage(tmp_path):
    old = {"form": "10-Q", "period": "2026-09-30"}
    save(tmp_path / publisher.FUNDAMENTALS / "PBT.json", {
        "report_discovery": {"source_url": "https://data.sec.gov/submissions/CIK0000319654.json"},
        "latest_report": old, "model_anchor": "2026-11-05", "primary_observations": [old],
        "facts": [{"field": "ocf", "period": "2026-09-30", "value": 123, "currency": "USD"}],
    })
    issuer = {"download": {"cik": "2142855"}, "issuer_effective": "2026-12-01"}
    with patch.object(ac._PRIMARY_SEC_CLIENT, "get_json", side_effect=OSError("offline")), \
            patch.object(ac, "provider_facts", side_effect=OSError("offline")):
        publisher.refresh_missing_model_inputs("PBT", issuer, tmp_path, "2026-12-19", {"PBT": issuer})
    current = publisher.read(tmp_path / publisher.FUNDAMENTALS / "PBT.json")
    assert not current.get("facts") and not current.get("latest_report") and not current.get("primary_observations")
    assert current["report_discovery"]["source_url"].endswith("CIK0002142855.json")
    assert current.get("model_anchor") != "2026-11-05"


def test_current_ticker_and_archived_claim_are_separate(tmp_path):
    registry = publisher.read(index.ROOT / "_system/portfolio/registry.json")["holdings"]
    issuer = registry["PBT"]
    assert issuer["download"]["cik"] == "2142855"
    assert issuer["issuer_effective"] == "2026-12-01"
    save(tmp_path / "_system/portfolio/registry.json", {"holdings": {"PBT": issuer}})

    # Use a minimal observation so the test is independent of the market-data checkout.
    quote = {"company_name": "PBT Land and Minerals, Inc.", "symbol": "PBT",
             "currency": "USD", "as_of": "2026-12-18", "value": 25}
    identity = publisher.quote_identity("PBT", issuer, quote, registry)
    assert identity["status"] == "matched_name"
    save(tmp_path / publisher.QUOTES / "PBT.json", {"quote": quote, "identity": identity})
    save(tmp_path / "PBT/research/valuation.json", {
        "ticker": "PBT", "as_of": "2026-06-03", "returns": {"base_irr_pct": -10},
    })
    save(tmp_path / index.SVF_PATH, {"as_of": "2026-12-19"})
    result = publisher.calculate("PBT", tmp_path, "2026-12-19")
    assert "issuer_succession_unreconciled" in {gap["code"] for gap in result["gaps"]}
    assert result["status"] == "identity_gap"
    record = index.build_completed_valuations(tmp_path)["companies"]["PBT"]
    assert record["issuer_effective"] == "2026-12-01"
    assert record["models"][0]["as_of"] == "2026-06-03"
    assert record["models"][0]["irr_pct"]["base"] == -10
