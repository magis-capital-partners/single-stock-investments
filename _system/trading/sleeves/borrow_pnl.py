"""Reconcile stock borrow to Flex and allocate it across the broker's short lots.

This is an economic overlay. Broker P&L, cost, ownership and trade dates stay
immutable. No price feed or trading client is used.
"""
from __future__ import annotations

import calendar
import hashlib
import io
import json
import re
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from .realized import decimal, digest, text
from ..portfolio_hub.flex import flex_date

ZERO = Decimal(0)
SHARES = {"STK", "ETF"}
SCALE = Decimal("0.000000000001")


def required(value):
    amount = decimal(value)
    if amount is None:
        raise ValueError("Missing or invalid Flex amount")
    return amount


def number(value):
    return text(Decimal(value).quantize(SCALE).normalize()) if value is not None else None


def key(row):
    return (str(row["conid"]), row.get("model") or row.get("model_code") or "", row["currency"])


def read_statement(path: Path, account: str, section: str):
    """One complete report per non-overlapping statement window.

    A subsequent YTD file replaces the prior window, including deleted rows.
    Repeated Po/Re entries inside one report are all real signed components.
    """
    raw = path.read_bytes()
    if len(raw) > 200_000_000 or b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
        raise ValueError("Invalid Flex evidence")
    statement = None
    found = False
    rows = []
    tags = {"HardToBorrowDetails": {"HardToBorrowDetail", "BorrowFeeDetail"},
            "CashTransactions": {"CashTransaction", "CorporateAction"}}
    for event, elem in ET.iterparse(io.BytesIO(raw), events=("start", "end")):
        tag = elem.tag.rsplit("}", 1)[-1]
        if event == "start":
            if tag == "FlexStatement":
                if statement is not None or elem.get("accountId") != account:
                    raise ValueError("Unexpected borrow statement account")
                statement = dict(elem.attrib)
            if tag == section or (section == "HardToBorrowDetails" and tag == "BorrowFeeDetails"):
                found = True
            continue
        if tag in tags[section]:
            if not statement or elem.get("accountId", account) != account:
                raise ValueError("Unexpected fee row account")
            rows.append((tag, dict(elem.attrib)))
        elem.clear()
    if not found or not statement:
        raise ValueError("Missing required Flex section")
    start, end = (flex_date(statement.get(k)) for k in ("fromDate", "toDate"))
    if not start or not end or end < start:
        raise ValueError("Invalid borrow report period")
    return {"from": start, "through": end, "sha256": hashlib.sha256(raw).hexdigest()}, rows


def statements(paths, account, section, through):
    previous = None
    for path in paths:
        meta, rows = read_statement(path, account, section)
        if previous and date.fromisoformat(meta["from"]) != previous + timedelta(days=1):
            raise ValueError("Gap or overlap in borrow statement windows")
        previous = date.fromisoformat(meta["through"])
        yield meta, rows
    if previous is None or previous.isoformat() != through:
        raise ValueError("Stale or missing borrow statement")


