"""Offline tests for research-only status evidence. No broker or remote sources."""

import json
import sqlite3

import pytest

from _system.trading.rs_evidence.status_evaluation import (
    entitlement_results,
    evaluation,
    journal_events,
    replay_sample,
)

AT = "2026-11-20T16:00:00Z"
LATER = "2026-11-20T16:02:00Z"
CALENDAR = {
    "coverage_start": "2026-11-20",
    "coverage_end": "2026-11-22",
    "sessions": [{"open": "2026-11-20T14:30:00Z", "close": "2026-11-20T21:00:00Z"}],
}
BASE = {
    "id": "original",
    "ticker": "XYZ",
    "cik": "0012",
    "publication_clock": "timestamp",
    "published_at": AT,
    "first_seen_at": AT,
    "status": "scheduled",
    "effective_date": "2026-11-25",
    "source_urls": [{"sha256": "a" * 64}],
}


def run(rows, events=(), packets=()):
    ops = {
        "schema": "reverse_split_operational_evidence.v1",
        "details_complete": True,
        "generated_at": "2026-11-22T09:00:00Z",
        "candidate_count": len(rows),
        "candidates": rows,
    }
    return evaluation(ops, packets, {}, CALENDAR, events)


def test_only_original_real_scheduled_actions_count_and_unknown_is_not_status_only():
    rows = [
        BASE,
        dict(BASE, id="repeat-wire", first_seen_at=LATER),
        dict(BASE, id="synthetic-control:1", cik="100"),
        dict(BASE, id="historical", status="historical"),
        dict(BASE, id="unknown", cik=None),
        dict(BASE, id="unknown-day", cik="327", effective_date=None),
    ]
    result = run(rows)
    assert result["excluded"] == {
        "duplicate_or_possible_duplicate": 1,
        "synthetic": 1,
        "issuer_or_action_unresolved": 2,
        "not_scheduled": 1,
    }
    assert result["venue_counts"] == {"unverified": {"downstream_untested": 1}}
    with pytest.raises(ValueError, match="repeated candidate IDs"):
        run([BASE, BASE])


def test_known_timing_blockers_and_score_metadata_is_not_broker_proof():
    late = dict(
        BASE,
        first_seen_at="2026-11-20T16:25:00Z",
        first_analysis_at="2026-11-20T16:26:00Z",
    )
    assert run([late])["unique_actions"][0]["other_blockers"] == [
        "receipt_outside_publication_window",
        "first_analysis_after_window",
    ]
    weekend = dict(
        BASE, first_seen_at="2026-11-21T16:00:00Z", published_at="2026-11-21T16:00:00Z"
    )
    assert run([weekend])["unique_actions"][0]["other_blockers"] == [
        "no_regular_session_in_entry_window"
    ]
    no_score = dict(
        BASE, first_scored_at=None, checks={"fundamentals": {"state": "fail"}}
    )
    assert (
        run([no_score])["unique_actions"][0]["classification"] == "downstream_untested"
    )


def test_positive_status_only_requires_the_same_real_issuer_action_and_clocks():
    proof = dict(
        BASE,
        action_id=BASE["id"],
        conid=111,
        fully_gated=False,
        eligibility_unknown=["ssr"],
    )

    def verdict(payload, kind="shadow_entry_conditional", at=LATER):
        return run([BASE], [(kind, at, payload)])["unique_actions"][0]["classification"]

    assert verdict(proof) == "status_only_observed"
    assert verdict(proof, "shadow_entry") == "downstream_untested"
    assert (
        verdict(dict(proof, fully_gated=True, eligibility_unknown=[]), "shadow_entry")
        == "fully_gated_observed"
    )
    for changed in (
        {"id": "other"},
        {"action_id": "other"},
        {"cik": "13"},
        {"ticker": "OTHER"},
        {"conid": True},
        {"synthetic_control": True},
        {"eligibility_unknown": ["margin"]},
        {"first_seen_at": LATER},
        {"published_at": LATER},
    ):
        assert verdict(dict(proof, **changed)) == "downstream_untested"
    assert verdict(proof, at="2026-11-20T16:20:00Z") == "downstream_untested"


def test_only_source_bound_owner_review_supplies_listing_not_trade_eligibility():
    packet = {
        "schema": "rs_security_approval_packet.v1",
        "approval": {"approved": True},
        "ticker": "XYZ",
        "candidate_id": "original",
        "primary_source_sha256": "a" * 64,
        "exchange": "Nasdaq",
        "cik": "12",
        "activation_allowed": False,
    }
    assert run([BASE], packets=[packet])["venue_counts"] == {
        "Nasdaq": {"downstream_untested": 1}
    }
    for field, value in (
        ("ticker", "XYZZ"),
        ("cik", "101"),
        ("candidate_id", "other"),
        ("approval", {}),
    ):
        assert (
            "unverified"
            in run([BASE], packets=[dict(packet, **{field: value})])["venue_counts"]
        )
    assert (
        "unverified"
        in run([BASE], packets=[packet, dict(packet, exchange="NYSE American")])[
            "venue_counts"
        ]
    )


def test_real_license_refusal_is_distinct_from_catalog_and_transport_errors(tmp_path):
    rows = [
        {
            "checked_at_et": AT,
            "status_catalog": {
                "mini": False,
                "primary": True,
                "other": True,
                "untried": True,
            },
        },
        {
            "dataset": "primary",
            "schema": "status",
            "error": "A live data license is required",
        },
        {"dataset": "other", "schema": "status", "error": "Name or service not known"},
    ]
    path = tmp_path / "probe.log"
    path.write_text("service chatter\n" + "\n".join(json.dumps(r) for r in rows))
    assert entitlement_results(path)["datasets"] == {
        "mini": "no_status_schema",
        "primary": "live_license_denied",
        "other": "access_unproven",
        "untried": "untested",
    }


