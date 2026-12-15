"""Daily SPAC tracker, snapshot, digest and deterministic paper replay."""

from __future__ import annotations

import argparse
import re
import time
import json
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import date, datetime, timedelta
from pathlib import Path

from .borrow import load_borrow
from .common import (
    DASHBOARD_FEED,
    ET,
    ROOT,
    UTC,
    atomic_bytes,
    is_session,
    iso_time,
    latest_session,
    load_config,
    lock_file,
    parse_timestamp,
    read_json,
    session_close,
    session_offset,
    write_json,
)
from .edgar import read_timeline, submissions, with_xbrl
from .model import build_row, listed_tickers
from .paper import PaperBook, append_journal, journal
from .publish import (
    build_feed,
    feed_from_snapshot,
    new_alerts,
    render_csv,
    render_digest,
    snapshot,
    tracker_rows,
    validate_feed,
)
from .sources import (
    SPAC_NAME,
    PublicCache,
    PublicDataError,
    collect_quotes,
    listed_options,
    live_universe,
)
from .timeline import TICKER_ROLES, issuer_state, outcome_seed


def snapshot_paths(root):
    return sorted((root / "daily_snapshots").glob("????-??-??.json"))


def history_seed(root, states, supplemental=()):
    path = root / "history.json"
    seed = read_json(
        path,
        {
            "schema_version": "spac_history.v1",
            "purpose": "Backtest seed of filing-confirmed outcomes",
            "caveats": [
                "Not a complete census. Seed outcomes contain no price history.",
                "Name-series sponsor matches are inferences.",
            ],
            "counts": {},
            "entries": [],
        },
    )
    if seed.get("schema_version") != "spac_history.v1":
        raise ValueError(f"Unexpected history schema in {path}")
    known = {
        (
            item.get("spac_id") or item.get("cik"),
            item.get("accession"),
            item.get("outcome"),
        )
        for item in seed["entries"]
    }
    entries = list(seed["entries"])
    additions = [item for state in states if (item := outcome_seed(state))] + list(
        supplemental
    )
    for item in sorted(
        additions, key=lambda item: (item.get("end_date") or "", item["spac_id"])
    ):
        key = (item["spac_id"], item["accession"], item["outcome"])
        if key not in known:
            entries.append(item)
            known.add(key)
    seed["entries"] = entries
    seed["counts"] = {
        **seed["counts"],
        **dict(Counter(item.get("outcome") or "unknown" for item in entries)),
        "entries": len(entries),
    }
    return seed


def known_ciks(root):
    previous = snapshot_paths(root)
    if previous:
        feed = read_json(previous[-1])
        return {row["spac_id"]: row for row in feed["research_rows"]}
    seed = read_json(root / "spac_tracker.json", {})
    return {row["spac_id"]: row for row in seed.get("rows", [])}


