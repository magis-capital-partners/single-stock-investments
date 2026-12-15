import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from spac.borrow import load_borrow
from spac.common import ROOT, UTC, load_config, read_json, session_close
from spac.extract import filing_events, parse_filing, terms
from spac.ledger import decide
from spac.model import build_row, hedge_math, unhedged_math
from spac.paper import PaperBook, journal
from spac.publish import new_alerts, validate_feed
from spac.refresh import import_correction, refresh, replay
from spac.sources import PublicDataError, build_universe, chart, chart_symbol
from spac.timeline import issuer_state, sponsor_record

DATE = "2026-12-10"
CIK = "0001999999"
SOURCE_URL = "https://www.sec.gov/Archives/edgar/data/1999999/"


def filing(form, sequence, day=DATE, hour=12, items=""):
    accession = f"0001999999-26-{sequence:06d}"
    return {
        "filed": day,
        "period": "2026-09-30",
        "items": items,
        "source": {
            "form": form,
            "accession": accession,
            "source_url": SOURCE_URL + accession + "/main.htm",
            "accepted_at": f"{day}T{hour:02d}:00:00Z",
            "classification": "FACT",
        },
    }


def candidate(right="TEST.R", common="TEST"):
    return {
        "cik": CIK,
        "base": "TEST",
        "name": "Example Acquisition III",
        "venue": "NYSE",
        "common": common,
        "right": right,
        "warrant": None,
        "unit": None,
        "fin_status": None,
        "listings_known": True,
    }


def ipo(sequence=1, day="2026-11-02"):
    return {
        **filing("424B4", sequence, day),
        "terms": {
            "is_blank_check": True,
            "has_right": True,
            "has_warrant": False,
            "right_fraction": 0.1,
            "sponsor": "Example Sponsor LLC",
            "months_to_close": 18,
            "conversion_automatic": True,
            "tickers": {"common": "TEST", "right": "TEST.R"},
        },
    }


def bca(day="2026-12-09", sequence=3):
    raw = b'<p>On December 9, 2026, the Company entered into a business combination agreement with Operating, Inc. (the "Target"). The agreement does not contain a minimum cash condition.</p>'
    return parse_filing(raw.decode(), filing("8-K", sequence, day, items="1.01"))


def periodic():
    return {
        **filing("10-Q", 2, "2026-12-07"),
        "deadline": "2027-02-06",
        "trust": {
            "per_share": 10,
            "assets": 1e8,
            "public_shares": 1e7,
            "assets_as_of": "2026-09-30",
            "basis": "filed per-share amount",
        },
    }


def quote(symbol, value, day=DATE):
    return {
        "sym": symbol,
        "price": value,
        "last_trade_date": day,
        "currency": "USD",
        "last_volume": 1000,
        "source": "https://example.com/delayed",
        "prev_close": value,
        "avg_vol_20d": 1000,
        "bars": [{"date": day, "price": value, "volume": 1000}],
        "fetched_at": f"{day}T21:20:00Z",
        "available_at": f"{day}T21:20:00Z",
    }


def config():
    return load_config(ROOT / "config.yaml")


def row_for(records, *, date=DATE, quotes=None, borrow=None, history=()):
    state = issuer_state(candidate(), records, session_close(date))
    return build_row(
        state,
        quotes
        or {"common": quote("TEST", 10, date), "right": quote("TEST.R", 0.33, date)},
        None,
        borrow,
        history,
        config(),
        f"{date}T21:20:00Z",
    )


