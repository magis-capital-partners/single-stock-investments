"""Detect and contain orphaned RS tickets using only the local journal."""

from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile
import time

from .inbox import read_json
from .policy import Policy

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


def exposure(path, config):
    pinned = config["endpoint"]
    expected = {key: pinned[key] for key in ("account", "client_id", "port")}
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        db.execute("BEGIN")
        keys = ("endpoint", "journal_role", "order_prefix", "policy_hash")
        values = dict(db.execute("SELECT key,value FROM meta WHERE key IN (?,?,?,?)", keys))
        meta = {key: json.loads(value) for key, value in values.items()}
        if (
            meta.get("endpoint") != expected or meta.get("journal_role") != "live"
            or meta.get("order_prefix") != LIVE_PREFIX
            or meta.get("policy_hash") != Policy(**config["policy"]).digest
        ):
            raise ValueError("Live journal identity could not be verified")
        if db.execute("SELECT 1 FROM orders WHERE ref NOT LIKE ? LIMIT 1",
                      (LIVE_PREFIX + "%",)).fetchone():
            raise ValueError("Live journal contains another order namespace")
        orders = db.execute(
            "SELECT COUNT(*) FROM orders WHERE state NOT IN ('filled','cancelled','rejected')"
        ).fetchone()[0]
        shares = db.execute("SELECT COALESCE(SUM(ABS(shares)),0) FROM positions").fetchone()[0]
    return orders, shares


def observe(config, journal, stop_file, *, owner_present=journal_owner_present):
    result = {
        "schema": "rs_watchdog_status.v1",
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "mode": "local_containment",
        "broker_recovery_enabled": False,
        "journal_present": journal.is_file(),
        "orders_unresolved": 0,
        "shares_open": 0,
        "state": "idle",
        "reason": "Awaiting an RS ticket",
    }
    if not result["journal_present"]:
        return result
    try:
        before = owner_present(journal)
        orders, shares = exposure(journal, config)
        writer = owner_present(journal) or before
    except (OSError, sqlite3.Error, TypeError, ValueError) as error:
        return dict(result, state="needs_review", reason="Journal proof failed (" + type(error).__name__ + ")")
    result.update(orders_unresolved=orders, shares_open=shares)
    if not orders and not shares:
        return dict(result, state="idle", reason="Journal has no open RS liability")
    if writer:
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
