"""Offline only. Report diagnostics never consult the broker or arm."""
import json
from _system.trading.rs_paper_executor.operations_feed import decision_clocks
from _system.trading.rs_paper_executor.pilot_status import candidate_status, delivery_clocks
from _system.trading.rs_paper_executor.policy import Calendar, Policy

NOW = "2026-12-14T16:32:00Z"
STAMP = "2026-12-14T16:25:20Z"
POLICY = Policy(entry_cutoff_et="15:30")
TEST = {
    "ticker": "TEST", "cik": "123", "id": "test", "published_at": STAMP,
    "publication_clock": "timestamp", "first_seen_at": "2026-12-14T16:26:02Z",
    "status": "scheduled", "effective_date": "2026-12-17", "ordinal_min": 2,
    "checks": {name: {"state": "pass"} for name in ("fundamentals", "announcement", "repeat", "timing")},
    "result": "passes_screen", "financials": {"score": 64.3, "signal_count": 3},
    "source_urls": [{"sha256": "a"*64}],
}


def status(evidence=None, row=TEST, now=NOW, **kwargs):
    return candidate_status(row, {"generated_at": now}, evidence or {}, POLICY, Calendar(), now, **kwargs)


def test_receipts_bind_exact_decisions_and_report_late_pilot_delivery(tmp_path):
    candidate = dict(TEST, first_analysis_at="2026-12-14T16:27:00Z", first_scored_at=NOW, first_pass_at=NOW)
    events = tmp_path / "events"
    events.mkdir()
    path = events / "2026-12-14.jsonl"
    late = "2026-12-14T16:42:00Z"

    def receipt(at, row):
        return json.dumps({"local_committed_at": at, "publication_id": "verified",
                           "decision_clocks": decision_clocks({"candidates": [row]}, at)})

    path.write_text("\n".join([receipt(NOW, dict(candidate, first_pass_at=None)),
                               receipt(late, candidate), receipt("2026-12-14T16:50:00Z", candidate)]))
    clocks = delivery_clocks(tmp_path, "2026-12-14", [candidate], late)["test"]
    assert clocks["first_analysis_at"] == NOW and clocks["first_pass_at"] == late
    assert not delivery_clocks(tmp_path, "2026-12-14", [dict(candidate, first_analysis_at=NOW)], late)
    assert status(row=dict(candidate, pilot_pass_received_at=late), now=late)["late_stage"] == "analysis_to_pilot"


def test_historical_and_duplicate_are_audits_even_with_an_apparent_clock():
    for row in [dict(TEST, status="historical"), dict(TEST, status="authorization"),
                dict(TEST, status="needs_review"), dict(TEST, duplicate_of="earlier"), TEST]:
        result = status(row=row, duplicate=row is TEST)
        assert result["outcome"] == "audit_only"
        assert not result.get("entry_deadline") and not result.get("review_due_at")
        assert not result.get("identity_check")


def test_missing_stale_and_unrun_are_distinct_and_bound_to_contract():
    ev = {"identities": {}, "borrow": {"42": {"at": NOW}}, "eligibility": {}}
    row = status(ev)
    assert row["identity_check"] == "missing" and row["borrow_check"] == "not_run"
    identity = {"cik": "123", "verified": True, "source_sha256": "b"*64, "source_url": "https://example.org",
                "action_source_sha256": "a"*64, "conid": 99, "at": NOW, "type": "CS", "currency": "USD",
                "valid_until": STAMP}
    ev["identities"]["TEST"] = identity
    assert status(ev)["identity_check"] == "stale"
    identity["valid_until"] = "2026-12-15T16:00:00Z"
    assert status(ev)["halt_check"] == "missing"
    ev["eligibility"]["99"] = {"conid": 99, "at": STAMP, "complete": True,
                                "source_verified": True, "halted": False, "ssr": True}
    assert status(ev)["ssr_check"] == "stale"
    ev["eligibility"]["99"]["at"] = NOW
    row = status(ev)
    assert row["halt_check"] == "pass" and row["ssr_check"] == "restricted"
    assert row["borrow_check"] == "not_run"
    ev["eligibility"]["99"]["ssr"] = False
    assert status(ev)["borrow_check"] == "missing"
    ev["borrow"]["99"] = {"at": "2026-12-14T15:00:00Z", "conid": 99, "available_shares": 300, "apr": 0.01}
    assert status(ev)["borrow_check"] == "stale"
    ev["borrow"]["99"]["at"] = NOW
    assert status(ev)["outcome"] == "ready"
    assert status(ev, feed_fresh=False)["identity_check"] == "not_run"


def test_late_recovery_and_rescore_never_reopen_regular_window_or_extend_cutoff():
    row = dict(TEST, first_seen_at="2026-12-14T16:45:00Z", analyzed_at="2026-12-14T16:46:00Z")
    for clock in ["2026-12-14T16:46:00Z","2026-12-14T16:55:00Z"]:
        result = status(row=row, now=clock)
        assert result["outcome"] == "expired"
        assert result["entry_deadline"] == "2026-12-14T16:40:20+00:00"
        assert result["late_stage"] == "publication_to_receipt"
        assert not result.get("identity_check")
    late = status(row=dict(TEST, first_analysis_at="2026-12-14T16:43:00Z"), now="2026-12-14T16:48:00Z")
    assert late["late_stage"] == "receipt_to_analysis"
    cutoff = status(row=dict(TEST, published_at="2026-12-14T20:24:00Z", first_seen_at="2026-12-14T20:25:00Z"),
                    now="2026-12-14T20:30:00Z")
    assert cutoff["outcome"] == "expired" and cutoff["entry_deadline"] == "2026-12-14T15:30:00-05:00"


def test_market_report_keeps_separately_timed_halts_and_positive_rule_201_evidence():
    from _system.trading.rs_evidence.eligibility import build_eligibility
    from _system.trading.rs_evidence.sources import shorthalts_url
    from _system.trading.rs_paper_executor.pilot_status import market_checks
    day = NOW[:10]
    restriction = {"day": day, "as_of": day + "T09:15:26Z", "source_url": shorthalts_url(day),
                   "symbols": {"TEST": "12/11/2026 9:30:00 AM"}, "source_sha256": "a"*64}
    feed = {"as_of": "2026-12-14T16:31:51Z", "items": [], "complete": True}

    def report(at, listed=True, approved=True):
        rows, _ = build_eligibility({99: "TEST"}, NOW, halt_feed=feed, halt_feed_clears=approved,
                                    restrictions=[restriction] if listed else [])
        return market_checks(99, {"eligibility": rows}, POLICY, at)

    assert report(NOW) == {"halt_check": "pass", "ssr_check": "restricted", "borrow_check": "not_run"}
    assert report(NOW, approved=False) == {
        "halt_check": "unverified", "ssr_check": "restricted", "borrow_check": "not_run"}
    assert report(NOW, listed=False) == {
        "halt_check": "pass", "ssr_check": "unverified", "borrow_check": "not_run"}
    assert report("2026-12-14T16:32:22Z")["halt_check"] == "stale"
    assert report("2026-12-15T16:32:22Z")["ssr_check"] == "stale"