class ResearchCalculations(unittest.TestCase):
    def test_worked_examples(self):
        hedge = hedge_math(0.1, 0.33, 10, 10)
        self.assertAlmostEqual(hedge["cost"], 3.30)
        self.assertAlmostEqual(hedge["lock_in_if_closes"], 6.70)
        self.assertAlmostEqual(hedge["pnl_if_fails"], -3.30)
        self.assertAlmostEqual(hedge["breakeven_raw"], 0.33)
        self.assertAlmostEqual(hedge_math(0.1, 0.33, 10, 10, 1)["p_star"], 0.43)
        unhedged = unhedged_math(0.1, 0.33, [5, 7, 9.9])
        self.assertAlmostEqual(
            unhedged["scenarios"][1]["multiple_at_V"], 2.12, places=2
        )
        self.assertAlmostEqual(unhedged["scenarios"][2]["multiple_at_V"], 3)
        self.assertIsNone(hedge_math(0.1, None, 10, 10))

    def test_unexplained_price_move_requires_an_adjacent_session_and_source(self):
        state = issuer_state(
            candidate(), [ipo(), periodic(), bca()], session_close(DATE)
        )
        state["filings_today"] = False
        common = quote("TEST", 10)
        right = {
            **quote("TEST.R", 0.60),
            "prev_close": 0.30,
            "prev_close_date": "2026-12-09",
        }
        row = build_row(
            state,
            {"common": common, "right": right},
            None,
            None,
            [],
            config(),
            "2026-12-10T21:20:00Z",
        )
        alerts, _ = new_alerts([state], [row], session_close("2026-12-09"), config())
        (move,) = [alert for alert in alerts if alert["kind"] == "PRICE_MOVE_NO_FILING"]
        self.assertEqual(move["accession"], bca()["source"]["accession"])
        self.assertEqual(move["price_source"], right["source"])
        state["filings_today"] = True
        alerts, _ = new_alerts([state], [row], session_close("2026-12-09"), config())
        self.assertFalse(
            any(alert["kind"] == "PRICE_MOVE_NO_FILING" for alert in alerts)
        )

    def test_warrant_trigger_uses_full_session_window(self):
        record = ipo()
        record["terms"].update(
            has_warrant=True,
            shares_per_warrant=1,
            warrants_per_unit=0.5,
            warrant_strike=11.5,
            triggers=[{"price": 18, "n_days": 2, "of_days": 3, "kind": "unknown"}],
        )
        mark = quote("TEST", 18.5)
        mark["bars"] = [
            {"date": day, "price": price}
            for day, price in (("2026-12-08", 18.2), ("2026-12-09", 17), (DATE, 18.5))
        ]
        row = row_for([record], quotes={"common": mark})
        warrant = row["warrant"]
        self.assertEqual(warrant["intrinsic"], 7)
        (trigger,) = warrant["redemption_triggers"]
        self.assertEqual(trigger["trigger_days_met"], 2)
        self.assertTrue(trigger["trigger_threshold_met"])
        self.assertAlmostEqual(trigger["trigger_distance_pct"], -0.5 / 18.5)

    def test_ticker_component_matching(self):
        info = {
            "fields": ["cik", "name", "ticker", "exchange"],
            "data": [
                [1999999, "Example Acquisition Corp", "TEST", "NYSE"],
                [1977777, "Other Company Inc", "EXOR", "NYSE"],
            ],
        }
        listing = [
            {"ticker": ticker, "name": name, "venue": "NYSE", "fin_status": None}
            for ticker, name in (
                ("TEST", "Example Acquisition Corp - Class A Common Stock"),
                ("TEST.R", "Example Acquisition Corp - Rights"),
                ("TEST.U", "Example Acquisition Corp - Units"),
                ("EXOR", "Other Company Inc - Common Stock"),
            )
        ]
        (group,) = build_universe(listing, info)
        self.assertEqual(
            (group["cik"], group["common"], group["right"], group["unit"]),
            (CIK, "TEST", "TEST.R", "TEST.U"),
        )

    def test_preferred_class_cannot_displace_spac_common(self):
        info = {
            "fields": ["cik", "name", "ticker", "exchange"],
            "data": [[1999999, "ClearThink 1 Acquisition Corp", "CTAA", "Nasdaq"]],
        }
        listings = [
            {"ticker": "CTAA", "name": "ClearThink 1 Acquisition Corp - Class A Ordinary Shares",
             "venue": "Nasdaq", "fin_status": "N"},
            {"ticker": "CTAAU", "name": "ClearThink 1 Acquisition Corp - Units",
             "venue": "Nasdaq", "fin_status": "N"},
            {"ticker": "CTA$A", "name": "EIDP, Inc. Preferred Stock", "venue": "NYSE", "fin_status": None},
        ]
        (row,) = build_universe(listings, info)
        self.assertEqual(row["common"], "CTAA")
        self.assertEqual(row["unit"], "CTAAU")

    def test_chart_ticker_is_role_specific_and_verified(self):
        self.assertEqual(chart_symbol("TEST.U", "unit"), "TEST-UN")
        self.assertEqual(chart_symbol("TEST.W", "warrant"), "TEST-WT")
        self.assertEqual(chart_symbol("TEST.W", "common"), "TEST-W")
        self.assertEqual(chart_symbol("TESTU", "unit"), "TESTU")
        def quote_cache(symbol, currency):
            result = {"meta": {"symbol": symbol, "currency": currency},
                      "timestamp": [int(session_close(DATE).timestamp())],
                      "indicators": {"quote": [{"close": [10.5], "volume": [5]}]}}
            return SimpleNamespace(data=lambda *a, **kw: ({"chart": {"result": [result]}}, DATE))

        item = chart(quote_cache("TEST-UN", "USD"), "TEST.U", "2026-12-11", DATE, role="unit")
        self.assertEqual(item["sym"], "TEST.U")
        self.assertIn("/TEST-UN?", item["source"])
        self.assertEqual(item["last_trade_date"], DATE)
        for symbol, currency in (("TEST", "USD"), ("TEST-UN", "CAD")):
            with self.assertRaises(PublicDataError):
                chart(quote_cache(symbol, currency), "TEST.U", DATE, DATE, role="unit")

    def test_boolean_equity_evidence(self):
        text = "We may enter a letter of intent, confidentiality or other similar agreement and terminate the agreement as stated."
        self.assertEqual(filing_events(text, filing("10-Q", 3), {}), [])
        self.assertEqual(
            filing_events(
                "We may enter into a merger agreement.",
                filing("8-K", 3, items="1.01"),
                {},
            ),
            [],
        )
        self.assertEqual(
            filing_events(
                "The Company entered into a business combination agreement with Another, Inc.",
                filing("8-K", 4, items="8.01"),
                {},
            ),
            [],
        )
        self.assertEqual(
            filing_events(
                "On December 10, 2026, the Company signed a non-binding letter of intent with Acme Limited.",
                filing("8-K", 5, items="8.01"),
                {},
            )[0]["target"],
            "Acme Limited",
        )
        self.assertEqual(
            filing_events(
                "If the business combination agreement is terminated later.",
                filing("8-K", 6, items="1.02"),
                {},
            ),
            [],
        )
        self.assertEqual(
            terms("Our sponsor is the company, its parent.", {})["sponsor"], None
        )


