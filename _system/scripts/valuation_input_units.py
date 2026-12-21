"""Source-bound unit conversions applied before modeling. Keep the source files intact."""
from __future__ import annotations

from copy import deepcopy

# The Companyfacts tag says "shares", but these observations use the displayed
# scale of the income statement. Match the filing, period AND reported number
# so a restatement or a corrected provider feed is never multiplied again.
# https://www.sec.gov/Archives/edgar/data/63908/000006390826000035/mcd-20251231.htm
# https://www.sec.gov/Archives/edgar/data/63908/000006390824000072/mcd-20231231.htm
# https://www.sec.gov/Archives/edgar/data/2000178/000200017826000003/ck0002000178-20251231.htm
_DILUTED = "us-gaap:WeightedAverageNumberOfDilutedSharesOutstanding; "
_STATEMENTS = {
    "0000063908-24-000072": (1_000_000, {"2021-12-31": 751.8}),
    "0000063908-25-000012": (1_000_000, {"2022-12-31": 741.3}),
    "0000063908-26-000035": (1_000_000, {"2023-12-31": 732.3, "2024-12-31": 721.9, "2025-12-31": 716.4}),
    "0002000178-26-000003": (1_000, {"2024-12-31": 91_684, "2025-12-31": 95_893}),
}


def reported_share_units(data: dict) -> dict:
    """Resolve statement units before choosing the share history or checking splits."""
    rows = list(data.get("facts") or [])
    for i, row in enumerate(rows):
        if row.get("field") != "shares" or row.get("source_kind") != "primary":
            continue
        locator = row.get("locator") or ""
        if not locator.startswith(_DILUTED):
            continue
        accession = locator[len(_DILUTED):]
        if accession not in _STATEMENTS:
            continue
        period, value = row.get("period"), row.get("value")
        if (accession, period, value) == ("0002000178-26-000003", "2023-12-31", 204):
            # Loar's pre-IPO comparator is common units. The common share row says N/A.
            rows[i] = {**row, "field": "pre_ipo_common_units"}
            continue
        scale, reported = _STATEMENTS[accession]
        if period in reported and value == reported[period]:
            rows[i] = {**row, "value": round(value * scale), "reported_value": value,
                       "locator": f"{locator}; statement shares x {scale}"}
    return {**data, "facts": rows} if rows else data


def filing_proof_units(valuation: dict) -> dict:
    """Repair the archived AXR template whose three dollar facts were labeled millions.

    FY2026 cash from operations $12,878,000 less capex $102,000, cash
    $52,327,000, notes $18,000. The denominator is already in millions.
    https://www.sec.gov/Archives/edgar/data/6207/000110465926086659/axr-20260430x10k.htm
    """
    if valuation.get("ticker") != "AXR" or valuation.get("underwriting"):
        return valuation
    source = "AXR/research/evidence/filing_facts_2026-10-23.json"
    amounts = {"owner_earnings": 12_878_000 - 102_000, "cash": 52_327_000, "debt": 18_000}
    components = (valuation.get("component_valuation_results") or {}).get("additive_components") or []
    if len(components) != 1 or components[0].get("method") != "owner_earnings_reinvestment_dcf":
        return valuation
    inputs = (components[0].get("calculation_proof") or {}).get("inputs") or []
    dollars = {p["id"]: p.get("value") for p in inputs if p.get("unit") == "USD millions"
               and (p.get("source") or {}).get("ref") == source}
    if dollars != amounts:
        return valuation
    result = deepcopy(valuation)
    for p in result["component_valuation_results"]["additive_components"][0]["calculation_proof"]["inputs"]:
        if p["id"] in amounts:
            p["value"] /= 1_000_000
            p["source"]["locator"] += "; USD converted to millions"
    return result
