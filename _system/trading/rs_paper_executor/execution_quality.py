"""Read-only execution measurements. A positive cost is worse for the strategy."""
from __future__ import annotations

import json
import math
import sqlite3
from datetime import datetime, timedelta

from .policy import Policy

STAGES = ("decision", "submit", "fill_observed")
COMPONENTS = ("bid", "ask", "bid_size", "ask_size")
TERMINAL = {"filled", "cancelled", "rejected"}


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def quote_observation(quote, at, source):
    """Freeze only observed components. Keep the observation and component clocks distinct."""
    record = {"at": at, "source": source, "quote": None}
    if quote:
        data = {field: _number(quote.get(field)) for field in COMPONENTS}
        data.update({field + "_at": quote.get(field + "_at") for field in COMPONENTS})
        data.update({key: quote.get(key) for key in ("conid", "market_data_type", "size_units")})
        data["source"] = quote.get("source")
        record["quote"] = data
    return record


def _time(value):
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    return parsed if parsed.utcoffset() is not None else None


def _seconds(later, earlier):
    end, start = _time(later), _time(earlier)
    return (end - start).total_seconds() if end and start else None


def _fill_times(broker_at, observed, max_age):
    """A whole-second IB stamp locates the execution inside that exact second."""
    filled = _time(broker_at)
    if filled is None:
        return None, None
    # Fractional stamps (including explicitly .000) receive no rounding allowance.
    latest = filled
    if isinstance(broker_at, str) and broker_at[19:20] in ("+", "-", "Z"):
        latest += timedelta(microseconds=999999)
    callback = _time((observed or {}).get("at"))
    if callback is None or not filled <= callback <= latest + timedelta(seconds=max_age):
        return latest, None
    return min(latest, callback), callback


def _order_times(order, latest):
    intent = _time(order["intent_at"])
    if intent is None or (latest is not None and intent > latest):
        return None, None, None
    evidence = order["decision"] or {}
    decision = _time(evidence.get("at"))
    if evidence.get("source") == "legacy_entry_evidence" and evidence.get("at") is None:
        decision = intent  # Upper bound only; never a measured decision-to-submit duration.
    submit = _time((order["submit"] or {}).get("at"))
    if decision is not None and decision > intent:
        decision = None
    if submit is not None and (submit < intent or (latest is not None and submit > latest)):
        submit = None
    return intent, decision, submit


def _reference(observation, order, at, max_age):
    if at is None or not observation or not observation.get("quote"):
        return None
    q = observation["quote"]
    if (q.get("conid") != order["conid"] or q.get("market_data_type") != 1
            or q.get("size_units") != "shares"):
        return None
    bid, ask = q["bid"], q["ask"]
    if bid is None or ask is None or not 0 < bid <= ask:
        return None
    if any(q[k] is None or q[k] <= 0 for k in ("bid_size", "ask_size")):
        return None
    ages = [_seconds(at, q.get(k + "_at")) for k in COMPONENTS]
    if any(age is None or not 0 <= age <= max_age for age in ages):
        return None
    return bid if order["side"] == "SELL" else ask


def _summary(orders, fills):
    requested = sum(o["shares"] for o in orders)
    total = sum(f["shares"] for f in fills)
    working = [o for o in orders if o["state"] not in TERMINAL]
    completed = sum(o["filled"] == o["shares"] for o in orders)
    benchmarks = {}
    for stage in STAGES:
        priced = [f for f in fills if f["reference_price"][stage] is not None]
        qty = sum(f["shares"] for f in priced)
        notional = sum(f["reference_price"][stage] * f["shares"] for f in priced)
        cost = sum(f["cost_per_share"][stage] * f["shares"] for f in priced)
        benchmarks[stage] = {
            "measured_fills": len(priced), "measured_shares": qty, "missing_shares": total - qty,
            "signed_cost_usd": round(cost, 6) if qty else None,
            "signed_cost_per_share": round(cost / qty, 8) if qty else None,
            "signed_cost_bps": round(10000 * cost / notional, 4) if notional else None,
        }
    return {
        "orders": len(orders), "fully_filled_orders": completed,
        "partially_filled_orders": sum(0 < o["filled"] < o["shares"] for o in orders),
        "unfilled_orders": sum(o["filled"] == 0 for o in orders),
        "cancelled_orders": sum(o["state"] == "cancelled" for o in orders),
        "rejected_orders": sum(o["state"] == "rejected" for o in orders),
        "uncertain_orders": sum(o["state"] == "uncertain" for o in orders),
        "outstanding_orders": len(working),
        "outstanding_shares": sum(o["shares"] - o["filled"] for o in working),
        "terminal_unfilled_shares": sum(o["shares"] - o["filled"] for o in orders if o["state"] in TERMINAL),
        "requested_shares": requested, "filled_shares": total,
        "share_fill_rate": total / requested if requested else None,
        "full_order_fill_rate": completed / len(orders) if orders else None,
        "benchmarks": benchmarks,
    }


