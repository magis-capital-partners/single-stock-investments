"""Evaluate saved market-status receipts and candidate windows offline. No trading authority."""

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from _system.trading.rs_paper_executor.policy import Policy
from _system.trading.rs_paper_executor.safety import SafetyError, timestamp
from _system.trading.rs_paper_executor.shadow_report import _ro

from .eligibility import build_eligibility
from .identity import duplicate_records, earliest_action_day, synthetic_control
from .sources import parse_market_status


def saved_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def entitlement_results(path):
    """Only an explicit license response proves denial. Transport failures prove less."""
    records = [
        json.loads(line)
        for line in Path(path).read_text(encoding="utf-8-sig").splitlines()
        if line.lstrip().startswith("{")
    ]
    header = next(row for row in records if "status_catalog" in row)
    catalog = header["status_catalog"]
    results = {
        name: "no_status_schema" if available is False else "untested"
        for name, available in catalog.items()
    }
    for row in records:
        name = row.get("dataset")
        if name not in catalog or row.get("schema") != "status":
            continue
        error = str(row.get("error", "")).lower()
        if "live data license is required" in error:
            verdict = "live_license_denied"
        elif "not available on this gateway" in error:
            verdict = "unavailable_on_tested_gateway"
        elif "heartbeat_interval" in error:
            verdict = "invalid_request_entitlement_unknown"
        else:
            verdict = "access_unproven"
        results[name] = verdict
    return {"checked_at": header["checked_at_et"], "datasets": results}


def journal_events(path):
    if not path:
        return []
    wal = Path(str(path) + "-wal")
    if wal.exists() and wal.stat().st_size:
        raise ValueError("use a consistent offline SQLite backup with no pending WAL")
    with closing(_ro(path)) as db:
        meta = {
            row["key"]: json.loads(row["value"])
            for row in db.execute("SELECT key,value FROM meta")
        }
        if (
            meta.get("journal_role") != "shadow"
            or meta.get("order_prefix") != "RSLIVE|"
        ):
            raise ValueError("requires a saved dedicated live-account shadow journal")
        if any(
            db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone()
            for table in ("orders", "positions")
        ):
            raise ValueError("shadow journal contains orders or positions")
        return [
            (row["kind"], row["at"], json.loads(row["payload"]))
            for row in db.execute(
                "SELECT kind,at,payload FROM events WHERE kind IN ('shadow_entry_conditional','shadow_entry')"
            )
        ]


def observed_broker_result(
    events, candidate, deadline, cutoff, calendar, pre_split_ids
):
    """Existing shadow event types prove later gates only for their original decision."""
    results = set()
    for kind, at, proof in events:
        if (
            not isinstance(proof, dict)
            or proof.get("id") != candidate["id"]
            or synthetic_control(proof)
            or str(proof.get("cik", "")).lstrip("0")
            != str(candidate["cik"]).lstrip("0")
            or proof.get("ticker") != candidate.get("ticker")
            or proof.get("action_id") != candidate["id"]
            or type(proof.get("conid")) is not int
            or proof["conid"] <= 0
            or (pre_split_ids and pre_split_ids != {proof["conid"]})
        ):
            continue
        try:
            observed = timestamp(at)
            seen = timestamp(proof["first_seen_at"])
            published = timestamp(proof["published_at"])
        except (KeyError, SafetyError):
            continue
        if (
            published != timestamp(candidate["published_at"])
            or seen != timestamp(candidate["first_seen_at"])
            or not max(published, seen) <= observed <= min(deadline, cutoff)
            or not any(
                timestamp(s["open"]) <= observed < timestamp(s["close"])
                for s in calendar["sessions"]
            )
        ):
            continue
        if (
            kind == "shadow_entry"
            and proof.get("fully_gated", True) is True
            and not proof.get("eligibility_unknown")
        ):
            results.add("fully_gated_observed")
        elif (
            kind == "shadow_entry_conditional"
            and proof.get("fully_gated") is False
            and isinstance(proof.get("eligibility_unknown"), list)
            and proof["eligibility_unknown"]
            and all(isinstance(name, str) for name in proof["eligibility_unknown"])
            and set(proof["eligibility_unknown"]) <= {"ssr", "halted"}
        ):
            results.add("status_only_observed")
    return next(
        (r for r in ("fully_gated_observed", "status_only_observed") if r in results),
        None,
    )


