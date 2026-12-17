"""Join saved reverse-split research and owned broker records. All inputs are local and read-only."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
from zoneinfo import ZoneInfo

from _system.trading.rs_evidence.identity import earliest_action_day, synthetic_control

from .book import et_day
from .execution_quality import execution_quality
from .operations_feed import KEY as OPERATIONS_KEY
from .safety import LIVE_PREFIX, PREFIX, LiveEndpoint, PaperEndpoint, timestamp

RESEARCH_DIRECTORY = Path(__file__).resolve().parents[3] / "dashboard/data/reverse_split_strategy"
DEFAULT_STUDY = "split_day_h5_single_base"
STUDY_CASES = {
    DEFAULT_STUDY: "One name · score tiers",
    "split_day_h5_single_stress": "One name · stressed costs",
    "split_day_h5_range_base": "One name · 20% daily high stop estimate",
    "split_day_h5_score_base": "Three names · score tiers",
    "split_day_h5_fixed_base": "Three names · fixed limits",
}
OBSERVED_EVENTS = {"proposal_blocked", "shadow_entry", "shadow_entry_conditional"}
TICKET_EVENTS = {"order_cancel_requested", "paper_order_submitted", "submission_uncertain",
                 "cover_trigger", "live_ticket_flat"}
TERMINAL = {"cancelled", "rejected", "filled"}


def fields(row, keys):
    return {key: row.get(key) for key in keys}


def read_json(path):
    return json.loads(Path(path).read_bytes().decode("utf-8-sig"))


def frozen_study(directory):
    """Use the historical export's existing manifest, never a similarly named live policy."""
    manifest = read_json(directory / "manifest.json")
    binding = manifest["summary"]
    data = (directory / "summary.json").read_bytes()
    if (manifest["schema"] != "reverse_split_strategy.manifest.v1" or binding["file"] != "summary.json"
            or binding["bytes"] != len(data) or hashlib.sha256(data).hexdigest() != binding["sha256"]):
        raise ValueError("historical study summary does not match its manifest")
    summary = json.loads(data)
    if summary["dataset_version"] != manifest["dataset_version"] or summary["research_only"] is not True:
        raise ValueError("historical research version or authority mismatch")
    if (summary.get("default_id") != DEFAULT_STUDY or summary["rules"].get("minimum_distress_score") != 0
            or summary["rules"].get("minimum_ordinal") != 2 or summary.get("authority") != "none"
            or summary["rules"].get("default_maximum_names") != 1
            or summary["rules"].get("default_maximum_notional") != 10000
            or summary["rules"].get("stop") is not None):
        raise ValueError("unexpected repeat-split policy")
    cases = {row["id"]: row for row in summary["models"]}
    comparison = []
    for name in STUDY_CASES:
        case = cases[name]
        if (case["h"] != 5 or case["timing"] != "split_day"
                or name != f"split_day_h5_{case['mode']}_{case['cost']}"):
            raise ValueError("unexpected five-session reference policy")
        comparison.append({"id": name, **fields(case["summary"], (
            "entered", "issuers", "closed", "overdue_positions", "net_pnl", "borrow_cost", "commissions_and_fees",
            "peak_margin", "max_drawdown_dollars", "open_positions", "open_liability", "price_asof",
        ))})
    return {"basis": "historical_modeled_five_sessions", "policy": summary["strategy_id"],
            "summary_sha256": binding["sha256"], "rules": summary["rules"], "cases": comparison}


def catalog_record(row, observed_at):
    record = fields(row, ("id", "cik", "ticker", "status", "result", "published_at", "publication_clock",
                          "first_seen_at", "first_analysis_at", "first_scored_at", "first_scored_decision_id",
                          "ordinal_min", "effective_date", "legal_effective_date", "trading_date",
                          "ratio", "implementation_conditions", "analyzed_at", "entry_deadline", "metadata_error"))
    record.update(observed_at=observed_at, action_day=earliest_action_day(row),
                  synthetic_control=synthetic_control(row), primary_sources=[
                      fields(source, ("url", "sha256")) for source in row.get("source_urls", [])
                  ], checks={key: fields(check, ("state", "reason")) for key, check in row.get("checks", {}).items()
                             if isinstance(check, dict)},
                  financials=fields(row.get("financials") or {}, ("score", "signal_count", "period", "evidence_revision",
                                                                  "source_profile_version", "source_sha256")))
    return record


