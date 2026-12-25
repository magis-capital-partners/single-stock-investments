"""Verify the release boundary independently of the GitHub job conclusion."""
import json
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import verify_dashboard_production as health


class ProductionChecks(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 22, 16, tzinfo=timezone.utc)
        self.project = {"canonical_deployment": {
            "created_on": "2026-12-22T14:00:00Z", "environment": "production",
            "latest_stage": {"status": "success"},
            "deployment_trigger": {"metadata": {"commit_hash": "a" * 40, "branch": "main"}},
            "d1_databases": {"DB": {"id": "live"}}}}
        self.rows = [{"ticker": str(i), "price_as_of": "2026-12-21", "forecast_id": str(i),
                      "value_base": None} for i in range(20)]

    def test_deployment_is_canonical_and_successful(self):
        self.assertEqual(health.binding(self.project, self.now, "a" * 40), "live")
        with self.assertRaises(ValueError):
            health.binding(self.project, self.now, "b" * 40)
        latest = self.project["canonical_deployment"]
        self.project["latest_deployment"] = dict(latest)
        for change in ({"created_on": "2026-12-18T18:00:00Z"}, {"is_skipped": True},
                       {"environment": "preview"}, {"latest_stage": {"status": "failure"}},
                       {"d1_databases": {}}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                health.binding({**self.project, "canonical_deployment": {**latest, **change}}, self.now)

    def test_broad_close_and_exact_snapshot(self):
        expected = health.index(self.rows)
        self.assertEqual(health.verify_rows(self.rows, expected, self.now)["current"], 20)
        for key, wrong in (("forecast_id", "old"), ("price_as_of", None), ("value_base", 10),
                           ("price_per_share", 20), ("status", "available"), ("reason", "old")):
            changed = [{**self.rows[0], key: wrong}] + self.rows[1:]
            with self.subTest(field=key), self.assertRaises(ValueError):
                health.verify_rows(changed, expected, self.now)
        for subset in ([], self.rows[1:], self.rows + self.rows[:1]):
            with self.assertRaises(ValueError):
                health.verify_rows(subset, expected, self.now)
        for row in self.rows[:2]:
            row["price_as_of"] = "2026-12-16"
        with self.assertRaises(ValueError):
            health.verify_rows(self.rows, health.index(self.rows), self.now)

    def test_verified_international_close_before_new_york_and_exact_expiry(self):
        now = self.now.replace(hour=19)
        newer = {"price_as_of": "2026-12-22", "valid_until": "2026-12-23T16:40:00+00:00"}
        rows = [{**row, **newer} if i < 2 else row for i, row in enumerate(self.rows)]
        self.assertEqual(health.verify_rows(rows, health.index(rows), now)["current"], 20)
        with self.assertRaisesRegex(ValueError, "disagree"):
            health.verify_rows([{**rows[0], "valid_until": None}] + rows[1:], health.index(rows), now)
        # An exchange that was shut on the 21st and 22nd has no newer close than the 18th's.
        shut = [{**row, "price_as_of": "2026-12-18"} for row in rows[:2]] + rows[2:]
        self.assertEqual(health.coverage(health.index(shut), now)["current"], 20)
        for change in ({"price_as_of": "2026-12-23"}, {"valid_until": None}, {"valid_until": "invalid"},
                       {"valid_until": "2026-12-22T16:40:00+00:00"}):
            altered = [{**row, **change} for row in rows[:2]] + rows[2:]
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "below 95%"):
                health.coverage(health.index(altered), now)
        with self.assertRaisesRegex(ValueError, "below 95%"):
            health.coverage(health.index(rows), now.replace(hour=22))

    def test_empty_comparisons_block_the_upload(self):
        core = {"tickers": [{"ticker": "A", "valuation_decision": {
            "dates": {"price_as_of": "2026-12-21"}, "forecast_id": "f",
            "value_per_share": {"base": None}}}]}
        with self.assertRaisesRegex(ValueError, "no active"):
            health.preflight(health.expected_snapshot(core), self.now)
        core["tickers"][0]["valuation_decision"]["value_per_share"]["base"] = 5
        self.assertEqual(health.preflight(health.expected_snapshot(core), self.now)["with_base"], 1)
        core["tickers"][0]["valuation_decision"]["dates"]["price_as_of"] = "2026-12-18"
        with self.assertRaisesRegex(ValueError, "below 95%"):
            health.preflight(health.expected_snapshot(core), self.now)

    def test_skipped_build_cannot_refresh_deployment_receipt(self):
        root = Path(__file__).resolve().parents[2]
        lanes = json.loads((root / "_system/graph/graph_sources.json").read_bytes())["lanes"]
        deploy = next(r for r in lanes if r["name"] == "deploy")
        self.assertEqual(deploy.get("work_step"), "Verify production dashboard snapshot")
        workflow = (root / ".github/workflows/dashboard-pages.yml").read_text()
        self.assertLess(workflow.index("verify_dashboard_production.py --preflight"), workflow.index("id: cloudflare"))
        self.assertLess(workflow.index("id: cloudflare"), workflow.index(deploy["work_step"]))
        self.assertLess(workflow.index(deploy["work_step"]), workflow.index("Prepare gate markers"))