def candidate_with_state(cache, candidate, known_row, cutoff, listed, *, sealed=False):
    cik = candidate["cik"]
    if not cik:
        return None, "Listed component did not resolve to an SEC CIK"
    profile = submissions(cache, cik, not_before=cutoff if sealed else None)
    if (
        str(profile.get("sic")) != "6770"
        and not known_row
        and not (
            candidate.get("right")
            or SPAC_NAME.search(candidate["name"])
            or any(
                SPAC_NAME.search(old["name"]) for old in profile.get("formerNames", [])
            )
        )
    ):
        return None, "No blank-check listing or prior SPAC name on SEC record"
    capture, _, errors = read_timeline(
        cache, cik, cutoff, profile=profile, component_tickers=candidate
    )
    try:
        with_xbrl(cache, cik, capture)
    except PublicDataError as exc:
        # Many filings tag trust as a custom fact absent from Company Facts.
        if "HTTP 404" not in str(exc):
            errors.append(
                {
                    "form": "companyfacts",
                    "error": str(exc),
                    "accession": None,
                    "accepted_at": None,
                }
            )
    state = issuer_state(candidate, capture, cutoff, errors)
    if not (
        str(profile.get("sic")) == "6770"
        or known_row
        or state["terms"].get("is_blank_check")
    ):
        return None, "No filing confirms a SPAC IPO"
    if not (state["has_right"] or state["has_warrant"] or state["status"] == "closed"):
        return None, "No listed or filed rights or warrants"
    if state["status"] == "closed":
        # SEC closing covers can still show the old symbol. Prefer a newly
        # listed class matched to this filer or the explicitly filed successor.
        if not state.get("common"):
            successor = state["deal"].get("post_close_ticker")
            if successor in listed:
                state["common"] = successor
        candidate_names = profile.get("tickers", [])
        if not state.get("common"):
            state["common"] = next(
                (
                    symbol
                    for symbol in candidate_names
                    if symbol in listed
                    and symbol
                    not in {state.get(role) for role in ("unit", "right", "warrant")}
                ),
                None,
            )
        state["eligible_us_listing"] = bool(state.get("common") in listed)
    current = profile["filings"]["recent"].get("acceptanceDateTime", [])
    state["filings_today"] = False
    for stamp in filter(None, current):
        try:
            timestamp = parse_timestamp(stamp)
        except ValueError:
            continue
        if (
            timestamp <= cutoff
            and timestamp.astimezone(ET).date().isoformat() == state["day"]
        ):
            state["filings_today"] = True
            break
    return state, None


def collect_states(cache, root, cutoff, workers, limit, *, sealed=False):
    groups, _, listed = live_universe(cache)
    earlier = known_ciks(root)
    ciks = {group["cik"] for group in groups}
    study = read_json(root / "backtest/census.json", {})
    since = (cutoff.astimezone(ET).date() - timedelta(days=210)).isoformat()
    for item in study.get("issuers", []):
        seed = item.get("outcome_seed") or {}
        outcome_source = seed.get("outcome_source") or {}
        candidate = item["candidate"]
        if (
            seed.get("outcome") == "closed"
            and (seed.get("end_date") or "") >= since
            and outcome_source.get("accepted_at")
            and parse_timestamp(outcome_source["accepted_at"]) <= cutoff
        ):
            earlier.setdefault(
                candidate["cik"],
                {
                    "base": candidate["base"],
                    "company": candidate["name"],
                    "venue": candidate["venue"],
                },
            )
    for cik, row in earlier.items():
        if cik in ciks:
            continue
        # Track delisted or ticker-changed positions through terminal filings.
        group = {
            "cik": cik,
            "base": row["base"],
            "name": row["company"],
            "venue": row["venue"],
            "fin_status": None,
            **dict.fromkeys(TICKER_ROLES),
        }
        groups.append(group)
    groups.sort(key=lambda group: (not bool(group["right"]), group["base"]))
    if limit:
        groups = groups[:limit]
    states, excluded = [], []
    errors = []

    def collect(group):
        group = {**group, "listings_known": True}
        try:
            state, reason = candidate_with_state(
                cache, group, earlier.get(group["cik"]), cutoff, listed, sealed=sealed
            )
        except PublicDataError as exc:
            return group, None, str(exc), True
        return group, state, reason, False

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for index, (group, state, reason, failed) in enumerate(
            pool.map(collect, groups), 1
        ):
            if state:
                states.append(state)
                errors.extend(
                    error["error"] for error in state["errors"] if "error" in error
                )
            else:
                excluded.append(
                    {"ticker": group["base"], "name": group["name"], "reason": reason}
                )
                if failed:
                    errors.append(reason)
            if index % 50 == 0 or index == len(groups):
                print(
                    f"Filings checked for {index}/{len(groups)} listing groups",
                    flush=True,
                )
    failed_groups = sum(
        group["reason"].startswith(
            ("HTTP ", "SEC is cooling down", "No cached response")
        )
        for group in excluded
    )
    if not states and errors or sealed and failed_groups > len(groups) / 2:
        raise PublicDataError(
            "Issuer coverage is unavailable. Previous tracker artifacts were retained."
        )
    states.sort(key=lambda state: (state["base"], state["spac_id"]))
    return states, excluded, errors, len(groups)