def add_catalog(records, research, document):
    data = document.get(OPERATIONS_KEY, document)
    if (data.get("schema") != "reverse_split_operational_evidence.v1"
            or data.get("details_complete") is not True or not isinstance(data.get("candidates"), list)
            or data.get("candidate_count") != len(data["candidates"])):
        raise ValueError("a complete saved Box R operations candidate list is required")
    observed_at = data["generated_at"]
    timestamp(observed_at)
    for row in data["candidates"]:
        event_id = row["id"]
        if not isinstance(event_id, str) or not event_id or event_id in records:
            raise ValueError("missing or duplicate publisher record ID in operations snapshot")
        records[event_id] = catalog_record(row, observed_at)
        for track in row.get("cohort_outcomes", []):
            research[event_id].append({
                "basis": "quote_simulation", "at": observed_at,
                **fields(track, ("policy_id", "lane", "state", "reason", "entry_shares", "remaining_shares")),
                "modeled_costs": fields(track.get("pnl") or {}, ("estimated_net_pnl", "missing_borrow_days", "cost_gaps")),
            })
    return {"observed_at": observed_at, "publisher_records": len(records), "pipeline_version": data.get("pipeline_version")}


def add_observation(records, research, data):
    if (data.get("schema") != "rs_research_simulation_observation.v1" or data.get("research_only") is not True
            or data.get("checkpoint_and_revision_verified") is not True):
        raise ValueError("a verified research-only prospective observation is required")
    start, end = timestamp(data["start"]), timestamp(data["end"])
    if timestamp(data["checkpoint_state_at"]) < end:
        raise ValueError("the prospective checkpoint predates the end of the observation window")
    received, scored = set(), 0
    for event in data["events"]:
        event_id = event["event_id"]
        if (not event_id or event_id in received
                or not start <= timestamp(event["first_received_at"]) < end):
            raise ValueError("missing, duplicate or out-of-window prospective receipt")
        received.add(event_id)
        score_at = event.get("first_score_at")
        if score_at is not None:
            if not timestamp(event["first_received_at"]) <= timestamp(score_at) < end:
                raise ValueError("first score falls outside the candidate's observation window")
            scored += 1
        supplemental = {
            "published_at": event.get("source_published_at"), "publication_clock": event.get("publication_clock"),
            "first_seen_at": event.get("first_received_at"), "first_analysis_at": event.get("first_analysis_at"),
            "first_scored_at": event.get("first_score_at"), "ticker": event.get("ticker"), "cik": event.get("cik"),
        }
        record = records.setdefault(event_id, {"id": event_id, "origin": "prospective_observation"})
        if record.get("origin") == "research_history":
            record["origin"] = "prospective_observation"
        check_issuer(record, event)
        # A later checkpoint is a dated observation. Do not replace a catalog's
        # source clocks or treat a later score as information held at receipt.
        record.setdefault("prospective_observations", []).append({
            **supplemental, "checkpoint_at": data["checkpoint_state_at"],
            "first_simulator_decision_at": event.get("first_simulator_decision_at"),
            "catalog_result_at_checkpoint": event.get("catalog_state_at_checkpoint"),
        })
        if record.get("origin") == "prospective_observation":
            for key, value in supplemental.items():
                if record.get(key) is None:
                    record[key] = value
    if (len(received) != data.get("events_first_received_in_window")
            or scored != data.get("events_with_first_score_in_window")):
        raise ValueError("prospective receipt or score count does not match the observed events")
    for key, basis in (("latest_logged_status_by_track_in_window", "research_status"),
                       ("counterfactual_records", "simulated_execution")):
        for row in data.get(key, []):
            event_id = row["event_id"]
            if not event_id or not start <= timestamp(row["recorded_at"]) < end:
                raise ValueError("missing or out-of-window prospective research record")
            # A carried position is visible even if its original notice was not in today's file.
            record = records.setdefault(event_id, {"id": event_id, "ticker": row.get("ticker"), "origin": "research_history"})
            check_issuer(record, row)
            research[event_id].append({"basis": basis, **fields(row, (
                "ticker", "policy_id", "lane", "kind", "recorded_at", "state", "reason", "shares",
                "price", "quote_at", "quote_received_at",
            ))})
    return {**fields(data, ("start", "end", "checkpoint_state_at", "checkpoint_and_revision_verified",
                            "runtime_commit_at_checkpoint", "checkpoint_sha256",
                            "events_first_received_in_window", "events_with_first_score_in_window")),
            "simulated_execution_counts": dict(Counter(row["kind"] for row in data.get("counterfactual_records", ())))}


