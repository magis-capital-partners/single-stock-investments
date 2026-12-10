"""Build the tracker envelope, source-linked alerts, and draft artifacts."""

from __future__ import annotations

import csv
import io
from collections import Counter

from jsonschema import Draft202012Validator, FormatChecker

from .common import (
    ROOT,
    atomic_bytes,
    iso_time,
    parse_timestamp,
    read_json,
    sessions_elapsed,
    write_json,
)
from .ledger import digest_id
from .model import relevant_price
from .sources import DIRECTORIES, MARKET_BASE, OPTIONS_BASE, SEC_DATA

EVENTS = {
    "bca_signed": ("BCA_SIGNED", "Business combination agreement signed", "high"),
    "bca_terminated": (
        "BCA_TERMINATED",
        "Business combination agreement terminated",
        "high",
    ),
    "extension_scheduled": ("EXTENSION_VOTE", "Extension vote scheduled", "info"),
    "extension_funded": ("EXTENSION_VOTE", "Extension funding filed", "info"),
    "extension_funded_month": ("EXTENSION_VOTE", "Extension funding filed", "info"),
    "extension_voted": ("EXTENSION_VOTE", "Extension vote reported", "info"),
    "redemption_results": (
        "REDEMPTION_RESULTS",
        "Share redemption results filed",
        "high",
    ),
    "delisting_notice": (
        "DELISTING_NOTICE",
        "Listing or deregistration notice filed",
        "high",
    ),
    "s4_effective": (
        "S4_EFFECTIVE",
        "Business combination registration effective",
        "info",
    ),
    "vote_scheduled": ("VOTE_DATE_SET", "Merger vote date set", "info"),
    "warrant_redemption": (
        "WARRANT_REDEMPTION_NOTICE",
        "Warrant redemption notice filed",
        "high",
    ),
    "deal_closed": ("DEAL_CLOSED", "Business combination closed", "high"),
    "liquidated": (
        "LIQUIDATED",
        "Liquidation or redemption of all public shares filed",
        "high",
    ),
}


def alert(
    row,
    kind,
    key,
    headline,
    fact,
    source,
    day,
    *,
    severity="info",
    inference=None,
    price_source=None,
):
    return {
        "alert_id": digest_id(row["spac_id"], kind, key),
        "kind": kind,
        "spac_id": row["spac_id"],
        "ticker": row["ticker"],
        "date": day,
        "headline": headline,
        "fact": fact,
        "inference": inference,
        "accession": source["accession"],
        "source_url": source["source_url"],
        "severity": severity,
        **({"price_source": price_source} if price_source else {}),
    }