def read_charges(fees, cash, account, through):
    """Return positive costs, preserving daily FX and actual reversals."""
    months, payments = Counter(), Counter()
    daily = defaultdict(lambda: [ZERO, ZERO, ZERO])
    sources, exchanges = [], defaultdict(list)
    last_day = None
    components = 0
    for meta, rows in statements(fees, account, "HardToBorrowDetails", through):
        sources.append(meta)
        for _, row in rows:
            day = flex_date(row.get("valueDate"))
            if not day or day > through or row.get("assetCategory") not in SHARES or not row.get("conid"):
                raise ValueError("Invalid borrow identity or date")
            currency = row["currency"]
            fx = Decimal(1) if currency == "USD" else required(row.get("fxRateToBase"))
            qty, cost = required(row.get("quantity")), -required(row.get("borrowFee"))
            if fx <= 0 or qty < 0 or row.get("code", "") not in {"", "Po", "Re"}:
                raise ValueError("Unrecognized borrow component")
            line = daily[key(row), day]
            line[0] += -qty if row.get("code") == "Re" else qty
            line[1] += cost
            line[2] += cost * fx
            months[currency, day[:7]] += cost
            components += 1
            last_day = max(day, last_day or day)
    first = sources[0]["from"]
    for meta, rows in statements(cash, account, "CashTransactions", through):
        sources.append(meta)
        for tag, row in rows:
            if tag == "CorporateAction":
                if row.get("code") or not row.get("conid"):
                    continue
                effective = flex_date(row.get("reportDate"))
                if row.get("type") in {"TC", "RS", "FS"} and row.get("actionID") and effective:
                    exchanges[row["actionID"], effective].append(row)
                continue
            match = re.search(r"\bBORROW FEES FOR ([A-Z]{3})-(\d{4})$", row.get("description", "").upper())
            if match:
                month = list(calendar.month_abbr).index(match[1].title())
                payments[row["currency"], f"{match[2]}-{month:02d}"] -= required(row["amount"])
    # Reconcile only fully covered months. An EOD report can include the
    # prior weekend and the most recent month may have no cash posting yet.
    checked, unposted = [], []
    for k in sorted(months.keys() | payments.keys()):
        if k[1] < first[:7] or k[1] >= through[:7]:
            continue
        if k not in payments and k[1] == (date.fromisoformat(through).replace(day=1) - timedelta(days=1)).isoformat()[:7]:
            unposted.append(k)
            continue
        if payments[k] != months[k]:
            raise ValueError(f"Borrow cash mismatch for {k[0]} {k[1]}")
        checked.append({"currency": k[0], "month": k[1], "posted": number(payments[k]),
                        "detail": number(months[k])})
    links = {}
    for (_, day), pair in exchanges.items():
        # A matched stock-for-stock conversion carries cost with the shares.
        legs = Counter()
        for r in pair:
            legs[key(r)] += required(r["quantity"])
        if len(legs) != 2 or len({k[1:] for k in legs}) != 1:
            continue
        old, new = sorted(legs, key=legs.get, reverse=True)
        if legs[old] > 0 > legs[new] and new not in links:
            if all(required(x.get("fifoPnlRealized") or "0") == 0 for x in pair):
                links[new] = (day, old, legs[old], -legs[new])
    return {"daily": dict(daily), "links": links,
            "audit": {"from": first, "through": through, "fee_through": last_day,
                      "sources": sources, "checked_months": len(checked), "postings": checked,
                      "unposted": unposted,
                      "components": components, "security_days": len(daily)}}


def category(row):
    if (row.get("record_kind") == "cancellation_adjustment" and row.get("lot_matched")
            and row["sec_type"] in SHARES and (decimal(row.get("quantity")) or ZERO) < 0):
        # The broker retained this tax realization on the original execution.
        # Only matched lots are eligible and the loan must still reconcile.
        return "short"
    if row.get("event_type") == "CorporateAction":
        return "action"
    if row.get("record_kind") != "closure":
        return "other"
    if row["sec_type"] in ("OPT", "FOP"):
        return "option"
    if row.get("covered_quantity"):
        return "short"
    if row["sec_type"] not in SHARES or not decimal(row.get("quantity")):
        return "other"
    # A Closed Lot signs the original position. A closing execution signs
    # the opposite leg. Treating both as buys would invert most of the book.
    return "short" if (required(row["quantity"]) < 0) == bool(row.get("lot_matched")) else "long"


def split_amount(total, weights):
    """Cumulative rounding conserves the entire reported charge."""
    denominator = sum(weights, ZERO)
    allocated = running = ZERO
    for index, weight in enumerate(weights):
        running += weight
        target = total if index + 1 == len(weights) else (total * running / denominator).quantize(SCALE)
        yield target - allocated
        allocated = target


