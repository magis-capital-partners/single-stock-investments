"""Proof of an intentional overnight short. No broker access or scheduled actions."""

from datetime import timedelta
import json

from .book import et_day
from .policy import FIVE_RULES
from .safety import LIVE_PREFIX, SafetyError, fresh, number, timestamp


def carry_receipt(db, policy, calendar, now):
    """Reconstruct the handoff from the immutable order, executions and position."""
    if not policy.split_five:
        raise SafetyError("Only the five-session policy permits carry")
    policy.validate()
    positions = db.execute(
        "SELECT signal_id,conid,shares,entry_at,exit_at,payload FROM positions WHERE shares!=0"
    ).fetchall()
    if len(positions) != 1:
        raise SafetyError("Carry requires one occupied slot")
    signal_id, conid, shares, entry, due, payload = positions[0]
    signal = json.loads(payload)
    orders = db.execute(
        "SELECT ref,side,state,filled,conid,payload,terminal_at FROM orders WHERE signal_id=?", (signal_id,)
    ).fetchall()
    if len(orders) != 1:
        raise SafetyError("Carry cannot include another order or a cover attempt")
    ref, side, state, filled, order_conid, intent, terminal = orders[0]
    order = json.loads(intent)
    fills = db.execute("SELECT shares,at FROM fills WHERE ref=?", (ref,)).fetchall()
    day = et_day(order["at"])
    session = calendar.for_day(day)
    at = timestamp(now)
    if (side != "SELL" or not ref.startswith(LIVE_PREFIX) or state not in ("filled", "cancelled")
            or order_conid != conid or shares <= 0 or shares != filled or shares != sum(f[0] for f in fills)
            or not session or not timestamp(session["open"]) <= timestamp(order["at"]) <
            timestamp(session["open"]) + timedelta(minutes=1)
            or not fills or min(timestamp(f[1]) for f in fills) != timestamp(entry)
            or any(et_day(f[1]) != day or timestamp(f[1]) > at for f in fills)
            or timestamp(terminal) > at or signal != order["signal"]
            or signal["id"] != signal_id or signal["conid"] != conid or signal["expected_conid"] != conid
            or signal["trading_date"] != day or not signal.get("split_decision")
            or due != signal["planned_exit_at"] or due != calendar.exit_at(entry, 5)):
        raise SafetyError("Unverified five-session entry or coverage deadline")
    meta = dict(db.execute("SELECT key,value FROM meta WHERE key IN (?,?,?)",
                           ("live_pilot_checked:" + day, "split_carry", "policy_hash")))
    receipt = json.loads(meta.get("split_carry", "null"))
    attempt = json.loads(meta["live_pilot_checked:" + day])
    if (attempt.get("id") != signal_id or attempt.get("launch_mode") != "automatic"
            or json.loads(meta["policy_hash"]) != policy.digest
            or not isinstance(receipt, dict) or receipt.get("gateway_rules") != FIVE_RULES
            or receipt.get("id") != signal_id or receipt.get("ref") != ref
            or receipt.get("ticker") != signal["ticker"] or receipt.get("conid") != conid
            or receipt.get("broker_shares") != -shares or receipt.get("due") != due
            or not timestamp(terminal) <= timestamp(receipt["at"]) <= at
            or not timestamp(entry) - timedelta(seconds=2) <= timestamp(receipt["position_at"]) <=
            timestamp(receipt["at"]) + timedelta(seconds=2)
            or et_day(receipt["at"]) != day):
        raise SafetyError("Matching broker-confirmed carry receipt absent")
    return receipt


def require_claim(executor, ticker, conid, now):
    claim = executor.claims.load()["claims"].get(ticker)
    if (not claim or claim.get("conid") != conid or claim.get("release_after") is not None
            or ticker in executor.claims.foreign(now)):
        raise SafetyError("RS no longer exclusively owns this contract")


def confirm_carry(executor, snapshot, position):
    journal = executor.journal
    now = executor.broker.now()
    conid, signal_id = position["conid"], position["signal_id"]
    ticker = json.loads(position["payload"])["ticker"]
    require_claim(executor, ticker, conid, now)
    fresh(snapshot["at"], now, executor.policy.evidence_age_seconds)
    if (snapshot["positions"].get(conid) != -position["shares"]
            or snapshot.get("foreign_open_conids") is None or conid in snapshot["foreign_open_conids"]
            or journal.get("entry_halt") or executor.killed() or not executor.transmit()[0]):
        raise SafetyError("Cannot confirm overnight ownership")
    ref, = journal.db.execute("SELECT ref FROM orders WHERE signal_id=?", (signal_id,)).fetchone()
    receipt = dict(id=signal_id, ref=ref, ticker=ticker, conid=conid, gateway_rules=FIVE_RULES,
                   broker_shares=-position["shares"], position_at=snapshot["at"],
                   due=position["exit_at"], at=now)
    with journal.db:
        journal.db.execute("INSERT OR REPLACE INTO meta VALUES('split_carry',?)", (json.dumps(receipt),))
        carry_receipt(journal.db, executor.policy, executor.calendar, now)
        journal.db.execute("INSERT INTO events(at,kind,payload) VALUES(?, 'live_ticket_carry', ?)",
                           (now, json.dumps(receipt)))


def cover_event(receipt, evidence, policy, now, session):
    """An actual local halt-clear observation is required, even in the closing minute."""
    at = timestamp(now)
    due = timestamp(receipt["due"])
    if not timestamp(session["open"]) <= at < timestamp(session["close"]) or at >= due + timedelta(minutes=1):
        return
    key = str(receipt["conid"])
    proof = evidence.get("eligibility", {}).get(key) or {}
    if (proof.get("conid") != receipt["conid"] or proof.get("ticker") != receipt["ticker"]
            or proof.get("halt_complete") is not True or proof.get("halted") is not False):
        return
    fresh(proof.get("halt_at"), now, policy.evidence_age_seconds)
    observed = timestamp(proof["halt_at"])
    if observed > at or observed < timestamp(session["open"]):
        return
    if observed >= due:
        return "session_five"
    if proof.get("recall") is True and proof.get("source_verified") is True and proof.get("complete") is True:
        fresh(proof.get("at"), now, policy.evidence_age_seconds)
        return "borrow_recall"
    loan = evidence.get("borrow", {}).get(key) or {}
    if loan.get("conid") == receipt["conid"] and number(loan.get("apr", 0), minimum=0) > policy.max_borrow_apr:
        fresh(loan.get("at"), now, policy.borrow_age_seconds)
        return "borrow_rate_exit"
