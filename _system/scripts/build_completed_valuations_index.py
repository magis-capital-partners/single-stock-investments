#!/usr/bin/env python3
"""Compile every completed valuation across the repository into a compact provenance index.

Active publication in ``valuation_forecast.py`` / ``research-data.js`` withholds
estimates whenever a newer filing arrives (`sync_gap`), an SOTP/NAV component has
no explicit realization date (`realization_timing_missing`), or a session quote
crosses its daily `valid_until` boundary. That gate protects active rankings,
but without a separate provenance ledger it hides hundreds of completed models.

This builder evaluates and indexes all completed valuation artifacts on disk
without relaxing ``shared_valuation_forecasts.json`` or ``human_decision.json``:

1. ``independent_underwriting``: compiled author+challenger underwritings.
2. ``stock_specific_contract`` / ``component_proof``: valid ``calculation_proof``
   component models (including ``present_value_today`` SOTP/NAV/optionality
   proofs whose IRR is intentionally unavailable).
3. ``cashflow_forecast``: adapted full per-share cash-flow schedules
   (``legacy_forecast_model``) repriced on verified split-adjusted quotes.
4. ``first_pass_screen``: deterministic first-pass operating screens in
   ``shared_valuation_forecasts.json``.
5. ``marvin_reference``: ``valuation.json`` / ``deep_dive_*.md`` reference
   valuations (explicitly marked ``reference_only: True``).
"""
from __future__ import annotations

import argparse
import copy
import json
from collections import Counter
from datetime import timedelta
from pathlib import Path

from atomic_io import write_json_if_changed
from automatic_forecast_model import build as build_auto_forecast
from calculation_proof import evaluate_calculation_proof
from legacy_forecast_model import build as build_legacy_forecast
from valuation_forecast import CASES, _component_rows, _day, _irr, _money, _npv, number
from valuation_share_basis import (
    BasisGap,
    history_start,
    normalize_fundamentals,
    normalize_model,
    validate_market,
)

ROOT = Path(__file__).resolve().parents[2]
OUT_PATH = Path("dashboard/data/completed_valuations.json")
SVF_PATH = Path("_system/data/shared_valuation_forecasts.json")
QUOTES_DIR = Path("_system/reference/market-data/valuation_quotes")
FUNDAMENTALS_DIR = Path("_system/reference/market-data/valuation_fundamentals")
LISTING_RATIOS_PATH = Path("_system/reference/valuation_listing_ratios.json")

TIER_PRIORITY = {
    "independent_underwriting": 0,
    "stock_specific_contract": 1,
    "component_proof": 2,
    "cashflow_forecast": 3,
    "first_pass_screen": 4,
    "marvin_reference": 5,
}

TIER_LABELS = {
    "independent_underwriting": "Underwritten",
    "stock_specific_contract": "Stock-specific proof",
    "component_proof": "Component proof",
    "cashflow_forecast": "Cash-flow model",
    "first_pass_screen": "1st-pass screen",
    "marvin_reference": "Marvin deep dive (ref)",
}


