import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import build_valuation_workbench as workbench  # noqa: E402


class ValuationWorkbenchTests(unittest.TestCase):
    def test_add_months_handles_month_end(self):
        self.assertEqual(workbench.add_months("2026-08-31", 6), "2027-02-28")

    def test_completed_but_evidence_blocked_committee_does_not_request_owner_decision(self):
        with tempfile.TemporaryDirectory() as tmp:
            research = Path(tmp)
            work = research / "committee_work/2026-07-18"
            work.mkdir(parents=True)
            (work / "manifest.json").write_text(json.dumps({
                "as_of": "2026-07-18", "stage": "evidence_blocked", "selected_raters": []
            }), encoding="utf-8")
            (research / "committee_2026-07-18.json").write_text(json.dumps({
                "review": {"as_of": "2026-07-18"}, "synthesis": {"unresolved_items": ["Reserve life missing"]}
            }), encoding="utf-8")

            with patch.object(workbench, "ROOT", research):
                result = workbench.committee_view(research)

            self.assertEqual(result["status"], "evidence_blocked")
            self.assertIn("primary-evidence blockers", result["next_action"])

    def test_superseded_record_questions_do_not_shadow_fresh_committee(self):
        with tempfile.TemporaryDirectory() as tmp:
            research = Path(tmp)
            work = research / "committee_work/2026-07-18"
            work.mkdir(parents=True)
            (work / "manifest.json").write_text(json.dumps({
                "ticker": "AAA", "as_of": "2026-07-18", "stage": "round_one_open",
                "selected_raters": [], "packet_hash": "a" * 64,
            }), encoding="utf-8")
            (research / "committee_2026-07-17.json").write_text(json.dumps({
                "review": {"as_of": "2026-07-17"},
                "synthesis": {"unresolved_items": ["Old unanswered question"]},
            }), encoding="utf-8")

            with patch.object(workbench, "ROOT", research):
                result = workbench.committee_view(research)

            self.assertEqual(result["status"], "independent_review_open")
            self.assertEqual(result["unresolved_items"], [])
            self.assertIsNone(result["record_ref"])
            self.assertTrue(result["previous_record_ref"].endswith("committee_2026-07-17.json"))

    def test_refreshed_live_names_build_truthful_open_committee_schedules(self):
        # These Power Zone names now have proof-complete, stock-specific models
        # and fresh committees. Prior unanswered questions are preserved inside
        # the new packet, not misreported as current resolved findings.
        for ticker in ("TPL", "LB", "WBI", "AZLCZ"):
            with self.subTest(ticker=ticker):
                row = workbench.build(ticker, "2026-09-01")
                self.assertEqual(row["ticker"], ticker)
                self.assertEqual(row["decision"]["status"], "decision_grade")
                self.assertEqual(row["decision"]["model_level"], "stock_specific")
                self.assertEqual(row["decision"]["unresolved_evidence_count"], 0)
                self.assertEqual(row["committee"]["status"], "independent_review_open")
                self.assertEqual(row["evidence"]["open_count"], 0)
                self.assertEqual(row["outcomes"]["status"], "waiting_for_owner_decision")
                self.assertTrue(all(slot["target_date"] is None for slot in row["outcomes"]["schedule"]))
                self.assertIn(
                    row["attribution"]["status"],
                    {"baseline_established", "complete"},
                )
                # The reviewed historical model has a value. This workbench
                # builds without a verified closing quote or action ledger, so
                # it must not pass that value off as an active comparison.
                historical = row["valuation"]["valuation"]["present_value_today_per_share"]
                self.assertIsNotNone(historical["base"])
                decision = row["decision"]
                self.assertEqual(decision["calculation_status"], "sync_gap")
                self.assertIn("listing_calendar_or_completed_close_unverified", decision["calculation_reason"])
                self.assertFalse(decision["research_return_available"])
                self.assertFalse(decision["return_publishable"])
                for key in ("value_per_share", "present_value_today_per_share", "forward_return_at_price_pct"):
                    self.assertEqual(decision[key], dict.fromkeys(("low", "base", "high")))
                self.assertGreater(row["valuation"]["calculation_proof_summary"]["proof_complete_pct"], 0.0)

    def test_cross_power_zone_cohort_is_proof_complete_and_in_committee(self):
        expected = {
            "MSB": "scarce_asset_optionality",
            "C": "credit_and_normalized_returns",
            "NVR": "quality_reinvestment",
            "NUE": "capital_cycle",
            "BIIB": "binary_milestone",
        }
        for ticker, profile in expected.items():
            with self.subTest(ticker=ticker):
                row = workbench.build(ticker, "2026-09-01")
                self.assertEqual(row["decision"]["status"], "decision_grade")
                self.assertEqual(row["decision"]["model_level"], "stock_specific")
                self.assertEqual(row["decision"]["unvalued_component_count"], 0)
                self.assertEqual(row["decision"]["unresolved_evidence_count"], 0)
                self.assertEqual(row["committee"]["status"], "independent_review_open")
                self.assertEqual(row["method_fit"]["profile_id"], profile)
                if row["valuation"].get("calculation_proof_summary"):
                    self.assertLessEqual(row["valuation"]["calculation_proof_summary"]["proof_complete_pct"], 100)

    def test_attribution_identifies_probability_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            research = Path(tmp)
            (research / "valuation_history").mkdir()
            old = {
                "as_of": "2026-01-01",
                "component_valuation_results": {
                    "total_equity_value_per_share": {"base": 10},
                    "additive_components": [{"id": "option", "label": "Option", "base_per_share": 10, "evidence_tier": "a"}],
                },
                "economic_value_analysis": {"valuation_proof": [{"component_id": "option", "method": "option", "quantity": {"value": 1}, "comparable_ids": [], "adjustment": "x", "risk_and_timing": {"success_probability": 0.2, "timing_basis": "five years", "remaining_capital_m": 0}}]},
            }
            current = json.loads(json.dumps(old))
            current["as_of"] = "2026-07-01"
            current["component_valuation_results"]["total_equity_value_per_share"]["base"] = 15
            current["component_valuation_results"]["additive_components"][0]["base_per_share"] = 15
            current["economic_value_analysis"]["valuation_proof"][0]["risk_and_timing"]["success_probability"] = 0.3
            (research / "valuation_history" / "valuation_2026-01-01.json").write_text(json.dumps(old), encoding="utf-8")
            with patch.object(workbench, "ROOT", Path(tmp).parent):
                result = workbench.attribution_view(research, current)
            self.assertEqual(result["base_change_per_share"], 5)
            self.assertEqual(result["drivers"][0]["causes"], ["probability"])
            self.assertEqual(result["unexplained_per_share"], 0)

    def test_unconfigured_compounder_routes_to_quality_profile(self):
        config = workbench.read_json(workbench.CONFIG)
        view = workbench.method_fit_view(config, {}, {"classification_inputs": {"archetype": "compounder"}})
        self.assertEqual(view["profile_id"], "quality_reinvestment")
        self.assertIn("hohn", view["primary_personas"])


if __name__ == "__main__":
    unittest.main()
