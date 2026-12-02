# CRWD — epistemic author forecast receipt (operating business)

**Work id:** `02ac4e724d95c942f9030caa`
**Task:** `author_forecast` · **Component:** `operating_business_and_net_assets`
**Draft:** `CRWD/research/falsifier_drafts/02ac4e724d95c942f9030caa.json` · **Status:** `awaiting_review`
**Evidence hash:** `6df2f494ff072f24dd2d249a6d0efe0952bbb924efb405282d7144dd2c50e3a9` <!-- pragma: allowlist secret -->
**Epistemic input SHA:** `bc86da42db3ed505073b9a6dfde2435bce34a04a` <!-- pragma: allowlist secret -->

## What was delivered

Prospective falsifier v3 **`crwd-operating-owner-earnings-2027q3`** (spec revision **37**) re-binds the admitted gate packet and input digest without changing forecast economics. The spec still types the owner-earnings leg: trailing-twelve-month normalized owner earnings at **2026-10-31** resolve **below 1,310.241 USD millions** (low-case `owner_earnings` on the `owner_earnings_reinvestment_dcf` proof trace).

## Facts (primary)

- **Low-case anchor 1,310.241M:** Unchanged; low trace per admitted calculation proof (`CRWD/research/valuation_fact_ledger.json`; FY2026 10-K accession `0001535527-26-000010`).
- **Historical replay Q3 FY2026 (end 2025-10-31):** Adapter `sec_companyfacts_ttm` still resolves **1,173.348 USD millions**.
- **Target Q3 FY2027:** Not observable at registration (**2026-12-02**).
- **Admitted gate packet:** `CRWD/investor-documents/DOWNLOAD_MANIFEST.json` and `CRWD/research/authorized_evidence.json` at evidence hash `6df2f494ff072f24dd2d249a6d0efe0952bbb924efb405282d7144dd2c50e3a9`. <!-- pragma: allowlist secret -->

## Inference

- Input digest moved from `cbe49f6cf7c5669f98a3650eb81fb1e08e448140` to `bc86da42db3ed505073b9a6dfde2435bce34a04a` with the same component fingerprint; threshold, probability, and period semantics are unchanged.

## Calibration and epistemic loop (analysis receipt)

| Field | Value |
|-------|--------|
| Epistemic loop | **COLLECTING** (not BOOTSTRAP_BLOCKED, DEGRADED, or HALTED) |
| Calibration (`quality_reinvestment` / `owner_earnings_reinvestment_dcf`) | **insufficient_outcomes** — cannot change threshold, probability, or sizing |
| `release_hash` | `null` |
| Named challenge | `null` |
| Response | **not_applicable** |

## Role boundaries

Author run only. No outcome scoring, no edits to `falsifier_specs.json`, no `human_decision.json`.