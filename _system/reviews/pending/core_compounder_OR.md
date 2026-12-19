# Core compounder review: OR

Research only; pending human review.
Proposal: `tci-33ec61df2496c929bf2e`

## Evidence and underwriting gaps

- CIK fix (1627273 → 1627272) required manual exhibit download for 40-F MD&A; confirm download script should pull 40-F exhibits automatically. — OR/research/thesis_card.json (as of 2026-06-03; inference)
- GEO outlook and development overlay weights are filing-based but probability assumptions need human sense-check. — OR/research/thesis_card.json (as of 2026-06-03; inference)
- PFIC status flagged in AIF for U.S. holders; no tax view in this dive. — OR/research/thesis_card.json (as of 2026-06-03; inference)
- {'persona': 'pabrai', 'label': 'Mohnish Pabrai', 'verdict': 'pass', 'return_pct': -1.4, 'key_metric': 'downside_upside_ratio=0.137', 'conviction': 0.82, 'falsifier': 'dhando -> none OR net-debt/EBITDA > 3 OR bear return < -15%'} — OR/research/valuation.json#lens_consensus (as of 2026-06-03; opinion)
- Typed moat-impairment falsifiers are missing. — OR/research/valuation_contract.json (as of 2026-06-03; inference)
- Tracked lens-investor history must be reconciled; existing specialist signals do not establish Hohn coverage. — _system/lenses/personas.json (as of None; inference)
- ---
filing: pass
consistency: pass
disclosure: pass
short: no_hit
third_party: n/a
block_final: false
blocking_issues: []
re_pass: false
---

# OR — Adversarial review

**Date:** 2026-06-03  
**Agent:** Milly (batch pass)  
**Dive reviewed:** `OR/research/deep_dive_2026-06-03.md`  
**Valuation reviewed:** `OR/research/valuation.json`  
**Filings used:** `OR/research/evidence/filing_facts_2026-06-03.json`

**Goal:** Truth-seeking QA. Not bearish for its own sake.

---

## Summary verdict

| Area | Status | One line |
|------|--------|----------|
| Filing reconciliation | pass | filing_facts spot-check |
| Internal consistency | pass | lint_adversarial |
| Disclosure scan | pass | no 8-K scan this batch |
| Short activist scan | no_hit | No Tier-1 forensic short in `short_scan_2026-05-28.md` — OR/research/adversarial_2026-06-03.md (as of 2026-06-03; opinion)