def retry_market_symbols(errors):
    # A single bounded pass. Denials, cooldowns, invalid and delisted symbols
    # stay in the report for the next scheduled capture.
    return sorted(symbol for symbol, error in errors.items() if error and re.search(
        r"HTTP 5[0-9]{2}\b|timed? ?out|connection reset|temporarily unavailable", error, re.I
    ))[:24]


def collect_market(cache, states, quote_day, stamp, workers, skip_options=False):
    roles = {}
    for state in states:
        for role, symbol in listed_tickers(state).items():
            if symbol and roles.setdefault(symbol, role) != role:
                roles[symbol] = "ambiguous"
    prices = collect_quotes(cache, roles.keys(), quote_day, stamp, workers, roles=roles)
    retries = retry_market_symbols({symbol: error for symbol, _, error in prices})
    if retries and not cache.offline:
        time.sleep(3)
        refreshed = collect_quotes(cache, retries, quote_day, stamp, min(workers, 3), roles=roles)
        prices = [p for p in prices if p[0] not in retries] + refreshed
    print(f"Delayed quotes checked for {len(prices)} symbols", flush=True)
    by_symbol = {symbol: result for symbol, result, _ in prices}
    price_errors = [error for _, _, error in prices if error]
    options = {}
    if not skip_options:
        option_symbols = sorted(
            {
                tickers["common"]
                for state in states
                if (tickers := listed_tickers(state))["common"]
                and (state["has_warrant"] or state["status"] == "closed")
            }
        )

        def get(symbol):
            try:
                return symbol, listed_options(cache, symbol)
            except PublicDataError as exc:
                return symbol, {"listed": None, "error": str(exc)}

        with ThreadPoolExecutor(max_workers=min(workers, 4)) as pool:
            options = dict(pool.map(get, option_symbols))
            retries = retry_market_symbols({s: r.get("error") for s, r in options.items()})
            if retries and not cache.offline:
                time.sleep(3)
                options.update(pool.map(get, retries))
    return by_symbol, price_errors, options


def publish_dashboard(path, feed, cache_path):
    def vintage(payload):
        return (
            payload.get("as_of", ""),
            payload.get("health", {}).get("mode") == "final",
            payload.get("generated_at", ""),
        )

    with lock_file(cache_path / ".dashboard-publish.lock"):
        existing = read_json(path, {})
        if not existing or vintage(feed) >= vintage(existing):
            write_json(path, feed)