def make_lots(history, snapshot, events, open_rows, charges, details=None):
    starts, by_day = {}, defaultdict(set)
    fills = {}
    for event in events:
        fills[event["event_id"]] = event
        if event["sec_type"] in SHARES and event.get("is_open") and event.get("settlement_date"):
            contract = key(event)
            by_day[contract, event["trade_date"]].add(event["settlement_date"])
            if event.get("transaction_id"):
                starts[contract, event["transaction_id"]] = event["settlement_date"]

    lots = defaultdict(list)
    def add(contract, target, qty, opened, opening_tx, end=None, seen=()):
        # Follow the paired corporate action legs backwards. Retain the
        # quantity in force on each value date, including fractional covers.
        link = charges["links"].get(contract)
        if link and opened and opened < link[0] and (not end or link[0] <= end or
                                                   (contract, opening_tx) not in starts):
            day, old, old_qty, new_qty = link
            if contract in seen:
                raise ValueError("Cyclic short exchange")
            previous = add(old, target, qty * old_qty / new_qty, opened, opening_tx,
                           min(end, day) if end else day, (*seen, contract))
            target["predecessor"] = old[0]
            start = max(day, previous["start"]) if previous["start"] else None
        else:
            start = starts.get((contract, opening_tx))
            candidates = by_day[contract, opened]
            if not start and len(candidates) == 1:
                start = next(iter(candidates))
            if not start and opened and opened < charges["audit"]["from"]:
                start = opened  # carried shares, earlier cost explicitly incomplete
        lot = {"target": target, "owner": target["owner"], "qty": qty,
               "start": start, "end": end, "opened": opened}
        lots[contract].append(lot)
        return lot

    for row in history["records"]:
        if not row.get("lot_matched") and row.get("record_kind") == "closure" and row["sec_type"] in SHARES:
            parts = [p for p in (details or {}).get(row.get("transaction_id"), ())
                     if decimal(p.get("quantity")) != ZERO]
            if parts and all(p.get("buySell") == "BUY" and key(p) == key(row)
                             and decimal(p["quantity"]) is not None and decimal(p["quantity"]) < 0
                             and decimal(p["fifoPnlRealized"]) is not None for p in parts):
                qty = -sum(required(p["quantity"]) for p in parts)
                # Broker lot fragments are printed to six decimals. Only use
                # the details for fee weights, never replace execution P&L.
                tolerance = Decimal("0.000001") * len(parts)
                fill = fills.get(row["event_id"], {})
                fill_qty = decimal(fill.get("quantity"))
                qty_ok = fill_qty and fill_qty > 0 and (
                    qty <= fill_qty + tolerance if row.get("is_open") else abs(qty - fill_qty) <= tolerance)
                if qty_ok:
                    row["covered_quantity"] = number(qty)
                    # Wash-sale P&L can differ from economic lot P&L. This
                    # never changes owner or redistributes execution P&L.
                    if all(decimal(p.get("cost")) is not None for p in parts):
                        row["covered_basis"] = number(-sum(required(p["cost"]) for p in parts))
                    elif not row.get("is_open"):
                        row["covered_basis"] = row.get("cost_basis")
                    for p in parts:
                        add(key(row), row, -required(p["quantity"]), flex_date(p.get("openDateTime")),
                            p.get("openingTransactionID"), row.get("settlement_date") or "")
                    continue
        if category(row) != "short":
            continue
        add(key(row), row, abs(required(row["quantity"])), row.get("opening_date"),
            row.get("opening_transaction_id"), row.get("settlement_date") or "")
    owners = defaultdict(set)
    for allocation in snapshot["completeness"]["ownership"]["allocations"]:
        if required(allocation["quantity_decimal"]) < 0:
            owners[str(allocation["conid"]), allocation["model_code"]].add(allocation["owner"])
    opened = []
    for row in open_rows:
        if row["sec_type"] not in SHARES or required(row["quantity"]) >= 0:
            continue
        contract = key(row)
        pool = owners[contract[:2]]
        owner = next(iter(pool)) if len(pool) == 1 else row.get("_lot_owner", "unallocated")
        item = dict(row, owner=owner, trade_date=None, realized_usd=None)
        opened.append(item)
        add(contract, item, -required(row["quantity"]), flex_date(row.get("openDateTime")),
            row.get("originatingTransactionID"))
    return lots, opened


