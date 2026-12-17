"""Detect and contain orphaned RS tickets using only the local journal."""

from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile
import time

from .arm import arm_mode
from .book import et_day
from .claims import ClaimBook
from .carry import carry_receipt
from .inbox import read_json
from .flat_receipt import matches
from .pilot_journal import empty_ticket, ticket_view
from .policy import CANCEL_CONFIRM_SECONDS, Calendar, Policy
from .safety import RS_SYSTEM, endpoint_from_config, timestamp

LIVE_PREFIX = "RSLIVE|"


def atomic_json(path, report):
    path = Path(path)
    with NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        json.dump(report, handle, separators=(",", ":"), allow_nan=False)
        handle.flush()
        os.fsync(handle.fileno())
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def journal_owner_present(path):
    """The Linux writer lock proves presence without competing for the lock."""
    try:
        lock = path.with_suffix(path.suffix + ".lock").stat()
    except FileNotFoundError:
        return False
    device = os.major(lock.st_dev), os.minor(lock.st_dev)
    with open("/proc/locks", encoding="ascii") as records:
        for row in records:
            fields = row.split()
            if len(fields) < 6 or fields[1] != "FLOCK" or fields[3] != "WRITE":
                continue
            major, minor, inode = fields[5].split(":")
            if (int(major, 16), int(minor, 16)) == device and int(inode) == lock.st_ino:
                return True
    return False


def missing_flat_receipts(db, checked):
    """Run only when the journal has no open orders or shares. Retain older missing tickets."""
    filled_tickets = {}
    for signal_id, conid, ref, payload in db.execute(
        """SELECT o.signal_id,o.conid,o.ref,o.payload FROM orders o JOIN
           (SELECT signal_id,max(rowid) AS last_row FROM orders GROUP BY signal_id
            HAVING sum(filled)>0) t ON t.last_row=o.rowid"""
    ):
        filled_tickets[signal_id] = [conid, ref, timestamp(json.loads(payload)["at"])]
    if not filled_tickets:
        return []
    for signal_id, at in db.execute("SELECT o.signal_id,f.at FROM fills f JOIN orders o ON o.ref=f.ref"):
        if signal_id in filled_tickets:
            filled_tickets[signal_id][2] = max(filled_tickets[signal_id][2], timestamp(at))
    for at, payload in db.execute("SELECT at,payload FROM events WHERE kind='live_ticket_flat'"):
        proof = json.loads(payload)
        signal_id = proof.get("signal_id")
        if signal_id in filled_tickets:
            conid, ref, last_activity = filled_tickets[signal_id]
            if matches(proof, signal_id=signal_id, conid=conid, last_ref=ref, last_activity=last_activity,
                       recorded_at=at, as_of=checked):
                del filled_tickets[signal_id]
    return [activity for _, _, activity in filled_tickets.values()]


def exposure(path, config, checked):
    pinned = config["endpoint"]
    expected = {key: pinned[key] for key in ("account", "client_id", "port")}
    policy = Policy(**config["policy"])
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        db.execute("BEGIN")
        keys = ("endpoint", "journal_role", "order_prefix", "policy_hash")
        values = dict(db.execute("SELECT key,value FROM meta WHERE key IN (?,?,?,?)", keys))
        meta = {key: json.loads(value) for key, value in values.items()}
        if (
            meta.get("endpoint") != expected or meta.get("journal_role") != "live"
            or meta.get("order_prefix") != LIVE_PREFIX
            or meta.get("policy_hash") != policy.digest
        ):
            raise ValueError("Live journal identity could not be verified")
        if db.execute("SELECT 1 FROM orders WHERE ref NOT LIKE ? LIMIT 1",
                      (LIVE_PREFIX + "%",)).fetchone():
            raise ValueError("Live journal contains another order namespace")
        orders = db.execute(
            """SELECT o.signal_id,o.side,o.payload,m.value FROM orders o
               LEFT JOIN meta m ON m.key = 'cancel_requested:' || o.ref
               WHERE o.state NOT IN ('filled','cancelled','rejected')"""
        ).fetchall()
        deadlines = []
        active = {row[0] for row in orders}
        for _, side, payload, cancel in orders:
            if cancel:
                start, seconds = json.loads(cancel), CANCEL_CONFIRM_SECONDS
            else:
                start = json.loads(payload)["at"]
                ttl = policy.entry_order_ttl_seconds if side == "SELL" else policy.cover_order_ttl_seconds
                # Allow the normal cancel-confirmation window before paging a held writer.
                seconds = ttl + CANCEL_CONFIRM_SECONDS
            deadlines.append(timestamp(start) + timedelta(seconds=seconds))
        shares = db.execute("SELECT COALESCE(SUM(ABS(shares)),0) FROM positions").fetchone()[0]
        if shares:
            active.update(row[0] for row in db.execute("SELECT signal_id FROM positions WHERE shares!=0"))
        finish = db.execute("SELECT value FROM meta WHERE key='live_ticket_deadline'").fetchone()
        position_deadline_known = not shares
        if finish:
            ticket = json.loads(finish[0])
            if ticket["signal_id"] in active:
                deadlines.append(timestamp(ticket["finish_by"]))
                position_deadline_known = True
        hold = None
        if shares and not orders and policy.split_five:
            try:
                proof = carry_receipt(db, policy, Calendar(), checked)
                failed = db.execute("SELECT value FROM meta WHERE key IN (?, 'entry_halt')",
                                    ("carry_attempt:" + proof["ref"],))
                live = config["live"]
                owner = ClaimBook(live["claims_dir"], RS_SYSTEM, expected["account"])
                claim = owner.load()["claims"][proof["ticker"]]
                due = timestamp(proof["due"])
                mode, _ = arm_mode(live["arm_file"], endpoint_from_config(pinned), policy, checked,
                                   required_through=due + timedelta(minutes=1))
                if (mode == "automatic" and not any(json.loads(row[0]) for row in failed)
                        and claim.get("conid") == proof["conid"] and claim.get("release_after") is None
                        and proof["ticker"] not in owner.foreign(checked.isoformat())):
                    hold = due
            except (OSError, AttributeError, KeyError, TypeError, ValueError):
                pass  # A malformed handoff is an unresolved liability.
        missing = missing_flat_receipts(db, checked) if not orders and not shares else []
        try:
            ticket = ticket_view(db, et_day(checked.isoformat()))
            json.dumps(ticket, allow_nan=False)
        except (sqlite3.Error, IndexError, KeyError, TypeError, ValueError):
            # A malformed display field must not interfere with containment.
            ticket = empty_ticket(True, "unavailable")
    return len(orders), shares, min(deadlines) if deadlines else None, position_deadline_known, missing, ticket, hold