def classify(candidate, cutoff, calendar, events, pre_split_ids):
    blockers = []
    if candidate.get("publication_clock") != "timestamp":
        blockers.append("publication_not_timestamped")
    try:
        published = timestamp(candidate.get("published_at"))
        seen = timestamp(candidate.get("first_seen_at"))
    except SafetyError:
        return "other_blocker_observed", ["original_clocks_missing"]
    window = timedelta(seconds=Policy().entry_window_seconds)
    deadline = min(published, seen) + window
    if seen < published - timedelta(seconds=2) or seen > deadline:
        blockers.append("receipt_outside_publication_window")
    # Only label a missed regular session if the calendar covers the entire window.
    et = ZoneInfo("America/New_York")
    days = [
        instant.astimezone(et).date().isoformat() for instant in (published, deadline)
    ]
    covered = (
        calendar["coverage_start"] <= min(days)
        and max(days) <= calendar["coverage_end"]
    )
    if covered and not any(
        timestamp(s["open"]) <= deadline and timestamp(s["close"]) > published
        for s in calendar["sessions"]
    ):
        blockers.append("no_regular_session_in_entry_window")
    action_day = earliest_action_day(candidate)
    if (
        action_day
        and max(seen, published).astimezone(et).date().isoformat() >= action_day
    ):
        blockers.append("original_receipt_on_or_after_action")
    # The first analysis is timestamped in the immutable decision log. Its first
    # *scoreable* timestamp also requires a separate research metadata check,
    # so the latter is context, not proof that the broker policy failed.
    analysis_at = candidate.get("first_analysis_at")
    if analysis_at and timestamp(analysis_at) > deadline:
        blockers.append("first_analysis_after_window")
    elif "first_analysis_at" in candidate and not analysis_at and cutoff >= deadline:
        blockers.append("no_analysis_recorded_by_window_end")
    if blockers:
        return "other_blocker_observed", blockers
    return observed_broker_result(
        events, candidate, deadline, cutoff, calendar, pre_split_ids
    ) or "downstream_untested", []


def evaluation(operations, packets, entitlements, calendar, events=(), pilot=None):
    ops = operations.get("collector-dashboard/operations.json", operations)
    if (
        ops.get("schema") != "reverse_split_operational_evidence.v1"
        or ops.get("details_complete") is not True
        or len(ops["candidates"]) != ops["candidate_count"]
    ):
        raise ValueError("a complete detailed saved operations catalog is required")
    cutoff = timestamp(ops["generated_at"])
    venue_rows = defaultdict(list)
    for packet in packets:
        if (
            packet.get("schema") == "rs_security_approval_packet.v1"
            and packet.get("approval", {}).get("approved") is True
            and packet.get("exchange")
            and packet.get("primary_source_sha256")
        ):
            venue_rows[
                (
                    str(packet["cik"]).lstrip("0"),
                    packet["candidate_id"],
                    packet["ticker"],
                )
            ].append(packet)
    candidates = ops["candidates"]
    ids = [c.get("id") for c in candidates if c.get("id")]
    if len(ids) != len(set(ids)):
        raise ValueError("catalog contains repeated candidate IDs")
    duplicates = duplicate_records(candidates)
    excluded = Counter()
    outcomes = []
    for c in candidates:
        if c.get("status") != "scheduled":
            excluded["not_scheduled"] += 1
        elif synthetic_control(c):
            excluded["synthetic"] += 1
        elif c.get("id") in duplicates:
            excluded["duplicate_or_possible_duplicate"] += 1
        elif (
            not c.get("id")
            or not str(c.get("cik", "")).isdigit()
            or not int(c["cik"])
            or not earliest_action_day(c)
        ):
            excluded["issuer_or_action_unresolved"] += 1
        else:
            cik = str(int(c["cik"]))
            hashes = {s.get("sha256") for s in c.get("source_urls", [])}
            matches = [
                p
                for p in venue_rows[(cik, c["id"], c.get("ticker"))]
                if p["primary_source_sha256"] in hashes
            ]
            venues = {p["exchange"] for p in matches}
            pre_split_ids = {
                p["pre_split_conid_reference"]
                for p in matches
                if type(p.get("pre_split_conid_reference")) is int
            }
            result, blockers = classify(c, cutoff, calendar, events, pre_split_ids)
            outcomes.append(
                {
                    "candidate_id": c["id"],
                    "cik": cik,
                    "ticker": c.get("ticker"),
                    "action_day": earliest_action_day(c),
                    "listing_venue": next(iter(venues))
                    if len(venues) == 1
                    else "unverified",
                    "classification": result,
                    "other_blockers": blockers,
                    "repeat_check_at_catalog_cutoff": c.get("checks", {})
                    .get("repeat", {})
                    .get("state"),
                    "first_scoreable_research_decision": c.get("first_scored_at"),
                }
            )
    venues = defaultdict(Counter)
    for row in outcomes:
        venues[row["listing_venue"]][row["classification"]] += 1
    report = {
        "schema": "rs_status_evaluation.v1",
        "catalog_generated_at": ops["generated_at"],
        "catalog_rows": len(candidates),
        "excluded": dict(excluded),
        "entitlements": entitlements,
        "venue_counts": dict(venues),
        "unique_actions": outcomes,
        "authority": "offline_research_only",
    }
    if pilot is not None:
        # A point-in-time empty window is never substituted for an entire session.
        report["pilot_snapshot"] = {k: pilot[k] for k in ("observed_at", "armed")}
        report["pilot_snapshot"].update(
            catalog_rows=pilot["feed"]["catalog_count"],
            recent_rows=pilot["feed"]["recent_count"],
            current_evidence={
                k: pilot["evidence"].get(k)
                for k in (
                    "approved_current",
                    "borrow_current",
                    "halt_clear_current",
                    "ssr_clear_current",
                )
            },
        )
    return report


