"""One explicitly started live ticket. The idle loop only reads local files."""

from __future__ import annotations

import asyncio
from datetime import timedelta
import json

from _system.trading.rs_evidence.identity import duplicate_records

from .book import et_day
from .carry import carry_receipt, confirm_carry, cover_event, require_claim
from .engine import TERMINAL
from .inbox import candidate_proposal, proposals, require_fresh_operations
from .operations_feed import read_local
from .pilot_timing import PRETRADE_SECONDS, latest_start, require_entry_window, require_entry_research
from .sec_split_terms import SEC_TERMS_BASIS
from .policy import CANCEL_CONFIRM_SECONDS, SCREEN_VERSION, score_multiplier
from .split_open import passes_split_screen
from .probe import require_local_ib_listener
from .protected_state import require_protected_gateway_listener, require_protected_health
from .safety import SafetyError, fresh, owned_order, timestamp

PILOT_NOTIONAL = 10_000


def validate_pilot_limits(policy):
    if (
        policy.max_names != 1
        or not 0 < policy.target_notional <= policy.max_name_notional <= PILOT_NOTIONAL
        or not 0 < policy.max_gross_notional <= PILOT_NOTIONAL
    ):
        raise SafetyError(
            f"live pilot requires one name and a positive notional capped at ${PILOT_NOTIONAL:,}"
        )


def open_orders(journal):
    return [row for row in journal.rows("orders") if row["state"] not in TERMINAL]


def open_positions(journal):
    return [row for row in journal.rows("positions") if row["shares"]]


def publish_book(executor, snapshot, now):
    try:
        executor.release_flat_claims(now)
        executor.book.publish(executor, snapshot, now)
    except (OSError, ValueError) as exc:
        # A local write failure stops new entries while the ticket can still exit.
        executor.halt(now, "account_guard_publish:" + type(exc).__name__)


async def wait_order(executor, order, updates, finish_by):
    """Reconcile when the owned order changes state or requires a timed action."""
    broker, journal = executor.broker, executor.journal
    ref = order["ref"]
    selling = order["side"] == "SELL"
    policy = executor.policy
    ttl = policy.entry_order_ttl_seconds if selling else policy.cover_order_ttl_seconds
    expires = timestamp(json.loads(order["payload"])["at"]) + timedelta(seconds=ttl)
    if policy.split_five and selling:
        session = executor.calendar.session(json.loads(order["payload"])["at"])
        expires = min(expires, timestamp(session["open"]) + timedelta(minutes=1))
    cancel_key = "cancel_requested:" + ref
    while timestamp(broker.now()) < finish_by:
        broker.prove()
        now = broker.now()
        cancel_at = journal.get(cancel_key)
        due = (
            timestamp(cancel_at) + timedelta(seconds=CANCEL_CONFIRM_SECONDS)
            if cancel_at else expires
        )
        stopped = selling and (executor.killed() or not executor.transmit()[0])
        if not updates.is_set() and timestamp(now) < due and not (stopped and not cancel_at):
            # One local deadline check per second, including the local kill file.
            seconds = (min(due, finish_by) - timestamp(now)).total_seconds()
            try:
                await asyncio.wait_for(updates.wait(), min(1, seconds))
            except TimeoutError:
                pass
            continue
        updates.clear()
        remaining = (finish_by - timestamp(broker.now())).total_seconds()
        snapshot = await asyncio.wait_for(executor.reconcile(broker.now()), remaining)
        current = next(row for row in journal.rows("orders") if row["ref"] == ref)
        if current["state"] in TERMINAL:
            return snapshot
        if current["state"] != "working":
            raise SafetyError("live order outcome uncertain: " + ref)
        if timestamp(broker.now()) < due and not (stopped and not cancel_at):
            continue
        if cancel_at:
            raise SafetyError("live cancellation unconfirmed: " + ref)
        row = next(
            (row for row in snapshot["orders"] if owned_order(row, executor.endpoint, {ref})),
            None,
        )
        if row is None:
            raise SafetyError("owned order missing from cancellation proof: " + ref)
        await executor.request_cancel(row, broker.now())
    raise SafetyError("same-day deadline reached with a live order unresolved: " + ref)