def observe(config, journal, stop_file, *, owner_present=journal_owner_present, now=None):
    result = {
        "schema": "rs_watchdog_status.v1",
        "checked_at": now or datetime.now(timezone.utc).isoformat(),
        "mode": "local_containment",
        "broker_recovery_enabled": False,
        "journal_present": journal.is_file(),
        "orders_unresolved": 0,
        "shares_open": 0,
        "state": "idle",
        "reason": "Awaiting an RS ticket",
    }
    if not result["journal_present"]:
        return dict(result, ticket=empty_ticket(False, "missing"))
    result["ticket"] = empty_ticket(True, "unavailable")
    try:
        before = owner_present(journal)
        checked = timestamp(result["checked_at"])
        orders, shares, deadline, position_deadline_known, missing, ticket, hold = exposure(journal, config, checked)
        writer = owner_present(journal) or before
    except (OSError, sqlite3.Error, KeyError, TypeError, ValueError) as error:
        return dict(result, state="needs_review", reason="Journal proof failed (" + type(error).__name__ + ")")
    result.update(orders_unresolved=orders, shares_open=shares, ticket=ticket)
    if not orders and not shares:
        if missing and (not writer or min(missing) + timedelta(seconds=CANCEL_CONFIRM_SECONDS) < checked):
            return dict(result, state="needs_review", issue="flat_confirmation_missing",
                        unconfirmed_tickets=len(missing), oldest_activity_at=min(missing).isoformat(),
                        reason="Journal flat, broker confirmation missing. "
                        "Operator: reconcile the final owned fills and position to independent broker records.")
        if missing:
            return dict(result, state="watching_ticket", reason="Awaiting the writer's final broker receipt")
        return dict(result, state="idle", reason="Journal has no open RS liability")
    if hold and not stop_file.exists() and checked < hold + timedelta(minutes=1):
        return dict(result, state="holding", planned_cover_at=hold.isoformat(),
                    reason="Confirmed short awaiting the fifth-session close")
    if writer:
        if not position_deadline_known:
            return dict(result, state="needs_review", reason="Open RS position has no matching progress deadline")
        if deadline and timestamp(result["checked_at"]) > deadline:
            return dict(result, state="needs_review", reason="RS writer present past the ticket deadline",
                        deadline_at=deadline.isoformat())
        return dict(result, state="watching_ticket", reason="RS journal writer is present")
    # The live runner treats this file as a durable stop on new SELLs. Its
    # existing supervised recovery can still cancel and cover owned orders.
    try:
        with stop_file.open("x", encoding="ascii") as handle:
            handle.write(result["checked_at"] + " RS writer absent with an unresolved liability\n")
            handle.flush()
            os.fsync(handle.fileno())
    except FileExistsError:
        pass
    return dict(result, state="recovery_required",
                reason="RS writer absent with unresolved orders or shares. New entries halted.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="/etc/rs-live/config.json")
    parser.add_argument("--state", default="/var/lib/rs-live/state.sqlite")
    parser.add_argument("--stop-file", default="/var/lib/rs-live/FLATTEN")
    parser.add_argument("--status", default="/var/lib/rs-live/watchdog.json")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    while True:
        report = observe(read_json(args.config), Path(args.state), Path(args.stop_file))
        atomic_json(args.status, report)
        if args.once:
            print(json.dumps(report))
            return
        time.sleep(10)


if __name__ == "__main__":
    main()