class TimelinesAndPaper(unittest.TestCase):
    def test_acceptance_cutoff_and_repeat_deal(self):
        stop = parse_filing(
            "<p>The Company terminated the business combination agreement.</p>",
            filing("8-K", 4, DATE, 22, "1.02"),
        )
        row = row_for([ipo(), periodic(), bca(), stop])
        self.assertEqual(row["status"], "announced")
        self.assertNotIn(stop["source"], row["filing_evidence"])
        later = bca("2026-12-11", 5)
        state = issuer_state(
            candidate(),
            [ipo(), periodic(), bca(), stop, later],
            session_close("2026-12-11"),
        )
        self.assertEqual(
            [deal["outcome"] for deal in state["deals"]], ["terminated", "pending"]
        )

    def test_item_506_with_a_completed_merger_and_shell_exit(self):
        record = {
            **filing("8-K", 123, "2026-12-11", items="2.01,5.06"),
            "period": "2026-12-10",
        }
        events = filing_events(
            "On December 10, 2026, Merger Sub was merged with and into Example, Inc. "
            "Item 5.06 Change in Shell Company Status. The company ceased to be a shell company.",
            record,
            {"common": "NEW"},
        )
        (event,) = [item for item in events if item["kind"] == "deal_closed"]
        self.assertEqual(event["date"], "2026-12-10")
        self.assertEqual(event["post_close_ticker"], "NEW")

    def test_only_funded_months_extend_the_deadline(self):
        program = filing("8-K", 6, "2026-09-23", 20, "5.07")
        program["events"] = [
            {
                "kind": "extension_voted",
                "date": "2026-09-23",
                "authorized_until": "2027-09-23",
                "extension_max_months": 12,
                "new_deadline": None,
                "source": program["source"],
            }
        ]
        third = parse_filing(
            "<p>The Insiders deposited the Contribution for the third month of the Extension.</p>",
            filing("8-K", 7, "2026-11-25", 20, "8.01"),
        )
        base = {
            **periodic(),
            "filed": "2026-09-01",
            "source": filing("10-Q", 8, "2026-09-01")["source"],
            "deadline": "2026-09-23",
        }
        with_program = row_for([ipo(), base, program])
        self.assertEqual(with_program["deadline"]["date"], "2026-09-23")
        row = row_for([ipo(), base, program, third])
        self.assertEqual(row["deadline"]["date"], "2026-12-23")
        self.assertTrue(row["deadline_estimated"])
        self.assertEqual(row["fact_sources"]["deadline"], third["source"])
        self.assertEqual(row["fact_sources"]["deadline_terms"], program["source"])

    def test_sponsor_starts_after_prior_outcome_was_known(self):
        state = issuer_state(
            candidate(), [ipo(), periodic(), bca()], session_close(DATE)
        )
        history = [
            {
                "name": "Example Acquisition II",
                "sponsor": "Example Sponsor LLC",
                "spac_id": "0001888888",
                "end_date": "2026-12-01",
                "outcome": "closed",
                "outcome_source": filing("8-K", 8, "2026-12-03")["source"],
            },
            {
                "name": "Example Acquisition I",
                "sponsor": "Example Sponsor LLC",
                "spac_id": "0001777777",
                "end_date": "2026-12-01",
                "outcome": "closed",
                "outcome_source": filing("8-K", 9, DATE)["source"],
            },
        ]
        sponsor = sponsor_record(state, history, config())
        self.assertEqual(sponsor["finished_count"], 1)
        self.assertEqual(sponsor["completion_rate"], 1)
        self.assertIn(
            "sponsor_record_below_filter",
            decide(
                row_for([ipo(), periodic(), bca()], history=history),
                DATE,
                config(),
                "S2",
            )["pass_reasons"],
        )

    def test_s1_with_unknown_borrow_and_with_manual_available(self):
        records = [ipo(), periodic(), bca()]
        signal = decide(row_for(records), DATE, config(), "S1")
        self.assertEqual(signal["decision"], "watch")
        self.assertEqual(signal["pass_reasons"], ["borrow_unknown"])
        self.assertIsNone(
            decide(row_for(records, date="2026-12-11"), "2026-12-11", config(), "S1")
        )
        borrow = {"shortable_qty": 10, "fee_rate_annual_pct": 5, "as_of": DATE}
        book = PaperBook()
        signals = book.day(
            [row_for(records, borrow=borrow)],
            DATE,
            f"{DATE}T21:20:00Z",
            config(),
            selectors=("S1",),
        )
        self.assertEqual(signals[0]["decision"], "paper_enter")
        self.assertEqual(signals[0]["entry"]["legs"][0]["qty"], 10)
        event = parse_filing(
            "<p>The Company terminated the business combination agreement.</p>",
            filing("8-K", 5, "2026-12-11", 13, "1.02"),
        )
        exits = book.day(
            [row_for([*records, event], date="2026-12-11")],
            "2026-12-11",
            "2026-12-11T21:20:00Z",
            config(),
            selectors=("S1",),
        )
        self.assertEqual(exits[0]["signal_id"], signals[0]["signal_id"])
        self.assertAlmostEqual(exits[0]["pnl"]["gross"], -3.30)
        self.assertEqual(exits[0]["exit"]["reason"], "terminated")
        self.assertEqual(
            book.day(
                [row_for([*records, event], date="2026-12-11")],
                "2026-12-11",
                "2026-12-11T21:20:00Z",
                config(),
                selectors=("S1",),
            ),
            [],
        )

    def test_s5_reports_separate_horizons_and_stop(self):
        close_date = "2026-12-07"
        close = filing("8-K", 5, close_date, 19, "5.06")
        close["events"] = [
            {
                "kind": "deal_closed",
                "date": close_date,
                "post_close_ticker": "NEW",
                "source": close["source"],
                "float_shares": 700000,
            }
        ]
        redemption = filing("8-K", 4, "2026-12-04", 19, "5.07")
        redemption["events"] = [
            {
                "kind": "deal_approved",
                "date": "2026-12-04",
                "redeemed_pct": 0.95,
                "source": redemption["source"],
            }
        ]
        records = [ipo(), periodic(), bca("2026-12-03"), redemption, close]
        borrow = {"shortable_qty": 1, "fee_rate_annual_pct": 5, "as_of": DATE}
        cfg = config()
        cfg["s5_max_float_shares"] = 1000000
        book = PaperBook()
        row = row_for(records, borrow=borrow, quotes={"common": quote("NEW", 8)})
        signals = book.day([row], DATE, f"{DATE}T21:20:00Z", cfg, selectors=("S5",))
        self.assertEqual(
            {item["inputs"]["horizon_sessions"] for item in signals}, {20, 60, 120}
        )
        self.assertTrue(all(item["decision"] == "paper_enter" for item in signals))
        day = "2026-12-11"
        stopped = row_for(
            records, borrow=borrow, date=day, quotes={"common": quote("NEW", 12, day)}
        )
        exits = book.day([stopped], day, f"{day}T21:20:00Z", cfg, selectors=("S5",))
        self.assertEqual(
            [position["exit"]["reason"] for position in exits], ["stopped"] * 3
        )