def allocate(lots, charges):
    """Allocate each actual fee once, over the settled slices on its value date."""
    audit = charges["audit"]
    days = defaultdict(list)
    for (contract, day), line in sorted(charges["daily"].items()):
        days[contract].append((day, *line))
    allocation = Counter()
    exceptions = []
    for contract in sorted(days.keys() | lots.keys()):
        group = lots.get(contract, [])
        if not any(l["owner"] == "michael" for l in group):
            allocation["outside"] += sum((line[3] for line in days[contract]), ZERO)
            continue
        for part in group:
            target = part["target"]
            if part["opened"] and part["opened"] < audit["from"]:
                target["borrow_issue"] = "opened before fee history"
            elif not part["start"] or part["end"] == "":
                target["borrow_issue"] = "missing settlement evidence"
            elif part["end"] and part["end"] > audit["through"]:
                target["borrow_issue"] = "cover settling"
        for day, qty, cost, usd in days[contract]:
            if not qty and not cost and not usd:
                continue
            active = [p for p in group if p["start"] and p["start"] <= day
                      and (p["end"] is None or p["end"] > day)]
            weights = [p["qty"] for p in active]
            shares = sum(weights, ZERO)
            # The brokerage loans whole shares for fractional stock holdings.
            # Converted fractional fragments can also have six-place rounding.
            if not active or qty <= 0 or abs(qty - shares) >= 1:
                allocation["unmatched"] += usd
                exceptions.append((contract, day, number(qty), number(shares), number(usd)))
                for p in active:
                    p["target"]["borrow_issue"] = "loan quantity mismatch"
                continue
            for lot, native_part, usd_part in zip(active, split_amount(cost, weights), split_amount(usd, weights)):
                item = lot["target"]
                if lot["owner"] != "michael":
                    allocation["outside"] += usd_part
                    continue
                allocation["closed" if item["trade_date"] else "open"] += usd_part
                item["_native"] = item.get("_native", ZERO) + native_part
                item["_usd"] = item.get("_usd", ZERO) + usd_part
                item.setdefault("_days", Counter())[day] += native_part
                item.setdefault("_months", Counter())[day[:7]] += usd_part
    # A position can have evidence on its predecessor contract only.
    for group in lots.values():
        for part in group:
            target = part["target"]
            if part["owner"] != "michael" or target.get("_days"):
                continue
            if part["start"] and (part["end"] or audit["through"]) > part["start"]:
                target.setdefault("borrow_issue", "no matched charge")
    total = sum((v[2] for v in charges["daily"].values()), ZERO)
    if sum(allocation.values(), ZERO) != total:
        raise ValueError("Borrow allocation does not conserve broker charges")
    audit["account_cost_usd"] = number(total)
    audit["allocation"] = {k: number(v) for k, v in allocation.items()}
    audit["unmatched_days"] = len(exceptions)
    return exceptions


def statement_reconciliation(history):
    """Check out-of-window fractional cash against its reporting period.

    IBKR can trade-date a fractional settlement on the preceding business day.
    Only reconcile to the exact source statement window. Keep trade dates,
    original broker amounts and an explicit bridge for each such adjustment.
    """
    windows = {s["report_id"]: (s["from"], s["through"]) for s in history["source_reports"]}
    bridge = Counter()
    for r in history["records"]:
        period = windows.get(r.get("report_id"))
        if period and r.get("event_type") == "FracShare" and r.get("trade_date") and (
                r["trade_date"] < period[0] or r["trade_date"] > period[1]):
            bridge[r["conid"], *period] += required(r["realized_usd"])
    recon = history["reconciliation"]
    remaining, matches = [], []
    for d in recon["differences"]:
        adjustment = bridge[d["conid"], d["period_from"], d["period_through"]]
        residual = required(d["difference_usd"]) - adjustment
        if adjustment and abs(residual) <= Decimal("0.02"):
            matches.append(dict(d, fractional_usd=number(adjustment), residual_usd=number(residual)))
        else:
            remaining.append(d)
    recon["statement_bridges"] = matches
    recon["differences"] = remaining
    recon["owner_difference_counts"] = {
        owner: sum(owner in d["owners"] for d in remaining) for owner in recon["owner_difference_counts"]}
    if not (remaining or recon["exceptions"] or recon.get("unmatched_action_count")):
        recon["status"] = "matched"