def new_alerts(states, rows, lower_bound, config):
    alerts = {}
    event_list = {}
    for state, row in zip(states, rows):
        day = row["as_of"]
        for event in state["events"]:
            source = event["source"]
            if parse_timestamp(source["accepted_at"]) <= lower_bound:
                continue
            event_key = digest_id(row["spac_id"], event["kind"], source["accession"])
            event_list[event_key] = {
                "event_id": event_key,
                "spac_id": row["spac_id"],
                "ticker": row["ticker"],
                **event,
            }
            if event["kind"] not in EVENTS:
                continue
            kind, headline, severity = EVENTS[event["kind"]]
            parts = [headline + f" ({event['date']})"]
            for key, label in (
                ("target", "target"),
                ("new_deadline", "new deadline"),
                ("redeemed_shares", "shares redeemed"),
                ("redemption_deadline", "redemption deadline"),
                ("post_close_ticker", "post-close ticker"),
            ):
                if event.get(key) is not None and not (
                    key == "new_deadline" and event.get("date_estimated")
                ):
                    parts.append(f"{label} {event[key]}")
            if event.get("redeemed_pct") is not None and not event.get("percent_basis"):
                parts.append(f"redemptions {event['redeemed_pct']:.1%}")
            inference = (
                f"Estimated redemptions {event['redeemed_pct']:.1%} using prior disclosed redeemable shares."
                if event.get("percent_basis")
                else None
            )
            if event.get("date_estimated"):
                inference = f"Estimated deadline {event['new_deadline']} from the authorized program and funding month."
            item = alert(
                row,
                kind,
                source["accession"],
                headline,
                ". ".join(parts) + ".",
                source,
                event["known_date"],
                severity=severity,
                inference=inference,
            )
            alerts[item["alert_id"]] = item
        deadline = row["deadline"]
        if "deadline_lt_60d" in row["flags"] and deadline.get("source"):
            item = alert(
                row,
                "DEADLINE_LT_60",
                deadline["date"],
                "Deadline within 60 days",
                f"The deadline basis is {deadline['basis']}.",
                deadline["source"],
                day,
                inference=f"Deadline {deadline['date']} is {deadline['days_left']} calendar days away.",
            )
            alerts[item["alert_id"]] = item
        if state.get("filings_today") is False and not state["errors"]:
            for role, q in (
                ("right", (row["right"] or {}).get("quote")),
                ("common", row["common"]["quote"]),
            ):
                if (
                    not q
                    or q.get("last_trade_date") != day
                    or not q.get("prev_close")
                    or not q.get("prev_close_date")
                    or sessions_elapsed(q["prev_close_date"], day) != 1
                    or not row.get("status_source")
                ):
                    continue
                move = q["price"] / q["prev_close"] - 1
                if abs(move) >= config["alert_move_fraction"]:
                    item = alert(
                        row,
                        "PRICE_MOVE_NO_FILING",
                        f"{day}:{role}",
                        f"{role.title()} moved {move:+.1%}",
                        f"Delayed {role} close moved {move:+.1%}. EDGAR shows no new submission dated today through the cutoff.",
                        row["status_source"],
                        day,
                        inference="Associated filing is background evidence for the issuer.",
                        price_source=q["source"],
                    )
                    alerts[item["alert_id"]] = item
    return sorted(
        alerts.values(), key=lambda item: (item["date"], item["ticker"], item["kind"])
    ), sorted(
        event_list.values(),
        key=lambda item: (item["known_date"], item["ticker"], item["kind"]),
    )


def build_feed(rows, alerts, events, health, excluded, as_of, stamp):
    coverage = Counter(flag for row in rows for flag in row["flags"])
    live = [row for row in rows if row["status"] not in {"closed", "liquidated"}]
    return {
        "schema_version": "spac_tracker.v1",
        "title": "SPAC rights and warrants tracker",
        "generated_at": stamp,
        "as_of": as_of,
        "definition": "US-listed SPACs and traced de-SPACs with listed or filed rights or warrants.",
        "caption": "Delayed closes and research calculations. Filing facts cite SEC accession numbers.",
        "policy": {
            "research_only": True,
            "trade_authority": False,
            "borrow_source": "manual IBKR CSV",
            "borrow": "Historical indications only. Missing or stale records are unknown.",
            "covered_call_rule": "UNKNOWN",
            "prices": "Delayed USD closes; diagnostic",
            "iv": "Optional model inputs where sourced.",
        },
        "sources": {
            "universe": DIRECTORIES,
            "terms": SEC_DATA,
            "prices": MARKET_BASE,
            "options": OPTIONS_BASE,
            "sec_user_agent": "Magis research (declared SEC contact)",
        },
        "rows": rows,
        "alerts": alerts,
        "events": events,
        "excluded": excluded,
        "summary": {
            "rows": len(rows),
            "by_lane": dict(Counter(row["lane"] for row in rows)),
            "flag_counts": dict(coverage),
            "excluded": len(excluded),
            "spacs": len(live),
            "with_rights": sum(row["has_right"] for row in live),
            "spac_rights_listed": sum(bool(row["tickers"]["right"]) for row in live),
            "spac_warrants_listed": sum(
                bool(row["tickers"]["warrant"]) for row in live
            ),
            "despac_warrants_listed": sum(
                row["status"] == "closed" and bool(row["tickers"]["warrant"])
                for row in rows
            ),
            "announced": sum(
                row["status"] in {"announced", "approved", "vote_set"} for row in live
            ),
            "signed_deals": sum(
                row["status"] in {"announced", "approved", "vote_set"} for row in live
            ),
            "deadline_lt_60": coverage["deadline_lt_60d"],
            "alerts": len(alerts),
            "with_ratio": sum(
                bool(row["right"] and row["right"]["ratio"]) for row in live
            ),
            "with_deadline": sum(bool(row["deadline"]["date"]) for row in live),
            "with_trust": sum(row["trust_per_share"] is not None for row in live),
            "with_common_price": sum(
                relevant_price(row["common"]["quote"]) is not None for row in rows
            ),
            "with_right_price": sum(
                bool(row["right"] and row["right"]["price"] is not None) for row in live
            ),
            "with_borrow": sum(bool(row["borrow"]) for row in rows),
            "options_listed": sum(row["options_listed"] is True for row in rows),
        },
        "health": health,
    }