class RefreshArtifacts(unittest.TestCase):
    def test_saturday_recovery_uses_fridays_close_without_sealing_a_paper_day(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d)
            args = SimpleNamespace(
                output=out, cache=out / "cache", config=ROOT / "config.yaml",
                limit=None, offline=False, workers=1, no_cache=False, skip_options=True,
                preview=False, no_publish=False, correction=None,
                dashboard_feed=out / "dashboard/spac_tracker.json", dashboard_close="2026-12-11",
            )
            now = datetime(2026, 12, 12, 11, 13, tzinfo=UTC)
            def collect(_cache, _out, cutoff, _workers, _limit, *, sealed=False):
                self.assertEqual(cutoff, session_close(args.dashboard_close))
                return [issuer_state(candidate(), [ipo(), periodic()], cutoff)], [], [], 1
            def market(_cache, states, day, stamp, workers, skip_options):
                self.assertEqual(day, args.dashboard_close)
                return {"TEST": quote("TEST", 10, day)}, [], {}
            with patch("spac.refresh.collect_states", side_effect=collect), \
                 patch("spac.refresh.collect_market", side_effect=market):
                feed = refresh(args, clock=now)
                self.assertEqual(feed["health"]["prices"]["session"], args.dashboard_close)
                self.assertEqual(feed["as_of"], args.dashboard_close)
                self.assertTrue(feed["generated_at"].startswith("2026-12-12"))
                self.assertTrue(args.dashboard_feed.exists())
                self.assertFalse((out / "daily_snapshots/2026-12-11.json").exists())
                self.assertFalse((out / "ledger/paper_ledger.jsonl").exists())
                repeated = refresh(args, clock=now)
                self.assertTrue(repeated["health"]["prices"]["recovery_attempted"])
                prior = json.loads(args.dashboard_feed.read_text(encoding="utf-8"))
                prior["health"]["prices"]["responses"] += 1
                args.dashboard_feed.write_text(json.dumps(prior), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "lost source coverage"):
                    refresh(args, clock=now)
                self.assertEqual(json.loads(args.dashboard_feed.read_text(encoding="utf-8")), prior)
                args.dashboard_close = "2026-12-10"
                with self.assertRaisesRegex(ValueError, "latest completed"):
                    refresh(args, clock=now)

    def test_borrow_malformed_stops_and_stale_retained_as_unknown(self):
        cutoff = session_close(DATE)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "inputs/borrow")
            path.mkdir(parents=True)
            self.assertEqual(load_borrow(Path(d), config(), cutoff)[0], {})
            stale = path / "ibkr_shortable_2026-12-01.csv"
            stale.write_text(
                "SYMBOL,CURRENCY,Available,Indicative_Rate,Lenders,AS_OF\nTEST,USD,42,5%,4,2026-12-01\n",
                encoding="utf-8",
            )
            self.assertEqual(load_borrow(Path(d), config(), cutoff)[0], {})
            bad = path / "ibkr_shortable_2026-12-10.csv"
            bad.write_text("symbol,shortable_qty\nTEST,10\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "malformed borrow CSV headers"):
                load_borrow(Path(d), config(), cutoff)

    def test_final_replay_alert_dedupe_and_snapshot_immutability(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d)
            args = SimpleNamespace(
                output=out,
                cache=out / "cache",
                config=ROOT / "config.yaml",
                limit=None,
                offline=False,
                workers=1,
                no_cache=False,
                skip_options=True,
                preview=False,
                no_publish=False,
                correction=None,
                dashboard_feed=out / "dashboard/spac_tracker.json",
            )
            states = []

            def collect(_cache, _out, cutoff, _workers, _limit, *, sealed=False):
                state = issuer_state(
                    candidate(), [ipo(), periodic(), bca("2026-12-10")], cutoff
                )
                states.append(state)
                return [state], [], [], 1

            def market(_cache, states, day, stamp, workers, skip_options):
                return (
                    {
                        "TEST": quote("TEST", 10, day),
                        "TEST.R": quote("TEST.R", 0.33, day),
                    },
                    [],
                    {},
                )

            with (
                patch("spac.refresh.collect_states", side_effect=collect),
                patch("spac.refresh.collect_market", side_effect=market),
            ):
                first = refresh(args, clock=datetime(2026, 12, 10, 21, 20, tzinfo=UTC))
                snap = out / "daily_snapshots/2026-12-10.json"
                initial = snap.read_bytes()
                ledger_path = out / "ledger/paper_ledger.jsonl"
                before, ledger = journal(ledger_path)
                self.assertEqual(first["alerts"][0]["kind"], "BCA_SIGNED")
                self.assertEqual(replay(out, DATE), ledger)
                second = refresh(args, clock=datetime(2026, 12, 10, 22, 0, tzinfo=UTC))
                self.assertEqual(first, second)
                self.assertEqual(initial, snap.read_bytes())
                self.assertEqual(before, ledger_path.read_bytes())
                args.correction = 1
                revised = refresh(args, clock=datetime(2026, 12, 10, 22, 5, tzinfo=UTC))
                self.assertEqual(revised["revision"]["number"], 1)
                self.assertEqual(revised, read_json(args.dashboard_feed))
                self.assertEqual(before, ledger_path.read_bytes())
                self.assertEqual(initial, snap.read_bytes())
                correction = read_json(
                    out / "daily_snapshots/2026-12-10.correction-1.json"
                )
                self.assertEqual(correction["correction_of"], DATE)
                imported = import_correction(out, DATE, 2, snap)
                self.assertEqual(read_json(imported)["correction_of"], DATE)
                rejected = out / "reviewed.json"
                correction["research_rows"][0]["status_source"]["accepted_at"] = (
                    "2026-12-11T01:00:00Z"
                )
                rejected.write_text(json.dumps(correction), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "after the sealed cutoff"):
                    import_correction(out, DATE, 3, rejected)
                args.correction = None
                repeated = refresh(
                    args, clock=datetime(2026, 12, 10, 22, 30, tzinfo=UTC)
                )
                self.assertEqual(repeated, revised)
                tomorrow = refresh(
                    args, clock=datetime(2026, 12, 11, 21, 20, tzinfo=UTC)
                )
                self.assertFalse(tomorrow["alerts"])
                self.assertTrue(replay(out, "2026-12-11"))
                self.assertEqual(replay(out, "2026-12-11"), journal(ledger_path)[1])
                validate_feed(read_json(args.dashboard_feed))
                ids = [item["record_id"] for item in journal(ledger_path)[1]]
                self.assertEqual(len(ids), len(set(ids)))
                self.assertEqual(len(states), 3)


if __name__ == "__main__":
    unittest.main()


def test_bounded_market_retry_excludes_cooldowns_and_permanent_errors():
    from spac.refresh import retry_market_symbols
    errors = {"OK": None, "PAUSE": "cooling down after HTTP 429", "DENIED": "HTTP 403",
              "GONE": "HTTP 404", "ONE": "HTTP 503 for remote", "TWO": "read timed out"}
    assert retry_market_symbols(errors) == ["ONE", "TWO"]
    assert len(retry_market_symbols({str(i): "HTTP 502" for i in range(60)})) == 24
