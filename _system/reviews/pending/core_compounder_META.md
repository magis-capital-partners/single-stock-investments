# Core compounder review: META

Research only; pending human review.
Proposal: `tci-d782158e6c9629fa542f`

## Evidence and underwriting gaps

- Inaugural deep dive 2026-06-01; confirm live price before sizing. — META/research/thesis_card.json (as of 2026-06-01; inference)
- Q1 2026 EPS normalization (CAMT tax benefit **$8.03B**). — META/research/thesis_card.json (as of 2026-06-01; inference)
- capex guide **$125–145B** vs Lawrence FY2025 starting FCF. Refresh when Q2 10-Q shows run-rate. — META/research/thesis_card.json (as of 2026-06-01; inference)
- May 2026 senior notes offering (~$25B aggregate per 8-K). Track net debt trajectory. — META/research/thesis_card.json (as of 2026-06-01; inference)
- PDF tier extracts failed (no `pypdf`); segment tables sourced from SEC HTML full tier. — META/research/thesis_card.json (as of 2026-06-01; inference)
- {'persona': 'pabrai', 'label': 'Mohnish Pabrai', 'verdict': 'pass', 'return_pct': -0.9, 'key_metric': 'downside_upside_ratio=0.1', 'conviction': 0.795, 'falsifier': 'dhando -> none OR net-debt/EBITDA > 3 OR bear return < -15%'} — META/research/valuation.json#lens_consensus (as of 2026-06-01; opinion)
- Typed moat-impairment falsifiers are missing. — META/research/valuation_contract.json (as of 2026-06-01; inference)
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

# META — Adversarial review

**Date:** 2026-06-01  
**Agent:** Milly (batch pass)  
**Dive reviewed:** `META/research/deep_dive_2026-06-01.md`  
**Valuation reviewed:** `META/research/valuation.json`  
**Filings used:** `META/research/evidence/filing_facts_2026-06-01.json`

**Goal:** Truth-seeking QA. Not bearish for its own sake.

---

## Summary verdict

| Area | Status | One line |
|------|--------|----------|
| Filing reconciliation | pass | filing_facts spot-check |
| Internal consistency | pass | lint_adversarial |
| Disclosure scan | pass | no 8-K scan this batch |
| Short activist scan | no_hit | No Tier-1 forensic short in `short_scan_2026-0 — META/research/adversarial_2026-06-01.md (as of 2026-06-01; opinion)
