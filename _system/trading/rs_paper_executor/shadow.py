"""Local shadow heartbeats and explicitly selected zero-order broker checks."""

import asyncio

from _system.trading.rs_evidence.identity import duplicate_records

from .book import et_day
from .inbox import candidate_proposal, require_fresh_operations
from .operations_feed import read_local, read_local_clocks
from .pilot import require_protected_health
from .pilot_timing import require_entry_window, require_opening_research
from .probe import require_local_ib_listener
from .safety import SafetyError, integer, number, timestamp


BROKER_CHECK_TIMEOUT_SECONDS = 25


async def check_ticket(executor, operations_file, read_evidence, ticket_id, day):
    broker, journal, policy = executor.broker, executor.journal, executor.policy
    connection_key = "connection_attempts:" + day

    def candidate(current):
        operations, meta = read_local(operations_file)
        if not meta.get("publish_receipt"):
            raise SafetyError("verified operations publication receipt absent")
        require_fresh_operations(operations, current)
        rows = operations.get("candidates", [])
        row = next((item for item in rows if item.get("id") == ticket_id), None)
        if row is None:
            raise SafetyError("selected rehearsal ticket is absent from the current feed")
        if ticket_id in duplicate_records(rows):
            raise SafetyError("an earlier detection owns this issuer's entry window")
        window = require_entry_window(row, executor.calendar, policy, current)
        if row.get("result") != "passes_screen":
            raise SafetyError("selected rehearsal ticket has no passing research decision")
        evidence = read_evidence()
        proposal = candidate_proposal(row, evidence, operations["generated_at"], current)
        number(proposal.get("score"), "financial score", minimum=60)
        if window.kind == "premarket":
            require_opening_research(row, proposal, window, current)
        executor.validate_local_entry(proposal, evidence, current, live_pilot=True)
        require_protected_health(executor.book.read_root, current)
        if proposal["ticker"] in executor.claims.foreign(current):
            raise SafetyError("symbol already claimed by another system")
        if executor.killed() or journal.get("entry_halt") or executor.transmit()[0]:
            raise SafetyError("rehearsal requires a disarmed, clear shadow journal")
        return proposal

    now = broker.now()
    proposal = candidate(now)
    issuer = integer(proposal["cik"], "CIK", minimum=1)
    checked_key = "shadow_broker_checks:" + day
    checked = journal.get(checked_key, [])
    key = f"{issuer}:{proposal['action_day']}"
    if key in checked:
        raise SafetyError("this issuer and action already had a broker rehearsal")
    if journal.get(connection_key) or broker.ib is not None:
        raise SafetyError("shadow connection budget exhausted")

    def guard(current):
        refreshed = candidate(current)
        fields = ("expected_conid", "source_sha256", "ratio", "action_day", "score",
                  "signal_count", "period", "ordinal_min", "terms_basis")
        if any(refreshed[field] != proposal[field] for field in fields):
            raise SafetyError("verified rehearsal ticket changed during the broker check")

    async def check():
        require_local_ib_listener(executor.endpoint.port)
        journal.set(connection_key, 1)
        journal.set(checked_key, [*checked, key])
        await broker.connect()
        snapshot = await executor.reconcile(broker.now())
        await executor.enter(proposal, snapshot, broker.now(), allow_conditional_shadow=False,
                             pilot_guard=guard)

    try:
        await asyncio.wait_for(check(), timeout=BROKER_CHECK_TIMEOUT_SECONDS)
    finally:
        broker.close()


async def run_shadow(executor, operations_file, read_evidence, *, once=False, ticket_id=None):
    broker, journal = executor.broker, executor.journal
    if journal.rows("orders") or journal.rows("positions") or journal.rows("fills"):
        raise SafetyError("shadow requires a journal without orders, fills or positions")
    day = et_day(broker.now())
    session = executor.calendar.for_day(day)
    if session is None or timestamp(broker.now()) >= timestamp(session["close"]):
        raise SafetyError("no remaining regular shadow session today")
    if ticket_id is not None:
        if not once:
            raise SafetyError("a broker rehearsal requires a one-shot invocation")
        await check_ticket(executor, operations_file, read_evidence, ticket_id, day)
        return

    close_at = timestamp(session["close"])
    while timestamp(broker.now()) < close_at and not executor.killed():
        now = broker.now()
        clocks = {}
        try:
            data, meta = read_local_clocks(operations_file)
            if not meta.get("publish_receipt"):
                raise SafetyError("verified operations publication receipt absent")
            clocks = {
                "operations_generated_at": data.get("generated_at"),
                "operations_state_at": data.get("state_at"),
                "operations_downloaded_at": meta.get("downloaded_at"),
            }
        except (OSError, AttributeError, KeyError, TypeError, ValueError) as exc:
            journal.event(now, "inbox_unavailable", {"type": type(exc).__name__})
        journal.event(now, "heartbeat", {"paper_only": False, "live_orders_allowed": False, **clocks})
        if once:
            break
        await asyncio.sleep(min(30, max(0, (close_at - timestamp(broker.now())).total_seconds())))
