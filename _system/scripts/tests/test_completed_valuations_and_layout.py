"""End-to-end regression suite for valuation provenance, link resolution, cross-tab connections and 5-workspace layout."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "_system" / "scripts"))


def _node(source: str) -> None:
    proc = subprocess.run(["node", "-e", source], cwd=ROOT, text=True, capture_output=True, encoding="utf-8")
    assert proc.returncode == 0, proc.stderr or proc.stdout


def test_completed_valuations_index_recovers_underwritten_and_sotp_models() -> None:
    payload = json.loads((ROOT / "dashboard/data/completed_valuations.json").read_text(encoding="utf-8"))
    assert payload["schema_version"] == "completed_valuations.v1"
    assert payload["capital_actionable"] is False
    assert payload["summary"]["with_numeric_valuation"] >= 500
    assert payload["summary"]["with_deep_dive"] >= 200

    companies = payload["companies"]
    # All three compiled independent underwritings (MA, CPRT, V) are preserved with numeric PV & IRR.
    for ticker in ("MA", "CPRT", "V"):
        assert ticker in companies, ticker
        uw = next(m for m in companies[ticker]["models"] if m["tier"] == "independent_underwriting")
        assert uw["pv"]["base"] and uw["pv"]["base"] > 0
        assert uw["irr_pct"] and uw["irr_pct"]["base"] is not None

    # Stock-specific component contracts suppressed by sync_gap (e.g. SPGI) retain numeric Base PV.
    assert companies["SPGI"]["models"][0]["pv"]["base"] > 0

    # Untimed SOTP / NAV component proofs (e.g. CSU, 0388.HK) retain Base PV without inventing an IRR.
    for sotp_ticker in ("CSU", "0388.HK"):
        primary = companies[sotp_ticker]["models"][0]
        assert primary["pv"]["base"] > 0
        if primary["output_basis"] == "present_value_today":
            assert primary["irr_pct"] is None

    # Every single company on the 46-name Quality Compounders roster has a numeric valuation on file.
    compounders_doc = json.loads((ROOT / "dashboard/data/compounders.json").read_text(encoding="utf-8"))
    for comp_row in compounders_doc["companies"]:
        cticker = comp_row["ticker"]
        assert cticker in companies, f"Missing compounder valuation: {cticker}"
        cmodels = companies[cticker]["models"]
        assert any(
            (m.get("pv") or {}).get("base") is not None or (m.get("irr_pct") or {}).get("base") is not None
            for m in cmodels
        ), f"No numeric valuation for compounder: {cticker}"


def test_research_data_provenance_ladder_and_identity_quarantine() -> None:
    _node(r"""
    const assert = require('node:assert/strict');
    const D = require('./dashboard/research-data.js');
    D.setCompletedIndex({
      companies: {
        CPRT: {
          deep_dive: { date: '2026-06-30', ref: 'CPRT/research/deep_dive_2026-06-30.md' },
          models: [
            { tier: 'independent_underwriting', label: 'Underwritten', reference_only: false, as_of: '2026-11-16', pv: { low: 24, base: 39.5, high: 55 }, irr_pct: { low: -4, base: 9.2, high: 18 }, currency: 'USD' },
            { tier: 'marvin_reference', label: 'Marvin deep dive (ref)', reference_only: true, as_of: '2026-06-30', pv: null, irr_pct: { low: null, base: 11.4, high: null }, currency: 'USD' }
          ]
        }
      }
    });
    const syncedGapRow = {
      ticker: 'CPRT',
      valuation_decision: { calculation_status: 'sync_gap', research_return_available: false, calculation_reason: 'new_financial_report_after_model', price_per_share: 32.73, quote_currency: 'USD' }
    };
    // Active gate stays withheld while completedModels and indexedPrimary surface completed valuations.
    assert.equal(D.describe(syncedGapRow).ready, false);
    assert.equal(D.describe(syncedGapRow).base, null);
    assert.equal(D.completedModels(syncedGapRow).length, 2);
    assert.equal(D.bestCompleted(syncedGapRow).pv.base, 39.5);
    assert.equal(D.indexedPrimary(syncedGapRow).pv.base, 39.5);
    assert.equal(D.deepDiveOf(syncedGapRow).date, '2026-06-30');

    // Identity mismatch quarantines completed models too.
    const mismatchRow = {
      ticker: 'CPRT',
      valuation_decision: { calculation_status: 'identity_gap', calculation_reason: 'quote_issuer_mismatch' }
    };
    assert.equal(D.completedModels(mismatchRow).length, 0);
    assert.equal(D.bestCompleted(mismatchRow), null);
    assert.equal(D.indexedPrimary(mismatchRow), null);
    """)


def test_source_link_resolver_fixes_double_pdf_vault_routing_and_md_notes() -> None:
    from build_dashboard_data import source_document_ref

    # Real Markdown evidence/note resolves to .md rather than inventing a missing .pdf.
    resolved_md = source_document_ref("TPL/research/evidence/thematic_context.md")
    assert resolved_md == "TPL/research/evidence/thematic_context.md"

    _node(r"""
    const assert = require('node:assert/strict');
    const S = require('./dashboard/source-links.js');

    // Doubled .pdf.pdf suffix is normalized to .pdf.
    assert.equal(
      S.resolve('https://github.com/magis-capital-partners/single-stock-investments/blob/main/0388.HK/research/evidence/_text/annual_report_fy2024.pdf.pdf'),
      'https://github.com/magis-capital-partners/single-stock-investments/blob/main/0388.HK/research/evidence/_text/annual_report_fy2024.pdf'
    );

    // Vault-owned paths erroneously emitted under SSI repo route to research-vault.
    assert.equal(
      S.resolve('https://github.com/magis-capital-partners/single-stock-investments/blob/main/_system/reference/podcasts/episodes/ep1.json'),
      'https://github.com/magis-capital-partners/research-vault/blob/main/podcasts/episodes/ep1.json'
    );
    """)


def test_cross_tab_dislocations_and_darwin_intrinsic_value_check() -> None:
    _node(r"""
    const assert = require('node:assert/strict');
    const fs = require('node:fs');
    const vm = require('node:vm');

    const ctx = { window: {}, navigator: { language: 'en-US' }, console, Intl, Map, Set, Date, URLSearchParams };
    ctx.globalThis = ctx.window;
    vm.createContext(ctx);
    for (const f of ['ui-format.js', 'research-data.js', 'darwin-cc-viz.js', 'criticality-viz.js']) {
      vm.runInContext(fs.readFileSync('dashboard/' + f, 'utf8'), ctx);
    }
    ctx.window.ResearchData.setCompletedIndex({
      companies: {
        KO: { models: [{ tier: 'stock_specific_contract', label: 'Stock-specific proof', reference_only: false, pv: { low: 60, base: 75, high: 90 }, currency: 'USD' }] },
        CPRT: { models: [{ tier: 'independent_underwriting', label: 'Underwritten', reference_only: false, pv: { low: 30, base: 45, high: 60 }, price_used: 32, currency: 'USD' }] }
      }
    });

    // Darwin CC flags call-away risk when short call strike sits below Base PV.
    const darwinHtml = ctx.window.DarwinCCViz.render({
      trading_date: '2026-12-16',
      top: [{ symbol: 'KO', expiry: '2027-01-15', dte: 30, strike: 65, otm_pct: 4.0, delta: 0.25, premium_pct: 1.2, ev_bp: 18, ev_annual_pct: 2.1, cell_t: 2.4, score: 4, conditions: ['low_beta'] }]
    }, { viewMode: 'overview', escapeHtml: String, staleBadge: () => '' });
    assert.match(darwinHtml, /Below PV/);
    assert.match(darwinHtml, /#\/research\/coverage\/KO/);

    // Market Risk renders Actionable Stock Dislocations when stressed stocks trade >=10% below Base PV.
    const riskHtml = ctx.window.CriticalityViz.renderRiskView(
      { components: [] },
      {},
      { escapeHtml: String, tickers: [{ ticker: 'CPRT', company: 'Copart', owned: { role: 'long' }, technicals: { capitulation: { state: 'panic', scores: { panic: 78 } } }, valuation_decision: { price_per_share: 32 } }] }
    );
    assert.match(riskHtml, /Actionable stock dislocations/);
    assert.match(riskHtml, /#\/research\/coverage\/CPRT\?section=valuation/);
    """)