class Breakdown:
    """Store the whole broker amount and the independently supported portion."""
    def __init__(self):
        self.lines = {k: Counter() for k in ("long", "short", "option", "action", "other", "total")}

    def add(self, kind, pnl, charge=ZERO, issue=None):
        for group in (self.lines[kind], self.lines["total"]):
            group["gross"] += pnl
            group["borrow"] += charge
            if issue:
                group["pending"] += 1
                group["pending_gross"] += pnl
                group["pending_borrow"] += charge

    def export(self):
        return {k: {"gross": number(v["gross"]), "borrow": number(v["borrow"]),
                    "net": None if v["pending"] else number(v["gross"] - v["borrow"]),
                    "supported_gross": number(v["gross"] - v["pending_gross"]),
                    "supported_borrow": number(v["borrow"] - v["pending_borrow"]),
                    "supported_net": number(v["gross"] - v["pending_gross"] - v["borrow"] + v["pending_borrow"]),
                    "pending": v["pending"], "pending_gross": number(v["pending_gross"]),
                    "pending_borrow": number(v["pending_borrow"])} for k, v in self.lines.items()}


def short_row(contract, symbol, parts, pnl, *, position=None):
    qty = basis = native = usd = price = ZERO
    missing = set()
    days = set()
    chains = set()
    by_month = Counter()
    for part in parts:
        size = abs(required(part.get("covered_quantity") or part["quantity"]))
        qty += size
        basis += abs(required(part.get("covered_basis") or part["cost_basis"]))
        native += part.pop("_native", ZERO)
        usd += part.pop("_usd", ZERO)
        days.update(part.pop("_days", {}))
        by_month.update(part.pop("_months", {}))
        if part.get("borrow_issue"):
            missing.add(part["borrow_issue"])
        if part.get("predecessor"):
            chains.add(part["predecessor"])
        if not position:
            if part.get("price") is None:
                price = None
            elif price is not None:
                price += required(part["price"]) * size
    if position:
        if qty != abs(required(position["quantity_decimal"])) or not qty:
            raise ValueError("Short quantities differ from the owner book")
        if abs(required(position["average_cost_native_decimal"]) * qty - basis) > Decimal("0.01"):
            raise ValueError("Short basis differs from the owner book")
        quote = decimal(position["mark"])
    else:
        quote = price / qty if price is not None else None
    return {"conid": contract[0], "model": contract[1], "currency": contract[2],
            "symbol": symbol, "ticker": parts[0].get("ticker") or symbol,
            "shares": number(qty), "entry": number(basis / qty),
            "adjusted_total": number(basis - native) if not missing else None,
            "borrow_per_share": number(native / qty) if not missing else None,
            "adjusted": number((basis - native) / qty) if not missing else None,
            "price": number(quote), "gross": number(pnl), "borrow": number(usd),
            "net": number(pnl - usd) if not missing else None,
            "first": min(days, default=None), "last": max(days, default=None),
            "months": [[k, number(v)] for k, v in sorted(by_month.items())],
            "days": len(days), "lots": len(parts), "prior": sorted(chains),
            "issue": ", ".join(sorted(missing)) or None}


