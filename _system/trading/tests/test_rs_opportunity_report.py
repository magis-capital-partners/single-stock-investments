"""The read-only decision record must keep research, rehearsal and actual cash separate."""

import hashlib
import json
import sqlite3

import pytest

from _system.trading.rs_paper_executor.inbox import proposals
from _system.trading.rs_paper_executor.journal import Journal
from _system.trading.rs_paper_executor.opportunity_report import (
    RESEARCH_DIRECTORY,
    build_report,
    frozen_study,
    main,
    markdown,
    select_actions,
)
from _system.trading.rs_paper_executor.safety import LIVE_PREFIX, PREFIX
from _system.trading.tests import test_rs_ticket_settlement as fixtures

closed, ticket, no_network = fixtures.closed, fixtures.ticket, fixtures.no_network


NOW = "2026-11-18T15:01:00Z"
DAY = "2026-11-25"


def candidate(event_id="sec:first", **updates):
    return {"id": event_id, "ticker": "TEST", "cik": "12345", "status": "scheduled", "result": "passes_screen",
            "effective_date": DAY, "published_at": "2026-11-18T14:57:00Z", "first_seen_at": "2026-11-18T14:58:00Z",
            "first_scored_at": "2026-11-18T15:00:30Z", "analyzed_at": NOW,
            "source_urls": [{"url": "https://example.invalid/filing", "sha256": "a" * 64}],
            "checks": {"announcement": {"state": "pass"}, "repeat": {"state": "pass"}},
            "cohort_outcomes": [{"policy_id": "five_day_shadow.v1", "lane": "capacity", "state": "open",
                                 "entry_shares": 50, "remaining_shares": 50, "pnl": {"estimated_net_pnl": 100}}],
            **updates}


def operations(*rows):
    return {"schema": "reverse_split_operational_evidence.v1", "generated_at": NOW, "candidates": list(rows),
            "candidate_count": len(rows), "details_complete": True}


def opportunity(*rows):
    return build_report(operations=operations(*rows))


def make_journal(path, prefix, role, pilot=False, partial=False, control=False):
    j = Journal(path, "policy-digest", prefix)
    try:
        j.set("endpoint", {"account": "DU1234", "port": 4002, "client_id": 171} if prefix == PREFIX
              else {"account": "U1234", "port": 7496, "client_id": 60})
        j.set("journal_role", role)
        signal = {**candidate(), "action_id": "sec:first", "action_day": DAY, "conid": 989,
                  "planned_exit_at": NOW, "synthetic_control": control,
                  "entry_evidence": {"account": {"account": "U1234"}, "borrow": {"apr": 0.43, "available_shares": 300}}}
        if pilot:
            j.set("live_pilot_checked:2026-11-18", {"id": signal["id"], "at": NOW})
        ref = j.intent(signal, "SELL", 10, 1.25, NOW)
        j.acknowledge(ref, 1)
        j.fill(ref, "exec-sell", 3 if partial else 10, 1.25, NOW, 1, "broker")
        j.event(NOW, "paper_order_submitted", {"ref": ref, "side": "SELL"})
        if not partial:
            cover = j.intent(signal, "BUY", 10, 1.10, NOW)
            j.acknowledge(cover, 2)
            j.fill(cover, "exec-buy", 10, 1.10, NOW, 1, "broker")
            j.event(NOW, "live_ticket_flat", {"signal_id": signal["id"], "last_order_ref": cover,
                                            "broker_shares": 0, "position_at": NOW})
        return ref
    finally:
        j.close()


def test_known_action_aliases_keep_publications_and_independent_policy_observations():
    first = candidate()
    duplicate = candidate("wire:second", cik="0000012345", first_seen_at=NOW)
    unknown_day = candidate("sec:unresolved", effective_date=None)
    recycled = candidate("sec:other", cik="99999")
    report = opportunity(duplicate, first, unknown_day, recycled)
    assert report["catalog"]["publisher_records"] == 4
    assert len(report["actions"]) == 3
    action = next(a for a in report["actions"] if a["key"] == "record:sec:first")
    assert [r["id"] for r in action["publications"]] == ["sec:first", "wire:second"]
    assert len(action["research"]) == 2 and not action["tickets"]
    assert report["prospective_research"] == [{"policy_id": "five_day_shadow.v1",
            "observed_actions": 3, "simulated_entries": 3, "open_at_capture": 3}]
    assert report["journal"] is None and report["disposition_counts"] == {"research_record_only": 3}
    assert frozen_study(RESEARCH_DIRECTORY)["cases"][1]["open_positions"] == 0


