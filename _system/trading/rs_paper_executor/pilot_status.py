"""Export a compact, masked pilot report from NY4 files, without a broker session."""

from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sqlite3

from _system.trading.rs_evidence.identity import duplicate_records

from .arm import arm_mode
from .book import et_day
from .flat_receipt import matches
from .inbox import candidate_proposal, read_json, require_fresh_operations, require_local_market_evidence
from .operations_feed import read_local
from .operations_payload import OPERATIONS_FRESH_SECONDS
from .pilot_timing import entry_window, opening_research_blocker, require_opening_research
from .policy import Calendar, Policy
from .safety import LIVE_APPROVAL, endpoint_from_config, fresh, integer, number, timestamp

TERMINAL = {"filled", "cancelled", "rejected"}
REPORT_LIMIT = 80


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
        attempt_key = "live_pilot_checked:" + day
        metadata = dict(conn.execute("SELECT key,value FROM meta WHERE key IN ('entry_halt', ?)", (attempt_key,)))
        watched = {
            "proposal_blocked": "Proposal blocked", "entry_halt": "Entries halted",
            "paper_order_submitted": "Order submitted", "order_cancel_requested": "Cancellation requested",
            "submission_uncertain": "Submission unconfirmed", "cover_trigger": "Cover triggered",
            "live_ticket_flat": "Broker position confirmed flat",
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
    return {"journal_present": True, "orders": orders, "events": events, "fills": fills,
            "shares_short": positions, "broker_confirmed_flat": confirmed and positions == 0
            and all(o["state"] in TERMINAL for o in orders),
            "halted": bool(json.loads(metadata.get("entry_halt", "null"))),
            "attempt": attempt}


def candidate_status(row, operations, evidence, policy, calendar, now, *, duplicate=False, feed_fresh=True, attempt=None):
    at = timestamp(now)
    financials = row.get("financials") or {}
    item = {
        "ticker": row.get("ticker"), "company": str(row.get("company") or "")[:100],
        "published_at": row.get("published_at"), "first_seen_at": row.get("first_seen_at"),
        "first_analysis_at": row.get("first_analysis_at") or row.get("analyzed_at"), "analyzed_at": row.get("analyzed_at"),
        "effective_date": row.get("effective_date"), "score": financials.get("score"), "result": row.get("result"),
    }
    ticket_id = row.get("id")
    if isinstance(ticket_id, str) and re.fullmatch(r"(?:sec:\d{10}-\d{2}-\d{6}|news:[a-f0-9]{64})", ticket_id):
        item["ticket_id"] = ticket_id
    try:
        window = entry_window(row, calendar, policy)
    except ValueError as exc:
        return {**item, "outcome": "blocked", "reason": str(exc)}
    item.update(window=window.kind, opens_at=window.opens_at.isoformat(), entry_deadline=window.deadline.isoformat())
    if duplicate:
        return {**item, "outcome": "blocked", "reason": "An earlier detection owns the entry window"}
    if attempt and attempt.get("id") == row.get("id"):
        if attempt.get("block_reason"):
            return {**item, "outcome": "blocked", "reason": attempt["block_reason"], "qualified_at": attempt.get("at")}
        mode = "automatic" if attempt.get("launch_mode") == "automatic" else "supervised"
        return {**item, "outcome": "qualified", "reason": f"Reached the {mode} ticket checks", "qualified_at": attempt.get("at")}

    opening_blocker = opening_research_blocker(row, window, now) if window.kind == "premarket" else None
    reason = opening_blocker
    if not reason and (financials.get("status") == "financial_source_conflict"
                       or (row.get("checks") or {}).get("fundamentals", {}).get("reason") == "financial_source_conflict"):
        reason = "Filed financial sources conflict"
    if not reason and financials.get("score") is None:
        reason = "Financial score unavailable"
    if window.expired(now):
        return {**item, "outcome": "expired", "reason": reason or "Entry deadline passed"}

    if not reason:
        try:
            if not feed_fresh:
                raise ValueError("Verified Box R publication is stale or missing")
            proposal = candidate_proposal(row, evidence, operations["generated_at"], now)
            if not proposal["identity_verified"] or proposal["instrument_type"] != "CS" or proposal["currency"] != "USD":
                raise ValueError("Verified USD common-share contract required")
            integer(proposal["ordinal_min"], "prior split ordinal", minimum=2)
            integer(proposal["signal_count"], "supported factors", minimum=3)
            if number(proposal["score"], "financial score", minimum=0) > 100:
                raise ValueError("Financial score exceeds 100")
            if window.kind == "premarket":
                require_opening_research(row, proposal, window, now)
            if at >= window.opens_at:
                require_local_market_evidence(proposal, evidence, now, policy)
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            reason = str(exc)[:140]

    alert_due = window.opens_at if window.kind == "premarket" and at < window.opens_at else window.deadline
    checks = row.get("checks") or {}
    score = financials.get("score")
    review_due = (
        row.get("ticker") and row.get("status") == "scheduled" and not row.get("implementation_conditions")
        and (row.get("effective_date") or "") > et_day(now)
        and row.get("result") == "passes_screen" and type(score) in (int, float) and 60 <= score <= 100
        and all(checks.get(key, {}).get("state") == "pass" for key in ("announcement", "repeat", "fundamentals"))
        and not row.get("metadata_error") and not opening_blocker
        and at <= alert_due <= at + timedelta(minutes=5)
    )
    item["review_due_at"] = alert_due.isoformat() if review_due else None
    if reason:
        return {**item, "outcome": "blocked", "reason": reason}
    if at < window.opens_at:
        return {**item, "outcome": "waiting", "reason": "Awaiting the scheduled entry window"}
    return {**item, "outcome": "ready", "reason": "Local checks passed. Supervised borrow and margin checks are pending."}


def source_lag(operations, now):
    sources = [(row.get("id"), row, 120) for row in operations.get("sources") or []
               if row.get("kind") == "news" or row.get("id") in ("sec-8-K", "sec-6-K")]
    discovery = operations.get("split_discovery") or {}
    sources.extend((name, row or {}, 180) for name, row in (discovery.get("exchange") or {}).items())
    sources.extend((row.get("ticker") + " newsroom", row, 240) for row in discovery.get("newsrooms") or [] if row.get("ticker"))
    lag = []
    for name, row, budget in sources:
        if not name:
            continue
        if row.get("status") in ("degraded", "error", "unavailable", "backoff"):
            reason = "Latest source check failed"
        elif not current(row.get("last_success"), now, budget):
            reason = "Source check overdue"
        elif row.get("coverage_gap"):
            reason = "Source reachable; earlier announcement coverage is incomplete"
        else:
            continue
        lag.append({"source": name, "last_success": row.get("last_success"), "reason": reason})
    return lag


def snapshot(config_path, operations_file, evidence_path, state_path, now):
    config = read_json(config_path)
    endpoint = endpoint_from_config(config["endpoint"])
    policy = Policy(**config["policy"]).validate()
    arm_file = Path(config["live"]["arm_file"])
    mode, arm_reason = arm_mode(arm_file, endpoint, policy, now)
    approved_host = LIVE_APPROVAL.exists()
    try:
        operations, meta = read_local(operations_file)
    except (OSError, ValueError):
        operations, meta = {}, {}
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
    day = et_day(now)
    ticket = read_ticket(Path(state_path), day)
    attempt = ticket.pop("attempt", None)
    calendar = Calendar()
    session = calendar.for_day(day)
    rows = operations.get("candidates") or []
    duplicates = duplicate_records(rows)
    daily = []
    for row in rows:
        try:
            if et_day(row.get("first_seen_at")) == day and timestamp(row.get("first_seen_at")) <= timestamp(now):
                daily.append(row)
        except ValueError:
            continue
    candidates = [candidate_status(row, operations, evidence, policy, calendar, now,
                  duplicate=row.get("id") in duplicates, feed_fresh=feed_fresh, attempt=attempt) for row in daily]
    candidates.sort(key=lambda row: timestamp(row["first_seen_at"]), reverse=True)
    lag = source_lag(operations, now)
    identity_checks = (evidence.get("producers", {}).get("identities") or {}).get("watchlist") or []
    watch = {row.get("ticker"): row for row in identity_checks}
    review = [{**row, "identity_ready": watch.get(row.get("ticker"), {}).get("identity_ready")}
              for row in (operations.get("watchlist") or [])]
    reconciliation = [
        {**row, "unmatched": (row.get("unmatched") or [])[:20], "unmatched_count": len(row.get("unmatched") or [])}
        for row in (operations.get("split_discovery") or {}).get("reconciliation") or []
    ]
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
    return {
        "schema": "rs_pilot_status.v1",
        "observed_at": now, "session_day": day, "account": endpoint.account[0] + "***" + endpoint.account[-4:],
        "client_id": endpoint.client_id, "target_notional": policy.target_notional,
        "max_names": policy.max_names, "armed": bool(mode and approved_host), "host_approved": approved_host,
        "launch_mode": mode if approved_host else None,
        "arm_reason": arm_reason, "policy_hash": policy.digest,
        "entry_window_seconds": policy.entry_window_seconds,
        "premarket_entry_window_seconds": policy.opening_window_seconds,
        "entry_cutoff_et": policy.entry_cutoff_et,
        "feed": {"fresh": feed_fresh, "receipt_verified": bool(receipt),
                 "max_age_seconds": OPERATIONS_FRESH_SECONDS,
                 "generated_at": operations.get("generated_at"), "state_at": operations.get("state_at"),
                 "upload_completed_at": receipt.get("upload_completed_at"), "received_at": meta.get("received_at"),
                 "catalog_count": len(rows), "recent_count": sum(c["outcome"] in {"ready", "waiting"} for c in candidates)},
        "evidence": {"approved_current": identities, "borrow_current": borrow,
                     "halt_clear_current": clear_halts, "ssr_clear_current": clear_ssr},
        "claims_directory_present": claims_ready, "watchdog_unit_present": watchdog_installed,
        "watchdog_state": watchdog.get("state") if watch_current else "no_current_report",
        "watchdog_issue": ("flat_confirmation_missing" if watch_current
                           and watchdog.get("issue") == "flat_confirmation_missing" else None),
        "watchdog_checked_at": watchdog.get("checked_at"),
        "broker_recovery_enabled": watch_current and watchdog.get("broker_recovery_enabled") is True,
        "candidates": candidates[:REPORT_LIMIT], "candidates_omitted": max(0, len(candidates)-REPORT_LIMIT),
        "sources_behind": lag, "watchlist": review, "reconciliation": reconciliation,
        "post_close_review": bool(session and timedelta(minutes=5) <= timestamp(now)-timestamp(session["close"]) < timedelta(minutes=13)),
        "ticket": ticket,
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