def project(history, snapshot, events, open_rows, charges, details=None):
    """Build a version-pinned projection exclusively for Michael's book."""
    ownership = snapshot["completeness"]["ownership"]
    audit = charges["audit"]
    coverage = history["coverage"]
    if not (snapshot["complete"] and snapshot["base_currency"] == "USD"
            and snapshot["account_alias"] == history["account"]
            and history["through"] == ownership["through"] == snapshot["completeness"]["session_date"]
            == audit["through"] == coverage["through"]
            and ownership["version"] == history["ownership_version"] and not coverage["gaps"]
            and coverage["from"] >= audit["from"]):
        raise ValueError("Incomplete or inconsistent P&L inputs")
    lots, opened = make_lots(history, snapshot, events, open_rows, charges, details)
    allocate(lots, charges)
    statement_reconciliation(history)
    closed, current, combined = Breakdown(), Breakdown(), Breakdown()
    covers, holds = defaultdict(list), defaultdict(list)
    for r in history["records"]:
        if r["owner"] != "michael":
            continue
        kind = category(r)
        gross, fee = required(r["realized_usd"]), r.get("_usd", ZERO)
        if not r["trade_date"] or (r["trade_date"] < coverage["from"] and (gross or fee)):
            raise ValueError("Realization outside statement coverage")
        r["pnl_group"] = kind
        if kind == "short":
            covers[key(r)].append(r)
            qty = abs(required(r.get("covered_quantity") or r["quantity"]))
            basis = abs(required(r.get("covered_basis") or r["cost_basis"]))
            r["entry_native"] = number(basis / qty)
            r["borrow_native"] = number(r.get("_native", ZERO))
            r["adjusted_basis_native"] = None if r.get("borrow_issue") else number(
                (basis - r.get("_native", ZERO)) / qty)
        r["borrow_usd"] = number(fee)
        r["after_borrow_usd"] = None if r.get("borrow_issue") else number(gross - fee)
        closed.add(kind, gross, fee, r.get("borrow_issue"))
        combined.add(kind, gross, fee, r.get("borrow_issue"))
    covered = [short_row(k, group[-1]["symbol"], group, sum(required(r["realized_usd"]) for r in group))
               for k, group in sorted(covers.items())]
    for r in opened:
        if r["owner"] == "michael":
            holds[key(r)].append(r)
    positions = {key(r)[:2]: r for r in snapshot["positions"]}
    active = []
    for a in ownership["allocations"]:
        if a["owner"] != "michael":
            continue
        p = positions[str(a["conid"]), a["model_code"]]
        gross = required(a["position"]["unrealized_pnl_base_decimal"])
        kind, fee, issue = "other", ZERO, None
        if p["sec_type"] in ("OPT", "FOP"):
            kind = "option"
        elif p["sec_type"] in SHARES:
            kind = "long" if required(a["quantity_decimal"]) > 0 else "short"
            if kind == "short":
                row = short_row(key(p), p["symbol"], holds.pop(key(p), []), gross,
                                position={**a["position"], "mark": p["mark_native"]})
                active.append(row)
                fee, issue = required(row["borrow"]), row["issue"]
        current.add(kind, gross, fee, issue)
        combined.add(kind, gross, fee, issue)
    if holds:
        raise ValueError("Orphaned open short")
    for group, section in ((closed, "closed"), (current, "open")):
        if group.lines["total"]["borrow"] != required(audit["allocation"].get(section, "0")):
            raise ValueError("Fee total does not agree with allocated loan charges")
    # A carried holding makes a lifetime total incomparable to this window.
    owned = {(str(a["conid"]), a["model_code"]) for a in ownership["allocations"] if a["owner"] == "michael"}
    carried = any((r.get("opening_date") or "") < coverage["from"] for r in history["records"]
                  if r["owner"] == "michael" and r.get("record_kind") == "closure")
    carried |= any((flex_date(r.get("openDateTime")) or "") < coverage["from"] for r in open_rows
                   if key(r)[:2] in owned)
    comparable = not (carried or combined.lines["total"]["pending"] or
                      history["reconciliation"]["owner_difference_counts"]["michael"])
    history["borrow"] = {
        "version": 1, "source_run_id": snapshot["source_run_id"], "through": history["through"],
        "from": coverage["from"], "fee_through": audit["fee_through"],
        "checked_months": audit["checked_months"], "unposted": audit["unposted"],
        "differences": history["reconciliation"]["owner_difference_counts"]["michael"],
        "realized": closed.export(), "open": current.export(),
        "combined": combined.export() if comparable else None,
        "active": active, "covered": covered,
    }
    history["borrow_audit"] = audit
    history["generation_id"] = digest(history)
    return history


