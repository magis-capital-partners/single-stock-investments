"""Read the masked ticket status from a single SQLite read transaction."""

from contextlib import closing
import json
import re
import sqlite3

from .book import et_day
from .flat_receipt import matches
from .safety import timestamp

TERMINAL = {"filled", "cancelled", "rejected"}


def empty_ticket(journal_present, journal_status):
    return {"journal_present": journal_present, "journal_status": journal_status,
            "orders": [], "events": [], "fills": [], "shares_short": None,
            "broker_confirmed_flat": False, "halted": False}


def read_ticket(path, day):
    if not path.is_file():
        return empty_ticket(False, "missing")
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        return ticket_view(db, day)


def ticket_view(conn, day):
    """Project order status from the caller's pinned read transaction."""
    conn.row_factory = sqlite3.Row
    orders = []
    for row in conn.execute("SELECT * FROM orders ORDER BY rowid"):
        payload = json.loads(row["payload"])
        if et_day(payload["at"]) != day and row["state"] in TERMINAL:
            continue
        orders.append({
            **{k: row[k] for k in ("conid", "side", "shares", "limit_price", "state", "filled", "ref")},
            "ticker": payload["signal"]["ticker"], "at": payload["at"],
        })
    positions = conn.execute("SELECT COALESCE(SUM(shares),0) FROM positions").fetchone()[0]
    attempt_key = "live_pilot_checked:" + day
    metadata = dict(conn.execute("SELECT key,value FROM meta WHERE key IN ('entry_halt', ?)", (attempt_key,)))
    watched = {
        "proposal_blocked": "Proposal blocked", "entry_halt": "Entries halted",
        "paper_order_submitted": "Order submitted", "order_cancel_requested": "Cancellation requested",
        "submission_uncertain": "Submission unconfirmed", "cover_trigger": "Cover triggered",
        "live_ticket_flat": "Broker position confirmed flat",
        "live_ticket_carry": "Short confirmed for the fifth-session cover",
    }
    attempt = json.loads(metadata.get(attempt_key, "null"))
    events = []
    for row in conn.execute("SELECT at,kind,payload FROM events ORDER BY id DESC LIMIT 150"):
        if row["kind"] not in watched or et_day(row["at"]) != day:
            continue
        payload = json.loads(row["payload"])
        reason = re.sub(r"\b(?:DU|U)\d{4,}\b", "[account]", str(payload.get("reason", "")))
        events.append({"at": row["at"], "label": watched[row["kind"]], "detail": reason[:220]})
        if (attempt and row["kind"] == "proposal_blocked" and payload.get("id") == attempt.get("id")
                and timestamp(row["at"]) >= timestamp(attempt["at"]) and "block_reason" not in attempt):
            attempt["block_reason"] = reason[:140]
    fills = [
        {k: row[k] for k in ("ref", "at", "shares", "price", "commission", "commission_source")}
        for row in conn.execute("SELECT * FROM fills ORDER BY at DESC LIMIT 100")
        if et_day(row["at"]) == day
    ]
    last_order = conn.execute(
        "SELECT ref,signal_id,conid,payload FROM orders ORDER BY rowid DESC LIMIT 1"
    ).fetchone()
    last_flat = conn.execute(
        "SELECT at,payload FROM events WHERE kind='live_ticket_flat' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    confirmed = False
    if last_order and last_flat and et_day(last_flat["at"]) == day:
        proof = json.loads(last_flat["payload"])
        activities = [timestamp(json.loads(last_order["payload"])["at"])]
        activities.extend(timestamp(row["at"]) for row in conn.execute(
            "SELECT f.at FROM fills f JOIN orders o ON o.ref=f.ref WHERE o.signal_id=?",
            (last_order["signal_id"],),
        ))
        confirmed = matches(proof, signal_id=last_order["signal_id"], conid=last_order["conid"],
                            last_ref=last_order["ref"], last_activity=max(activities),
                            recorded_at=last_flat["at"])
    return {"journal_present": True, "journal_status": "current", "orders": orders, "events": events, "fills": fills,
            "shares_short": positions, "broker_confirmed_flat": confirmed and positions == 0
            and all(o["state"] in TERMINAL for o in orders),
            "halted": bool(json.loads(metadata.get("entry_halt", "null"))),
            "attempt": attempt}
