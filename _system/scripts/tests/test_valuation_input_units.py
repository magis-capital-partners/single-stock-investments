"""Unit and share-class regressions at the completed and active forecast boundaries."""
import copy
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import automate_valuation_readiness as readiness
import build_completed_valuations_index as index
from automatic_forecast_model import build, missing_inputs
from refresh_shared_forecasts import calculate
from valuation_input_units import filing_proof_units, reported_share_units


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def facts(shares, accession):
    rows = []
    for period, count in shares.items():
        for field, value in (("ocf", 120_000_000), ("capex", 20_000_000), ("shares", count)):
            rows.append({
                "field": field, "period": period, "value": value, "source_kind": "primary",
                "source_url": "https://data.sec.gov/api/xbrl/companyfacts/CIK" + accession[:10] + ".json",
                "locator": "us-gaap:WeightedAverageNumberOfDilutedSharesOutstanding; " + accession
                           if field == "shares" else field,
                "currency": None if field == "shares" else "USD",
            })
    return {"facts": rows, "model_anchor": "2026-11-01"}


@pytest.mark.parametrize("ticker,accession,reported,actual", [
    ("MCD", "0000063908-26-000035", 716.4, 716_400_000),
    ("LOAR", "0002000178-26-000003", 95_893, 95_893_000),
])
def test_completed_screen_matches_whole_shares(tmp_path, ticker, accession, reported, actual):
    save(tmp_path / index.SVF_PATH, {"as_of": "2026-12-19", "companies": {ticker: {"status": "sync_gap"}}})
    def replay(count):
        save(tmp_path / index.FUNDAMENTALS_DIR / (ticker + ".json"), facts({"2025-12-31": count}, accession))
        return index.build_completed_valuations(tmp_path)["companies"][ticker]["models"][0]

    model = replay(reported)
    assert model["active_status"] == "sync_gap"
    assert model["pv"] == replay(actual)["pv"]


def test_berkshire_alias_uses_class_b_book_value_and_never_an_operating_screen(tmp_path):
    tickers = ("BRK-B", "BRK.B")
    save(tmp_path / index.SVF_PATH, {"as_of": "2026-12-19", "companies": dict.fromkeys(tickers, {})})
    for t in tickers:
        data = facts({"2025-12-31": 1_438_223}, "test")
        assert build(t, data, {}, "2026-12-19") is None
        assert "holding_company_component_forecast_missing" in missing_inputs(t, data, {}, "2026-12-19")
        data["facts"][-1]["field"] = "ordinary_shares"
        data["facts"].append({"field": "equity", "period": "2025-12-31",
                              "value": 1_438_223 * 1_500 * 300, "currency": "USD"})
        save(tmp_path / index.FUNDAMENTALS_DIR / (t + ".json"), data)
        save(tmp_path / index.QUOTES_DIR / (t + ".json"),
             {"quote": {"value": 500, "currency": "USD", "symbol": "BRK-B", "as_of": "2026-12-18"}})
    results = index.build_completed_valuations(tmp_path)["companies"]
    for t in tickers:
        model, = results[t]["models"]
        assert model["method"] == "parent_book_value"
        assert model["source_ref"].endswith("/" + t + ".json")
        assert model["pv"]["base"] == pytest.approx(300 * 1.45 * (1.09 / 1.10)**7)


def test_source_locked_filing_ledger_uses_millions_only_for_money(tmp_path, monkeypatch):
    monkeypatch.setattr(readiness, "ROOT", tmp_path)
    metrics = {k: {"current": v, "unit": "USD"} for k, v in
               {"operating_cash_flow": 12_878_000, "capital_expenditures": 102_000,
                "cash": 52_327_000, "long_term_debt": 18_000}.items()}
    metrics["shares_outstanding"] = {"current": 5_324_849, "unit": "shares"}
    metrics["revenues"] = {"current": 7, "unit": "USD millions"}
    metrics["net_income"] = {"current": 45, "unit": "DKK"}
    save(tmp_path / "AXR/research/evidence/filing_facts_2026-10-23.json", {"metrics": metrics})
    values = {p["field_id"]: p["value"] for p in readiness.build_fact_ledger("AXR", "2026-10-23")["facts"]}
    assert values["normalized_owner_earnings_m"] == pytest.approx(12.776)
    assert values["cash_m"] == 52.327 and values["debt_m"] == 0.018
    assert values["shares_outstanding"] == 5_324_849
    assert values["revenue_m"] == 7
    assert "net_income_m" not in values


def test_loar_excludes_pre_ipo_units_before_checking_split_coverage(tmp_path):
    data = facts({"2023-12-31": 204, "2024-12-31": 91_684, "2025-12-31": 95_893}, "0002000178-26-000003")
    original = copy.deepcopy(data)
    fixed = reported_share_units(data)
    assert data == original and reported_share_units(fixed) == fixed
    assert [p["value"] for p in fixed["facts"] if p["field"] == "shares"] == [91_684_000, 95_893_000]
    other = facts({"2025-12-31": 95_893}, "0002000178-26-000004")
    assert reported_share_units(other) == other

    quote = {"symbol": "LOAR", "price_type": "completed_session_close", "calendar": "XNYS",
             "as_of": "2026-12-18", "currency": "USD", "value": 75, "source_url": "https://example.org/close"}
    actions = {"symbol": "LOAR", "status": "verified", "currency": "USD", "source_url": "https://example.org/actions",
               "coverage_start": "2024-04-25", "first_trade_date": "2024-04-25", "coverage_end": "2026-12-18", "events": []}
    save(tmp_path / index.QUOTES_DIR / "LOAR.json", {"quote": quote, "corporate_actions": actions})
    save(tmp_path / index.FUNDAMENTALS_DIR / "LOAR.json", data)
    forecast = calculate("LOAR", tmp_path, "2026-12-19")
    assert forecast["status"] == "available" and not forecast["capital_actionable"]
    assert forecast["market_sync"]["fundamental_adjustments"][-1]["value"] == 95_893_000
    # A genuine, unverified share history must still block publication.
    data["facts"][2]["value"] = 205
    save(tmp_path / index.FUNDAMENTALS_DIR / "LOAR.json", data)
    blocked = calculate("LOAR", tmp_path, "2026-12-19")
    assert "pre_listing_share_basis_unverified" in {gap["code"] for gap in blocked["gaps"]}


def test_archived_axr_proof_is_corrected_once_without_overwriting_source():
    source = {"ref": "AXR/research/evidence/filing_facts_2026-10-23.json", "locator": "IX fact"}
    amounts = {"owner_earnings": 12_776_000, "cash": 52_327_000, "debt": 18_000}
    inputs = [{"id": k, "value": v, "unit": "USD millions", "source": dict(source)} for k, v in amounts.items()]
    inputs.append({"id": "shares_m", "value": 5.324849, "unit": "million shares"})
    component = {"method": "owner_earnings_reinvestment_dcf", "calculation_proof": {"inputs": inputs}}
    raw = {"ticker": "AXR", "component_valuation_results": {"additive_components": [component]}}
    original = copy.deepcopy(raw)
    fixed = filing_proof_units(raw)
    resolved = fixed["component_valuation_results"]["additive_components"][0]["calculation_proof"]["inputs"]
    assert [p["value"] for p in resolved] == [12.776, 52.327, 0.018, 5.324849]
    assert raw == original and filing_proof_units(fixed) == fixed
    inputs[0]["source"]["ref"] = "different.json"
    assert filing_proof_units(raw) == raw