def replay_sample(sample):
    """Evaluate normalized sample delivery for one contract. Never publishes eligibility."""
    source, ticker, venue, conid = [
        sample[k] for k in ("source", "ticker", "listing_venue", "conid")
    ]
    if (
        not all(isinstance(x, str) and x.strip() for x in (source, ticker, venue))
        or type(conid) is not int
        or conid < 1
    ):
        raise ValueError(
            "expected source, ticker, listing venue and positive contract ID"
        )
    generations = set()
    generation = sequence = last_at = last_source_at = lost_at = None
    output = []
    for event in sample["events"]:
        event_clock = event.get("checked_at") if isinstance(event, dict) else None
        try:
            now = timestamp(event_clock)
            if last_at is not None and now < last_at:
                raise ValueError("receipt clock regressed")
            last_at = now
            kind, version, seq = event["kind"], event["generation"], event["sequence"]
            if (
                not isinstance(version, str)
                or not version
                or type(seq) is not int
                or seq < 0
            ):
                raise ValueError("invalid generation or sequence")
            if kind == "gap":
                raise ValueError("sequence gap")
            if kind == "baseline":
                if version in generations:
                    raise ValueError("replayed baseline")
                generations.add(version)
            elif (
                kind != "update"
                or version != generation
                or sequence is None
                or seq != sequence + 1
            ):
                raise ValueError("new baseline required")
            packet = event["packet"]
            if not isinstance(packet, dict) or not isinstance(
                packet.get("symbols"), dict
            ):
                raise TypeError("invalid market status packet")
            parsed = parse_market_status(
                json.dumps(packet).encode(),
                now,
                allowed_sources={source},
                max_age_seconds=Policy().evidence_age_seconds,
            )
            source_at = timestamp(parsed["as_of"])
            if (lost_at is not None and source_at < lost_at) or (
                last_source_at is not None and source_at < last_source_at
            ):
                raise ValueError(
                    "source state predates gap or last accepted observation"
                )
            binding = packet["symbols"].get(ticker, {})
            if (
                not isinstance(parsed["coverage"], list)
                or venue not in parsed["coverage"]
                or binding.get("listing_venue") != venue
                or type(binding.get("conid")) is not int
                or binding["conid"] != conid
            ):
                raise ValueError("contract or listing coverage mismatch")
            rows, _ = build_eligibility({conid: ticker}, now.isoformat(), status=parsed)
            row = rows[str(conid)]
            # Unknown/restricted instruments with a gapless stream can later receive genuine updates.
            generation, sequence = version, seq
            last_source_at, lost_at = source_at, None
            state = (
                "clear"
                if row["complete"] and row["halted"] is False and row["ssr"] is False
                else (
                    "restricted"
                    if row["halted"] is True or row["ssr"] is True
                    else "unknown"
                )
            )
            output.append({"checked_at": event["checked_at"], "state": state})
        except (KeyError, ValueError, TypeError) as exc:
            generation = sequence = None
            lost_at = last_at
            output.append(
                {
                    "checked_at": event_clock,
                    "state": "unknown",
                    "reason": str(exc),
                }
            )
    return {"authority": "offline_research_only", "observations": output}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    evaluate = commands.add_parser("evaluate")
    evaluate.add_argument("--operations", type=Path, required=True)
    evaluate.add_argument("--entitlements", type=Path, required=True)
    evaluate.add_argument("--security-packet", type=Path, action="append", default=[])
    evaluate.add_argument("--shadow-journal", type=Path)
    evaluate.add_argument("--pilot-status", type=Path)
    sample = commands.add_parser("sample")
    sample.add_argument("path", type=Path)
    args = parser.parse_args(argv)
    if args.command == "sample":
        result = replay_sample(saved_json(args.path))
    else:
        sessions = (
            Path(__file__).resolve().parents[3]
            / "dashboard/cloudflare/reverse-split-live/sessions.json"
        )
        result = evaluation(
            saved_json(args.operations),
            [saved_json(p) for p in args.security_packet],
            entitlement_results(args.entitlements),
            saved_json(sessions),
            journal_events(args.shadow_journal),
            saved_json(args.pilot_status) if args.pilot_status else None,
        )
        paths = [args.operations, args.entitlements, *args.security_packet]
        paths.extend(
            p for p in (args.shadow_journal, args.pilot_status) if p is not None
        )
        result["input_sha256"] = {
            p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in paths
        }
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
