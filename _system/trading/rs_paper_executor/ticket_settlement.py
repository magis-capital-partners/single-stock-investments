"""Review a single closed live ticket against an offline IBKR Flex XML statement."""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import xml.etree.ElementTree as ET
from collections import Counter
from contextlib import closing
from datetime import date
from decimal import Decimal, DecimalException
from pathlib import Path
from zoneinfo import ZoneInfo

from .flat_receipt import matches
from .safety import LiveEndpoint, timestamp

COST_FIELDS = {
    "borrow",
    "additional_fees",
    "payments_in_lieu",
    "corporate_actions",
    "other",
}
SCHEMA = "rs_ticket_settlement_review.v1"


class Discrepancy(ValueError):
    """Reasons are fixed strings safe to display outside the account."""


class Unresolved(ValueError):
    """Additional evidence is required to close the obligation."""


def require(condition, reason):
    if not condition:
        raise Discrepancy(reason)


def amount(value):
    result = Decimal(str(value))
    require(result.is_finite(), "nonfinite_amount")
    return result


def signature(ref, side, shares, price):
    quantity, price = amount(shares), amount(price)
    require(side in {"BUY", "SELL"} and price > 0, "invalid_execution")
    require(
        quantity == quantity.to_integral_value() and quantity > 0,
        "invalid_share_quantity",
    )
    return ref, side, quantity, price


def unique(rows, exec_id, value):
    require(
        isinstance(exec_id, str) and exec_id and exec_id not in rows,
        "invalid_or_repeated_execution_id",
    )
    rows[exec_id] = value


def flex_day(value):
    if not value:
        raise Unresolved("statement_date_evidence_missing")
    return date.fromisoformat(value)