@pytest.mark.parametrize("role,prefix,pilot,expected", [
    ("paper", PREFIX, False, "broker_paper"), ("live", LIVE_PREFIX, True, "same_session_pilot"),
    ("live", LIVE_PREFIX, False, "live_policy_unclassified"),
])
def test_round_trip_reports_exact_shares_without_conflating_paper_and_study(tmp_path, role, prefix, pilot, expected):
    path = tmp_path / "journal.sqlite"
    make_journal(path, prefix, role, pilot=pilot)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    report = build_report(operations=operations(candidate()), journal=path)
    action, = report["actions"]
    ticket, = action["tickets"]
    assert ticket["basis"] == expected and ticket["sold"] == ticket["covered"] == 10
    assert ticket["gross_closed_usd"] == 1.5 and ticket["settlement"]["net_usd"] is None
    assert [f["commission"] for f in ticket["fills"]] == [1, 1]
    assert ticket["entry_checks"]["borrow"]["apr"] == 0.43
    assert ticket["policy_hash"] == "policy-digest"
    assert "U1234" not in json.dumps(report)
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digest
    cases = report["historical_five_session"]["cases"]
    assert cases[0]["id"] == "split_day_h5_single_base"
    assert (cases[0]["entered"], cases[0]["overdue_positions"]) == (62, 19)
    assert [round(case["net_pnl"], 2) for case in cases] == [9015.29, 7045.98, -6762.55, 14336.77, 10507.26]
    assert "One name · score tiers | 62" in markdown(report)
    assert "Three names · score tiers | 105" in markdown(report)
    assert report["journal"]["entry"]["orders"] == 1 and report["prospective_research"][0]["simulated_entries"] == 1
    assert len(action["broker_decisions"]) == 2


def test_partial_entry_and_unknowns_remain_visible(tmp_path):
    path = tmp_path / "journal.sqlite"
    ref = make_journal(path, LIVE_PREFIX, "live", pilot=True, partial=True)
    action, = build_report(journal=path)["actions"]
    assert action["disposition"] == "order_outcome_pending"
    ticket, = action["tickets"]
    assert ticket["working_or_unconfirmed_refs"] == [ref]
    assert ticket["journal_shares_short"] == 3 and ticket["gross_closed_usd"] is None


def test_foreign_identity_shadow_order_and_invalid_sources_refused(tmp_path):
    path = tmp_path / "journal.sqlite"
    make_journal(path, LIVE_PREFIX, "live", pilot=True)
    with pytest.raises(ValueError, match="issuer"):
        build_report(journal=path, operations=operations(candidate(cik="0000099999")))
    with sqlite3.connect(path) as db:
        db.execute("UPDATE meta SET value=? WHERE key='journal_role'", (json.dumps("shadow"),))
    with pytest.raises(ValueError, match="shadow journal contains"):
        build_report(journal=path)
    with pytest.raises(ValueError, match="candidate list"):
        build_report(operations={**operations(candidate()), "details_complete": False})
    with pytest.raises(ValueError, match="duplicate publisher"):
        opportunity(candidate(), candidate())
    missing = tmp_path / "missing.sqlite"
    with pytest.raises(sqlite3.OperationalError):
        build_report(journal=missing)
    assert not missing.exists()


def test_legacy_refusal_and_new_blocker_bind_without_inventing_fills(tmp_path):
    path = tmp_path / "shadow.sqlite"
    j = Journal(path, "p", LIVE_PREFIX)
    try:
        j.set("endpoint", {"account": "U1234", "port": 7496, "client_id": 60})
        j.set("journal_role", "shadow")
        j.event(NOW, "proposal_blocked", {"id": "sec:first", "reason": "missing SSR"})
        j.event(NOW, "shadow_entry_conditional", {"id": "sec:first", "cik": "12345", "fully_gated": False,
                                                 "eligibility_unknown": ["ssr"], "reason": "U1234 unarmed"})
    finally:
        j.close()
    report = build_report(journal=path, operations=operations(candidate()))
    action, = report["actions"]
    assert [e["kind"] for e in action["broker_decisions"]] == ["proposal_blocked", "shadow_entry_conditional"]
    assert action["disposition"] == "shadow_entry_conditional" and not action["tickets"]
    assert report["journal"]["basis"] == "broker_shadow" and "U1234" not in json.dumps(report)


