"""Export a compact, masked pilot report from NY4 files, without a broker session."""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re

from _system.trading.rs_evidence.identity import duplicate_records
from _system.trading.rs_evidence.sources import shorthalts_url

from .arm import arm_mode
from .split_open import passes_split_screen
from .book import et_day
from .inbox import (candidate_proposal, read_json, require_entry_eligibility,
                    require_fresh_operations, require_local_market_evidence)
from .operations_feed import read_local
from .operations_payload import OPERATIONS_FRESH_SECONDS
from .pilot_journal import empty_ticket, read_ticket
from .pilot_timing import entry_window, entry_research_blocker, require_entry_research
from .policy import Calendar, Policy
from .pilot import require_pilot_screen
from .safety import LIVE_APPROVAL, endpoint_from_config, fresh, integer, number, timestamp

WATCHDOG_STATUS = Path("/var/lib/rs-live/watchdog.json")
WATCHDOG_MAX_AGE = 40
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


def delivery_clocks(directory, day, daily, now):
    """First recorded local commits for matching immutable decisions, advisory only."""
    found = {}
    rows = {row.get("id"): row for row in daily}
    if not rows:
        return found
    try:
        with (directory / "events" / (day + ".jsonl")).open(encoding="utf-8") as events:
            for line in events:
                try:
                    entry = json.loads(line)
                    at = entry.get("local_committed_at")
                    if not entry.get("publication_id") or not at or timestamp(at) > timestamp(now):
                        continue
                    for key, clocks in (entry.get("decision_clocks") or {}).items():
                        if key not in rows or not isinstance(clocks, list) or len(clocks) != 3:
                            continue
                        row = rows[key]
                        if clocks[0] != row.get("first_analysis_at"):
                            continue
                        for clock, name in zip(clocks, ("first_analysis_at", "first_scored_at", "first_pass_at")):
                            if clock and clock == row.get(name) and timestamp(clock) <= timestamp(at):
                                found.setdefault(key, {}).setdefault(name, at)
                except (ValueError, TypeError, AttributeError):
                    continue
    except OSError:
        pass
    return found


def _market_components(proof, now, seconds):
    """Report independent evidence without granting composite entry clearance."""
    verified = proof.get("complete") is True and proof.get("source_verified") is True
    if verified and current(proof.get("at"), now, seconds):
        def label(value):
            return "pass" if value is False else "restricted" if value is True else "unknown"
        return label(proof.get("halted")), label(proof.get("ssr"))

    halt = ssr = "stale" if verified else "unverified"
    if proof.get("producer") != "rs_eligibility_producer.v1":
        return halt, ssr
    sources = proof.get("deciding_sources") or {}
    if proof.get("halt_complete") is True and sources.get("halted"):
        if not current(proof.get("halt_at"), now, seconds):
            halt = "stale"
        elif proof.get("halted") is False:
            halt = "pass"
        elif proof.get("halted") is True:
            halt = "restricted"
    # A dated listing is restriction-only. Never infer SSR clearance from an
    # absent symbol, a producer heartbeat, or a previous session's listing.
    if (proof.get("ssr") is True and "same_session_restriction" in sources.get("ssr", [])
            and current(proof.get("observed_at"), now, seconds)):
        ssr = "restricted"
    if proof.get("ssr") is True and "nasdaq_rule201_file" in sources.get("ssr", []):
        today = shorthalts_url(et_day(now))
        for row in proof.get("components", []):
            if (row.get("kind") == "ssr_listing" and row.get("source_url") == today
                    and re.fullmatch("[a-f0-9]{64}", row.get("source_sha256") or "")):
                ssr = "restricted"
                break
    return halt, ssr


def market_checks(conid, evidence, policy, now, ticker=None):
    """Explain the same ordered local gates. No approval or external reads."""
    proof = evidence.get("eligibility", {}).get(str(conid)) or {}
    result = {"borrow_check": "not_run"}
    if proof.get("conid") != conid:
        return dict(result, halt_check="missing", ssr_check="missing")
    result["halt_check"], result["ssr_check"] = _market_components(proof, now, policy.evidence_age_seconds)
    if policy.price_unknown_ssr:
        try:
            route = require_entry_eligibility(proof, now, conid, ticker, policy)
        except (ValueError, TypeError):
            if result["ssr_check"] == "pass":
                result["ssr_check"] = "unverified"
            return result
        if route == "above_bid":
            result["ssr_check"] = "unknown_above_bid_only"
        elif route == "restricted_above_bid":
            result["ssr_check"] = "restricted_above_bid_only"
    elif result["halt_check"] != "pass" or result["ssr_check"] != "pass":
        return result
    borrow = evidence.get("borrow", {}).get(str(conid)) or {}
    if borrow.get("conid") != conid:
        return dict(result, borrow_check="missing")
    if not current(borrow.get("at"), now, policy.borrow_age_seconds):
        return dict(result, borrow_check="stale")
    try:
        integer(borrow.get("available_shares"), "borrow quantity", minimum=1)
        apr = number(borrow.get("apr"), "borrow APR", minimum=0)
    except ValueError:
        return dict(result, borrow_check="invalid_quantity_or_rate")
    return dict(result, borrow_check="rate_exceeds_limit" if apr > policy.max_borrow_apr else "pass")


