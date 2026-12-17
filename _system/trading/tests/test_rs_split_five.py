"""Offline client-60 lifecycle checks, including a short session and a holiday."""
from datetime import timedelta
import json
from pathlib import Path
import sqlite3

import pytest

from _system.trading.rs_evidence.identity import build_identities
from _system.trading.rs_paper_executor import arm, safety, watchdog
from _system.trading.tests.test_rs_evidence_producers import refs
from _system.trading.tests.test_rs_live_guards import LiveBroker
from _system.trading.rs_paper_executor.policy import Calendar, FIVE_RULES, Policy
from _system.trading.rs_paper_executor.pilot_timing import entry_window
from _system.trading.rs_paper_executor.split_open import freeze_decision
from _system.trading.tests.test_rs_live_pilot import (
    LIVE, cli, no_network, scored_ticket, set_opening_case, spx_file, ticket, write_arm,
)

OPEN = "2026-11-18T14:30:05Z"
DUE = "2026-11-24T20:59:03Z"
BASE = Path(__file__).parents[1] / "rs_paper_executor"
RULES = json.loads((BASE / "config.split-five.example.json").read_text())["policy"]


@pytest.fixture(autouse=True)
def isolated_held_watch(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "HELD_WATCH", tmp_path / "contracts.json")


def advance(ticket, now):
    day = now[:10]
    spx_file(ticket.root, 1_000_000, today=day)
    for old in list(ticket.root.rglob("2026-11-18/heartbeat.json")):
        new = old.parent.parent / day / old.name
        new.parent.mkdir(exist_ok=True)
        new.write_text(json.dumps({**json.loads(old.read_text()), "ts": now}))
    path = ticket.root / day / "book_margin_spx.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "ts": now}))
    ticket.broker.clock = now
    ticket.evidence["producers"] = {"eligibility": {"held_watch_ready": True, "generated_at": now}}
    ticket.broker.proof.update(at=now, ticker="TEST", halt_complete=True, halt_at=now)
    ticket.broker.loan["at"] = now
    ticket.broker.preview["at"] = now
    ticket.operations.update(generated_at=now, state_at=now)
    ticket.publish_generation()


def prepare(ticket, now=OPEN):
    ticket.broker.snap["excess_liquidity"] = 6_000_000
    set_opening_case(ticket, now=now)
    row = scored_ticket(ticket, 65, 1.5)
    path = ticket.root.parent / "config.json"
    config = json.loads(path.read_text())
    config["policy"] = RULES.copy()
    path.write_text(json.dumps(config))
    policy = Policy(**config["policy"]).validate()
    write_arm(path.parent / "arm_file", policy, schema=arm.FIVE_SCHEMA, gateway_rules=FIVE_RULES,
              overnight=True, hold_sessions=5, routine_price_stop=False, entry="split_open",
              launch_mode="automatic", target_notional=10000, max_name_notional=10000,
              max_gross_notional=10000, max_names=1, valid_until="2026-12-31T23:59:59Z")
    day = now[:10]
    accession = "0001104659-26-123456"
    url = f"https://www.sec.gov/Archives/edgar/data/{row['cik']}/{accession.replace('-', '')}/{accession}.txt"
    proof = dict(schema="rs_sec_split_terms.v1", cik=row["cik"], ticker=row["ticker"],
                 accession=accession, source_url=url, source_sha256=row["source_sha256"],
                 legal_effective_date=day, trading_date=day, ratio=row["ratio"],
                 new_cusip="52187K309", security_class="common shares", published_at=row["published_at"],
                 received_at=row["first_seen_at"], captured_at=row["analyzed_at"])
    row.update(effective_date=day, legal_effective_date=day, trading_date=day, action_day=day,
               result="fails_screen", split_open_sec_terms=proof,
               source_urls=[{"url": url, "sha256": row["source_sha256"]}])
    row["checks"]["timing"]["state"] = "fail"
    identity = ticket.evidence["identities"]["TEST"]
    identity.update(action_id=row["id"], terms_basis="sec_verified", proof={"sec_terms": proof},
                    action_day=day, isin="US52187K3095", valid_until=day+"T14:31:00Z")
    window = entry_window(row, Calendar(), policy)
    identity["split_decision"] = freeze_decision(row, identity, None, window, "1"*64, day+"T14:24:59Z")
    advance(ticket, now)
    return row, policy


def status(ticket, now):
    return watchdog.observe(json.loads((ticket.root.parent/"config.json").read_text()), ticket.state,
                            ticket.root.parent/"kill", owner_present=lambda _: False, now=now)


