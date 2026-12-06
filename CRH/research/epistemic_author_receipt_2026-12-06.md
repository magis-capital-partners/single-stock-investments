# CRH — epistemic author forecast receipt

**Work id:** `0c6457af11f4a63293a9b6da`  
**Task:** `author_forecast` · **Component:** `operating_business_and_net_assets`  
**Draft:** `CRH/research/falsifier_drafts/0c6457af11f4a63293a9b6da.json` · **Status:** `awaiting_review`  
**Spec:** `crh-operating-owner-earnings-2026q3-v34` (supersedes v33)

## What was delivered

Prospective falsifier v3 revision **34** types the owner-earnings leg of the valuation-contract falsifier: trailing-twelve-month normalized owner earnings at **2026-09-30** resolve **below 2,912 USD millions** (low-case `owner_earnings` anchor on the admitted `owner_earnings_reinvestment_dcf` proof trace). This run is **admission rebind only**; threshold, comparator, observation plan, probability (0.34), and severity (4) are unchanged from v33.

## Facts (primary)

- **Admitted evidence:** `CRH/investor-documents/DOWNLOAD_MANIFEST.json` (SHA `f9214ccf1a62e6216065fb9106d3c15eb570e88de9ff46a6d1e60f30cf5ecf99`).
- **Admission packet:** evidence hash `6240a1b7c3ad1661d3b42f43b971ab82524d6e711ae4b0181053456c3d83d1ea` (base64: `YkCht8OtFmHTtC9DuXGrglJNbnEa5LAYEFNFbD2D0eo=`). <!-- pragma: allowlist secret -->
- **Epistemic input SHA:** `d0a13eaa21936de9aa9a654cc4a31065a2c74536`. <!-- pragma: allowlist secret -->
- **Low-case anchor 2,912M:** Locked on traces.low.owner_earnings in the work packet (`contract_hash` `bd620a53edf5039b9434177e2cbb06669d54209ff49ae136ef27404044ddaa1d`).
- **Historical replay Q3 FY2025 (end 2025-09-30):** Adapter `sec_companyfacts_ttm` resolves **2,605 USD millions** (`CRH/research/evidence/sec_companyfacts.json#normalized_owner_earnings_ttm_m@2025-09-30`).

## Inference

- A fire would imply distributable owner cash has fallen below the automated low-case bridge; incremental ROIC and reinvestment-rate judgments are separate and not resolvable from SEC TTM alone.
- Registration is after `observable_after` (2026-11-06); `calibration_eligible` stays false and the author did not incorporate Q3 FY2026 outcomes at cutoff (anti-lookahead).

## Calibration and epistemic loop (analysis receipt)

| Field | Value |
|-------|--------|
| Epistemic loop | **COLLECTING** (not BOOTSTRAP_BLOCKED / DEGRADED / HALTED) |
| Calibration | **insufficient_outcomes** for route `quality_reinvestment` — cannot change threshold, probability, or sizing |
| Active route | `quality_reinvestment` |
| `release_hash` | `null` |
| Named challenge (`owner_earnings_reinvestment_dcf`) | `null` |
| Response | **not_applicable** |

## Routed memory (inbox only)

Routed observations repeat that this draft awaits **independent review** before promotion. Verified against primary evidence: draft remains `awaiting_review`; no self-review performed.

## Role boundaries

Author run only. No outcome scoring, no edits to `falsifier_specs.json`, no `human_decision.json`.