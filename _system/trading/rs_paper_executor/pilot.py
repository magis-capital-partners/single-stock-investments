"""One explicitly started live ticket. The idle loop only reads local files."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import json

from _system.trading.rs_evidence.identity import duplicate_records

from .book import et_day
from .engine import TERMINAL
from .inbox import candidate_proposal, proposals, read_json, require_fresh_operations
from .operations_feed import read_local
from .pilot_timing import ET, PRETRADE_SECONDS, latest_start, require_entry_window, require_opening_research
from .policy import CANCEL_CONFIRM_SECONDS
from .probe import require_local_ib_listener
from .safety import SafetyError, fresh, owned_order, timestamp

PILOT_NOTIONAL = 2500


def require_protected_health(root, now):
    for product in ("spx", "spy", "qqq", "tsla"):
        directory = root if product == "spx" else root / product
        try:
            data = read_json(directory / et_day(now) / "heartbeat.json")
            at = datetime.fromisoformat(data["ts"])
            if at.tzinfo is None:
                at = at.replace(tzinfo=ET)
            fresh(at, now, 120)
            link = data["connection_health"]
            if (
                data["state"] != "trading"
                or data["fill_state"] != "verified"
                or data.get("entries_halted") is True
                or any(link.get(key) is not False for key in (
                    "upstream_down", "resubscribe_required", "farm_degraded",
                ))
            ):
                raise SafetyError("executor has not verified a healthy connection and fills")
        except (OSError, AttributeError, KeyError, TypeError, ValueError) as exc:
            raise SafetyError(f"{product.upper()} heartbeat blocks RS entry: {exc}") from exc
    margin = read_json(root / et_day(now) / "book_margin_spx.json")
    if margin.get("entry_reservation"):
        raise SafetyError("SPX has an outstanding entry reservation")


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


async def settle_ticket(executor, snapshot, conid, orders_changed, quotes_changed, finish_by, *, signal_id):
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


async def run_pilot(executor, operations_file, read_evidence, *, once=False, recover_only=False):
    broker, journal, policy = executor.broker, executor.journal, executor.policy
    now = broker.now()
    day = et_day(now)
    session = executor.calendar.for_day(day)
    if session is None or timestamp(now) >= timestamp(session["close"]):
        raise SafetyError("no remaining regular session today for a live ticket")
    open_at, close_at = timestamp(session["open"]), timestamp(session["close"])
    finish_by = close_at - timedelta(minutes=1)
    last_entry = latest_start(session, policy)

    def entry_guard(current):
        if not open_at <= timestamp(current) < last_entry:
            raise SafetyError("no longer enough time for a same-day round trip")
        if executor.killed() or journal.get("entry_halt"):
            raise SafetyError("live entries halted")
        armed, reason = executor.transmit()
        if not armed:
            raise SafetyError(reason)
        require_protected_health(executor.book.read_root, current)

    async def connect():
        executor.endpoint.runtime_guard()
        require_local_ib_listener(executor.endpoint.port)
        await broker.connect()
        updates = asyncio.Event(), asyncio.Event()
        broker.watch_orders(*updates)
        return updates

    # An explicit recovery run handles an already-owned liability only. It
    # receives no new proposals and never reconnects automatically.
    liabilities = open_orders(journal) + open_positions(journal)
    if liabilities:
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
    if not executor.transmit()[0]:
        raise SafetyError("no armed live run or position to protect; use --shadow for observation")
    if (
        policy.max_names != 1
        or not 0 < policy.target_notional <= policy.max_name_notional <= PILOT_NOTIONAL
        or not 0 < policy.max_gross_notional <= PILOT_NOTIONAL
    ):
        raise SafetyError("live pilot requires one name and a positive notional capped at $2,500")
    attempt_key = "live_pilot_checked:" + day
    if journal.get(attempt_key):
        raise SafetyError("today's live pilot already attempted its ticket")
    if any(
        row["side"] == "SELL" and et_day(json.loads(row["payload"])["at"]) == day
        for row in journal.rows("orders")
    ):
        raise SafetyError("today's live journal already contains a short ticket")
    while timestamp(broker.now()) < last_entry:
        now = broker.now()
        if executor.killed() or journal.get("entry_halt") or not executor.transmit()[0]:
            return
        try:
            evidence = read_evidence()
            operations, meta = read_local(operations_file)
            if not meta.get("publish_receipt"):
                raise SafetyError("verified operations publication receipt absent")
            ready = proposals(operations, evidence, now)
            rows = operations.get("candidates", [])
            by_id = {row["id"]: row for row in rows}
            duplicates = duplicate_records(rows)
        except (OSError, AttributeError, KeyError, TypeError, ValueError) as exc:
            journal.event(now, "inbox_unavailable", {"reason": str(exc)})
            ready = []
        for candidate in ready:
            now = broker.now()
            try:
                entry_guard(now)
                window = require_entry_window(candidate, executor.calendar, policy, now)
                if candidate["id"] in duplicates:
                    raise SafetyError("A prior detection owns this issuer's entry window")
                if window.kind == "premarket":
                    require_opening_research(by_id[candidate["id"]], candidate, window, now)
                executor.validate_local_entry(candidate, evidence, now, live_pilot=True)
                if candidate["ticker"] in executor.claims.foreign(now):
                    raise SafetyError("symbol already claimed by another system")
            except (OSError, AttributeError, KeyError, TypeError, ValueError) as exc:
                executor.note_blocked(now, candidate, exc)
                continue

            def ticket_guard(current):
                entry_guard(current)
                if window.kind == "premarket":
                    refreshed, receipt = read_local(operations_file)
                    require_fresh_operations(refreshed, current)
                    if not receipt.get("publish_receipt"):
                        raise SafetyError("verified operations publication receipt absent")
                    current_rows = refreshed.get("candidates", [])
                    row = next((item for item in current_rows if item["id"] == candidate["id"]), {})
                    if candidate["id"] in duplicate_records(current_rows):
                        raise SafetyError("An earlier detection was found before submission")
                    reviewed = candidate_proposal(row, read_evidence(), refreshed["generated_at"], current)
                    for key in ("expected_conid", "source_sha256", "ratio", "action_day", "identity_verified",
                                "conditions_resolved", "identity_known_at", "terms_reviewed_at", "terms_basis",
                                "published_at", "first_seen_at", "publication_clock"):
                        if reviewed[key] != candidate[key]:
                            raise SafetyError("Verified stock contract or terms changed before submission")
                    require_opening_research(row, reviewed, window, current)

            journal.set(attempt_key, {"id": candidate["id"], "at": now})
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
                                        finish_by, signal_id=candidate["id"])
            except (OSError, ValueError) as exc:
                executor.note_blocked(broker.now(), candidate, exc)
                if open_orders(journal) or open_positions(journal):
                    executor.halt(broker.now(), "live_ticket_requires_attention")
                if isinstance(exc, OSError):
                    raise SafetyError("live ticket broker/deadline failure: " + type(exc).__name__) from exc
                raise
            return
        if once:
            break
        await asyncio.sleep(min(5, max(0, (last_entry - timestamp(broker.now())).total_seconds())))