def valid_issuer(value):
    value = str(value or "").strip()
    return str(int(value)) if re.fullmatch(r"[0-9]{1,10}", value) and int(value) else None


def check_issuer(record, incoming):
    existing, other = valid_issuer(record.get("cik")), valid_issuer(incoming.get("cik"))
    if existing and other and existing != other:
        raise ValueError("conflicting issuer identities for the same publisher ID")


def broker_record_key(records, publisher_id, evidence):
    """Keep a changed notice and its original broker decision independently auditable."""
    record = records.setdefault(publisher_id, {"id": publisher_id, "origin": "journal"})
    check_issuer(record, evidence)
    differences = []
    for key in ("ticker", "action_day", "published_at", "first_seen_at"):
        earlier, later = record.get(key), evidence.get(key)
        if earlier is None or later is None:
            continue
        if key in ("published_at", "first_seen_at"):
            earlier, later = timestamp(earlier), timestamp(later)
        if earlier != later:
            differences.append(key)
    source = evidence.get("source_sha256")
    known_sources = {s["sha256"] for s in record.get("primary_sources", ()) if s.get("sha256")}
    if source and known_sources and source not in known_sources:
        differences.append("source_sha256")
    key = publisher_id
    if differences:
        original = {k: evidence.get(k) for k in ("cik", "ticker", "action_day", "published_at", "first_seen_at", "source_sha256")}
        suffix = hashlib.sha256(json.dumps(original, sort_keys=True).encode()).hexdigest()[:16]
        key = f"journal-version:{publisher_id}:{suffix}"
        record = records.setdefault(key, {"id": key, "publisher_id": publisher_id, "origin": "journal_revision",
                                         "binding_conflict_fields": differences})
    for field in ("cik", "ticker", "action_day", "status", "published_at", "first_seen_at"):
        if record.get(field) is None and evidence.get(field) is not None:
            record[field] = evidence[field]
    if source and record.get("origin") in ("journal", "journal_revision"):
        record["primary_sources"] = [{"sha256": source, "url": None}]
    if synthetic_control(evidence):
        record["synthetic_control"] = True
    return key


def action_keys(records):
    """Use a stable publisher ID. Tickers and unknown dates never join unrelated records."""
    def first_seen(record):
        value = record.get("first_seen_at")
        return (False, timestamp(value).isoformat(), record["id"]) if value else (True, "", record["id"])

    first_by_day = {}
    keys = {}
    for row in sorted(records.values(), key=first_seen):
        event_id = row["id"]
        if synthetic_control(row):
            keys[event_id] = "control:" + event_id
            continue
        issuer, day = valid_issuer(row.get("cik")), row.get("action_day")
        identifier = event_id
        if issuer and day and row.get("status") == "scheduled" and not row.get("binding_conflict_fields"):
            identifier = first_by_day.setdefault((issuer, day), event_id)
        keys[event_id] = "record:" + identifier
    return keys


def entry_checks(signal):
    evidence = signal.get("entry_evidence") or {}
    return {key: fields(evidence.get(key) or {}, keys) for key, keys in (
        ("borrow", ("at", "conid", "available_shares", "apr", "locate_approved")),
        ("eligibility", ("at", "conid", "halted", "ssr", "source_verified", "source")),
        ("margin", ("at", "what_if", "initial_change", "maintenance_change")),
    )}


def ticket_contract(signal, orders, position):
    conid = signal.get("conid")
    if (type(conid) is not int or conid <= 0 or signal.get("expected_conid", conid) != conid
            or any(o["conid"] != conid or o["signal_id"] != signal.get("id") for o in orders)
            or (position and (position["conid"] != conid or valid_issuer(position["issuer"]) != valid_issuer(signal.get("cik"))))):
        raise ValueError("journal signal, orders and position disagree on the ticket identity")