def refresh(args, *, clock=None):
    now = clock or datetime.now(UTC)
    today = now.astimezone(ET).date().isoformat()
    latest = latest_session(now)
    complete = today == latest and now >= session_close(today) + timedelta(minutes=15)
    coverage_preview = not complete or args.limit or args.preview or args.offline
    quote_day = latest if complete or latest != today else session_offset(today, -1)
    cutoff = now if coverage_preview else session_close(today)
    dashboard_close = getattr(args, "dashboard_close", None)
    if dashboard_close:
        if args.limit or args.offline or args.correction or args.preview or args.no_publish:
            raise ValueError("Dashboard close requires an unrestricted public refresh")
        if dashboard_close != quote_day or now < session_close(quote_day) + timedelta(minutes=15):
            raise ValueError("Requested close is no longer the latest completed session")
        # A delayed run uses the actual collection timestamp. Keep it separate
        # from the sealed paper book even when we recover the previous Friday.
        today = quote_day
        cutoff = session_close(quote_day)
        coverage_preview = True
    config = load_config(args.config)
    directory = args.output
    ledger_path = directory / "ledger/paper_ledger.jsonl"
    snap_dir = directory / "daily_snapshots"
    snap_path = snap_dir / f"{today}.json"
    original = read_json(snap_path)
    if original and (args.preview or args.limit) and not args.correction:
        raise ValueError(
            f"A final vintage already exists in {directory}; use a separate --output for a preview"
        )
    publication = snap_dir / f"{today}.publication.json"
    selected = args.correction or read_json(publication, {}).get("revision")
    if args.correction is not None and (
        not original or coverage_preview or args.correction < 1
    ):
        raise ValueError(
            "A numbered correction requires a finalized snapshot for today"
        )
    if selected:
        snap_path = snap_dir / f"{today}.correction-{selected}.json"
    frozen = read_json(snap_path) if not coverage_preview else None
    if selected and frozen is None and not args.correction and not coverage_preview:
        raise ValueError(f"The published correction is missing: {snap_path}")
    if frozen:
        feed = feed_from_snapshot(frozen)
        config = frozen["config"]
    else:
        borrow, borrow_status = load_borrow(directory, config, cutoff)
        cache = PublicCache(args.cache, offline=args.offline, refresh=args.no_cache)
        states, excluded, errors, group_count = collect_states(
            cache,
            directory,
            cutoff,
            args.workers,
            args.limit,
            sealed=not coverage_preview,
        )
        stamp = iso_time(now)
        by_symbol, price_errors, options = collect_market(
            cache, states, quote_day, stamp, args.workers, args.skip_options
        )
        supplement = read_json(directory / "backtest/census.json", {}).get(
            "outcome_seed", []
        )
        seed = history_seed(directory, states, supplement)
        rows = []
        for state in states:
            tickers = listed_tickers(state)
            quotes = {role: by_symbol.get(symbol) for role, symbol in tickers.items()}
            if state["status"] == "closed":
                state["eligible_us_listing"] = bool(state["eligible_us_listing"])
            row = build_row(
                state,
                quotes,
                options.get(tickers.get("common")),
                borrow.get(tickers.get("common")),
                seed["entries"],
                config,
                stamp,
            )
            row["eligible_us_listing"] = state.get("eligible_us_listing", True)
            rows.append(row)
        old = read_json(directory / "spac_tracker.json", {})
        prior = [path for path in snapshot_paths(directory) if path.stem < today]
        lower = (
            parse_timestamp(read_json(prior[-1])["cutoff"])
            if prior
            else session_close(session_offset(today, -1 if is_session(today) else 0))
        )
        seen = read_json(directory / "alerts.json", {})
        alerts, events = new_alerts(states, rows, lower, config)
        alerts = [
            alert
            for alert in alerts
            if alert["alert_id"] not in seen or seen[alert["alert_id"]] == today
        ]
        prev_edgar = old.get("health", {}).get("edgar", {})
        health = {
            "edgar_errors": len(errors),
            "runtime_sec": round((datetime.now(UTC) - now).total_seconds(), 2)
            if not clock
            else 0,
            "mode": "limited"
            if args.limit
            else "preview"
            if coverage_preview
            else "final",
            "edgar": {
                "last_success_at": stamp
                if not errors
                else prev_edgar.get("last_success_at"),
                "consecutive_failures": 1 + prev_edgar.get("consecutive_failures", 0)
                if errors
                else 0,
                "candidate_groups": group_count,
            },
            "prices": {
                "session": quote_day,
                "responses": sum(row is not None for row in by_symbol.values()),
                "errors": len(price_errors),
                "traded_this_session": sum(
                    (q or {}).get("last_trade_date") == quote_day for q in by_symbol.values()
                ),
                "failed_quote_symbols": sorted(s for s, row in by_symbol.items() if row is None),
                "failed_options_symbols": sorted(s for s, row in options.items() if row.get("error")),
                "options_errors": sum("error" in chain for chain in options.values()),
            },
            "borrow_file": borrow_status,
        }
        feed = build_feed(rows, alerts, events, health, excluded, today, stamp)
        if args.correction:
            feed["revision"] = {"number": args.correction, "correction_of": today}
        validate_feed(feed)
        write_json(directory / "history.json", seed)
        if not coverage_preview:
            frozen = snapshot(
                snap_path,
                feed,
                cutoff,
                config,
                correction=original["date"] if args.correction else None,
            )
        feed = {**feed, "rows": tracker_rows(feed["rows"])}

    validate_feed(feed)
    if dashboard_close:
        old_feed = read_json(args.dashboard_feed, {})
        prices = feed["health"]["prices"]
        if not feed["rows"] or not prices["responses"] or prices["session"] != dashboard_close:
            raise ValueError("Missing SPAC close observations. Keeping the last published tracker.")
        previous_health = old_feed.get("health", {})
        previous = previous_health.get("prices", {})
        if previous.get("session") == dashboard_close:
            # One same-session catch-up for partial public releases. Never
            # replace the better batch if a provider deteriorated on retry.
            if (prices["responses"] < previous.get("responses", 0)
                    or prices["errors"] > previous.get("errors", 0)
                    or prices["options_errors"] > previous.get("options_errors", 0)
                    or feed["health"]["edgar_errors"] > previous_health.get("edgar_errors", 0)):
                raise ValueError("SPAC recovery lost source coverage. Keeping the published tracker.")
            prices["recovery_attempted"] = True
        if len(feed["rows"]) < 0.8 * len(old_feed.get("rows", [])):
            raise ValueError("SPAC coverage fell by over 20%. Review sources before replacing the tracker.")
    if frozen and not args.correction:
        raw, records = journal(ledger_path)
        if any(record["as_of"] > today for record in records):
            raise ValueError(
                "A later paper vintage already exists; use replay for earlier days"
            )
        book = PaperBook(records)
        observed = original or frozen
        created = book.day(
            observed["research_rows"],
            today,
            observed["generated_at"],
            observed["config"],
        )
        append_journal(ledger_path, raw, created)
    if frozen and (not args.correction or not args.no_publish):
        dedup = read_json(directory / "alerts.json", {})
        for alert in feed["alerts"]:
            dedup.setdefault(alert["alert_id"], today)
        write_json(directory / "alerts.json", dedup)
    write_json(directory / "spac_tracker.json", feed)
    atomic_bytes(directory / "spac_tracker.csv", render_csv(feed))
    if not args.limit and not args.no_publish:
        publish_dashboard(args.dashboard_feed, feed, args.cache)
        if args.correction:
            write_json(publication, {"revision": args.correction})
    if not args.correction or not args.no_publish:
        render_digest(directory / "digest" / f"{today}.md", today, feed["alerts"])
    print(json.dumps(feed["summary"], sort_keys=True))
    return feed