def test_observation_records_do_not_turn_carry_or_later_score_into_a_live_entry(tmp_path, capsys):
    session = {"schema": "rs_research_simulation_observation.v1", "research_only": True,
               "start": "2026-11-18T14:30:00Z", "end": "2026-11-18T21:00:00Z", "checkpoint_state_at": "2026-11-18T21:01:00Z",
               "checkpoint_and_revision_verified": True,
               "events_first_received_in_window": 1, "events_with_first_score_in_window": 0,
               "events": [{"event_id": "sec:first", "ticker": "TEST",
               "first_received_at": NOW, "catalog_state_at_checkpoint": "fails_screen", "first_score_at": None}],
               "counterfactual_records": [{"event_id": "sec:older", "ticker": "CARRY", "policy_id": "p", "shares": 7,
                                           "recorded_at": NOW, "kind": "counterfactual_cover"}]}
    path = tmp_path / "session.json"
    path.write_text(json.dumps(session))
    main(["--observation", str(path), "--format", "json", "--ticker", "TEST"])
    result = json.loads(capsys.readouterr().out)
    action, = result["actions"]
    assert not action["tickets"] and action["publications"][0]["first_scored_at"] is None
    assert result["observed_sessions"][0]["events_first_received_in_window"] == 1
    assert result["journal"] is None and "fails screen" in markdown(result)
    with pytest.raises(ValueError, match="overlap"):
        build_report(observations=[session, session])
    with pytest.raises(ValueError, match="verified"):
        build_report(observations=[{**session, "checkpoint_and_revision_verified": False}])
    with pytest.raises(ValueError, match="count"):
        build_report(observations=[{**session, "events_first_received_in_window": 999}])
    with pytest.raises(ValueError, match="out-of-window"):
        build_report(observations=[{**session, "counterfactual_records": [
            {**session["counterfactual_records"][0], "recorded_at": session["end"]}]}])


def test_study_requires_bound_file_and_uses_right_primary_source(tmp_path):
    (tmp_path / "manifest.json").write_bytes((RESEARCH_DIRECTORY / "manifest.json").read_bytes())
    (tmp_path / "summary.json").write_bytes(b"{}")
    with pytest.raises(ValueError, match="manifest"):
        frozen_study(tmp_path)
    row = candidate(source_urls=[{"sha256": "wrong"}, {"sha256": "reviewed"}])
    identity = {"cik": row["cik"], "at": NOW, "valid_until": NOW, "conid": 1, "source_url": "https://example.invalid",
                "source_sha256": "proof", "action_source_sha256": "reviewed"}
    proposal, = proposals(operations(row), {"identities": {"TEST": identity}}, NOW)
    assert proposal["source_sha256"] == "reviewed" and proposal["first_scored_at"] == row["first_scored_at"]
    assert proposal["financial_known_at"] == NOW
    row["source_urls"] = [{}]
    identity.pop("action_source_sha256")
    assert proposals(operations(row), {"identities": {"TEST": identity}}, NOW) == []


def test_revised_announcement_keeps_broker_ticket_bound_to_the_version_it_used(tmp_path):
    path = tmp_path / "paper.sqlite"
    make_journal(path, PREFIX, "paper")
    original = candidate()
    updated = {**original, "ticker": "NEW", "first_seen_at": NOW}
    report = build_report(operations=operations(updated), journal=path)
    current, = select_actions(report, "NEW")["actions"]
    assert not current["tickets"]
    old, = select_actions(report, "TEST")["actions"]
    assert old["tickets"][0]["source_signal_id"] == original["id"]
    assert set(old["publications"][0]["binding_conflict_fields"]) == {"ticker", "first_seen_at"}
    renamed = opportunity(candidate(), candidate("wire:later", ticker="NEW", first_seen_at=NOW))
    assert select_actions(renamed, "NEW")["actions"][0]["ticker"] == "TEST"


@pytest.mark.parametrize("damage", ["position", "order", "signal", "orphan", "endpoint"])
def test_inconsistent_broker_identity_cannot_hide_or_reassign_shares(tmp_path, damage):
    path = tmp_path / "journal.sqlite"
    make_journal(path, LIVE_PREFIX, "live", pilot=True)
    with sqlite3.connect(path) as db:
        if damage == "position":
            db.execute("UPDATE positions SET conid=222")
        elif damage == "order":
            db.execute("UPDATE orders SET conid=222 WHERE side='BUY'")
        elif damage == "signal":
            db.execute("UPDATE signals SET payload=json_set(payload,'$.conid',222)")
        elif damage == "orphan":
            db.execute("UPDATE positions SET shares=2,signal_id='unowned'")
        else:
            db.execute("UPDATE meta SET value=json_set(value,'$.client_id',17) WHERE key='endpoint'")
    with pytest.raises(ValueError):
        build_report(journal=path)


def test_complete_pilot_recovers_reviewed_net_only_from_matching_statement(closed):
    path, entry, receipt, root = closed
    raw = fixtures.encode(root, receipt)
    report = build_report(journal=path, settlement=(receipt, raw))
    action, = report["actions"]
    ticket, = action["tickets"]
    assert (action["disposition"], ticket["basis"], ticket["entry_ref"]) == ("settled", "same_session_pilot", entry)
    assert ticket["settlement"]["net_usd"] is not None and ticket["settlement"]["source_sha256"] == receipt["statement_sha256"]
    assert receipt["account"] not in json.dumps(report)
    wrong = build_report(journal=path, settlement=({**receipt, "statement_sha256": "0" * 64}, raw))
    failed, = wrong["actions"]
    assert failed["disposition"] == "statement_discrepancy"
    assert failed["tickets"][0]["settlement"]["net_usd"] is None