def join_journal(db, records, settlement=None):
    metadata = {row["key"]: json.loads(row["value"]) for row in db.execute(
        "SELECT key, value FROM meta WHERE key IN ('endpoint','order_prefix','journal_role','policy_hash')"
    )}
    prefix = metadata.get("order_prefix")
    role = metadata.get("journal_role")
    endpoint = metadata.get("endpoint") or {}
    account = str(endpoint.get("account") or "")
    if prefix == PREFIX and re.fullmatch(r"DU[0-9]+", account) and role in (None, "paper"):
        basis = "broker_paper"
        endpoint_type = PaperEndpoint
    elif prefix == LIVE_PREFIX and re.fullmatch(r"U[0-9]+", account) and role in ("live", "shadow"):
        basis = "broker_live" if role == "live" else "broker_shadow"
        endpoint_type = LiveEndpoint
    else:
        raise ValueError("journal account, order namespace or operating role is unverified")
    endpoint_type(account=account, client_id=endpoint.get("client_id"), port=endpoint.get("port")).validate()
    policy_hash = metadata.get("policy_hash")
    if not policy_hash:
        raise ValueError("journal lacks policy identity")
    events = defaultdict(list)
    checked = {}
    for row in db.execute("SELECT key,value FROM meta WHERE key GLOB 'live_pilot_checked:*'"):
        day = row["key"].removeprefix("live_pilot_checked:")
        attempt = json.loads(row["value"])
        if et_day(attempt["at"]) == day:
            checked[day] = attempt
    quality = execution_quality(db)
    orders_by_signal = defaultdict(list)
    fills_by_ref = defaultdict(list)
    signal_for_ref = {}
    for order in quality["orders"]:
        if not order["ref"].startswith(prefix):
            raise ValueError("foreign order reference in RS journal")
        orders_by_signal[order["signal_id"]].append(order)
        signal_for_ref[order["ref"]] = order["signal_id"]
    for fill in quality["fills"]:
        fills_by_ref[fill["ref"]].append(fill)
    signals = {row["id"]: json.loads(row["payload"]) for row in db.execute("SELECT id,payload FROM signals")}
    positions = {r["signal_id"]: r for r in db.execute("SELECT signal_id,issuer,conid,shares FROM positions")}
    if basis == "broker_shadow" and (orders_by_signal or positions):
        raise ValueError("shadow journal contains orders or positions")
    if orders_by_signal.keys() - signals.keys():
        raise ValueError("owned order has no source signal in journal")
    if any(p["shares"] and event_id not in orders_by_signal for event_id, p in positions.items()):
        raise ValueError("journal contains shares with no owned order")
    ticket_keys = {event_id: broker_record_key(records, event_id, signals[event_id]) for event_id in orders_by_signal}
    for row in db.execute("SELECT at,kind,payload FROM events ORDER BY id"):
        kind = row["kind"]
        if kind not in OBSERVED_EVENTS and kind not in TICKET_EVENTS:
            continue
        info = json.loads(row["payload"])
        event_id = info.get("id") if kind in OBSERVED_EVENTS else (
            signal_for_ref.get(info.get("ref")) or info.get("signal_id"))
        if not event_id:
            continue  # Legacy unbound flat events do not identify a ticket.
        if kind in OBSERVED_EVENTS or event_id not in ticket_keys:
            event_id = broker_record_key(records, event_id, info)
        else:
            event_id = ticket_keys[event_id]
        observation = fields(info, (
            "reason", "action_id", "source_sha256", "expected_conid", "published_at", "first_seen_at",
            "conid", "shares", "limit", "initial_margin", "maintenance_margin", "borrow_indication",
            "fully_gated", "eligibility_unknown", "ref", "last_order_ref", "broker_shares", "position_at"))
        if observation["reason"]:
            observation["reason"] = re.sub(r"\b(?:DU|U)\d{4,}\b", "[account]", str(observation["reason"]))
        events[event_id].append({"at": row["at"], "kind": kind, **observation})
    columns = {col["name"] for col in db.execute("PRAGMA table_info(fills)")}
    source_column = "commission_source" if "commission_source" in columns else "'unknown' AS commission_source"
    fill_cost = {row["exec_id"]: (row["commission"], row["commission_source"])
                 for row in db.execute(f"SELECT exec_id,commission,{source_column} FROM fills")}
    if {f["exec_id"] for f in quality["fills"]} != fill_cost.keys():
        raise ValueError("journal contains a fill without a matching owned order")
    ticket_by_signal = {}
    for event_id, orders in orders_by_signal.items():
        signal = signals[event_id]
        position = positions.get(event_id)
        ticket_contract(signal, orders, position)
        fills = [fill for order in orders for fill in fills_by_ref[order["ref"]]]
        for fill in fills:
            fill["commission"], fill["commission_source"] = fill_cost[fill["exec_id"]]
        sold = sum(f["shares"] for f in fills if f["side"] == "SELL")
        covered = sum(f["shares"] for f in fills if f["side"] == "BUY")
        if covered > sold or sold - covered != (position["shares"] if position else 0) or any(
                sum(f["shares"] for f in fills_by_ref[o["ref"]]) != o["filled"] for o in orders):
            raise ValueError("journal order, fills and position quantities disagree")
        sale = sum(f["shares"] * f["price"] for f in fills if f["side"] == "SELL")
        purchase = sum(f["shares"] * f["price"] for f in fills if f["side"] == "BUY")
        entry_refs = [o["ref"] for o in orders if o["side"] == "SELL"]
        if len(entry_refs) != 1:
            raise ValueError("one owned entry reference is required per ticket")
        ticket_basis = basis
        if basis == "broker_live":
            entry = next(o for o in orders if o["ref"] == entry_refs[0])
            attempt = checked.get(et_day(entry["intent_at"]), {})
            method = "split_open_five" if attempt.get("purpose") == "split_open_five" else "same_session_pilot"
            ticket_basis = (method if attempt.get("id") == event_id
                            and timestamp(attempt["at"]) <= timestamp(entry["intent_at"])
                            else "live_policy_unclassified")
        ticket = {
            "entry_ref": entry_refs[0], "source_signal_id": event_id, "basis": ticket_basis, "policy_hash": policy_hash,
            "entry_checks": entry_checks(signal),
            "signal_at_entry": fields(signal, ("action_id", "conid", "source_sha256", "ratio", "action_day",
                "ordinal_min", "score", "period", "published_at", "first_seen_at", "terms_known_at",
                "identity_known_at", "history_known_at", "financial_known_at", "first_analysis_at", "first_scored_at",
                "first_scored_decision_id", "primary_exchange", "currency", "instrument_type", "planned_exit_at")),
            "orders": orders, "fills": fills, "sold": sold, "covered": covered, "journal_shares_short": sold-covered,
            "working_or_unconfirmed_refs": [o["ref"] for o in orders if o["state"] not in TERMINAL],
            "gross_closed_usd": round(sale-purchase, 8) if sold and sold == covered else None,
            "settlement": {"status": "pending" if basis == "broker_live" else "not_applicable",
                           "net_usd": None},
        }
        if settlement and ticket["entry_ref"] == settlement[0]["entry_ref"]:
            if ticket_basis not in {"same_session_pilot", "split_open_five"} or synthetic_control(signal):
                raise ValueError("settlement must belong to a genuine live pilot ticket")
            from .ticket_settlement import review_ticket_snapshot
            ticket["settlement"] = review_ticket_snapshot(db, ticket["entry_ref"], *settlement)
        ticket_by_signal[ticket_keys[event_id]] = ticket
    if settlement and not any(t["entry_ref"] == settlement[0]["entry_ref"] for t in ticket_by_signal.values()):
        raise ValueError("settlement reference not found in selected journal")
    return events, ticket_by_signal, {"basis": basis, "policy_hash": policy_hash,
            "entry": quality["entry"], "cover": quality["cover"]}


