"""Broker truth from IBKR Flex. No Gateway, no client ID, no polling.

This is the replacement for the collector that was masked on 2026-08-25 for
reconnect-storming the Gateway shared with the live SPX 0DTE executor
(CLAUDE.md rule 9). The difference is structural, not a tuning change:

  * Flex is an HTTPS report service. It cannot contend with SPX for a Gateway
    socket, an API client id, or a market-data line, because it uses none of
    them. There is no failure mode here that reaches the executor.
  * It reads XML that already exists on disk. ls-algo fetches these files once
    a day for its own accounting, so this path adds *zero* IBKR requests --
    not a smaller number of them, zero.
  * It runs once, after the close, and exits. Nothing is held open between runs.

It also removes the FX problem rather than fixing it. Flex states
`fxRateToBase` on every position row, so nothing is inferred; the collector had
to derive a rate from marketValue / (position x price) and got ~1.0 for every
foreign holding, publishing yen at dollar magnitudes.

A positions-only file stays `complete: false`. The read model serves only
complete runs, so publishing positions without a stated net liquidation would
put a positions book behind a cockpit that shows NAV and margin, and those
tiles would then be silently empty forever.

When the same file contains `EquitySummaryByReportDateInBase` (or a
`ChangeInNAV` row that states ending value), those stated amounts become
account values and the snapshot is complete. Margin tags stay absent until a
Flex section actually states them. Adding that equity-summary section is a
Client Portal change to the positions query; this path only reads the XML
already on disk.

An equity summary is one row *per report date*, and a query whose period spans
more than one day carries several. The NAV is the one at the latest report
date -- not the first row in the file, which is the oldest when IBKR lists them
in ascending order. The same holds for several ChangeInNAV rows.

The snapshot declares itself `completeness.feed = "flex_eod"` with the
statement's session date, so the read model can judge its age against the
next expected session close instead of the dead collector's two-hour clock.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from .flex import flex_date, parse_flex_file
from .publisher import publish_payload
from .allocation_policy import classify_policy_position, load_ls_universe, load_drew_symbols, load_rs_symbol_claims
from _system.trading.sleeves.strategy_ownership import configured_registry, annotate_lots, digest
from _system.trading.sleeves.symbol_claims import SymbolClaims


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _decimal(value: Any) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None


def _text(value: Decimal | None) -> str | None:
    return None if value is None else format(value, "f")


def file_age_hours(path: Path, now: float | None = None) -> float:
    import time

    return ((now or time.time()) - path.stat().st_mtime) / 3600.0


def build_account_snapshot(
    positions_xml: Path, *, account_alias: str, base_currency: str = "USD",
    source_run_id: str | None = None, rs_claims: SymbolClaims | None = None,
) -> dict[str, Any]:
    """An account_snapshot.v1 envelope sourced entirely from Flex.

    Deliberately reuses the existing schema rather than inventing a Flex-shaped
    one: every consumer -- the read model, the risk endpoint, the allocation
    ledger -- already speaks it, and a parallel schema would mean two code paths
    that can disagree about the same account.

    ``rs_claims`` is reverse-split's symbol claims (read from
    ``IB_ACCOUNT_SYMBOL_CLAIMS_DIR`` when omitted). They are judged at the
    statement's session date, and when configured the effective set rides in
    ``completeness.symbol_claims`` so hosts without the file (the edge) see
    what the lots were attributed against.
    """
    parsed = parse_flex_file(positions_xml, account_alias=account_alias)
    claims = (rs_claims if rs_claims is not None else load_rs_symbol_claims()).for_snapshot(
        session_date=parsed.get("session_date"),
    )
    claims_summary = {claims.system: claims.summary()} if claims.configured else {}
    registry = configured_registry(account=account_alias, through=parsed["session_date"])
    snapshot_run = parsed["source_run_id"]
    if registry:
        # Retrying an evidence version must preserve its snapshot identity.
        parsed["as_of"] = registry.payload["prepared_at"]
        snapshot_run += "-" + registry.version[:20]
    if claims_summary:
        # A previously ingested Flex statement can acquire newer ownership
        # evidence. Keep retries identical and versions independently auditable.
        snapshot_run += "-claims-" + digest(claims_summary)[:20]
    rows: list[dict[str, Any]] = []
    untranslated = 0

    # Flex reports at LOT level: 5,804 rows for roughly 495 instruments, with
    # the same conId repeated once per tax lot. `portfolio_positions` is keyed
    # (source_run_id, account_alias, conid, model_code), so inserting lots
    # directly would collide on the primary key and fail the whole batch. Lots
    # are summed into one position per contract here -- quantity and value add,
    # and average cost is recomputed from the summed cost so it stays a real
    # weighted average rather than the mean of per-lot averages.
    for row in _fold_lots(parsed["positions"]):
        conid = int(row.get("conid") or 0)
        if conid <= 0:
            # A position with no conId cannot be reconciled or allocated. Count
            # it rather than dropping it silently.
            untranslated += 1
            continue
        currency = str(row.get("currency") or base_currency).upper()
        quantity = _decimal(row.get("quantity")) or Decimal(0)
        native_value = _decimal(row.get("market_value"))
        rate = _decimal(row.get("fx_rate_to_base"))
        sec_type = str(row.get("sec_type") or "STK").upper()

        if currency == base_currency:
            fx_rate, fx_source = Decimal(1), "identity"
        elif rate is not None and rate > 0:
            fx_rate, fx_source = rate, "ibkr_flex_rate"
        else:
            fx_rate, fx_source = None, "fx_unavailable"
            untranslated += 1

        base_value = None if (native_value is None or fx_rate is None) else native_value * fx_rate
        unrealized_native = _decimal(row.get("unrealized_pnl"))
        unrealized_base = None if (unrealized_native is None or fx_rate is None) else unrealized_native * fx_rate
        cost = _decimal(row.get("cost_basis"))

        rows.append({
            "account_alias": account_alias, "conid": conid,
            "model_code": row.get("model_code") or "",
            "symbol": str(row.get("symbol") or ""),
            "local_symbol": row.get("local_symbol") or None,
            "description": row.get("description") or None,
            "sec_type": sec_type, "currency": currency,
            "native_currency": currency, "base_currency": base_currency,
            "quantity_unit": "contracts" if sec_type in {"OPT", "FOP"} else "shares",
            "exchange": row.get("exchange") or None,
            "expiry": row.get("expiry") or None,
            "strike": row.get("strike") or None,
            "right": row.get("right") or None,
            "multiplier": row.get("multiplier") or None,
            "quantity": _text(quantity),
            "average_cost": _text(cost / quantity) if cost is not None and quantity else None,
            "average_cost_native": _text(cost / quantity) if cost is not None and quantity else None,
            "mark": row.get("mark"), "mark_native": row.get("mark"),
            "market_value": _text(native_value), "market_value_native": _text(native_value),
            # The envelope requires a decimal here even when the row cannot be
            # translated; fx_source and quality are what forbid using it as base.
            "market_value_base": _text(base_value if base_value is not None else native_value),
            "fx_rate_to_base": _text(fx_rate), "fx_as_of": parsed["as_of"], "fx_source": fx_source,
            "unrealized_pnl": _text(unrealized_native),
            "unrealized_pnl_base": _text(unrealized_base if unrealized_base is not None else unrealized_native),
            "realized_pnl": None, "daily_pnl": None,
            "source": "ibkr_flex", "as_of": parsed["as_of"],
            "quality": "estimated" if fx_source == "fx_unavailable" and quantity else "settled",
        })

    warnings: list[str] = []
    account_values = _account_values(parsed, base_currency=base_currency, warnings=warnings)
    has_nav = any(row["tag"] == "NetLiquidation" for row in account_values)
    ownership = None
    if registry:
        ownership = {"version": registry.version, "through": registry.payload["through"],
                     "allocations": _owned_allocations(parsed, registry, account_alias, base_currency, claims)}
    if parsed.get("session_date") is None:
        # Flagged, never papered over: without a readable session date the edge
        # can only judge freshness from ingest time, and says so.
        warnings.append(f"session date unreadable: {parsed.get('session_date_raw')!r}")
    if claims.unreadable:
        # Surfaced, never silently "no claims": lots on the last good copy's
        # names are reverse_split, and every other unproven short is an
        # ownership review, until the file reads again.
        warnings.append(
            f"{claims.system} symbol claims unreadable; attributed against the "
            f"{'last good copy' if claims.source == 'last_good' else 'no copy at all'}: {claims.error}"
        )
    return {
        "schema_version": "account_snapshot.v1",
        "source_run_id": source_run_id or snapshot_run,
        "account_alias": account_alias,
        "gateway_session_id": None,
        "as_of": parsed["as_of"], "base_currency": base_currency,
        # Complete only when the file states a net liquidation. A positions-only
        # file has no NAV to put in the cockpit, and inventing one from marked
        # positions would hide that the equity summary is still missing.
        "complete": has_nav,
        "completeness": {
            "positions": True, "account_summary": has_nav, "open_orders": False, "pnl": False,
            # Read by the edge (snapshotFreshness in _lib/portfolio.js): an
            # end-of-day statement is fresh until the next session's statement
            # is due, not for two hours.
            "feed": "flex_eod",
            "session_date": parsed["session_date"],
            **({"ownership_required": True, "ownership": ownership} if ownership else {}),
            # Only when this host is configured for claims, so a host without
            # reverse-split publishes exactly what it did before.
            **({"symbol_claims": claims_summary} if claims_summary else {}),
            "note": (
                "Flex equity summary states net liquidation. Margin tags are absent until a Flex section states them."
                if has_nav else
                "Flex positions query carries no equity summary; add one in Client Portal for account values."
            ),
            **({"warnings": warnings} if warnings else {}),
        },
        "account_values": account_values,
        "positions": rows,
        "open_orders": [],
        "flex": {
            "session_date": parsed["session_date"],
            "position_rows": len(rows),
            "untranslated_rows": untranslated,
        },
    }


def _owned_allocations(parsed, registry, account, base_currency, rs_claims=None):
    """Split BEFORE folding: cost/P&L follow broker lots, not a quantity ratio."""
    from collections import defaultdict
    groups = defaultdict(list)
    ls_symbols, drew_symbols = load_ls_universe(), load_drew_symbols()
    for row in annotate_lots(parsed["positions"], registry, account=account):
        policy = classify_policy_position(row, ls_symbols=ls_symbols, drew_symbols=drew_symbols, rs_claims=rs_claims)
        groups[(row["conid"], row.get("model_code") or "", policy.owner, policy.strategy)].append(row)
    allocations = []
    for (conid, model, owner, strategy), lots in sorted(groups.items()):
        quantity = sum((Decimal(str(r["quantity"])) for r in lots), Decimal(0))
        cost = sum((Decimal(str(r.get("cost_basis") or 0)) for r in lots), Decimal(0))
        value = sum((Decimal(str(r.get("market_value") or 0)) for r in lots), Decimal(0))
        pnl = sum((Decimal(str(r.get("unrealized_pnl") or 0)) for r in lots), Decimal(0))
        rates = [Decimal(1) if r.get("currency") == base_currency else _decimal(r.get("fx_rate_to_base")) for r in lots]
        translated = all(rate is not None and rate > 0 for rate in rates)
        base_value = sum((Decimal(str(r.get("market_value") or 0)) * rate for r, rate in zip(lots, rates)), Decimal(0)) if translated else None
        base_pnl = sum((Decimal(str(r.get("unrealized_pnl") or 0)) * rate for r, rate in zip(lots, rates)), Decimal(0)) if translated else None
        allocations.append({"conid": conid, "model_code": model, "owner": owner, "strategy": strategy,
            "quantity_decimal": _text(quantity), "confidence": "authoritative",
            "position": {"quantity_decimal": _text(quantity), "average_cost_decimal": _text(cost / quantity) if quantity else None,
                "average_cost_native_decimal": _text(cost / quantity) if quantity else None,
                "market_value_decimal": _text(value), "market_value_native_decimal": _text(value),
                "market_value_base_decimal": _text(base_value), "unrealized_pnl_decimal": _text(pnl),
                "unrealized_pnl_base_decimal": _text(base_pnl)}})
    return allocations


def publish_flex_snapshot(
    ledger: Any, *, positions: Path, account_alias: str, url: str = "",
    cash: Path | None = None, trades: Path | None = None,
    stale_hours: int = 30, dry_run: bool = False, token: str | None = None,
) -> dict[str, Any]:
    """Ingest locally, then publish. Refuses a stale file rather than republishing it.

    Freshness is read off the file's mtime, not off this run succeeding. A
    producer that stops writing leaves a well-formed file behind, and
    republishing it forever presents a frozen book as current -- the failure
    that let a podcast catalog sit at 3,561 episodes while the page called it
    live, and the same failure the strategy publisher guards against.
    """
    import os

    if not positions.exists():
        return {"published": False, "reason": f"{positions} does not exist"}
    age = file_age_hours(positions)
    if age > stale_hours:
        return {
            "published": False,
            "reason": f"flex positions file is {age:.1f}h old (> {stale_hours}h); not republishing stale state",
            "session_date": None,
        }

    # The last good claims copy sits beside the ledger, so a oneshot run can
    # still attribute against it when the RS file is unreadable.
    ledger_path = getattr(ledger, "path", None)
    payload = build_account_snapshot(positions, account_alias=account_alias, rs_claims=load_rs_symbol_claims(
        last_good_dir=Path(ledger_path).parent / "symbol-claims" if ledger_path else None,
    ))
    if url and not dry_run and not payload["completeness"].get("ownership_required"):
        raise ValueError("ownership registry required for publication; prepare realized sync before publishing positions")
    result: dict[str, Any] = {
        "session_date": payload["completeness"]["session_date"],
        "position_rows": payload["flex"]["position_rows"],
        "untranslated_rows": payload["flex"]["untranslated_rows"],
        "age_hours": round(age, 2),
        "complete": payload["complete"],
        "gateway_contacted": False,
        **({"symbol_claims": payload["completeness"]["symbol_claims"]}
           if payload["completeness"].get("symbol_claims") else {}),
    }
    ledger.ingest_account_snapshot(payload)
    if dry_run or not url:
        result["published"] = False
        result["reason"] = "dry run" if dry_run else "no ingest url configured"
        return result
    response = publish_payload(url, token or os.environ.get("PORTFOLIO_INGEST_TOKEN", ""), payload)
    result["published"] = True
    result["response"] = response
    return result


_GROSS_LEGS = (
    "stockLong", "stockShort", "optionsLong", "optionsShort",
    "bondsLong", "bondsShort", "commoditiesLong", "commoditiesShort",
)


def _in_base(currency: str | None, base_currency: str) -> bool:
    code = str(currency or "").upper()
    return code in {base_currency.upper(), "BASE", ""}


def _value_row(tag: str, amount: Decimal, *, currency: str, as_of: str) -> dict[str, Any]:
    return {
        "tag": tag,
        "value": _text(amount),
        "currency": currency,
        "segment": None,
        "model_code": None,
        "source": "ibkr_flex",
        "as_of": as_of,
    }


def _account_values(parsed: dict[str, Any], *, base_currency: str,
                    warnings: list[str] | None = None) -> list[dict[str, Any]]:
    """Map a stated equity summary onto the account-value tags the cockpit reads.

    Margin tags are not invented. Flex states them only when the query includes
    a section that carries them, and this query does not.
    """
    as_of = parsed["as_of"]
    summaries = [
        row for row in parsed.get("equity_summaries") or []
        if _in_base(row.get("currency"), base_currency) and _decimal(_pick_amount(row, "total")) is not None
    ]
    if summaries:
        # The latest report date, not the first row: a multi-day period lists
        # every date, oldest first.
        row = _latest(summaries, ("reportDate", "toDate", "date"), parsed.get("date_order"), warnings)
        currency = base_currency
        values = [_value_row("NetLiquidation", _decimal(_pick_amount(row, "total")), currency=currency, as_of=as_of)]
        cash = _decimal(_pick_amount(row, "cash"))
        if cash is not None:
            values.append(_value_row("TotalCashValue", cash, currency=currency, as_of=as_of))
        legs = [_decimal(row.get(name)) for name in _GROSS_LEGS]
        stated = [abs(amount) for amount in legs if amount is not None]
        if stated:
            values.append(_value_row("GrossPositionValue", sum(stated, Decimal(0)), currency=currency, as_of=as_of))
        return values

    navs = [
        row for row in parsed.get("nav_rows") or []
        if _decimal(row.get("net_liquidation")) is not None and _in_base(row.get("currency"), base_currency)
    ]
    if navs:
        row = _latest(navs, ("to_date",), parsed.get("date_order"), warnings)
        values = [_value_row("NetLiquidation", _decimal(row.get("net_liquidation")), currency=base_currency, as_of=as_of)]
        cash = _decimal(row.get("cash"))
        if cash is not None:
            values.append(_value_row("TotalCashValue", cash, currency=base_currency, as_of=as_of))
        return values
    return []


def _report_date_key(raw: Any, order: str | None = None) -> str:
    """A sortable ISO date for any Flex date format (see flex.flex_date), or ''.

    '' sorts before every real date, so a row that states its date always beats
    one that does not.
    """
    return flex_date(raw, order) or ""


def _latest(rows: list[dict[str, Any]], date_keys: tuple[str, ...], order: str | None = None,
            warnings: list[str] | None = None) -> dict[str, Any]:
    """The row with the latest stated date; later in the file wins a tie.

    When some rows state a date that cannot be read -- above all a dd/MM vs
    MM/dd question the statement never settles -- sorting on the readable ones
    alone could pick an older row, so the file's own order decides (IBKR lists
    report dates ascending) and a warning says so.
    """
    raw = [_pick_amount(row, *date_keys) for row in rows]
    keys = [_report_date_key(value, order) for value in raw]
    unreadable = [value for value, key in zip(raw, keys) if value not in (None, "") and not key]
    if unreadable:
        if warnings is not None:
            warnings.append(
                f"report dates not readable ({', '.join(map(str, unreadable[:3]))}); took the last row in file order"
            )
        return rows[-1]
    return max(enumerate(rows), key=lambda item: (keys[item[0]], item[0]))[1]


def _pick_amount(row: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        value = row.get(key)
        if value not in (None, ""):
            return value
    return None


def _fold_lots(lots: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One row per (conid, model_code), summing the tax lots underneath it."""
    folded: dict[tuple[int, str], dict[str, Any]] = {}
    for lot in lots:
        conid = int(lot.get("conid") or 0)
        key = (conid, str(lot.get("model_code") or ""))
        target = folded.get(key)
        if target is None:
            folded[key] = dict(lot)
            continue
        for field in ("quantity", "market_value", "cost_basis", "unrealized_pnl"):
            left, right = _decimal(target.get(field)), _decimal(lot.get(field))
            if left is None and right is None:
                continue
            target[field] = _text((left or Decimal(0)) + (right or Decimal(0)))
        # mark, fx rate and identity are per-contract, not per-lot, so the first
        # lot's values already describe the position. Taking a "sum" of a price
        # would be meaningless.
    return list(folded.values())
