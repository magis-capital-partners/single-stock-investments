"""One operator-started shadow session with candidate-driven broker reads."""

import asyncio
from zoneinfo import ZoneInfo

from .inbox import proposals
from .operations_feed import read_local
from .probe import require_local_ib_listener
from .safety import SafetyError, integer, timestamp


MAX_BROKER_CHECKS = 10
BROKER_CHECK_TIMEOUT_SECONDS = 25


async def _check_broker(executor, proposal, connection_key):
    broker = executor.broker
    if broker.ib is None or not broker.ib.isConnected():
        if executor.journal.get(connection_key):
            raise ConnectionError("shadow connection budget exhausted")
        executor.journal.set(connection_key, 1)
        try:
            require_local_ib_listener(executor.endpoint.port)
            await broker.connect()
        except (SafetyError, OSError) as exc:
            raise ConnectionError("shadow handshake failed") from exc
    snapshot = await executor.reconcile(broker.now())
    await executor.enter(proposal, snapshot, broker.now(), allow_conditional_shadow=False)


async def run_shadow(executor, operations_file, read_evidence, *, once=False):
    broker, journal = executor.broker, executor.journal
    if journal.rows("orders") or journal.rows("positions") or journal.rows("fills"):
        raise SafetyError("shadow requires a journal without orders, fills or positions")
    day = timestamp(broker.now()).astimezone(ZoneInfo("America/New_York")).date().isoformat()
    session = next((row for row in executor.calendar.rows if row["day"] == day), None)
    if session is None or timestamp(broker.now()) >= timestamp(session["close"]):
        raise SafetyError("no remaining regular shadow session today")
    open_at, close_at = timestamp(session["open"]), timestamp(session["close"])
    connection_key = "connection_attempts:" + day
    checks_key = "shadow_broker_checks:" + day
    while timestamp(broker.now()) < close_at:
        now = broker.now()
        if executor.killed():
            break
        if broker.ib is not None and (
            getattr(broker, "link_interrupted", False) or not broker.ib.isConnected()
        ):
            executor.halt(now, "shadow_connection_lost")
            break
        clocks, candidates, evidence = {}, [], {}
        try:
            data, meta = read_local(operations_file)
            clocks = {
                "operations_generated_at": data.get("generated_at"),
                "operations_state_at": data.get("state_at", data.get("generated_at")),
                "operations_downloaded_at": meta.get("downloaded_at"),
            }
            if timestamp(now) >= open_at and not journal.get("entry_halt"):
                evidence = read_evidence()
                candidates = proposals(data, evidence, now)
        except (OSError, AttributeError, KeyError, TypeError, ValueError) as exc:
            journal.event(now, "inbox_unavailable", {"type": type(exc).__name__})
        journal.event(now, "heartbeat", {"paper_only": False, "live_orders_allowed": False, **clocks})

        checked = journal.get(checks_key, [])
        for proposal in candidates:
            now = broker.now()
            if timestamp(now) >= close_at or executor.killed():
                break
            try:
                executor.validate_local_entry(proposal, evidence, now)
                # Deduplicate by issuer and effective date, including duplicate
                # publisher records with distinct ids. Persist before any API call.
                issuer = integer(proposal["cik"], "CIK", minimum=1)
                key = f"{issuer}:{proposal['action_day']}"
                if key in checked:
                    continue
                if len(checked) >= MAX_BROKER_CHECKS:
                    raise SafetyError("shadow broker check budget exhausted")
            except (AttributeError, KeyError, TypeError, ValueError) as exc:
                executor.note_blocked(now, proposal, exc)
                continue
            journal.set(checks_key, [*checked, key])
            try:
                await asyncio.wait_for(
                    _check_broker(executor, proposal, connection_key),
                    timeout=BROKER_CHECK_TIMEOUT_SECONDS,
                )
            except (SafetyError, KeyError, TypeError, ValueError) as exc:
                executor.note_blocked(now, proposal, exc)
            except OSError as exc:
                executor.halt(now, "shadow_broker_unavailable:" + type(exc).__name__)
                return
            finally:
                if broker.ib is not None and broker.ib.isConnected():
                    broker.retain_quotes(set())
            # Leave time for the next heartbeat and re-read local evidence
            # before spending another broker check.
            break
        if once:
            break
        await asyncio.sleep(min(5, max(0, (close_at - timestamp(broker.now())).total_seconds())))