def disposition(action):
    if action["synthetic_control"]:
        return "synthetic_control"
    tickets = action["tickets"]
    if tickets:
        if any(t["working_or_unconfirmed_refs"] for t in tickets):
            return "order_outcome_pending"
        if any(t["journal_shares_short"] for t in tickets):
            return "open_shares"
        if not any(t["sold"] for t in tickets):
            return "no_fill"
        if all(t["settlement"]["status"] == "reviewed_settled" for t in tickets if t["sold"]):
            return "settled"
        if any(t["settlement"]["status"] == "discrepancy" for t in tickets):
            return "statement_discrepancy"
        return "paper_round_trip" if tickets[0]["basis"] == "broker_paper" else "round_trip_pending_review"
    if action["broker_decisions"]:
        return action["broker_decisions"][-1]["kind"]
    return "research_record_only"


def prospective_cohorts(actions):
    # Each policy is an independent experimental account. Summarize only rows from the
    # same operations snapshot. Later observation logs can be partial and remain on the action.
    policies = defaultdict(lambda: defaultdict(set))
    for action in actions:
        if action["synthetic_control"]:
            continue
        for row in action["research"]:
            if row["basis"] != "quote_simulation":
                continue
            policy = policies[row["policy_id"]]
            policy["observed_actions"].add(action["key"])
            if (row.get("entry_shares") or 0) > 0:
                policy["simulated_entries"].add(action["key"])
            if (row.get("remaining_shares") or 0) > 0:
                policy["open_at_capture"].add(action["key"])
    return [{"policy_id": name, **{key: len(counts[key]) for key in (
        "observed_actions", "simulated_entries", "open_at_capture")}} for name, counts in sorted(policies.items())]


