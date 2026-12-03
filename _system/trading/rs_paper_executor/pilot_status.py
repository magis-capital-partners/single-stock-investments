"""Export a compact, masked pilot report from NY4 files, without a broker session."""

from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3

from .arm import arm_state
from .book import et_day
from .flat_receipt import matches
from .inbox import read_json, require_fresh_operations
from .operations_feed import read_local
from .policy import Policy
from .safety import LIVE_APPROVAL, endpoint_from_config, fresh, timestamp

TERMINAL = {"filled", "cancelled", "rejected"}


def current(value, now, seconds):
    try:
        fresh(value, now, seconds)
        return True
    except ValueError:
        return False


def load_if_present(path):
    try:
        return read_json(path)
    except FileNotFoundError:
        return {}


def read_ticket(path, day):
    if not path.is_file():
        return {"journal_present": False, "orders": [], "events": [], "fills": [],
                "shares_short": None, "broker_confirmed_flat": False, "halted": False}
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN")  # All status fields must describe the same journal snapshot.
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
        metadata = dict(conn.execute("SELECT key,value FROM meta WHERE key='entry_halt'"))
        watched = {
            "proposal_blocked": "Proposal blocked", "entry_halt": "Entries halted",
            "paper_order_submitted": "Order submitted", "order_cancel_requested": "Cancellation requested",
            "submission_uncertain": "Submission unconfirmed", "cover_trigger": "Cover triggered",
            "live_ticket_flat": "Broker position confirmed flat",
        }
        events = []
        for row in conn.execute("SELECT at,kind,payload FROM events ORDER BY id DESC LIMIT 150"):
            if row["kind"] not in watched or et_day(row["at"]) != day:
                continue
            payload = json.loads(row["payload"])
            reason = re.sub(r"\b(?:DU|U)\d{4,}\b", "[account]", str(payload.get("reason", "")))
            events.append({"at": row["at"], "label": watched[row["kind"]], "detail": reason[:220]})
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
    return {"journal_present": True, "orders": orders, "events": events, "fills": fills,
            "shares_short": positions, "broker_confirmed_flat": confirmed and positions == 0
            and all(o["state"] in TERMINAL for o in orders),
            "halted": bool(json.loads(metadata.get("entry_halt", "null")))}


def snapshot(config_path, operations_file, evidence_path, state_path, now):
    config = read_json(config_path)
    endpoint = endpoint_from_config(config["endpoint"])
    policy = Policy(**config["policy"]).validate()
    arm_file = Path(config["live"]["arm_file"])
    armed, arm_reason = arm_state(arm_file, endpoint, policy, now)
    approved_host = LIVE_APPROVAL.exists()
    operations, meta = read_local(operations_file)
    evidence = load_if_present(evidence_path)
    proofs = list(evidence.get("eligibility", {}).values())
    identities = sum(
        row.get("verified") is True and current(row.get("at"), now, 86400)
        and bool(row.get("valid_until")) and timestamp(row["valid_until"]) >= timestamp(now)
        for row in evidence.get("identities", {}).values()
    )
    borrow = sum(
        current(row.get("at"), now, policy.borrow_age_seconds)
        and (row.get("available_shares") or 0) > 0
        for row in evidence.get("borrow", {}).values()
    )
    valid_proofs = [row for row in proofs if row.get("complete") is True
                    and row.get("source_verified") is True
                    and current(row.get("at"), now, policy.evidence_age_seconds)]
    clear_halts = sum(row.get("halted") is False for row in valid_proofs)
    clear_ssr = sum(row.get("ssr") is False for row in valid_proofs)
    receipt = meta.get("publish_receipt") or {}
    try:
        require_fresh_operations(operations, now)
        feed_fresh = bool(receipt)
    except ValueError:
        feed_fresh = False
    rows = operations.get("candidates") or []
    recent = [row for row in rows if current(row.get("published_at"), now, policy.entry_window_seconds)
              and current(row.get("first_seen_at"), now, policy.entry_window_seconds)]
    recent.sort(key=lambda row: timestamp(row["first_seen_at"]), reverse=True)
    candidates = [{
        "ticker": row.get("ticker"), "company": row.get("company"), "published_at": row.get("published_at"),
        "first_seen_at": row.get("first_seen_at"), "effective_date": row.get("effective_date"),
        "score": (row.get("financials") or {}).get("score"),
        "result": row.get("result"),
    } for row in recent[:40]]
    claims_ready = Path(config["live"]["claims_dir"]).is_dir()
    watchdog_installed = any(
        Path("/etc/systemd/system", name).is_file()
        for name in ("rs-live-watchdog.service", "rs-watchdog.service")
    )
    watchdog = load_if_present("/var/lib/rs-live/watchdog.json")
    watch_current = (
        watchdog.get("schema") == "rs_watchdog_status.v1"
        and current(watchdog.get("checked_at"), now, 40)
    )
    day = et_day(now)
    ticket = read_ticket(Path(state_path), day)
    return {
        "schema": "rs_pilot_status.v1",
        "observed_at": now, "session_day": day, "account": endpoint.account[0] + "***" + endpoint.account[-4:],
        "client_id": endpoint.client_id, "target_notional": policy.target_notional,
        "max_names": policy.max_names, "armed": armed and approved_host, "host_approved": approved_host,
        "arm_reason": arm_reason, "policy_hash": policy.digest,
        "entry_window_seconds": policy.entry_window_seconds,
        "feed": {"fresh": feed_fresh, "receipt_verified": bool(receipt),
                 "generated_at": operations.get("generated_at"), "state_at": operations.get("state_at"),
                 "upload_completed_at": receipt.get("upload_completed_at"), "received_at": meta.get("received_at"),
                 "catalog_count": len(rows), "recent_count": len(recent)},
        "evidence": {"approved_current": identities, "borrow_current": borrow,
                     "halt_clear_current": clear_halts, "ssr_clear_current": clear_ssr},
        "claims_directory_present": claims_ready, "watchdog_unit_present": watchdog_installed,
        "watchdog_state": watchdog.get("state") if watch_current else "no_current_report",
        "watchdog_issue": ("flat_confirmation_missing" if watch_current
                           and watchdog.get("issue") == "flat_confirmation_missing" else None),
        "watchdog_checked_at": watchdog.get("checked_at"),
        "broker_recovery_enabled": watch_current and watchdog.get("broker_recovery_enabled") is True,
        "candidates": candidates, "ticket": ticket,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="/etc/rs-live/config.json")
    parser.add_argument("--operations", default="/var/lib/rs-feed-check/feed/operations.json")
    parser.add_argument("--evidence", default="/var/lib/rs-feed-check/evidence.json")
    parser.add_argument("--state", default="/var/lib/rs-live/state.sqlite")
    args = parser.parse_args()
    report = snapshot(args.config, args.operations, args.evidence, args.state,
                      datetime.now(timezone.utc).isoformat())
    print(json.dumps(report, separators=(",", ":"), allow_nan=False))


if __name__ == "__main__":
    main()