def late_stage(row, window):
    # Opening research must be complete before the open even on a late recovery.
    for field, stage in (("first_seen_at", "publication_to_receipt"), ("first_analysis_at", "receipt_to_analysis"),
                         ("first_scored_at", "financial_verification"), ("first_pass_at", "research_checks"),
                         ("pilot_pass_received_at", "analysis_to_pilot")):
        if not row.get(field):
            continue
        try:
            if window.kind == "premarket" and field != "pilot_pass_received_at":
                late = timestamp(row[field]) >= window.opens_at
            else:
                late = window.expired(row[field])
        except ValueError:
            continue
        if late:
            return stage
    return None


def candidate_status(row, operations, evidence, policy, calendar, now, *, duplicate=False, feed_fresh=True, attempt=None, journal_available=True):
    at = timestamp(now)
    financials = row.get("financials") or {}
    item = {
        "ticker": row.get("ticker"), "company": str(row.get("company") or "")[:100],
        "published_at": row.get("published_at"), "first_seen_at": row.get("first_seen_at"),
        "first_analysis_at": row.get("first_analysis_at") or row.get("analyzed_at"), "analyzed_at": row.get("analyzed_at"),
        "effective_date": row.get("effective_date"), "score": financials.get("score"), "result": row.get("result"),
    }
    screen_ok = passes_split_screen(row) if policy.split_five else item["result"] == "passes_screen"
    if policy.score_sizing and screen_ok:
        try:
            require_pilot_screen(row, financials, policy)
            limits = policy.entry_limits(item["score"])
            item.update(score_multiplier=limits["multiplier"], target_ceiling=limits["target"])
        except (TypeError, AttributeError, ValueError):
            pass
    for name in ("pilot_received_at", "pilot_pass_received_at", "first_pass_at", "first_scored_at"):
        if row.get(name):
            item[name] = row[name]
    ticket_id = row.get("id")
    if isinstance(ticket_id, str) and re.fullmatch(r"(?:sec:\d{10}-\d{2}-\d{6}|news:[a-f0-9]{64})", ticket_id):
        item["ticket_id"] = ticket_id
    checks = row.get("checks") or {}
    if duplicate or row.get("duplicate_of"):
        return {**item, "outcome": "audit_only", "reason": "Duplicate. An earlier detection owns the entry window"}
    if (row.get("status") != "scheduled" or row.get("implementation_conditions")
            or checks.get("announcement", {}).get("state") != "pass"):
        reason = checks.get("announcement", {}).get("reason") or row.get("status") or "Unverified announcement"
        return {**item, "outcome": "audit_only", "reason": str(reason)[:140]}
    try:
        window = entry_window(row, calendar, policy)
    except ValueError as exc:
        return {**item, "outcome": "blocked", "reason": str(exc)}
    item.update(window=window.kind, opens_at=window.opens_at.isoformat(), entry_deadline=window.deadline.isoformat())
    item["late_stage"] = late_stage(row, window)
    if attempt and attempt.get("id") == row.get("id"):
        if attempt.get("block_reason"):
            return {**item, "outcome": "blocked", "reason": attempt["block_reason"], "qualified_at": attempt.get("at")}
        mode = "automatic" if attempt.get("launch_mode") == "automatic" else "supervised"
        return {**item, "outcome": "qualified", "reason": f"Reached the {mode} ticket checks", "qualified_at": attempt.get("at")}

    opening_blocker = entry_research_blocker(row, window, now) if window.kind != "regular" else None
    reason = opening_blocker
    if not reason and (financials.get("status") == "financial_source_conflict"
                       or (row.get("checks") or {}).get("fundamentals", {}).get("reason") == "financial_source_conflict"):
        reason = "Filed financial sources conflict"
    if not reason and financials.get("score") is None:
        reason = "Financial score unavailable"
    if window.expired(now):
        return {**item, "outcome": "expired", "reason": reason or "Entry deadline passed"}

    item.update(identity_check="not_run", halt_check="not_run", ssr_check="not_run", borrow_check="not_run")
    if not reason and checks.get("repeat", {}).get("state") != "pass":
        reason = "Prior split is unverified"
    if not reason and (not screen_ok or checks.get("fundamentals", {}).get("state") != "pass"):
        reason = "Financial or timing screen did not pass"
    if not reason and policy.score_sizing and "target_ceiling" not in item:
        reason = "Missing or inconsistent scored-repeat decision"
    if not reason and not policy.score_sizing and type(item["score"]) in (int, float) and item["score"] < 60:
        reason = "Legacy ticket requires a score of at least 60"
    if not reason and not journal_available:
        reason = "Current NY4 journal status is unavailable"
    if not reason:
        try:
            if not feed_fresh:
                raise ValueError("Verified Box R publication is stale or missing")
            identity = evidence.get("identities", {}).get(row.get("ticker"))
            item["identity_check"] = "missing" if not identity else "unverified"
            if identity and identity.get("cik") == row.get("cik") and (
                not current(identity.get("at"), now, 86400)
                or (identity.get("valid_until") and timestamp(identity["valid_until"]) < at)
            ):
                item["identity_check"] = "stale"
            proposal = candidate_proposal(row, evidence, operations["generated_at"], now)
            if not proposal["identity_verified"] or proposal["instrument_type"] != "CS" or proposal["currency"] != "USD":
                raise ValueError("Verified USD common-share contract required")
            conid = integer(proposal["expected_conid"], "reviewed contract", minimum=1)
            item["identity_check"] = "pass"
            integer(proposal["ordinal_min"], "prior split ordinal", minimum=2)
            integer(proposal["signal_count"], "supported factors", minimum=3)
            if number(proposal["score"], "financial score", minimum=0) > 100:
                raise ValueError("Financial score exceeds 100")
            require_entry_research(row, proposal, window, now)
            if at >= window.opens_at:
                item.update(market_checks(conid, evidence, policy, now, proposal["ticker"]))
                require_local_market_evidence(proposal, evidence, now, policy)
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            reason = str(exc)[:140]
            if item["ssr_check"] == "restricted" and item["halt_check"] != "restricted":
                reason = "A short-sale price test restriction is listed for this session"

    alert_due = window.opens_at if window.kind != "regular" and at < window.opens_at else window.deadline
    score = financials.get("score")
    review_due = (
        row.get("ticker") and row.get("status") == "scheduled" and not row.get("implementation_conditions")
        and (row.get("effective_date") or "") > et_day(now)
        and screen_ok and type(score) in (int, float) and 0 <= score <= 100
        and ("target_ceiling" in item if policy.score_sizing else score >= 60)
        and all(checks.get(key, {}).get("state") == "pass" for key in ("announcement", "repeat", "fundamentals"))
        and not row.get("metadata_error") and not opening_blocker
        and at <= alert_due <= at + timedelta(minutes=5)
    )
    item["review_due_at"] = alert_due.isoformat() if review_due else None
    if reason:
        return {**item, "outcome": "blocked", "reason": reason}
    if at < window.opens_at:
        return {**item, "outcome": "waiting", "reason": "Awaiting the scheduled entry window"}
    if policy.tick_pricing and item["ssr_check"] in ("restricted_above_bid_only", "unknown_above_bid_only"):
        state = "restricted" if item["ssr_check"] == "restricted_above_bid_only" else "unknown"
        return {**item, "outcome": "ready",
                "reason": f"SSR {state}. One valid tick above the national best bid. Broker checks pending."}
    if item["ssr_check"] == "unknown_above_bid_only":
        return {**item, "outcome": "ready", "reason": "SSR unknown. Bid plus $0.01 only. Broker checks pending."}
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
        kind = "source_health"
        coverage_gap = bool(row.get("coverage_gap"))
        if row.get("status") in ("degraded", "error", "unavailable", "backoff"):
            reason = "Latest source check failed"
            if row.get("error") in ("Source request timed out", "Feed archive timed out", "Empty or unreadable priority feed"):
                reason += " (" + row["error"] + ")"
        elif not current(row.get("last_success"), now, budget):
            reason = "Source check overdue"
        elif coverage_gap:
            kind = "archive_coverage"
            reason = "Source reachable; earlier announcement coverage is incomplete"
        else:
            continue
        lag.append({"source": name, "last_success": row.get("last_success"), "reason": reason,
                    "kind": kind, "coverage_gap": coverage_gap})
    analysis = next((row for row in operations.get("dependencies") or []
                     if row.get("id") == "document_analysis"), {})
    if type(analysis.get("delayed_jobs")) is int and analysis["delayed_jobs"] > 0:
        lag.append({"source": "announcement analysis", "last_success": None,
                    "reason": "Entry-related filing or split history analysis is delayed",
                    "kind": "source_health", "coverage_gap": False})
    return lag