def build_report(*, operations=None, observations=(), journal=None, historical_dir=RESEARCH_DIRECTORY,
                 settlement=None, pilot_status=None):
    records, research = {}, defaultdict(list)
    catalog = add_catalog(records, research, operations) if operations is not None else None
    sessions = []
    for data in sorted(observations, key=lambda x: timestamp(x["start"])):
        start, end = timestamp(data["start"]), timestamp(data["end"])
        if start >= end or (sessions and timestamp(sessions[-1]["end"]) > start):
            raise ValueError("prospective observation windows are invalid or overlap")
        sessions.append(add_observation(records, research, data))
    pilot_observation = None
    if pilot_status is not None:
        if pilot_status.get("schema") != "rs_pilot_status.v1" or type(pilot_status.get("armed")) is not bool:
            raise ValueError("invalid dated pilot status")
        timestamp(pilot_status["observed_at"])
        summary = pilot_status["ticket"]
        pilot_observation = {"observed_at": pilot_status["observed_at"], "armed_at_observation": pilot_status["armed"],
                             "policy_hash": pilot_status.get("policy_hash"), "journal_policy_matches": None,
                             "reported_orders": len(summary["orders"]), "journal_present": summary.get("journal_present"),
                             "reported_shares_short": summary.get("shares_short")}
    events, tickets, broker = {}, {}, None
    if journal is not None:
        with closing(sqlite3.connect(Path(journal).resolve().as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")  # Every table belongs to the same committed journal generation.
            events, tickets, broker = join_journal(db, records, settlement)
        if pilot_observation and pilot_observation["policy_hash"] and broker["basis"] == "broker_live":
            pilot_observation["journal_policy_matches"] = pilot_observation["policy_hash"] == broker["policy_hash"]
    elif settlement:
        raise ValueError("settlement requires its matching live journal")
    actions = {}
    keys = action_keys(records)
    for event_id, record in records.items():
        issuer, day = valid_issuer(record.get("cik")), record.get("action_day")
        action_key = keys[event_id]
        action = actions.setdefault(action_key, {"key": action_key, "issuer": issuer,
            "ticker": record.get("ticker"), "action_day": day, "synthetic_control": synthetic_control(record),
            "publications": [], "research": [], "broker_decisions": [], "tickets": []})
        action["publications"].append(record)
        action["research"].extend({"publisher_id": event_id, **row} for row in research.get(event_id, ()))
        action["broker_decisions"].extend({"publisher_id": event_id, **row} for row in events.get(event_id, ()))
        if event_id in tickets:
            action["tickets"].append(tickets[event_id])
    for action in actions.values():
        action["publications"].sort(key=lambda r: (r["id"] != action["key"].partition(":")[2], r["id"]))
        action["ticker"] = action["publications"][0].get("ticker") or action["ticker"]
        action["broker_decisions"].sort(key=lambda r: timestamp(r["at"]))
        action["disposition"] = disposition(action)
    return {"schema": "rs_opportunity_report.v1", "authority": "read_only",
            "catalog": catalog, "observed_sessions": sessions, "journal": broker, "pilot_observation": pilot_observation,
            "disposition_counts": dict(Counter(a["disposition"] for a in actions.values())),
            "prospective_research": prospective_cohorts(actions.values()),
            "historical_five_session": frozen_study(historical_dir), "actions": list(actions.values())}


def select_actions(report, ticker):
    if not ticker:
        return report
    selected = [a for a in report["actions"] if any(
        str(p.get("ticker") or "").upper() == ticker.upper() for p in a["publications"]
    )]
    return {**report, "actions": selected, "ticker_filter": ticker.upper(),
            "disposition_counts": dict(Counter(a["disposition"] for a in selected)),
            "prospective_research": prospective_cohorts(selected)}


def local_clock(value):
    return timestamp(value).astimezone(ZoneInfo("America/New_York")).strftime("%Y-%m-%d %H:%M:%S %Z") if value else "unknown"


def markdown(report, ticker=None):
    report = select_actions(report, ticker)
    selected = report["actions"]
    lines = ["# Reverse-split opportunity and execution report", "",
             "## Five-session research", "",
             "| Modeled case | Entries | Issuers | Marked net | Open positions |",
             "|---|---:|---:|---:|---:|"]
    for case in report["historical_five_session"]["cases"]:
        label = STUDY_CASES[case["id"]]
        amount = case["net_pnl"]
        money = f"{'-' if amount < 0 else ''}${abs(amount):,.2f}"
        lines.append(f"| {label} | {case['entered']} | {case['issuers']} | {money} | {case['open_positions']} |")
    lines += ["", "The default enters at the split-adjusted open and targets the fifth session close, counting entry as session one.",
              "Amounts are historical modeled results. Delayed covers remain open until filled. Daily highs cannot verify stop fills."]
    lines += ["", "## Observed opportunities", ""]
    catalog = report["catalog"]
    if catalog:
        lines.append(f"The catalog captured at {local_clock(catalog['observed_at'])} contains {catalog['publisher_records']} publisher records.")
    counts = Counter(a["disposition"] for a in selected)
    lines.append(f"{len(selected)} grouped records in view, including {counts['synthetic_control']} synthetic controls. "
                 "Only scheduled announcements with the same known issuer and action date share a group.")
    if report["observed_sessions"]:
        arrivals = sum(s["events_first_received_in_window"] for s in report["observed_sessions"])
        lines += ["", f"Across all tickers, the saved prospective sessions contain {arrivals} newly received publisher records.",
                  "", "| Session (Eastern) | Newly received | First scored in session | Simulated sales or covers |",
                  "|---|---:|---:|---:|"]
        for session in report["observed_sessions"]:
            executions = sum(session["simulated_execution_counts"].values())
            lines.append(f"| {et_day(session['start'])} | {session['events_first_received_in_window']} "
                         f"| {session['events_with_first_score_in_window']} | {executions} |")
    if report["prospective_research"]:
        lines.append("")
        active = [r for r in report["prospective_research"] if r["simulated_entries"]]
        lines.append(f"The selected records contain {len(report['prospective_research'])} distinct simulated policies. "
                     f"{len(active)} recorded a simulated entry. Each policy has its own portfolio.")
    lines += ["", "## Same-session live pilot"]
    if report["pilot_observation"]:
        p = report["pilot_observation"]
        lines += ["", (f"At {local_clock(p['observed_at'])} the pilot was **{'armed' if p['armed_at_observation'] else 'disarmed'}** "
                       f"with {p['reported_orders']} reported orders. This is a dated observation.")]
        if p["journal_policy_matches"] is False:
            lines.append("The supplied live journal and pilot snapshot have different policy versions.")
    else:
        lines += ["", "No dated pilot status snapshot was supplied."]
    journal = report["journal"]
    if journal:
        heading = {"broker_paper": "Paper execution rehearsal", "broker_shadow": "Broker shadow decisions",
                   "broker_live": "Live ticket evidence"}[journal["basis"]]
        lines += ["", f"## {heading}", "", "The following totals cover the whole journal.",
                  (f"Entry attempts {journal['entry']['orders']}, filled shares {journal['entry']['filled_shares']}. "
                   f"Cover attempts {journal['cover']['orders']}, filled shares {journal['cover']['filled_shares']}."), ""]
        for side in ("entry", "cover"):
            mark = journal[side]["benchmarks"]["decision"]
            cost = mark["signed_cost_usd"]
            amount = "unavailable" if cost is None else f"{cost:+.2f} USD"
            lines.append(f"- {side.capitalize()} cost versus the decision quote is {amount}. "
                         f"Shares measured {mark['measured_shares']}. Shares without a usable benchmark {mark['missing_shares']}.")
    else:
        lines += ["", "Broker evidence is unavailable in this report."]
    if selected:
        lines += ["", "## Announcement and ticket details"]
    for action in selected:
        if not report.get("ticker_filter") and not (action["tickets"] or action["broker_decisions"] or
                any(p.get("prospective_observations") for p in action["publications"])):
            continue  # The full JSON retains every lead. The daily brief shows active or newly observed records.
        item = action["publications"][0]
        lines += ["", f"### {action['ticker'] or 'Unmapped'} / {action['key']}", "",
                  (f"Published {local_clock(item.get('published_at'))}. Received {local_clock(item.get('first_seen_at'))}. "
                   f"Catalog screen {(item.get('result') or 'unavailable').replace('_', ' ')}."), ""]
        if item.get("binding_conflict_fields"):
            lines.append("This journal records a different version of the announcement. Fields that differ include "
                         + ", ".join(item["binding_conflict_fields"]) + ".")
            lines.append("")
        for pub in action["publications"]:
            for obs in pub.get("prospective_observations", []):
                score = obs.get("first_scored_at")
                outcome = (obs.get("catalog_result_at_checkpoint") or "no outcome").replace("_", " ")
                lines.append(f"- At {local_clock(obs['checkpoint_at'])} the screen recorded “{outcome}”. "
                             + (f"The first score was recorded at {local_clock(score)}." if score else "No first score was recorded."))
        for decision in action["broker_decisions"]:
            lines.append(f"- {local_clock(decision['at'])} / {decision['kind'].replace('_', ' ')} / "
                         f"{decision.get('reason') or decision.get('ref') or 'recorded'}")
        for ticket in action["tickets"]:
            status = ticket["settlement"]
            net = status.get("net_usd")
            lines.append(f"- {ticket['entry_ref']} recorded {ticket['sold']} sold, {ticket['covered']} covered, "
                         f"{ticket['journal_shares_short']} shares short in the journal. Settlement {status['status'].replace('_', ' ')}. "
                         f"Reviewed net is {net + ' USD' if net is not None else 'unavailable'}.")
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--operations", type=Path, help="Saved operations.json or a saved Box R snapshot wrapper")
    parser.add_argument("--observation", type=Path, action="append", default=[], help="Prospective simulation session report (repeatable)")
    parser.add_argument("--journal", type=Path, help="One paper, shadow or pilot journal, opened read-only")
    parser.add_argument("--pilot-status", type=Path, help="Dated, read-only pilot status export")
    parser.add_argument("--study-dir", type=Path, default=RESEARCH_DIRECTORY)
    parser.add_argument("--settlement-receipt", type=Path, help="Reviewed costs for one live ticket")
    parser.add_argument("--statement", type=Path, help="Local broker statement backing the settlement receipt")
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown")
    parser.add_argument("--ticker", help="Limit detailed records to this ticker")
    args = parser.parse_args(argv)
    settlement = None
    try:
        if args.settlement_receipt or args.statement:
            if not (args.journal and args.settlement_receipt and args.statement):
                parser.error("settlement requires --journal, --settlement-receipt and --statement")
            receipt = read_json(args.settlement_receipt)
            settlement = (receipt, args.statement.read_bytes())
        report = build_report(operations=read_json(args.operations) if args.operations else None,
                              observations=[read_json(p) for p in args.observation],
                              journal=args.journal, historical_dir=args.study_dir, settlement=settlement,
                              pilot_status=read_json(args.pilot_status) if args.pilot_status else None)
        if args.format == "json":
            print(json.dumps(select_actions(report, args.ticker), indent=2, ensure_ascii=True, allow_nan=False))
        else:
            print(markdown(report, args.ticker), end="")
    except (OSError, TypeError, ValueError, KeyError, sqlite3.Error) as exc:
        parser.exit(1, f"Cannot build opportunity report: {exc}\n")


if __name__ == "__main__":
    main()