async def settle_ticket(executor, snapshot, conid, orders_changed, quotes_changed, finish_by, *, signal_id, allow_carry=False):
    """Finish the existing order before sizing a cover from confirmed shares."""
    broker, journal = executor.broker, executor.journal
    next_progress = None
    def record_progress():
        nonlocal next_progress
        now = timestamp(broker.now())
        if next_progress is None or now >= next_progress:
            # One durable local heartbeat per minute at most. A missing quote
            # can be a legitimate wait; an event loop that stops making progress cannot.
            next_progress = now + timedelta(seconds=60)
            due = min(finish_by, now + timedelta(seconds=120))
            journal.set("live_ticket_deadline", {"signal_id": signal_id, "finish_by": due.isoformat()})

    while timestamp(broker.now()) < finish_by:
        record_progress()
        broker.prove()
        working = open_orders(journal)
        if working:
            if (len(working) != 1 or working[0]["conid"] != conid
                    or working[0]["signal_id"] != signal_id):
                raise SafetyError("live ticket has conflicting open orders")
            snapshot = await wait_order(executor, working[0], orders_changed, finish_by)
            publish_book(executor, snapshot, broker.now())
            continue
        if not open_positions(journal):
            if snapshot["positions"].get(conid, 0) != 0:
                raise SafetyError("broker has not confirmed flat")
            terminal = journal.db.execute(
                "SELECT ref FROM orders WHERE signal_id=? AND conid=? ORDER BY rowid DESC LIMIT 1",
                (signal_id, conid),
            ).fetchone()
            if terminal is None:
                raise SafetyError("flat confirmation has no owned ticket")
            journal.event(broker.now(), "live_ticket_flat", {
                "conid": conid, "signal_id": signal_id, "last_order_ref": terminal["ref"],
                "position_at": snapshot["at"], "broker_shares": 0,
            })
            return

        quotes_changed.clear()
        now = broker.now()
        if allow_carry:
            # Perform the risk checks once while this entry still owns its bounded session.
            # A safety exit takes priority. A partial cover can never create a new hold.
            allow_carry = False
            positions = open_positions(journal)
            if len(positions) != 1 or positions[0]["signal_id"] != signal_id or positions[0]["conid"] != conid:
                raise SafetyError("unexpected liability at entry handoff")
            await executor.protect(snapshot, now, pilot_deadline=finish_by, allow_carry=True)
            if open_orders(journal):
                continue
            publish_book(executor, snapshot, broker.now())
            confirm_carry(executor, snapshot, positions[0])
            return
        await executor.protect(snapshot, now, pilot_deadline=finish_by)
        if open_orders(journal):
            continue
        # The leased line can deliver a later usable quote after a stale quote
        # or halt. While waiting, there are no repeated broker requests.
        while not quotes_changed.is_set() and timestamp(broker.now()) < finish_by:
            record_progress()
            remaining = (finish_by - timestamp(broker.now())).total_seconds()
            try:
                await asyncio.wait_for(quotes_changed.wait(), min(60, remaining))
            except TimeoutError:
                pass
    raise SafetyError("same-day deadline reached without proof RS is flat")


def require_pilot_receipt(meta, automatic):
    receipt = meta.get("publish_receipt")
    if not receipt:
        raise SafetyError("verified operations publication receipt absent")
    if automatic and (
        not meta.get("generation_file") or receipt.get("report_sha256") != meta.get("sha256")
    ):
        raise SafetyError("automatic entry requires the verified immutable operations generation")