def check_flex(
    raw, account, conid, owned_refs, executions, fill_days, reviewed_at, receipt
):
    require(
        len(raw) <= 128_000_000
        and b"<!DOCTYPE" not in raw.upper()
        and b"<!ENTITY" not in raw.upper(),
        "unsupported_statement_document",
    )
    root = ET.fromstring(raw)
    statements = [
        row for row in root.iter("FlexStatement") if row.get("accountId") == account
    ]
    require(bool(statements), "statement_account_mismatch")
    require(len(statements) == 1, "single_closing_period_statement_required")
    actual, commissions = {}, Decimal(0)
    cash = Counter()
    statement = statements[0]
    start, end = flex_day(statement.get("fromDate")), flex_day(statement.get("toDate"))
    require(
        start <= min(fill_days) <= max(fill_days) <= end <= reviewed_at.date(),
        "statement_period_mismatch",
    )
    required = ("Trades", "OpenPositions", "CashTransactions", "CorporateActions")
    if any(statement.find(section) is None for section in required):
        raise Unresolved("statement_sections_incomplete")
    if (
        statement.find("BorrowFeeDetails") is None
        and statement.find("HardToBorrowDetails") is None
    ):
        raise Unresolved("borrow_charge_section_missing")
    symbols = {
        trade.get("symbol")
        for trade in statement.findall("./Trades/Trade")
        if trade.get("conid") == str(conid) and trade.get("symbol")
    }

    def instrument(row):
        identifier = row.get("conid")
        if not identifier and (
            not row.get("symbol") or row.get("symbol") in symbols or not symbols
        ):
            raise Unresolved("statement_row_instrument_unverified")
        return identifier == str(conid)

    for position in statement.findall("./OpenPositions/OpenPosition"):
        if instrument(position):
            require(
                position.get("accountId", account) == account,
                "statement_position_account_mismatch",
            )
            require(
                amount(position.get("position")) == 0,
                "statement_position_conflicts_with_flat_review",
            )
    for action in statement.findall("./CorporateActions/CorporateAction"):
        involved = {
            action.get(field) for field in ("oldConid", "newConid", "underlyingConid")
        }
        if str(conid) in involved or instrument(action):
            if action.get("quantity") is None or amount(action.get("quantity")) != 0:
                raise Unresolved("statement_share_adjustment_requires_reconciliation")
            if action.get("amount") is None or amount(action.get("amount")) != 0:
                raise Unresolved("corporate_action_cash_requires_reconciliation")
    for trade in statement.findall("./Trades/Trade"):
        # Summary/lot rows may repeat execution details; only an execution can certify a fill.
        if trade.get("levelOfDetail", "EXECUTION").upper() not in {
            "EXECUTION",
            "EXECUTION_DETAIL",
        }:
            continue
        ref = trade.get("orderReference") or trade.get("orderRef")
        exec_id = trade.get("ibExecID") or trade.get("execID")
        if ref not in owned_refs and exec_id not in executions:
            # An untagged buy-in, correction, or another ticket in the same
            # stock needs attribution before this scoped statement can close it.
            require(not instrument(trade), "unattributed_same_contract_execution")
            continue
        require(
            trade.get("accountId", account) == account
            and trade.get("conid") == str(conid),
            "statement_instrument_or_account_mismatch",
        )
        require(
            trade.get("currency") == "USD"
            and trade.get("ibCommissionCurrency") == "USD"
            and trade.get("assetCategory") == "STK",
            "unsupported_statement_currency_or_instrument",
        )
        change = (trade.get("transactionType") or "").lower()
        notes = {
            s.strip().upper()
            for s in (trade.get("notes") or trade.get("code") or "").split(";")
        }
        if (
            any(x in change for x in ("cancel", "bust", "correct"))
            or notes & {"CA", "CANCEL", "BUST", "CORRECT"}
            or trade.get("origTradeID") not in (None, "", "0")
        ):
            raise Unresolved("execution_cancellation_or_correction_requires_review")
        side, quantity = trade.get("buySell"), amount(trade.get("quantity"))
        require(
            (side == "BUY" and quantity > 0) or (side == "SELL" and quantity < 0),
            "statement_side_quantity_mismatch",
        )
        settle_day = flex_day(trade.get("settleDateTarget") or trade.get("settleDate"))
        if settle_day > end:
            raise Unresolved("statement_precedes_trade_settlement")
        value = signature(ref, side, abs(quantity), trade.get("tradePrice"))
        if trade.get("proceeds") not in (None, ""):
            require(
                abs(amount(trade.get("proceeds")) + quantity * value[3])
                <= Decimal("0.005"),
                "statement_trade_proceeds_mismatch",
            )
        unique(actual, exec_id, value)
        commissions += amount(trade.get("ibCommission"))
    classification = receipt.get("cash_transaction_categories")
    if not isinstance(classification, dict):
        raise Unresolved("cash_transaction_attribution_missing")
    matched_cash = set()
    for row in statement.findall("./CashTransactions/CashTransaction"):
        key = row.get("transactionID")
        if not row.get("conid") and (row.get("type") or "").strip().lower() in {
            "deposit",
            "deposits",
            "withdrawal",
            "withdrawals",
            "deposits & withdrawals",
            "deposits/withdrawals",
        }:
            require(
                key not in classification, "deposit_or_withdrawal_is_not_ticket_cash"
            )
            continue
        if not instrument(row):
            require(key not in classification, "cash_transaction_instrument_mismatch")
            continue
        if not key or key not in classification:
            raise Unresolved("unattributed_posted_cash")
        require(
            key not in matched_cash and classification[key] in COST_FIELDS,
            "invalid_cash_allocation",
        )
        require(
            row.get("currency") == "USD" and row.get("accountId", account) == account,
            "posted_cash_scope_mismatch",
        )
        require(
            start <= flex_day(row.get("reportDate")) <= end, "posted_cash_date_mismatch"
        )
        matched_cash.add(key)
        cash[classification[key]] += amount(row.get("amount"))
    require(matched_cash == set(classification), "cash_transaction_ids_mismatch")
    # Fee detail may corroborate a posted cash movement; adding both would double count.
    borrow_detail = Decimal(0)
    for tag in ("BorrowFeeDetails", "HardToBorrowDetails"):
        for detail in statement.findall("./" + tag + "/*"):
            if instrument(detail):
                fee = detail.get("borrowFee", detail.get("fee"))
                if fee is None or detail.get("currency") != "USD":
                    raise Unresolved("borrow_charge_attribution_incomplete")
                borrow_detail += abs(amount(fee))
    if borrow_detail and borrow_detail != abs(cash["borrow"]):
        raise Unresolved("borrow_charge_and_cash_unreconciled")
    require(actual == executions, "statement_executions_mismatch")
    return commissions, cash