def replay(root, day, correction=None):
    paths = [path for path in snapshot_paths(root) if path.stem <= day]
    if not paths or paths[-1].stem != day:
        raise ValueError(f"No sealed snapshot for {day}")
    if correction is not None:
        paths[-1] = paths[-1].with_name(f"{day}.correction-{correction}.json")
    book = PaperBook()
    final = []
    for path in paths:
        value = read_json(path)
        if not value or value["schema_version"] != "spac_daily.v1":
            raise ValueError(f"No valid SPAC vintage in {path}")
        final = book.day(
            value["research_rows"],
            value["date"],
            value["generated_at"],
            value["config"],
        )
    return final


def import_correction(root, day, number, revision):
    day = date.fromisoformat(day).isoformat()
    if number < 1:
        raise ValueError("Use a positive correction number")
    folder = root / "daily_snapshots"
    original = read_json(folder / f"{day}.json")
    replacement = read_json(revision)
    if (
        not original
        or not replacement
        or replacement.get("schema_version") != "spac_daily.v1"
    ):
        raise ValueError(
            "A correction requires both the original snapshot and a reviewed SPAC vintage"
        )
    if (
        replacement.get("date") != day
        or replacement.get("cutoff") != original["cutoff"]
    ):
        raise ValueError(
            "The correction date and filing cutoff must match the sealed day"
        )
    cutoff = parse_timestamp(original["cutoff"])
    validate_feed(feed_from_snapshot(replacement))

    def inspect(value):
        if isinstance(value, list):
            for element in value:
                inspect(element)
        elif isinstance(value, dict):
            if (
                value.get("accepted_at")
                and parse_timestamp(value["accepted_at"]) > cutoff
            ):
                raise ValueError(
                    "The correction cites a filing accepted after the sealed cutoff"
                )
            for key in ("last_trade_date", "price_date"):
                if value.get(key) and value[key] > day:
                    raise ValueError(
                        "The correction contains a price from a later session"
                    )
            for field in value.values():
                inspect(field)

    inspect(replacement["research_rows"])
    inspect({key: replacement["feed"][key] for key in ("alerts", "events")})
    corrected = {**replacement, "correction_of": day}
    path = folder / f"{day}.correction-{number}.json"
    if not write_json(path, corrected, once=True) and read_json(path) != corrected:
        raise ValueError(f"Correction {number} already exists for {day}")
    return path


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0].startswith("-"):
        argv.insert(0, "daily")
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    daily = modes.add_parser("daily", help="Refresh and publish the local tracker")
    daily.add_argument("--output", type=Path, default=ROOT)
    daily.add_argument("--config", type=Path, default=ROOT / "config.yaml")
    daily.add_argument("--cache", type=Path, default=ROOT / "cache")
    daily.add_argument("--workers", type=int, default=8)
    daily.add_argument(
        "--limit", type=int, help="Preview at most this many listing groups"
    )
    daily.add_argument(
        "--no-cache", action="store_true", help="Refresh mutable public resources"
    )
    daily.add_argument("--offline", action="store_true")
    daily.add_argument("--skip-options", action="store_true")
    daily.add_argument("--preview", action="store_true")
    daily.add_argument("--no-publish", action="store_true")
    daily.add_argument("--dashboard-close", metavar="YYYY-MM-DD",
                       help="Refresh only the latest completed close without sealing a paper vintage")
    daily.add_argument("--dashboard-feed", type=Path, default=DASHBOARD_FEED)
    daily.add_argument("--correction", type=int)
    repl = modes.add_parser(
        "replay", help="Print one day's paper decisions from sealed snapshots"
    )
    repl.add_argument("date")
    repl.add_argument("--output", type=Path, default=ROOT)
    repl.add_argument("--correction", type=int)
    fix = modes.add_parser(
        "correct", help="Preserve a reviewed correction to a prior vintage"
    )
    fix.add_argument("date")
    fix.add_argument("number", type=int)
    fix.add_argument("vintage", type=Path)
    fix.add_argument("--output", type=Path, default=ROOT)
    args = parser.parse_args(argv)
    try:
        if args.mode == "replay":
            for record in replay(args.output, args.date, args.correction):
                print(json.dumps(record, sort_keys=True))
        elif args.mode == "correct":
            with lock_file(args.output / ".refresh.lock"):
                path = import_correction(
                    args.output, args.date, args.number, args.vintage
                )
                print(path)
        else:
            if (
                args.workers < 1
                or args.workers > 12
                or (args.limit is not None and args.limit <= 0)
            ):
                raise ValueError("Use 1â€“12 workers and a positive limit")
            source_lock = (
                nullcontext()
                if args.offline
                else lock_file(args.cache / ".source.lock")
            )
            with source_lock, lock_file(args.output / ".refresh.lock"):
                refresh(args)
    except (PublicDataError, ValueError, OSError) as exc:
        parser.exit(1, f"SPAC tracker: {exc}\n")


if __name__ == "__main__":
    main()
