# CRWD — epistemic author forecast receipt (operating business)

**Work id:** `02ac4e724d95c942f9030caa`
**Task:** `author_forecast` · **Component:** `operating_business_and_net_assets`
**Draft:** `CRWD/research/falsifier_drafts/02ac4e724d95c942f9030caa.json` · **Status:** `awaiting_review`
**Evidence hash:** `01712f54cbf894a43ec0f0dc859442f1eb5298c08aafe9f563a5b0406b87f71e` <!-- pragma: allowlist secret -->
**Epistemic input SHA:** `c5436674743d395d935d0da45e3b5b852634dbc6` <!-- pragma: allowlist secret -->

## What was delivered

Prospective falsifier v3 **`crwd-operating-owner-earnings-2027q3`** (spec revision **44**) types the owner-earnings leg of the valuation-contract prose falsifier: trailing-twelve-month normalized owner earnings at **2026-10-31** resolve **below 1,310.241 USD millions** (low-case `owner_earnings` anchor on the `owner_earnings_reinvestment_dcf` proof trace). Forecast economics are unchanged from revision 43; provenance was rebound to admission packet `01712f54…` and `epistemic_input_sha` `c5436674…`.

## Facts (primary)

- **Low-case anchor 1,310.241M:** Locked on the low trace per admitted calculation proof (FY2026 10-K accession `0001535527-26-000010` via `sec_companyfacts.json`).
- **Historical replay Q3 FY2026 (end 2025-10-31):** Adapter `sec_companyfacts_ttm` records **1,173.348 USD millions** in `observation_plan.historical_replay` (evidence ref `CRWD/research/evidence/sec_companyfacts.json#normalized_owner_earnings_ttm_m@2025-10-31`).
- **Target Q3 FY2027:** Not observable at registration (2026-12-12) under admitted evidence (`DOWNLOAD_MANIFEST.json`, `authorized_evidence.json` only).
- **Per-share context (unchanged):** Low / base / high **69.04 / 108.98 / 190.19 USD** on `operating_business_and_net_assets` at this input digest.

## Inference

- A fire would imply distributable owner cash has fallen below the automated low-case bridge; incremental ROIC and reinvestment-rate legs remain judgment inputs without a resolvable SEC metric and are not typed in this spec.
- **probability_fires:** 0.22 · **severity:** 4 · **component_value_impact_pct:** 36.6

## Calibration and epistemic loop (analysis receipt)

| Field | Value |
|-------|--------|
| Epistemic loop | **COLLECTING** (`calibration_status` = `insufficient_outcomes`; not BOOTSTRAP_BLOCKED, DEGRADED, or HALTED) |
| Route | `quality_reinvestment` / `owner_earnings_reinvestment_dcf` |
| Calibration | **insufficient_outcomes** (eligible_scored_outcomes = 2, minimum 20) — cannot change threshold, probability, or sizing |
| `release_hash` | `null` |
| Named challenge | `null` |
| Response | **not_applicable** |

## Role boundaries

Author run only. No outcome scoring, no edits to `falsifier_specs.json`, no `human_decision.json`. Independent reviewer required before promotion.