def review_ticket_snapshot(
    db: sqlite3.Connection,
    entry_ref: str,
    receipt: dict | None,
    statement: bytes | None,
) -> dict:
    """Return redacted, signed USD cash flows. Credits are positive and debits negative."""
    result = {
        "status": "pending",
        "reason": "review_or_statement_missing",
        "source_sha256": None,
        "gross_usd": None,
        "commission_usd": None,
        "other_costs_usd": None,
        "net_usd": None,
    }
    if receipt is None or statement is None:
        return result
    try:
        require(
            db.in_transaction and db.row_factory is sqlite3.Row,
            "consistent_journal_snapshot_required",
        )
        digest = hashlib.sha256(statement).hexdigest()
        result["source_sha256"] = digest
        require(
            receipt["schema"] == SCHEMA and receipt["statement_sha256"] == digest,
            "receipt_schema_or_statement_hash_mismatch",
        )
        require(
            receipt["entry_ref"] == entry_ref and entry_ref.startswith("RSLIVE|"),
            "entry_reference_mismatch",
        )
        require(receipt["currency"] == "USD", "unsupported_receipt_currency")
        require(
            isinstance(receipt["reviewed_by"], str) and receipt["reviewed_by"].strip(),
            "reviewer_missing",
        )
        reviewed_at = timestamp(receipt["reviewed_at"])
        meta = {
            k: json.loads(v)
            for k, v in db.execute(
                "SELECT key,value FROM meta WHERE key IN ('endpoint','policy_hash','journal_role','order_prefix')"
            )
        }
        require(
            meta.get("journal_role") == "live"
            and meta.get("order_prefix") == "RSLIVE|",
            "live_journal_required",
        )
        try:
            account = LiveEndpoint(**meta["endpoint"]).validate().account
        except (KeyError, TypeError, ValueError):
            raise Discrepancy("recorded_live_endpoint_invalid") from None
        require(
            account == receipt["account"]
            and meta["policy_hash"] == receipt["policy_hash"],
            "account_or_policy_mismatch",
        )
        entry = db.execute(
            "SELECT signal_id,side,conid FROM orders WHERE ref=?", (entry_ref,)
        ).fetchone()
        require(
            entry is not None
            and entry["side"] == "SELL"
            and entry["conid"] == receipt["conid"],
            "entry_or_instrument_mismatch",
        )
        orders = {
            row["ref"]: row
            for row in db.execute(
                "SELECT * FROM orders WHERE signal_id=?", (entry["signal_id"],)
            )
        }
        require(
            all(
                ref.startswith("RSLIVE|") and order["conid"] == entry["conid"]
                for ref, order in orders.items()
            ),
            "mixed_ticket_identity",
        )
        require(
            [ref for ref, order in orders.items() if order["side"] == "SELL"]
            == [entry_ref],
            "one_entry_per_ticket_required",
        )
        if any(
            order["state"] not in {"filled", "cancelled", "rejected"}
            for order in orders.values()
        ):
            return dict(result, reason="owned_order_unresolved")
        position = db.execute(
            "SELECT shares,conid FROM positions WHERE signal_id=?",
            (entry["signal_id"],),
        ).fetchone()
        closing_shares = receipt.get("closing_shares")
        if (
            position is None
            or position["shares"]
            or isinstance(closing_shares, bool)
            or closing_shares != 0
        ):
            return dict(result, reason="position_or_reviewed_close_unresolved")
        require(
            position["conid"] == entry["conid"], "journal_position_contract_mismatch"
        )
        fills = db.execute(
            """SELECT f.*,o.side FROM fills f JOIN orders o ON o.ref=f.ref
                              WHERE o.signal_id=?""",
            (entry["signal_id"],),
        ).fetchall()
        executions, quantities = {}, Counter()
        gross, sold, bought = Decimal(0), Decimal(0), Decimal(0)
        for fill in fills:
            require(timestamp(fill["at"]) <= reviewed_at, "review_precedes_fill")
            value = signature(fill["ref"], fill["side"], fill["shares"], fill["price"])
            unique(executions, fill["exec_id"], value)
            ref, side, quantity, price = value
            quantities[ref] += quantity
            if side == "SELL":
                sold += quantity
                gross += quantity * price
            else:
                bought += quantity
                gross -= quantity * price
        require(
            all(quantities[ref] == row["filled"] for ref, row in orders.items()),
            "order_fill_quantity_mismatch",
        )
        require(bool(sold) and sold == bought, "unbalanced_or_empty_execution_ledger")
        reviewed = {}
        for fill in receipt["executions"]:
            unique(
                reviewed,
                fill["exec_id"],
                signature(
                    fill["order_ref"], fill["side"], fill["shares"], fill["price"]
                ),
            )
        require(reviewed == executions, "receipt_executions_mismatch")
        flat_events = db.execute(
            "SELECT at,payload FROM events WHERE kind='live_ticket_flat' ORDER BY id DESC"
        )
        last_order = db.execute(
            "SELECT ref,payload FROM orders WHERE signal_id=? ORDER BY rowid DESC LIMIT 1",
            (entry["signal_id"],),
        ).fetchone()
        latest = max(
            timestamp(json.loads(last_order["payload"])["at"]),
            *(timestamp(f["at"]) for f in fills),
        )
        if not any(
            matches(
                json.loads(row["payload"]),
                signal_id=entry["signal_id"],
                conid=entry["conid"],
                last_ref=last_order["ref"],
                last_activity=latest,
                recorded_at=row["at"],
                as_of=reviewed_at,
            )
            for row in flat_events
        ):
            raise Unresolved("ticket_bound_flat_proof_missing")
        fill_days = {
            timestamp(fill["at"]).astimezone(ZoneInfo("America/New_York")).date()
            for fill in fills
        }
        commission, posted_cash = check_flex(
            statement,
            account,
            entry["conid"],
            orders,
            executions,
            fill_days,
            reviewed_at,
            receipt,
        )
        require(
            amount(receipt["commission_usd"]) == commission,
            "statement_commission_mismatch",
        )
        if receipt.get("outstanding_obligations") != []:
            return dict(result, reason="external_obligation_review_incomplete")
        if receipt.get("charges_final") is not True:
            return dict(result, reason="charges_not_reviewed_final")
        costs = receipt.get("cash_adjustments_usd")
        if not isinstance(costs, dict) or not COST_FIELDS <= costs.keys():
            return dict(result, reason="posted_cost_review_incomplete")
        require(costs.keys() == COST_FIELDS, "unexpected_cost_category")
        require(
            all(amount(costs[key]) == posted_cash[key] for key in COST_FIELDS),
            "posted_cash_amount_mismatch",
        )
        other = sum(posted_cash.values(), Decimal(0))
        return dict(
            result,
            status="reviewed_settled",
            reason="matched_fills_and_reviewed_posted_cash",
            gross_usd=format(gross, "f"),
            commission_usd=format(commission, "f"),
            other_costs_usd=format(other, "f"),
            net_usd=format(gross + commission + other, "f"),
        )
    except Discrepancy as exc:
        return dict(result, status="discrepancy", reason=str(exc))
    except Unresolved as exc:
        return dict(result, reason=str(exc))
    except (
        KeyError,
        TypeError,
        AttributeError,
        ValueError,
        DecimalException,
        ET.ParseError,
        sqlite3.Error,
        OSError,
    ):
        return dict(
            result, status="discrepancy", reason="invalid_receipt_statement_or_journal"
        )