def _read_json(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("private_snapshot") is not True:
            return data
    except (OSError, ValueError, TypeError):
        return {}
    return {}


def _round_case_map(values: dict | None, digits: int = 4) -> dict | None:
    if not isinstance(values, dict):
        return None
    out = {}
    for case in CASES:
        val = number(values.get(case))
        out[case] = round(val, digits) if val is not None else None
    return out if any(v is not None for v in out.values()) else None


def _latest_deep_dive(research_dir: Path) -> dict | None:
    if not research_dir.is_dir():
        return None
    dives = sorted(research_dir.glob("deep_dive_*.md"))
    if not dives:
        return None
    latest = dives[-1]
    stem = latest.stem.replace("deep_dive_", "")
    rel = latest.relative_to(research_dir.parents[1]).as_posix()
    return {"date": stem[:10], "ref": rel}


def _verified_quote_bundle(root: Path, ticker: str) -> tuple[dict, dict, dict | None]:
    cached = _read_json(root / QUOTES_DIR / f"{ticker}.json")
    identity = cached.get("identity") or {}
    if identity.get("status") == "mismatch":
        return {"identity_status": "mismatch"}, {}, None
    quote = dict(cached.get("quote") or {})
    actions = copy.deepcopy(cached.get("corporate_actions") or {})
    fx = cached.get("fx") if isinstance(cached.get("fx"), dict) else None
    return quote, actions, fx


def _evaluate_additive_components(
    valuation: dict,
    quote: dict,
    actions: dict,
    fx: dict | None,
) -> dict | None:
    components = (valuation.get("component_valuation_results") or {}).get("additive_components") or []
    if not components or quote.get("identity_status") == "mismatch":
        return None

    working = copy.deepcopy(valuation)
    price = number(quote.get("value"))
    price_as_of = quote.get("as_of")
    quote_currency = quote.get("currency")
    share_verified = False

    if actions and quote and price is not None:
        try:
            start = history_start(working, {})
            validate_market(actions, quote, start)
            if not actions.get("normalization_error"):
                working, _ = normalize_model(working, actions, quote)
                components = (working.get("component_valuation_results") or {}).get("additive_components") or []
                share_verified = True
        except (BasisGap, KeyError, TypeError, ValueError):
            share_verified = False

    if not share_verified:
        inputs = working.get("inputs") or {}
        snap_quote = (working.get("market_snapshot") or {}).get("quote") or {}
        fallback_price = number(inputs.get("price"))
        if fallback_price is None:
            fallback_price = number(snap_quote.get("value"))
        price = fallback_price
        price_as_of = inputs.get("price_as_of") or snap_quote.get("as_of") or working.get("as_of")
        quote_currency = inputs.get("currency") or snap_quote.get("currency") or quote_currency

    methodology = working.get("valuation_methodology") or {}
    model_day = _day(methodology.get("forecast_as_of") or working.get("as_of"))
    today = _day(price_as_of) or model_day
    elapsed = ((today - model_day).days / 365.25) if (today and model_day and today >= model_day) else 0.0

    scalar_pv = {c: 0.0 for c in CASES}
    currencies: set[str] = set()
    schedules: dict[str, list[dict]] = {c: [] for c in CASES}
    timed_ok = bool(model_day and today and today >= model_day)

    for comp in components:
        proof = comp.get("calculation_proof") or {}
        unit = str(proof.get("output_unit") or "").strip()
        if not ("per share" in unit.lower().replace("_", " ") or "per unit" in unit.lower().replace("_", " ")):
            return None
        if len(unit) >= 3 and unit[:3].isalpha():
            currencies.add(unit[:3].upper())
        evaluated = evaluate_calculation_proof(proof)
        if evaluated.get("status") != "valid":
            return None
        outputs = evaluated.get("outputs") or {}
        for case in CASES:
            val = number(outputs.get(case))
            if val is None:
                return None
            scalar_pv[case] += val
            if timed_ok:
                try:
                    local_meth = methodology if len(components) == 1 else {}
                    rows, _pv, _rate, _sources = _component_rows(comp, case, model_day, local_meth)
                    for r in rows:
                        instant = r["timing"] == "immediate_net_asset_settlement"
                        rem = 0.0 if instant else r["year"] - elapsed
                        if rem < 0:
                            continue
                        schedules[case].append(
                            {
                                **r,
                                "year": rem,
                                "date": (
                                    today if instant else model_day + timedelta(days=round(r["year"] * 365.25))
                                ).isoformat(),
                            }
                        )
                except Exception:  # noqa: BLE001 -- Untimed SOTP/NAV components retain scalar PV only.
                    timed_ok = False

    if len(currencies) > 1:
        return None
    rep_currency = next(iter(currencies), None) or quote_currency or "USD"
    fx_factor = 1.0
    out_currency = rep_currency
    if quote_currency and rep_currency and quote_currency != rep_currency:
        conv = number((fx or {}).get("value"))
        if (
            conv
            and conv > 0
            and (fx or {}).get("from_currency") == rep_currency
            and (fx or {}).get("to_currency") == quote_currency
        ):
            fx_factor = conv
            out_currency = quote_currency
        else:
            # Keep PV in reporting currency; do not compare against mismatched quote currency.
            price = None

    pv_out = {c: _money(scalar_pv[c] * fx_factor) for c in CASES}
    irr_out = None
    entry_12 = None
    horizon_years = methodology.get("horizon_years")

    if timed_ok and all(schedules[c] for c in CASES):
        if fx_factor != 1.0:
            schedules = {
                c: [{**r, "amount_per_share": r["amount_per_share"] * fx_factor} for r in rows]
                for c, rows in schedules.items()
            }
        pv_out = {c: _money(_npv(schedules[c])) for c in CASES}
        entry_12_val = _npv(schedules["base"], 0.12)
        entry_12 = round(_money(entry_12_val), 4) if entry_12_val > 0 else None
        horizon_years = round(max((r["year"] for rows in schedules.values() for r in rows), default=0.0), 2)
        if price is not None and price > 0:
            irrs = {c: _irr(price, schedules[c]) for c in CASES}
            if irrs.get("base") is not None:
                irr_out = _round_case_map(irrs, 2)

    if any(pv_out[c] < 0 for c in CASES) and pv_out["base"] <= 0:
        return None

    return {
        "pv": _round_case_map(pv_out, 4),
        "irr_pct": irr_out,
        "entry_12pct": entry_12,
        "currency": out_currency,
        "price_used": round(price, 4) if (price is not None and price > 0) else None,
        "price_as_of": price_as_of,
        "share_basis_verified": share_verified,
        "output_basis": "dated_cashflows" if irr_out is not None else "present_value_today",
        "horizon_years": horizon_years,
    }


def _extract_marvin_reference(valuation: dict, dive: dict | None) -> dict | None:
    if not valuation and not dive:
        return None
    irr_val = number(valuation.get("implied_return"))
    if irr_val is None and isinstance(valuation.get("irr"), dict):
        irr_val = number(valuation["irr"].get("base"))
    if irr_val is None and isinstance(valuation.get("outputs"), dict):
        irr_val = number(valuation["outputs"].get("implied_irr") or valuation["outputs"].get("base_irr"))
    if irr_val is not None and abs(irr_val) <= 1.5 and valuation.get("method") == "full":
        # Convert decimal ratio to percentage points when stored as a fraction.
        irr_val = irr_val * 100.0

    fv = number(valuation.get("fair_value") or valuation.get("base_value_per_share"))
    if fv is None and isinstance(valuation.get("nav_overlay"), dict):
        fv = number(valuation["nav_overlay"].get("nav_per_share") or valuation["nav_overlay"].get("base_per_share"))
    if fv is None and isinstance(valuation.get("segment_build"), dict):
        fv = number(valuation["segment_build"].get("equity_value_per_share"))

    if irr_val is None and fv is None and not dive:
        return None
    inputs = valuation.get("inputs") or {}
    return {
        "tier": "marvin_reference",
        "label": TIER_LABELS["marvin_reference"],
        "reference_only": True,
        "as_of": valuation.get("as_of") or (dive or {}).get("date"),
        "method": valuation.get("valuation_mode") or valuation.get("method") or "deep_dive",
        "currency": inputs.get("currency") or "USD",
        "pv": {"low": None, "base": round(fv, 4), "high": None} if fv is not None else None,
        "irr_pct": {"low": None, "base": round(irr_val, 2), "high": None} if irr_val is not None else None,
        "price_used": number(inputs.get("price")),
        "price_as_of": inputs.get("price_as_of") or valuation.get("as_of"),
        "deep_dive_date": (dive or {}).get("date"),
        "source_ref": (dive or {}).get("ref") or (f"{valuation.get('ticker')}/research/valuation.json" if valuation.get("ticker") else None),
    }


def build_completed_valuations(root: Path = ROOT) -> dict:
    svf = _read_json(root / SVF_PATH)
    svf_companies = svf.get("companies") or {}
    reg = _read_json(root / "_system/portfolio/registry.json").get("holdings") or {}
    listing_ratios = _read_json(root / LISTING_RATIOS_PATH).get("listings") or {}
    as_of_default = svf.get("as_of") or "2026-12-16"

    tickers = sorted(
        set(reg)
        | set(svf_companies)
        | {
            p.parts[-3]
            for p in root.glob("*/research/valuation.json")
            if not p.parts[-3].startswith(("_", ".", "docs", "dashboard", "output"))
        }
    )

    companies: dict[str, dict] = {}
    tier_counter: Counter[str] = Counter()
    all_models_counter: Counter[str] = Counter()

    for ticker in tickers:
        research_dir = root / ticker / "research"
        valuation = _read_json(research_dir / "valuation.json")
        contract = _read_json(research_dir / "valuation_contract.json")
        svf_row = svf_companies.get(ticker) or {}
        dive = _latest_deep_dive(research_dir)
        quote, actions, fx = _verified_quote_bundle(root, ticker)

        models: list[dict] = []

        # 1 & 2. Additive component models (Independent underwriting or Contract proof)
        has_additive = bool((valuation.get("component_valuation_results") or {}).get("additive_components"))
        if has_additive:
            eval_res = _evaluate_additive_components(valuation, quote, actions, fx)
            if eval_res and eval_res.get("pv"):
                is_uw = bool(valuation.get("underwriting"))
                model_level = (
                    (valuation.get("valuation_methodology") or {}).get("model_level")
                    or contract.get("model_level")
                    or "screening_grade"
                )
                tier = (
                    "independent_underwriting"
                    if is_uw
                    else ("stock_specific_contract" if model_level == "stock_specific" else "component_proof")
                )
                gaps = [g.get("code") for g in (svf_row.get("gaps") or []) if isinstance(g, dict) and g.get("code")]
                models.append(
                    {
                        "tier": tier,
                        "label": TIER_LABELS[tier],
                        "reference_only": False,
                        "model_level": "stock_specific" if is_uw else model_level,
                        "as_of": (valuation.get("valuation_methodology") or {}).get("forecast_as_of")
                        or valuation.get("as_of"),
                        "financial_period": valuation.get("financial_period") or svf_row.get("financial_period"),
                        "method": (valuation.get("underwriting") or {}).get("framework")
                        or (valuation.get("valuation_methodology") or {}).get("primary_method")
                        or valuation.get("method"),
                        "assumptions_count": (valuation.get("underwriting") or {}).get("assumptions_count"),
                        "active_status": svf_row.get("status") or contract.get("status") or "compiled",
                        "gaps": gaps[:4],
                        "source_ref": f"{ticker}/research/valuation.json",
                        **eval_res,
                    }
                )

        # 2b. Contract v3 scalar PV fallback when valuation.json lacked additive_components
        if not models and contract:
            c_val = contract.get("valuation") or {}
            c_pv = _round_case_map(c_val.get("present_value_today_per_share") or c_val.get("value_per_share"), 4)
            if c_pv and c_pv.get("base") is not None and c_pv["base"] > 0:
                model_level = contract.get("model_level") or "screening_grade"
                tier = "stock_specific_contract" if model_level == "stock_specific" else "component_proof"
                c_mkt = contract.get("market") or {}
                models.append(
                    {
                        "tier": tier,
                        "label": TIER_LABELS[tier],
                        "reference_only": False,
                        "model_level": model_level,
                        "as_of": (contract.get("dates") or {}).get("model_as_of") or contract.get("as_of"),
                        "financial_period": (contract.get("dates") or {}).get("latest_fact_as_of"),
                        "method": (contract.get("method_route") or {}).get("profile_id") or "contract_proof",
                        "active_status": svf_row.get("status") or contract.get("status") or "compiled",
                        "gaps": [g.get("code") for g in (svf_row.get("gaps") or []) if isinstance(g, dict) and g.get("code")][:4],
                        "pv": c_pv,
                        "irr_pct": _round_case_map(c_val.get("forward_return_at_price_pct"), 2)
                        if c_val.get("forward_return_status") == "available"
                        else None,
                        "entry_12pct": None,
                        "currency": quote.get("currency") or "USD",
                        "price_used": number(c_mkt.get("price_per_share")),
                        "price_as_of": c_mkt.get("price_as_of"),
                        "output_basis": c_val.get("output_basis") or "present_value_today",
                        "horizon_years": c_val.get("horizon_years"),
                        "source_ref": f"{ticker}/research/valuation_contract.json",
                    }
                )

        # 3. Adapted full per-share cash-flow forecast (legacy_forecast_model)
        if not has_additive and valuation:
            adapted = build_legacy_forecast(valuation, currency=quote.get("currency") or "USD")
            if adapted:
                eval_res = _evaluate_additive_components(adapted, quote, actions, fx)
                if eval_res and eval_res.get("pv"):
                    models.append(
                        {
                            "tier": "cashflow_forecast",
                            "label": TIER_LABELS["cashflow_forecast"],
                            "reference_only": False,
                            "model_level": "stock_specific",
                            "as_of": valuation.get("as_of"),
                            "financial_period": valuation.get("financial_period") or svf_row.get("financial_period"),
                            "method": valuation.get("method") or "cashflow_schedule",
                            "active_status": svf_row.get("status") or "sync_gap",
                            "gaps": [g.get("code") for g in (svf_row.get("gaps") or []) if isinstance(g, dict) and g.get("code")][:4],
                            "source_ref": f"{ticker}/research/valuation.json",
                            **eval_res,
                        }
                    )

        # 4. Shared Valuation Forecast & dynamic automatic_operating_first_pass screens
        svf_pv = _round_case_map(svf_row.get("present_value_today_per_share"), 4)
        svf_irr = _round_case_map(svf_row.get("forward_irr_pct"), 2)
        if svf_pv and svf_pv.get("base") is not None:
            basis = svf_row.get("model_basis")
            if basis == "automatic_operating_first_pass" or not models:
                tier = "independent_underwriting" if basis == "independent_underwriting" else "first_pass_screen"
                if not any(m["tier"] == tier for m in models):
                    msync = svf_row.get("market_sync") or {}
                    models.append(
                        {
                            "tier": tier,
                            "label": TIER_LABELS[tier],
                            "reference_only": False,
                            "model_level": "stock_specific" if tier == "independent_underwriting" else "screening_grade",
                            "as_of": msync.get("model_as_of") or svf_row.get("assumptions_as_of") or as_of_default,
                            "financial_period": svf_row.get("financial_period"),
                            "method": basis or "operating_dcf",
                            "active_status": svf_row.get("status") or "available",
                            "gaps": [],
                            "pv": svf_pv,
                            "irr_pct": svf_irr,
                            "entry_12pct": None,
                            "currency": quote.get("currency") or "USD",
                            "price_used": round(number(quote.get("value")), 4) if number(quote.get("value")) else None,
                            "price_as_of": msync.get("price_as_of") or quote.get("as_of"),
                            "output_basis": "dated_cashflows",
                            "horizon_years": None,
                            "source_ref": svf_row.get("forecast_ref"),
                        }
                    )
        elif not has_additive and not any(m["tier"] in ("cashflow_forecast", "first_pass_screen") for m in models):
            facts = _read_json(root / FUNDAMENTALS_DIR / f"{ticker}.json")
            if facts and quote.get("identity_status") != "mismatch":
                norm_facts = facts
                if actions and quote:
                    try:
                        validate_market(actions, quote, history_start(valuation, facts))
                        norm_facts, _ = normalize_fundamentals(facts, actions, quote)
                    except (BasisGap, KeyError, TypeError, ValueError):
                        norm_facts = facts
                try:
                    auto_model = build_auto_forecast(
                        ticker,
                        norm_facts,
                        reg.get(ticker) or {},
                        as_of_default,
                        share_basis=listing_ratios.get(ticker),
                    )
                except Exception:  # noqa: BLE001
                    auto_model = None
                if auto_model:
                    eval_res = _evaluate_additive_components(auto_model, quote, actions, fx)
                    if eval_res and eval_res.get("pv"):
                        models.append(
                            {
                                "tier": "first_pass_screen",
                                "label": TIER_LABELS["first_pass_screen"],
                                "reference_only": False,
                                "model_level": "screening_grade",
                                "as_of": auto_model.get("as_of") or as_of_default,
                                "financial_period": auto_model.get("financial_period") or svf_row.get("financial_period"),
                                "method": "automatic_operating_first_pass",
                                "active_status": svf_row.get("status") or "sync_gap",
                                "gaps": [g.get("code") for g in (svf_row.get("gaps") or []) if isinstance(g, dict) and g.get("code")][:4],
                                "source_ref": f"{FUNDAMENTALS_DIR.as_posix()}/{ticker}.json",
                                **eval_res,
                            }
                        )

        # 5. Marvin Deep Dive / valuation.json reference
        marvin_ref = _extract_marvin_reference(valuation, dive)
        if marvin_ref and (marvin_ref.get("pv") or marvin_ref.get("irr_pct") or marvin_ref.get("deep_dive_date")):
            models.append(marvin_ref)

        if not models:
            continue

        models.sort(key=lambda m: TIER_PRIORITY.get(m["tier"], 99))
        for m in models:
            all_models_counter[m["tier"]] += 1

        primary = next(
            (m for m in models if (m.get("pv") or {}).get("base") is not None or (m.get("irr_pct") or {}).get("base") is not None),
            models[0],
        )
        tier_counter[primary["tier"]] += 1
        companies[ticker] = {
            "primary_tier": primary["tier"],
            "primary_label": primary["label"],
            "deep_dive": dive,
            "models": models,
        }

    return {
        "schema_version": "completed_valuations.v1",
        "as_of": svf.get("as_of") or "2026-12-16",
        "research_only": True,
        "capital_actionable": False,
        "summary": {
            "indexed_companies": len(companies),
            "with_numeric_valuation": sum(
                1
                for c in companies.values()
                if any(
                    (m.get("pv") or {}).get("base") is not None or (m.get("irr_pct") or {}).get("base") is not None
                    for m in c["models"]
                )
            ),
            "with_deep_dive": sum(1 for c in companies.values() if c.get("deep_dive")),
            "primary_by_tier": dict(tier_counter),
            "total_models_by_tier": dict(all_models_counter),
        },
        "companies": companies,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()

    payload = build_completed_valuations(args.root)
    target = args.root / OUT_PATH
    if args.check:
        current = _read_json(target)
        if current != payload:
            raise SystemExit("completed_valuations.json is out of date; run build_completed_valuations_index.py")
        print(json.dumps(payload["summary"]))
        return 0

    write_json_if_changed(target, payload, indent=None)
    print(json.dumps(payload["summary"], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