def require_pilot_screen(row, proposal, policy):
    fundamentals = (row.get("checks") or {}).get("fundamentals") or {}
    passed = passes_split_screen(row) if policy.split_five else row.get("result") == "passes_screen"
    if not passed or fundamentals.get("state") != "pass":
        raise SafetyError("entry requires a verified passing financial screen")
    score = proposal.get("score")
    weight = score_multiplier(score)
    if not policy.score_sizing:
        if score < 60:
            raise SafetyError("legacy ticket requires a score of at least 60")
        return
    # Never reinterpret an earlier pass or a partial collector rollout as v2.
    if (fundamentals.get("policy") != SCREEN_VERSION
            or type(fundamentals.get("score")) not in (int, float) or fundamentals["score"] != score
            or type(fundamentals.get("multiplier")) not in (int, float) or fundamentals["multiplier"] != weight
            or (row.get("financials") or {}).get("status") != "scored"
            or row.get("metadata_error") or row.get("duplicate_of")
            or (not policy.split_five and (row.get("checks") or {}).get("timing", {}).get("state") != "pass")):
        raise SafetyError("verified scored-repeat decision missing or inconsistent")


async def run_carry_event(executor, read_evidence, connect, session):
    """A new contract-specific event can settle one planned liability, never retry a failed ticket."""
    broker, journal, policy = executor.broker, executor.journal, executor.policy
    now = broker.now()
    key = "live_pilot_checked:" + et_day(now)
    if (open_orders(journal) or journal.get(key) or journal.get("entry_halt")
            or executor.killed() or not executor.transmit()[0]):
        return
    try:
        receipt = carry_receipt(journal.db, policy, executor.calendar, now)
        if journal.get("carry_attempt:" + receipt["ref"]):
            return
        reason = cover_event(receipt, read_evidence(), policy, now, session)
        if not reason:
            return
        require_claim(executor, receipt["ticker"], receipt["conid"], now)
        require_protected_health(executor.book.read_root, now)
        require_protected_gateway_listener(executor.book.read_root, executor.endpoint.port, now)
        now = broker.now()
        if (not executor.transmit()[0] or executor.killed()
                or cover_event(receipt, read_evidence(), policy, now, session) != reason):
            return
    except (OSError, AttributeError, KeyError, TypeError, ValueError):
        return
    # Both rows commit together under the shared client lock before any network call.
    attempt = {"id": receipt["id"], "at": now, "launch_mode": "automatic", "purpose": reason}
    with journal.db:
        journal.db.executemany("INSERT INTO meta(key,value) VALUES(?,?)",
                               [(k, json.dumps(attempt)) for k in (key, "carry_attempt:" + receipt["ref"])])
    finish = min(timestamp(session["close"]), timestamp(now) + timedelta(seconds=90))
    journal.set("live_ticket_deadline", {"signal_id": receipt["id"], "finish_by": finish.isoformat()})
    try:
        async with asyncio.timeout((finish - timestamp(now)).total_seconds()):
            updates = await connect()
            snapshot = await executor.reconcile(broker.now())
            conid = receipt["conid"]
            if (snapshot.get("foreign_open_conids") is None or conid in snapshot["foreign_open_conids"]
                    or snapshot["positions"].get(conid) != receipt["broker_shares"]):
                raise SafetyError("cover quantity or ownership changed")
            require_claim(executor, receipt["ticker"], conid, broker.now())
            publish_book(executor, snapshot, broker.now())
            await settle_ticket(executor, snapshot, conid, *updates, finish, signal_id=receipt["id"])
    except Exception as exc:
        executor.halt(broker.now(), "live_cover_requires_attention")
        if isinstance(exc, OSError):
            raise SafetyError("cover broker/deadline failure: " + type(exc).__name__) from exc
        raise