def test_holding_closes_only_on_verified_fifth_session_event(ticket):
    prepare(ticket)
    assert ticket.launch(automatic=True) == 0
    broker = ticket.broker
    assert [x["side"] for x in broker.sent] == ["SELL"]
    assert broker.sent[0]["shares"] * broker.book["ask"] <= 7500
    assert broker.calls[-1] == "disconnect"
    assert json.loads(cli.HELD_WATCH.read_text()) == {
        "schema": "rs_held_contracts.v1", "system": "reverse-split", "claims": {"TEST": {"conid": 1001}}}
    for now in ("2026-11-19T15:00:00Z", "2026-11-20T20:59:02Z", "2026-11-23T20:59:02Z",
                "2026-11-24T20:58:59Z"):
        advance(ticket, now)
        assert ticket.launch(automatic=True) == 0
        assert status(ticket, now)["state"] == "holding"
    assert broker.calls.count("connect") == 1
    advance(ticket, DUE)
    assert ticket.launch(automatic=True) == 0
    assert [x["side"] for x in broker.sent] == ["SELL", "BUY"]
    assert broker.sent[0]["shares"] == broker.sent[1]["shares"]
    assert status(ticket, DUE)["state"] == "idle"
    assert status(ticket, DUE)["ticket"]["broker_confirmed_flat"]
    assert json.loads(cli.HELD_WATCH.read_text())["claims"] == {}
    assert ticket.launch(automatic=True) == 0
    assert broker.calls.count("connect") == 2


@pytest.mark.parametrize("broken", ["old_arm", "expiry", "late", "changed", "wrong_date",
                                     "wrong_isin", "ssr", "unknown", "late_open", "trade_day_missing", "no_watch", "old_proof"])
def test_five_refuses_before_connect(ticket, broken):
    row, policy = prepare(ticket)
    identity = ticket.evidence["identities"]["TEST"]
    if broken == "old_arm":
        write_arm(ticket.root.parent / "arm_file", policy, schema=arm.AUTOMATIC_SCHEMA,
                  gateway_rules=arm.AUTOMATIC_GATEWAY_RULES, launch_mode="automatic")
    if broken == "expiry":
        path = ticket.root.parent / "arm_file"
        path.write_text(json.dumps({**json.loads(path.read_text()), "valid_until": "2026-11-24T20:59:59Z"}))
    if broken == "late":
        identity["split_decision"]["at"] = "2026-11-18T14:25:00Z"
    if broken == "changed":
        row["financials"]["score"] = row["checks"]["fundamentals"]["score"] = 66
    if broken == "wrong_date":
        row["trading_date"] = "2026-11-19"
    if broken == "wrong_isin":
        identity["isin"] = "US1111122221"
    if broken in ("ssr", "unknown"):
        ticket.broker.proof.update(ssr=True if broken == "ssr" else None)
    if broken == "late_open":
        advance(ticket, "2026-11-18T14:31:00Z")
    if broken == "old_proof":
        row["sec_split_terms"] = row.pop("split_open_sec_terms")
    if broken == "no_watch":
        del ticket.evidence["producers"]
    if broken == "trade_day_missing":
        del row["trading_date"]
    ticket.publish_generation()
    assert ticket.launch(automatic=True) == 0
    assert not ticket.broker.calls


@pytest.mark.parametrize("broken", ["expired", "halted", "wrong_contract", "lost_receipt"])
def test_fifth_close_never_guesses_or_retries(ticket, broken):
    prepare(ticket)
    assert ticket.launch(automatic=True) == 0
    assert len(ticket.broker.sent) == 1
    advance(ticket, DUE)
    if broken == "expired":
        ticket.broker.proof["halt_at"] = "2026-11-24T20:57:00Z"
    if broken == "halted":
        ticket.broker.proof["halted"] = True
    if broken == "wrong_contract":
        ticket.broker.proof["conid"] = 2002
    if broken == "lost_receipt":
        with sqlite3.connect(ticket.state) as db:
            db.execute("DELETE FROM meta WHERE key='split_carry'")
    assert ticket.launch(automatic=True) == 0
    assert ticket.broker.calls.count("connect") == 1
    assert status(ticket, "2026-11-24T21:00:00Z")["state"] == "recovery_required"
    assert (ticket.root.parent / "kill").exists()
    advance(ticket, "2026-11-25T20:59:03Z")
    assert ticket.launch(automatic=True) == 0
    assert ticket.broker.calls.count("connect") == 1


