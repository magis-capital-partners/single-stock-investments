import csv
import unittest
from itertools import pairwise
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

from test_tracker import CIK, bca, candidate, config, filing, ipo, periodic

from spac.backtest import run_backtest
from spac.common import read_json
from spac.extract import terms
from spac.historical import HistoricalTape, coverage, daily_rows
from spac.sources import SEC_AGENT, PublicCache


class PublishedProspectusFixtures(unittest.TestCase):
    def test_filed_right_ratios_and_warrant_only_units(self):
        fixtures = read_json(Path(__file__).parent / "fixtures/ipo_excerpts.json")
        self.assertGreaterEqual(len(fixtures), 20)
        self.assertTrue(
            {0.25, 0.2, 1 / 6, 0.125, 0.1, 0.05, None}
            <= {item["right_fraction"] for item in fixtures}
        )
        for item in fixtures:
            with self.subTest(ticker=item["ticker"], accession=item["accession"]):
                result = terms(item["excerpt"], {})
                self.assertEqual(result["right_fraction"], item["right_fraction"])
                self.assertEqual(result["has_warrant"], item["has_warrant"])
                self.assertEqual(
                    result["has_right"], item["right_fraction"] is not None
                )


class HistoricalCases(unittest.TestCase):
    def test_file_acceptance_and_no_delisted_prices(self):
        start = "2026-11-02"
        opened = ipo(day=start)
        closure = filing("8-K", 10, "2026-12-11", 22, "8.01")
        closure["events"] = [
            {"kind": "liquidated", "date": "2026-12-11", "source": closure["source"]}
        ]
        issued = dict(candidate(), right=None, common=None, listings_known=False)
        record = {
            "candidate": issued,
            "ipo_filing": opened["source"],
            "vintage": 2026,
            "records": [opened, periodic(), bca(), closure],
            "gaps": [],
            "delisted": True,
            "has_right": True,
            "outcome": "liquidated",
            "outcome_seed": {"end_date": "2026-12-11"},
        }
        missing = {
            **record,
            "candidate": {**issued, "cik": "0001999998"},
            "vintage": 2018,
        }
        census = {
            "schema_version": "spac_census.v1",
            "start": 2010,
            "cutoff": "2026-12-16T23:00:00Z",
            "quarters": [],
            "index_ipo_ciks": 2,
            "examined_ciks": 2,
            "counts": {},
            "pilot": True,
            "errors": [],
            "issuers": [record, missing],
            "outcome_seed": [],
        }
        fields = [
            "spac_id",
            "role",
            "ticker",
            "date",
            "price",
            "available_at",
            "source_url",
            "volume",
        ]
        with TemporaryDirectory() as raw:
            folder = Path(raw)
            source = folder / "tape.csv"
            with source.open("w", newline="", encoding="utf-8") as handle:
                writer = csv.writer(handle)
                writer.writerow(fields)
                writer.writerow(
                    [
                        CIK,
                        "right",
                        "TEST.R",
                        "2026-12-10",
                        0.33,
                        "2026-12-10T21:07:00Z",
                        "https://example.com/tape",
                        500,
                    ]
                )
                writer.writerow(
                    [
                        CIK,
                        "common",
                        "TEST",
                        "2026-12-10",
                        10,
                        "2026-12-10T21:05:00Z",
                        "https://example.com/tape",
                        500,
                    ]
                )
                writer.writerow(
                    [
                        CIK,
                        "right",
                        "TEST.R",
                        "2026-12-11",
                        0.01,
                        "2026-12-14T21:00:00Z",
                        "https://example.com/tape",
                        200,
                    ]
                )
            tape = HistoricalTape(folder, source)
            self.assertEqual(tape.quote(CIK, "right", "2026-12-11")["price"], 0.33)
            self.assertIsNone(tape.quote(CIK, "right", "2026-12-09"))
            cfg = config()
            cfg["bootstrap_samples"] = 20
            vintages = {
                day: rows[-1]["status"]
                for day, _, rows, _ in daily_rows(census, tape, cfg)
                if rows
            }
            self.assertEqual(vintages["2026-12-11"], "announced")
            self.assertEqual(vintages["2026-12-14"], "liquidated")
            self.assertEqual(
                coverage(census, tape, 2017)["2018"]["price_coverage_pct"], 0
            )
            report = run_backtest(census, tape, cfg)
            self.assertEqual(set(report["rights"]), {"2017", "2021"})
            self.assertEqual(
                report["rights"]["2021"]["scenarios"]["observed_borrow"]["S1"][
                    "paper_entries"
                ],
                0,
            )
            expected = report["rights"]["2021"]["scenarios"]["borrow_5pct_delivery_0"][
                "S1"
            ]
            self.assertEqual(expected["paper_entries"], 1)
            self.assertEqual(expected["closed"], 1)
            self.assertLess(expected["mean_net_pnl"], -3.3)
            self.assertEqual(len(expected["mean_net_ci90"]), 2)
            self.assertEqual(
                report["rights"]["2021"]["scenarios"]["observed_borrow"][
                    "sponsor_blind"
                ]["failures_marked_at_zero"],
                1,
            )
            empty = run_backtest(census, HistoricalTape(folder), cfg)
            self.assertEqual(empty["status"], "coverage_only")
            self.assertIsNone(
                empty["rights"]["2021"]["scenarios"]["observed_borrow"]["S1"]
            )


class SecAccess(unittest.TestCase):
    def test_declared_agent_and_rate_budget(self):
        with TemporaryDirectory() as d:
            cache = PublicCache(Path(d))
            self.assertEqual(cache.sec.user_agent, SEC_AGENT)
            self.assertGreaterEqual(cache.sec.min_interval, 0.1)
            clock = [1.0]
            starts = []
            response = MagicMock()
            response.__enter__.return_value = response
            response.headers = {}
            response.read.return_value = b"{}"

            def sleep(seconds):
                clock[0] += seconds

            def request(req, timeout):
                starts.append((clock[0], req.get_header("User-agent")))
                return response

            with (
                patch(
                    "_system.scripts.sec_client.time.monotonic",
                    side_effect=lambda: clock[0],
                ),
                patch("_system.scripts.sec_client.time.sleep", side_effect=sleep),
                patch("_system.scripts.sec_client.random.uniform", return_value=0),
                patch(
                    "_system.scripts.sec_client.urllib.request.urlopen",
                    side_effect=request,
                ),
            ):
                for index in range(22):
                    host = "data.sec.gov" if index % 2 else "www.sec.gov"
                    cache.get(f"https://{host}/checked/{index}")
            self.assertEqual(len(starts), 22)
            self.assertTrue(all(agent == SEC_AGENT for _, agent in starts))
            self.assertTrue(all(b[0] - a[0] >= 0.124 for a, b in pairwise(starts)))


if __name__ == "__main__":
    unittest.main()