def execution_quality(db, *, start=None, end=None, refs=None):
    """Order-intent cohort [start,end), using all its executions known in this journal."""
    owned_transaction = not db.in_transaction
    if owned_transaction:
        db.execute("BEGIN")
    try:
        return _read_quality(db, start, end, refs)
    finally:
        if owned_transaction:
            db.rollback()


def _read_quality(db, start, end, refs):
    bounds = [_time(v) for v in (start, end)]
    if any(v is not None and t is None for v, t in zip((start, end), bounds)):
        raise ValueError("Execution-quality windows require timezone-aware timestamps.")
    if all(bounds) and bounds[0] >= bounds[1]:
        raise ValueError("Execution-quality end must follow start.")
    selected = None if refs is None else set(refs)
    cursor = db.cursor()
    cursor.row_factory = sqlite3.Row
    observations = {}
    if cursor.execute("SELECT 1 FROM sqlite_master WHERE name='execution_quotes'").fetchone():
        for r in cursor.execute("SELECT * FROM execution_quotes"):
            observations[r["ref"], r["stage"], r["exec_id"]] = json.loads(r["observation"])
    orders = {}
    for r in cursor.execute("SELECT * FROM orders ORDER BY rowid"):
        ref = r["ref"]
        if selected is not None and ref not in selected:
            continue
        payload = json.loads(r["payload"])
        intent_at = payload.get("intent_recorded_at", payload["at"])
        stamp = _time(intent_at)
        if (bounds[0] and (not stamp or stamp < bounds[0])) or (bounds[1] and (not stamp or stamp >= bounds[1])):
            continue
        decision = observations.get((ref, "decision", ""))
        if not decision and r["side"] == "SELL":
            legacy = payload["signal"].get("entry_evidence", {}).get("quote")
            if legacy:
                decision = quote_observation(legacy, None, "legacy_entry_evidence")
        submit = observations.get((ref, "submit", ""))
        orders[ref] = {key: r[key] for key in (
            "ref", "signal_id", "conid", "side", "state", "shares", "filled", "limit_price", "order_id", "perm_id"
        )}
        orders[ref].update(intent_at=intent_at, decision=decision, submit=submit)
    # A single send precedes every partial execution. A later partial must never
    # rehabilitate a send clock contradicted by an earlier fill or notification.
    earliest = {}
    fill_rows = []
    for r in cursor.execute("SELECT * FROM fills ORDER BY rowid"):
        ref = r["ref"]
        if ref not in orders:
            continue
        observed = observations.get((ref, "fill_observed", r["exec_id"]))
        age = (orders[ref]["decision"] or {}).get("quote_age_seconds", Policy.quote_age_seconds)
        latest, callback = _fill_times(r["at"], observed, age)
        if latest is not None and (ref not in earliest or latest < earliest[ref]):
            earliest[ref] = latest
        fill_rows.append((r, observed, age, latest, callback))
    clocks = {}
    for ref, order in orders.items():
        intent, decision, submit = _order_times(order, earliest.get(ref))
        clocks[ref] = intent, decision, submit
        order["decision_to_submit_seconds"] = (
            _seconds(submit, decision) if (order["decision"] or {}).get("at") else None
        )
    fills = []
    for r, observed, max_age, latest, callback in fill_rows:
        order = orders[r["ref"]]
        intent, decision, submit = clocks[r["ref"]]
        if latest is None or intent is None:
            decision = submit = callback = None
        reference = {
            "decision": _reference(order["decision"], order, decision, max_age),
            "submit": _reference(order["submit"], order, submit, max_age),
            "fill_observed": _reference(observed, order, callback, max_age),
        }
        direction = -1 if order["side"] == "SELL" else 1
        fills.append({
            "ref": r["ref"], "exec_id": r["exec_id"], "side": order["side"],
            "shares": r["shares"], "price": r["price"], "broker_at": r["at"],
            "fill_observed": observed, "reference_price": reference,
            "cost_per_share": {k: direction * (r["price"] - v) if v is not None else None
                               for k, v in reference.items()},
            "submit_to_observed_seconds": _seconds(callback, submit),
        })
    result = {"schema": "rs_execution_quality.v1",
              "basis": "Order attempts and recorded fills. Positive cost is worse. Sell uses bid; buy uses ask. "
                       "Fill observation is the existing stream at the broker callback. Missing, late or out-of-order "
                       "benchmarks are excluded. A whole-second broker timestamp covers only its recorded second. "
                       "Legacy entry quotes use intent time as an upper bound and a two-second reporting freshness limit.",
              "orders": list(orders.values()), "fills": fills}
    for side, key in (("SELL", "entry"), ("BUY", "cover")):
        result[key] = _summary([o for o in orders.values() if o["side"] == side],
                               [f for f in fills if f["side"] == side])
    return result