def attribute_shared_lots(snapshot, rows):
    """Replay the book's pre-fold policy only for shared short contracts."""
    from .strategy_ownership import configured_registry, annotate_lots
    from ..portfolio_hub.allocation_policy import (
        classify_policy_position, load_ls_universe, load_drew_symbols, load_rs_symbol_claims,
    )
    ownership = snapshot["completeness"]["ownership"]
    owners = defaultdict(set)
    for a in ownership["allocations"]:
        if required(a["quantity_decimal"]) < 0:
            owners[str(a["conid"]), a["model_code"]].add(a["owner"])
    shared = [r for r in rows if r["sec_type"] in SHARES and required(r["quantity"]) < 0
              and len(owners[key(r)[:2]]) > 1 and "michael" in owners[key(r)[:2]]]
    if not shared:
        return
    account, through = snapshot["account_alias"], ownership["through"]
    registry = configured_registry(account=account, through=through)
    if not registry or registry.version != ownership["version"]:
        raise ValueError("Unverified shared stock ownership")
    claims = load_rs_symbol_claims().for_snapshot(session_date=through)
    ls, drew = load_ls_universe(), load_drew_symbols()
    for row in annotate_lots(shared, registry, account=account):
        row["_lot_owner"] = classify_policy_position(row, ls_symbols=ls, drew_symbols=drew,
                                                    rs_claims=claims).owner


def attach_borrow(store, history, positions, *, snapshot=None):
    """Use the local Flex producer's YTD statements plus sealed prior periods."""
    from ..portfolio_hub.flex import parse_flex_file
    from ..portfolio_hub.flex_ingest import build_account_snapshot
    import gzip

    account = history["account"]
    root = store.root / "borrow"
    root.mkdir(mode=0o700, exist_ok=True)
    through = history["through"]
    # Only complete previous years are eligible. A later YTD file supersedes
    # the whole current year, so replays cannot append the same charge twice.
    def windows(prefix, filename):
        older = sorted(p for p in root.glob(prefix + "-????-??-??-????-??-??.xml")
                       if p.stem[-10:-6] < through[:4])
        return [*older, positions.with_name(filename)]

    fees = windows("fees", "flex_borrow_fee_details.xml")
    cash = windows("cash", "flex_cash.xml")
    charges = read_charges(fees, cash, account, through)
    events = [json.loads(r[0]) for r in store.db.execute(
        "SELECT payload FROM realized_events WHERE account=? AND active=1", (account,))]
    ids = {r["transaction_id"] for r in history["records"] if r["sec_type"] in SHARES
           and not r.get("lot_matched") and r["record_kind"] == "closure" and r.get("transaction_id")}
    details = {}
    for (payload,) in store.db.execute(
            """SELECT d.payload FROM realized_details d JOIN realized_reports r USING(report_id)
               WHERE r.account=? AND d.family='lots' ORDER BY r.generated DESC,r.report_id DESC""", (account,)):
        group = defaultdict(list)
        for p in json.loads(payload):
            tx = p.get("closingTransactionID")
            if tx in ids and tx not in details:
                group[tx].append(p)
        details.update(group)
    snapshot = snapshot or build_account_snapshot(positions, account_alias=account)
    parsed = parse_flex_file(positions, account_alias=account)
    if not snapshot["source_run_id"].startswith(parsed["source_run_id"] + "-"):
        raise ValueError("Ownership projection does not match the Flex position report")
    attribute_shared_lots(snapshot, parsed["positions"])
    project(history, snapshot, events, parsed["positions"], charges, details)
    for path, source in zip([*fees, *cash], charges["audit"]["sources"], strict=True):
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != source["sha256"]:
            raise ValueError("Statement changed while preparing borrow evidence")
        archive = root / (source["sha256"] + ".xml.gz")
        if not archive.exists():
            temporary = archive.with_suffix(".tmp")
            temporary.write_bytes(gzip.compress(raw, mtime=0))
            temporary.replace(archive)
        if path in (fees[-1], cash[-1]) and through.endswith("-12-31"):
            prefix = "fees" if path == fees[-1] else "cash"
            sealed = root / f"{prefix}-{source['from']}-{through}.xml"
            sealed.write_bytes(raw)
    return history