def test_partial_short_cancels_remaining_and_covers_only_filled_shares(ticket, monkeypatch):
    prepare(ticket)
    b = ticket.broker
    normal_submit = b.submit

    async def partial(intent):
        if intent["side"] == "BUY":
            return await normal_submit(intent)
        ack = await LiveBroker.submit(b, intent)
        b.execute(shares=17)
        b.clock = "2026-11-18T14:30:36Z"
        b.proof["at"] = b.clock
        return ack

    monkeypatch.setattr(b, "submit", partial)
    assert ticket.launch(automatic=True) == 0
    assert len(b.cancelled) == 1 and b.snap["positions"][1001] == -17
    assert status(ticket, b.clock)["state"] == "holding"
    advance(ticket, DUE)
    assert ticket.launch(automatic=True) == 0
    assert [x["side"] for x in b.sent] == ["SELL", "BUY"]
    assert b.sent[-1]["shares"] == 17


@pytest.mark.parametrize("failure", ["disconnect", "other_owner", "buy_in"])
def test_exit_attempt_is_durable_and_never_opens_a_long(ticket, failure, monkeypatch):
    prepare(ticket)
    assert ticket.launch(automatic=True) == 0
    advance(ticket, DUE)
    b = ticket.broker
    if failure == "disconnect":
        async def disconnect():
            b.calls.append("connect")
            raise OSError("network lost")
        monkeypatch.setattr(b, "connect", disconnect)
    elif failure == "other_owner":
        b.snap["foreign_open_conids"] = [1001]
    else:
        b.snap["positions"][1001] = 0
    assert ticket.launch(automatic=True) == 2
    assert ticket.launch(automatic=True) == 0
    assert b.calls.count("connect") == 2
    assert [x["side"] for x in b.sent] == ["SELL"]
    assert status(ticket, DUE)["state"] == "recovery_required"


def test_recall_event_is_early_buy_only(ticket):
    prepare(ticket)
    assert ticket.launch(automatic=True) == 0
    now = "2026-11-19T15:30:00Z"
    advance(ticket, now)
    ticket.broker.proof["recall"] = True
    assert ticket.launch(automatic=True) == 0
    assert [x["side"] for x in ticket.broker.sent] == ["SELL", "BUY"]
    assert status(ticket, now)["state"] == "idle"


def test_no_routine_twenty_percent_stop(ticket, monkeypatch):
    prepare(ticket)
    b = ticket.broker
    submit = b.submit

    async def squeeze(intent):
        ack = await submit(intent)
        b.book.update(bid=12, ask=12.01)
        return ack

    monkeypatch.setattr(b, "submit", squeeze)
    # Keep the loss below the independent account-level loss threshold.
    b.book["bid_size"] = 1000
    assert ticket.launch(automatic=True) == 0
    assert len(b.sent) == 1 and status(ticket, OPEN)["state"] == "holding"


def test_producer_freezes_real_adjusted_contract_and_refuses_backdating(ticket):
    row, policy = prepare(ticket)
    data = refs()
    data["ibkr"]["by_symbol"]["TEST"][0]["isin"] = "US52187K3095"
    def produce(now, previous=None):
        return build_identities(ticket.operations, data, None, now, terms_mode="sec_verified",
                                opening_calendar=Calendar(), opening_policy=policy, previous=previous,
                                report_sha256="2"*64)[0]
    pre = produce("2026-11-18T14:24:59Z")
    assert pre["TEST"]["verified"]
    assert produce(OPEN, pre)["TEST"]["split_decision"] == pre["TEST"]["split_decision"]
    assert not produce("2026-11-18T14:25:00Z")["TEST"]["verified"]
    assert not produce(OPEN)["TEST"]["verified"]
    assert not produce("2026-11-18T14:31:00Z", pre)
    row["ordinal_min"] = 3
    assert not produce(OPEN, pre)["TEST"]["verified"]


@pytest.mark.parametrize("change", [dict(stop_fraction=.2), dict(pre_action_exit=True), dict(hold_sessions=1),
                                     dict(max_names=2), dict(max_gross_notional=10001),
                                     dict(allow_overnight_entries=True), dict(entry_cutoff_et="15:30")])
def test_limits_cannot_drift(change):
    with pytest.raises(safety.SafetyError):
        Policy(**{**RULES, **change}).validate()


def test_calendar_counts_entry_holidays_and_early_close():
    c = Calendar()
    assert c.exit_at("2026-12-17T14:30:05Z", 5) == "2026-12-23T20:59:00+00:00"
    assert c.exit_at("2026-12-18T14:30:05Z", 5) == "2026-12-24T17:59:00+00:00"
    assert c.exit_at("2026-12-22T14:30:05Z", 5) == "2026-12-29T20:59:00+00:00"