def review_ticket(
    journal_path: Path, entry_ref: str, receipt: dict | None, statement: bytes | None
) -> dict:
    try:
        with closing(
            sqlite3.connect(
                Path(journal_path).resolve().as_uri() + "?mode=ro", uri=True
            )
        ) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            return review_ticket_snapshot(db, entry_ref, receipt, statement)
    except (sqlite3.Error, OSError):
        return {
            "status": "discrepancy",
            "reason": "journal_unreadable",
            "source_sha256": None,
            "gross_usd": None,
            "commission_usd": None,
            "other_costs_usd": None,
            "net_usd": None,
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--journal", type=Path, required=True)
    parser.add_argument("--entry-ref", required=True)
    parser.add_argument("--receipt", type=Path)
    parser.add_argument("--statement", type=Path)
    args = parser.parse_args()
    try:
        receipt = (
            json.loads(args.receipt.read_text(encoding="utf-8"))
            if args.receipt
            else None
        )
        statement = args.statement.read_bytes() if args.statement else None
    except (ValueError, OSError):
        print(json.dumps({"status": "discrepancy", "reason": "input_file_unreadable"}))
        return 2
    outcome = review_ticket(args.journal, args.entry_ref, receipt, statement)
    print(json.dumps(outcome))
    return {"reviewed_settled": 0, "pending": 1, "discrepancy": 2}[outcome["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