async def run_pilot(executor, operations_file, read_evidence, *, ticket_id=None, automatic=False, recover_only=False):
    broker, journal, policy = executor.broker, executor.journal, executor.policy
    now = broker.now()
    day = et_day(now)
    session = executor.calendar.for_day(day)
    if session is None or timestamp(now) >= timestamp(session["close"]):
        if automatic:
            return
        raise SafetyError("no remaining regular session today for a live ticket")
    open_at, close_at = timestamp(session["open"]), timestamp(session["close"])
    finish_by = (open_at + timedelta(minutes=3) if policy.split_five else close_at - timedelta(minutes=1))
    last_entry = latest_start(session, policy)

    def require_watch(evidence, current):
        if policy.split_five:
            health = evidence.get("producers", {}).get("eligibility", {})
            if health.get("held_watch_ready") is not True:
                raise SafetyError("verified held-contract observation unavailable")
            fresh(health.get("generated_at"), current, policy.evidence_age_seconds)

    def entry_guard(current):
        if not open_at <= timestamp(current) < last_entry:
            raise SafetyError("split-day opening minute closed" if policy.split_five
                              else "no longer enough time for a same-day round trip")
        if executor.killed() or journal.get("entry_halt"):
            raise SafetyError("live entries halted")
        armed, reason = executor.transmit()
        if not armed:
            raise SafetyError(reason)
        require_protected_health(executor.book.read_root, current)
        if automatic:
            require_protected_gateway_listener(executor.book.read_root, executor.endpoint.port, current)

    async def connect():
        executor.endpoint.runtime_guard()
        if automatic:
            require_protected_gateway_listener(executor.book.read_root, executor.endpoint.port, broker.now())
        else:
            require_local_ib_listener(executor.endpoint.port)
        await broker.connect()
        updates = asyncio.Event(), asyncio.Event()
        broker.watch_orders(*updates)
        return updates

    # An explicit recovery run handles an already-owned liability only. It
    # receives no new proposals and never reconnects automatically.
    liabilities = open_orders(journal) + open_positions(journal)
    if liabilities:
        if automatic:
            if policy.split_five:
                await run_carry_event(executor, read_evidence, connect, session)
            return
        if not recover_only:
            raise SafetyError("an existing live liability requires --recover-only")
        tickets = {(row["conid"], row["signal_id"]) for row in liabilities}
        if len(tickets) != 1 or not open_at <= timestamp(now) < close_at:
            raise SafetyError("live recovery requires one known ticket and contract in the regular session")
        conid, signal_id = tickets.pop()
        try:
            updates = await connect()
            snapshot = await executor.reconcile(broker.now())
            publish_book(executor, snapshot, broker.now())
            await settle_ticket(executor, snapshot, conid, *updates, close_at, signal_id=signal_id)
        except Exception:
            executor.halt(broker.now(), "live_recovery_requires_attention")
            raise
        return

    if recover_only:
        raise SafetyError("no outstanding RS order or position in the live journal")
    if policy.split_five and not automatic:
        raise SafetyError("five-session entries require the automatic owner arm")
    if not executor.transmit()[0]:
        if automatic:
            return
        raise SafetyError("no armed live run or position to protect; use --shadow for observation")
    if not automatic and not ticket_id:
        raise SafetyError("a new live entry requires --live-ticket")
    validate_pilot_limits(policy)
    attempt_key = "live_pilot_checked:" + day
    if journal.get(attempt_key):
        if automatic:
            return
        raise SafetyError("today's live pilot already attempted its ticket")
    if any(
        row["side"] == "SELL" and et_day(json.loads(row["payload"])["at"]) == day
        for row in journal.rows("orders")
    ):
        if automatic:
            return
        raise SafetyError("today's live journal already contains a short ticket")
    now = broker.now()
    if not open_at <= timestamp(now) < last_entry or executor.killed() or journal.get("entry_halt"):
        return
    try:
        evidence = read_evidence()
        require_watch(evidence, now)
        operations, meta = read_local(operations_file)
        require_pilot_receipt(meta, automatic)
        candidates = [row for row in proposals(operations, evidence, now) if automatic or row["id"] == ticket_id]
        if not candidates:
            return
        rows = operations.get("candidates", [])
        by_id = {row["id"]: row for row in rows}
        duplicates = duplicate_records(rows)
    except (OSError, AttributeError, KeyError, TypeError, ValueError) as exc:
        if not automatic:
            journal.event(now, "inbox_unavailable", {"reason": str(exc)})
        return
    now = broker.now()
    try:
        entry_guard(now)
        claimed = executor.claims.foreign(now)
    except (OSError, AttributeError, KeyError, TypeError, ValueError) as exc:
        executor.note_blocked(now, candidates[0], exc)
        return

    eligible = []
    for candidate in candidates:
        try:
            row = by_id[candidate["id"]]
            window = require_entry_window(candidate, executor.calendar, policy, now)
            if candidate["id"] in duplicates:
                raise SafetyError("A prior detection owns this issuer's entry window")
            if automatic or policy.score_sizing:
                require_pilot_screen(row, candidate, policy)
            require_entry_research(row, candidate, window, now)
            executor.validate_local_entry(candidate, evidence, now, live_pilot=True)
            if candidate["ticker"] in claimed:
                raise SafetyError("symbol already claimed by another system")
        except (OSError, AttributeError, KeyError, TypeError, ValueError) as exc:
            executor.note_blocked(now, candidate, exc)
        else:
            eligible.append((candidate, window))
    if not eligible:
        return
    if policy.split_five:
        from .watchdog import missing_flat_receipts

        if missing_flat_receipts(journal.db, timestamp(broker.now())):
            executor.halt(broker.now(), "flat_confirmation_missing")
            return
    candidate, window = min(eligible, key=lambda item: (
        timestamp(item[0]["first_seen_at"]), timestamp(item[0]["published_at"]), item[0]["id"],
    ))

    def ticket_guard(current):
        entry_guard(current)
        if automatic or policy.score_sizing or window.kind != "regular" or candidate.get("terms_basis") == SEC_TERMS_BASIS:
            refreshed, receipt = read_local(operations_file)
            require_fresh_operations(refreshed, current)
            require_pilot_receipt(receipt, automatic)
            current_rows = refreshed.get("candidates", [])
            row = next((item for item in current_rows if item["id"] == candidate["id"]), {})
            if candidate["id"] in duplicate_records(current_rows):
                raise SafetyError("An earlier detection was found before submission")
            current_evidence = read_evidence()
            require_watch(current_evidence, current)
            reviewed = candidate_proposal(row, current_evidence, refreshed["generated_at"], current)
            for key in ("expected_conid", "source_sha256", "ratio", "action_day", "identity_verified",
                        "trading_date", "isin", "split_decision",
                        "conditions_resolved", "identity_known_at", "terms_reviewed_at", "terms_basis",
                        "published_at", "first_seen_at", "publication_clock"):
                if reviewed[key] != candidate[key]:
                    raise SafetyError("Verified stock contract or terms changed before submission")
            if automatic or policy.score_sizing:
                require_pilot_screen(row, reviewed, policy)
                if any(reviewed[key] != candidate[key] for key in ("score", "period", "signal_count", "ordinal_min")):
                    raise SafetyError("Verified financial or prior split check changed before submission")
                route = executor.validate_local_entry(reviewed, current_evidence, current, live_pilot=True)
            require_entry_research(row, reviewed, window, current)
            if policy.price_unknown_ssr:
                return route

    if automatic:
        try:
            now = broker.now()
            ticket_guard(now)
        except (OSError, AttributeError, KeyError, TypeError, ValueError) as exc:
            executor.note_blocked(now, candidate, exc)
            return
    journal.set(attempt_key, {"id": candidate["id"], "at": now,
                              "launch_mode": "automatic" if automatic else "supervised",
                              **({"purpose": "split_open_five"} if policy.split_five else {})})
    try:
        async with asyncio.timeout(PRETRADE_SECONDS):
            updates = await connect()
            snapshot = await executor.reconcile(broker.now())
            publish_book(executor, snapshot, broker.now())
            ref = await executor.enter(
                candidate, snapshot, broker.now(),
                allow_conditional_shadow=False, pilot_guard=ticket_guard,
            )
        publish_book(executor, snapshot, broker.now())
        if ref is not None:
            await settle_ticket(executor, snapshot, candidate["expected_conid"], *updates,
                                finish_by, signal_id=candidate["id"], allow_carry=policy.split_five)
    except (OSError, ValueError) as exc:
        executor.note_blocked(broker.now(), candidate, exc)
        if open_orders(journal) or open_positions(journal):
            executor.halt(broker.now(), "live_ticket_requires_attention")
        if isinstance(exc, OSError):
            raise SafetyError("live ticket broker/deadline failure: " + type(exc).__name__) from exc
        raise
