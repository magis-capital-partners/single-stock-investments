"""Single-writer durable intents/outcomes, adapted from SPX operation recovery."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sqlite3

from .safety import PREFIX, SafetyError


TERMINAL = {"filled", "cancelled", "rejected"}


def acquire_file_lock(path, message):
    """Take a nonblocking process lock and release it when the handle closes."""
    lock = None
    try:
        lock = Path(path).open("a+b")
        if os.name == "nt":
            import msvcrt

            lock.seek(0)
            if not lock.read(1):
                lock.write(b"0")
                lock.flush()
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        if lock is not None:
            lock.close()
        raise SafetyError(message) from exc
    return lock


class Journal:
    def __init__(self, path, policy_hash, prefix=PREFIX):
        if prefix not in ("RSPAPER|", "RSLIVE|"):
            raise SafetyError("unknown order reference prefix")
        self.prefix = prefix
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = acquire_file_lock(path.with_suffix(path.suffix + ".lock"), "another paper executor owns this journal")
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
          PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL;
          CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS signals(id TEXT PRIMARY KEY,issuer TEXT,payload TEXT);
          CREATE TABLE IF NOT EXISTS orders(ref TEXT PRIMARY KEY,signal_id TEXT,issuer TEXT,
            conid INTEGER,side TEXT,shares INTEGER,limit_price REAL,state TEXT,order_id INTEGER,
            perm_id INTEGER,filled INTEGER DEFAULT 0,payload TEXT,terminal_at TEXT);
          CREATE TABLE IF NOT EXISTS fills(exec_id TEXT PRIMARY KEY,ref TEXT,shares INTEGER,
            price REAL,at TEXT,commission REAL);
          CREATE TABLE IF NOT EXISTS positions(signal_id TEXT PRIMARY KEY,issuer TEXT,
            conid INTEGER,shares INTEGER,entry_price REAL,entry_at TEXT,exit_at TEXT,payload TEXT);
          CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY,at TEXT,kind TEXT,payload TEXT);
          CREATE TABLE IF NOT EXISTS execution_quotes(
            ref TEXT NOT NULL, stage TEXT NOT NULL, exec_id TEXT NOT NULL,
            observation TEXT NOT NULL, PRIMARY KEY(ref,stage,exec_id));
        """)
        if "commission_source" not in {r["name"] for r in self.db.execute("PRAGMA table_info(fills)")}:
            self.db.execute("ALTER TABLE fills ADD COLUMN commission_source TEXT NOT NULL DEFAULT 'unknown'")
        if prefix == PREFIX:
            self.db.executescript("""
              CREATE TABLE IF NOT EXISTS execution_order_states (
                id INTEGER PRIMARY KEY, at TEXT NOT NULL, ref TEXT NOT NULL,
                state TEXT NOT NULL, filled INTEGER NOT NULL
              );
              CREATE TRIGGER IF NOT EXISTS execution_order_state AFTER UPDATE ON orders
              WHEN new.state != old.state OR new.filled != old.filled
              BEGIN
                INSERT INTO execution_order_states(at,ref,state,filled)
                VALUES(strftime('%Y-%m-%dT%H:%M:%fZ','now'),new.ref,new.state,new.filled);
              END;
            """)
        old = self.get("policy_hash")
        if old and old != policy_hash:
            self.close()
            raise SafetyError("policy changed: use a separately registered journal")
        self.set("policy_hash", policy_hash)
        if self.get("order_prefix", prefix) != prefix:
            self.close()
            raise SafetyError("journal belongs to another order namespace")
        self.set("order_prefix", prefix)
        if "terminal_at" not in {row["name"] for row in self.db.execute("PRAGMA table_info(orders)")}:
            with self.db:
                self.db.execute("ALTER TABLE orders ADD COLUMN terminal_at TEXT")

    def get(self, key, default=None):
        row = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set(self, key, value):
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO meta VALUES(?,?)", (key, json.dumps(value))
            )

    def event(self, at, kind, payload):
        with self.db:
            self.db.execute(
                "INSERT INTO events(at,kind,payload)VALUES(?,?,?)",
                (at, kind, json.dumps(payload)),
            )

    def rows(self, table):
        if table not in ("orders", "positions", "signals", "fills", "events"):
            raise SafetyError("invalid journal table")
        return [dict(x) for x in self.db.execute("SELECT *FROM " + table)]

    def _execution_quote(self, ref, stage, observation, exec_id=""):
        if observation is not None:
            self.db.execute(
                "INSERT OR IGNORE INTO execution_quotes VALUES(?,?,?,?)",
                (ref, stage, exec_id, json.dumps(observation, allow_nan=False)),
            )

    def intent(self, signal, side, shares, limit_price, at, decision_quote=None, recorded_at=None):
        # Unclipped entries get one attempt. Clips and covers require the previous order to be terminal.
        previous = [
            x
            for x in self.rows("orders")
            if x["signal_id"] == signal["id"] and x["side"] == side
        ]
        if side == "SELL" and previous:
            parent = self.db.execute("SELECT payload FROM signals WHERE id=?", (signal["id"],)).fetchone()
            plan = json.loads(parent["payload"]).get("entry_plan") if parent else None
            if not plan or signal.get("entry_plan") != plan:
                raise SafetyError("entry already attempted")
            if len(previous) >= plan["max_clips"] or any(x["state"] == "rejected" for x in previous):
                raise SafetyError("entry clip plan is closed")
            if self.get("clip_stop:" + signal["id"]) or self.db.execute(
                "SELECT 1 FROM orders WHERE signal_id=? AND side='BUY'", (signal["id"],)
            ).fetchone():
                raise SafetyError("entry clip plan is closed")
        if any(x["state"] not in TERMINAL for x in previous):
            raise SafetyError("order outcome unresolved")
        ref = (
            self.prefix
            + hashlib.sha256(
                f"{signal['id']}:{side}:{len(previous)}".encode()
            ).hexdigest()[:20]
        )
        payload = {"at": at, "signal": signal, "paper_only": self.prefix == PREFIX}
        if recorded_at is not None:
            payload["intent_recorded_at"] = recorded_at
        if side == "SELL" and signal.get("entry_plan"):
            payload["clip_number"] = len(previous) + 1
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO signals VALUES(?,?,?)",
                (signal["id"], signal["cik"], json.dumps(signal)),
            )
            self.db.execute(
                "INSERT INTO orders(ref,signal_id,issuer,conid,side,shares,limit_price,state,payload)VALUES(?,?,?,?,?,?,?,'submitting',?)",
                (
                    ref,
                    signal["id"],
                    signal["cik"],
                    signal["conid"],
                    side,
                    shares,
                    limit_price,
                    json.dumps(payload),
                ),
            )
            if self.prefix == PREFIX:
                self.db.execute(
                    "INSERT INTO execution_order_states(at,ref,state,filled) VALUES(?,?,'submitting',0)",
                    (at, ref),
                )
            self._execution_quote(ref, "decision", decision_quote)
        return ref

    def acknowledge(self, ref, order_id, perm_id=0, *, submit_quote=None):
        with self.db:
            self._execution_quote(ref, "submit", submit_quote)
            self.db.execute(
                "UPDATE orders SET state='working',order_id=?,perm_id=? WHERE ref=?",
                (order_id, perm_id, ref),
            )

    def uncertain(self, ref, at, *, submit_quote=None):
        with self.db:
            self._execution_quote(ref, "submit", submit_quote)
            self.db.execute("UPDATE orders SET state='uncertain'WHERE ref=?", (ref,))
        self.event(at, "submission_uncertain", {"ref": ref})

    def reconcile_order(self, ref, state, order_id, perm_id, observed_at):
        terminal_at = observed_at if state in TERMINAL else None
        with self.db:
            self.db.execute(
                """UPDATE orders SET terminal_at=CASE WHEN state=? THEN COALESCE(terminal_at,?) ELSE ? END,
                   state=?,order_id=?,perm_id=? WHERE ref=?""",
                (state, terminal_at, terminal_at, state, order_id, perm_id, ref),
            )

    def fill(self, ref, exec_id, shares, price, at, commission, commission_source="unknown",
             quote_observation=None, *, observed_at=None):
        order = self.db.execute("SELECT *FROM orders WHERE ref=?", (ref,)).fetchone()
        if not order:
            raise SafetyError("foreign fill")
        duplicate = self.db.execute(
            "SELECT *FROM fills WHERE exec_id=?", (exec_id,)
        ).fetchone()
        if duplicate:
            if (duplicate["ref"], duplicate["shares"], duplicate["price"]) != (
                ref,
                shares,
                price,
            ):
                raise SafetyError("conflicting execution identity")
            update_fee = commission_source == "broker" and (
                duplicate["commission_source"] != "broker" or duplicate["commission"] != commission)
            if quote_observation is not None or update_fee:
                with self.db:
                    self._execution_quote(ref, "fill_observed", quote_observation, exec_id)
                    if update_fee:
                        self.db.execute(
                            "UPDATE fills SET commission=?,commission_source=? WHERE exec_id=?",
                            (commission, commission_source, exec_id),
                        )
            return False
        if shares <= 0 or order["filled"] + shares > order["shares"]:
            raise SafetyError("execution exceeds order quantity")
        signal = json.loads(order["payload"])["signal"]
        pos = self.db.execute(
            "SELECT *FROM positions WHERE signal_id=?", (order["signal_id"],)
        ).fetchone()
        old_shares = pos["shares"] if pos else 0
        if order["side"] == "BUY" and shares > old_shares:
            raise SafetyError("cover would create a long position")
        remaining = (
            old_shares + shares if order["side"] == "SELL" else old_shares - shares
        )
        entry_price = (
            ((old_shares * pos["entry_price"] if pos else 0) + shares * price)
            / remaining
            if order["side"] == "SELL"
            else pos["entry_price"]
        )
        if signal.get("entry_plan") and order["side"] == "SELL":
            previous = json.loads(pos["payload"]) if old_shares else {}
            incremental_margin = signal["entry_maintenance_margin"] if not order["filled"] else 0
            signal["entry_maintenance_margin"] = previous.get("entry_maintenance_margin", 0) + incremental_margin
            signal["entry_borrow_apr"] = max(previous.get("entry_borrow_apr", 0), signal["entry_borrow_apr"])
        outcome_at = observed_at or at
        with self.db:
            self._execution_quote(ref, "fill_observed", quote_observation, exec_id)
            self.db.execute(
                "INSERT INTO fills(exec_id,ref,shares,price,at,commission,commission_source) VALUES(?,?,?,?,?,?,?)",
                (exec_id, ref, shares, price, at, commission, commission_source),
            )
            self.db.execute(
                """UPDATE orders SET filled=filled+?,state=CASE WHEN filled+?=shares THEN 'filled' ELSE 'working' END,
                   terminal_at=CASE WHEN filled+?=shares THEN ? ELSE NULL END WHERE ref=?""",
                (shares, shares, shares, outcome_at, ref),
            )
            self.db.execute(
                "INSERT OR REPLACE INTO positions VALUES(?,?,?,?,?,?,?,?)",
                (
                    order["signal_id"],
                    signal["cik"],
                    signal["conid"],
                    remaining,
                    entry_price,
                    pos["entry_at"] if pos else at,
                    signal["planned_exit_at"],
                    json.dumps(signal),
                ),
            )
        return True

    def execution_mark(self, signal_id, ask, at, source):
        if self.prefix != PREFIX:
            return
        key = "execution_mark:" + signal_id
        mark = {"ask": ask, "at": at, "source": source}
        if self.get(key) != mark:
            self.set(key, mark)

    def close(self):
        self.db.close()
        if os.name == "nt":
            import msvcrt

            self.lock.seek(0)
            msvcrt.locking(self.lock.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(self.lock.fileno(), fcntl.LOCK_UN)
        self.lock.close()