def test_refuses_paper_journal(tmp_path):
    path = tmp_path / "journal.sqlite"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE meta(key,value)")
        db.executemany(
            "INSERT INTO meta VALUES(?,?)",
            [("journal_role", '"shadow"'), ("order_prefix", '"RSPAPER|"')],
        )
    with pytest.raises(ValueError, match="live-account shadow journal"):
        journal_events(path)


def test_broker_result_outside_session_or_for_another_contract_remains_untested():
    c = dict(
        BASE, published_at="2026-11-20T14:28:00Z", first_seen_at="2026-11-20T14:28:00Z"
    )
    proof = dict(
        c, action_id=c["id"], conid=101, eligibility_unknown=["ssr"], fully_gated=False
    )
    p = {
        "schema": "rs_security_approval_packet.v1",
        "approval": {"approved": True},
        "ticker": "XYZ",
        "cik": "12",
        "candidate_id": "original",
        "primary_source_sha256": "a" * 64,
        "exchange": "Nasdaq",
        "pre_split_conid_reference": 101,
        "conid": 901,
    }

    def result(at, conid):
        events = [("shadow_entry_conditional", at, dict(proof, conid=conid))]
        return run([c], events=events, packets=[p])["unique_actions"][0][
            "classification"
        ]

    assert result("2026-11-20T14:29:00Z", 101) == "downstream_untested"
    assert result("2026-11-20T14:30:00Z", 901) == "downstream_untested"
    assert result("2026-11-20T14:30:00Z", 101) == "status_only_observed"
    assert (
        "unverified"
        in run([c], packets=[dict(p, primary_source_sha256="b" * 64)])["venue_counts"]
    )


@pytest.mark.parametrize("bad", [None, [], {"packet": []}, {"symbols": []}])
def test_malformed_observation_degrades_only_until_a_new_baseline(bad):
    event = bad
    if isinstance(bad, dict):
        event = sample_event("update", 2, 2)
        event["packet"] = bad.get("packet", bad)
    sequence = [
        sample_event("baseline", 1, 1),
        event,
        sample_event("update", 3, 3),
        sample_event("baseline", 1, 4, "B"),
    ]
    assert replay(sequence) == ["clear", "unknown", "unknown", "clear"]


def sample_event(
    kind, seq, sec, generation="A", *, conid=101, venue="XNAS", halted=False, ssr=False
):
    at = f"2026-11-20T16:00:{sec:02d}Z"
    return {
        "kind": kind,
        "generation": generation,
        "sequence": seq,
        "checked_at": at,
        "packet": {
            "schema": "rs_market_status.v1",
            "source": "trial-feed",
            "coverage": [venue],
            "gapless": True,
            "current_as_of": at,
            "symbols": {
                "XYZ": {
                    "halted": halted,
                    "ssr": ssr,
                    "listing_venue": venue,
                    "conid": conid,
                }
            },
        },
    }


def replay(events):
    result = replay_sample(
        {
            "source": "trial-feed",
            "ticker": "XYZ",
            "conid": 101,
            "listing_venue": "XNAS",
            "events": events,
        }
    )
    assert result["authority"] == "offline_research_only"
    return [row["state"] for row in result["observations"]]


def test_startup_halt_ssr_and_gap_recovery_need_current_generation_state():
    events = [
        sample_event("update", 1, 1),
        sample_event("baseline", 2, 2),
        sample_event("update", 3, 3, halted=True),
        sample_event("update", 4, 4, ssr=True),
        sample_event("gap", 5, 5),
        sample_event("update", 6, 6),
        sample_event("baseline", 7, 7),
        sample_event("baseline", 10, 8, "B", ssr=None),
        sample_event("update", 11, 9, "B"),
        sample_event("update", 13, 10, "B"),
        sample_event("update", 14, 11, "B"),
    ]
    assert replay(events) == [
        "unknown",
        "clear",
        "restricted",
        "restricted",
        "unknown",
        "unknown",
        "unknown",
        "unknown",
        "clear",
        "unknown",
        "unknown",
    ]


@pytest.mark.parametrize(
    "fault",
    [
        "wrong_conid",
        "wrong_venue",
        "coverage",
        "old",
        "feed",
        "future",
        "gapless",
        "symbol",
    ],
)
def test_invalid_samples_do_not_clear_or_allow_heartbeat_to_restore_state(fault):
    event = sample_event("baseline", 1, 8)
    packet = event["packet"]
    if fault == "wrong_conid":
        packet["symbols"]["XYZ"]["conid"] = 102
    if fault == "wrong_venue":
        packet["symbols"]["XYZ"]["listing_venue"] = "XASE"
    if fault == "coverage":
        packet["coverage"] = ["XASE"]
    if fault == "old":
        packet["current_as_of"] = "2026-11-20T15:00:08Z"
    if fault == "future":
        packet["current_as_of"] = "2026-11-20T16:10:08Z"
    if fault == "gapless":
        packet["gapless"] = False
    if fault == "feed":
        packet["source"] = "other"
    if fault == "symbol":
        packet["symbols"] = {}
    assert replay([event, sample_event("update", 2, 9)]) == ["unknown", "unknown"]


def test_recovery_rejects_a_baseline_from_before_the_gap():
    after = sample_event("baseline", 1, 10, "B")
    after["packet"]["current_as_of"] = "2026-11-20T16:00:02Z"
    assert replay(
        [sample_event("baseline", 1, 1), sample_event("gap", 2, 8), after]
    ) == ["clear", "unknown", "unknown"]