def validate_feed(feed):
    schema = read_json(ROOT / "tests/spac_tracker.schema.json")
    Draft202012Validator(schema, format_checker=FormatChecker()).validate(feed)


def tracker_rows(rows):
    """Keep point-in-time bar windows in local snapshots, outside the dashboard feed."""
    result = []
    for row in rows:
        reduced = row.copy()
        for role in ("common", "unit", "right", "warrant"):
            value = row.get(role)
            if value and value.get("quote"):
                reduced[role] = {
                    **value,
                    "quote": {
                        key: field
                        for key, field in value["quote"].items()
                        if key != "bars"
                    },
                }
        result.append(reduced)
    return result


def snapshot(path, feed, cutoff, config, *, correction=None):
    record = {
        "schema_version": "spac_daily.v1",
        "date": feed["as_of"],
        "generated_at": feed["generated_at"],
        "cutoff": iso_time(cutoff),
        "config": config,
        "feed": {key: value for key, value in feed.items() if key != "rows"},
        "rows": [
            {
                "id": row["id"],
                "cik": row["cik"],
                "tickers": row["tickers"],
                "common_price": relevant_price(row["common"]["quote"]),
                "right_price": (row["right"] or {}).get("price"),
                "warrant_price": (row["warrant"] or {}).get("price"),
                "trust_per_share": row["trust_per_share"],
                "deal_status": row["deal"]["status"],
                "deadline": row["deadline"]["date"],
                "flags": row["flags"],
            }
            for row in feed["rows"]
        ],
        "research_rows": feed["rows"],
    }
    if correction:
        record["correction_of"] = correction
    write_json(path, record, once=True)
    return read_json(path)


def feed_from_snapshot(value):
    return {**value["feed"], "rows": tracker_rows(value["research_rows"])}


def render_csv(feed):
    columns = (
        "ticker",
        "company",
        "spac_id",
        "status",
        "right_ticker",
        "warrant_ticker",
        "right_fraction",
        "common_price",
        "right_price",
        "warrant_price",
        "trust_per_share",
        "deadline",
        "breakeven_close_prob",
        "accession",
        "source_url",
        "flags",
    )
    stream = io.StringIO()
    writer = csv.DictWriter(stream, columns, lineterminator="\n")
    writer.writeheader()
    for row in feed["rows"]:
        writer.writerow(
            {
                "ticker": row["ticker"],
                "company": row["company"],
                "spac_id": row["spac_id"],
                "status": row["status"],
                "right_ticker": row["tickers"].get("right"),
                "warrant_ticker": row["tickers"].get("warrant"),
                "right_fraction": (row["right"] or {}).get("ratio"),
                "common_price": relevant_price(row["common"]["quote"]),
                "right_price": (row["right"] or {}).get("price"),
                "warrant_price": (row["warrant"] or {}).get("price"),
                "trust_per_share": row["trust_per_share"],
                "deadline": row["deadline"]["date"],
                "breakeven_close_prob": (row["hedge"] or {}).get(
                    "breakeven_close_prob"
                ),
                "accession": (
                    row.get("status_source") or row["fact_sources"].get("terms") or {}
                ).get("accession"),
                "source_url": row["evidence_url"],
                "flags": "|".join(row["flags"]),
            }
        )
    return stream.getvalue().encode("utf-8")


def render_digest(output, day, alerts):
    if not alerts:
        return
    lines = [f"# SPAC desk digest draft · {day}", ""]
    for alert in alerts:
        inference = f" INFERENCE — {alert['inference']}" if alert["inference"] else ""
        price = (
            f" [Delayed quote]({alert['price_source']})"
            if alert.get("price_source")
            else ""
        )
        lines.append(
            f"- {alert['ticker']} · FACT — {alert['fact']}{inference} [{alert['accession']}]({alert['source_url']}){price}"
        )
    atomic_bytes(output, ("\n".join(lines) + "\n").encode("utf-8"))