def snapshot(config_path, operations_file, evidence_path, state_path, now, *, use_watchdog_ticket=False):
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
    clear_halts = sum(_market_components(row, now, policy.evidence_age_seconds)[0] == "pass" for row in proofs)
    clear_ssr = sum(row.get("ssr") is False for row in valid_proofs)
    receipt = meta.get("publish_receipt") or {}
    try:
        require_fresh_operations(operations, now)
        feed_fresh = bool(receipt)
    except ValueError:
        feed_fresh = False
    day = et_day(now)
    try:
        watchdog = load_if_present(WATCHDOG_STATUS)
    except (OSError, ValueError):
        watchdog = {}
    if not isinstance(watchdog, dict):
        watchdog = {}
    watch_current = (
        watchdog.get("schema") == "rs_watchdog_status.v1"
        and current(watchdog.get("checked_at"), now, WATCHDOG_MAX_AGE)
    )
    if use_watchdog_ticket:
        # The reporter filesystem is read-only. The local watchdog reads the
        # journal under the permissions SQLite needs for its WAL sidecars.
        view = watchdog.get("ticket") if watch_current and et_day(watchdog["checked_at"]) == day else None
        ticket = (dict(view) if isinstance(view, dict)
                  and view.get("journal_status") in {"current", "missing", "unavailable"}
                  else empty_ticket(watchdog.get("journal_present"), "unavailable"))
    else:
        ticket = read_ticket(Path(state_path), day)
    attempt = ticket.pop("attempt", None)
    journal_available = ticket["journal_status"] != "unavailable"
    calendar = Calendar()
    session = calendar.for_day(day)
    rows = operations.get("candidates") or []
    duplicates = duplicate_records(rows)
    daily = []
    for row in rows:
        try:
            seen = row.get("first_seen_at")
            if timestamp(seen) > timestamp(now):
                continue
            if policy.split_five:
                if row.get("trading_date") == day:
                    daily.append(row)
            elif et_day(seen) == day:
                daily.append(row)
            elif policy.allow_overnight_entries:
                window = entry_window(row, calendar, policy)
                if window.kind == "next_session" and et_day(window.opens_at) == day:
                    daily.append(row)
        except ValueError:
            continue
    deliveries = delivery_clocks(Path(operations_file).parent, day, daily, now)
    daily = [dict(row, pilot_received_at=deliveries.get(row.get("id"), {}).get("first_analysis_at"),
                  pilot_pass_received_at=deliveries.get(row.get("id"), {}).get("first_pass_at")) for row in daily]
    candidates = [candidate_status(row, operations, evidence, policy, calendar, now,
                  duplicate=row.get("id") in duplicates, feed_fresh=feed_fresh, attempt=attempt,
                  journal_available=journal_available) for row in daily]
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
    return {
        "schema": "rs_pilot_status.v1",
        "observed_at": now, "session_day": day, "account": endpoint.account[0] + "***" + endpoint.account[-4:],
        "client_id": endpoint.client_id, "target_notional": policy.target_notional,
        "sizing_mode": "score_bands" if policy.score_sizing else "fixed",
        "max_names": policy.max_names, "armed": bool(mode and approved_host), "host_approved": approved_host,
        "launch_mode": mode if approved_host else None,
        "arm_reason": arm_reason, "policy_hash": policy.digest,
        "entry_method": "split_open" if policy.split_five else "announcement",
        "hold_sessions": 5 if policy.split_five else 1,
        "unknown_ssr_limit": policy.unknown_ssr_limit,
        "planned_cover_at": watchdog.get("planned_cover_at") if watch_current else None,
        "entry_window_seconds": policy.entry_window_seconds,
        "premarket_entry_window_seconds": policy.opening_window_seconds,
        "allow_overnight_entries": policy.allow_overnight_entries,
        "entry_cutoff_et": policy.entry_cutoff_et,
        "feed": {"fresh": feed_fresh, "receipt_verified": bool(receipt),
                 "max_age_seconds": OPERATIONS_FRESH_SECONDS,
                 "generated_at": operations.get("generated_at"), "state_at": operations.get("state_at"),
                 "upload_completed_at": receipt.get("upload_completed_at"), "received_at": meta.get("received_at"),
                 "catalog_count": len(rows), "recent_count": sum(c["outcome"] in {"ready", "waiting"} for c in candidates)},
        "evidence": {"approved_current": identities, "borrow_current": borrow,
                     "halt_clear_current": clear_halts, "ssr_clear_current": clear_ssr},
        "claims_directory_present": claims_ready, "watchdog_unit_present": watchdog_installed,
        "watchdog_current": watch_current,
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
