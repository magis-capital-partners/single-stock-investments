"""Offline statement closure against a terminal or partially filled pilot fixture."""

import hashlib
import json
import sqlite3
import xml.etree.ElementTree as ET
from copy import deepcopy
from decimal import Decimal

import pytest

from _system.trading.rs_paper_executor.ticket_settlement import (
    review_ticket,
    review_ticket_snapshot,
)
from _system.trading.tests.test_rs_live_pilot import (
    ticket,  # noqa: F401 (pytest fixture)
)
from _system.trading.tests.test_rs_paper_executor import (
    no_network,  # noqa: F401 (pytest fixture)
)


def encode(root, receipt):
    raw = ET.tostring(root)
    receipt["statement_sha256"] = hashlib.sha256(raw).hexdigest()
    return raw


@pytest.fixture
def closed(request):
    session = request.getfixturevalue("ticket")
    session.broker.partial = True
    assert session.launch() == 0
    with sqlite3.connect(session.state) as db:
        db.row_factory = sqlite3.Row
        meta = {k: json.loads(v) for k, v in db.execute("SELECT key,value FROM meta")}
        fills = db.execute(
            "SELECT f.*,o.side,o.conid FROM fills f JOIN orders o ON o.ref=f.ref"
        ).fetchall()
    account = meta["endpoint"]["account"]
    root = ET.fromstring("<FlexQueryResponse><FlexStatements/></FlexQueryResponse>")
    node = ET.SubElement(
        root[0],
        "FlexStatement",
        accountId=account,
        fromDate="20261118",
        toDate="20261119",
    )
    ET.SubElement(node, "OpenPositions")
    cash = ET.SubElement(node, "CashTransactions")
    for transaction, posted in (
        ("fee-1", "-0.17"),
        ("fee-2", "-0.04"),
        ("credit", "0.03"),
    ):
        ET.SubElement(
            cash,
            "CashTransaction",
            conid="1001",
            currency="USD",
            reportDate="20261119",
            transactionID=transaction,
            amount=posted,
        )
    ET.SubElement(node, "BorrowFeeDetails")
    ET.SubElement(node, "CorporateActions")
    trades = ET.SubElement(node, "Trades")
    executions = []
    for fill in fills:
        executions.append(
            {
                "order_ref": fill["ref"],
                "exec_id": fill["exec_id"],
                "side": fill["side"],
                "shares": fill["shares"],
                "price": fill["price"],
            }
        )
        ET.SubElement(
            trades,
            "Trade",
            accountId=account,
            conid=str(fill["conid"]),
            currency="USD",
            assetCategory="STK",
            levelOfDetail="EXECUTION",
            ibCommissionCurrency="USD",
            orderReference=fill["ref"],
            ibExecID=fill["exec_id"],
            buySell=fill["side"],
            quantity=str(fill["shares"] * (-1 if fill["side"] == "SELL" else 1)),
            tradePrice=str(fill["price"]),
            ibCommission="-0.60",
            settleDateTarget="20261119",
        )
    entry = next(row["order_ref"] for row in executions if row["side"] == "SELL")
    receipt = {
        "schema": "rs_ticket_settlement_review.v1",
        "account": account,
        "entry_ref": entry,
        "conid": 1001,
        "policy_hash": meta["policy_hash"],
        "currency": "USD",
        "reviewed_by": "operator",
        "reviewed_at": "2026-11-19T12:00:00Z",
        "closing_shares": 0,
        "outstanding_obligations": [],
        "executions": executions,
        "commission_usd": "-1.20",
        "charges_final": True,
        "cash_transaction_categories": {
            "fee-1": "borrow",
            "fee-2": "additional_fees",
            "credit": "other",
        },
        "cash_adjustments_usd": {
            "borrow": "-0.17",
            "additional_fees": "-0.04",
            "payments_in_lieu": "0",
            "corporate_actions": "0",
            "other": "+0.03",
        },
    }
    return session.state, entry, receipt, root


def test_reviewed_statement_reconciles_signed_cash_and_later_fee_correction(closed):
    path, entry, receipt, root = closed
    raw = encode(root, receipt)
    result = review_ticket(path, entry, receipt, raw)
    assert result["status"] == "reviewed_settled"
    assert Decimal(result["other_costs_usd"]) == Decimal("-0.18")
    assert Decimal(result["net_usd"]) == Decimal(result["gross_usd"]) - Decimal("1.38")
    assert not any(
        private in json.dumps(result)
        for private in (receipt["account"], entry, "operator", "<Trade")
    )
    root.find(".//Trade").set("ibCommission", "-0.40")
    receipt["commission_usd"] = "-1.00"
    corrected = review_ticket(path, entry, receipt, encode(root, receipt))
    assert corrected["source_sha256"] != result["source_sha256"]
    assert Decimal(corrected["net_usd"]) == Decimal(result["net_usd"]) + Decimal("0.20")


@pytest.mark.parametrize(
    "change",
    [
        "hash",
        "account",
        "instrument",
        "policy",
        "receipt_fill",
        "statement_fill",
        "commission",
        "foreign_contract_trade",
        "duplicate",
        "non_usd",
        "nan",
        "after_review",
    ],
)
def test_statement_discrepancies_withhold_all_amounts(closed, change):
    path, entry, receipt, root = closed
    row = root.find(".//Trade")
    if change == "account":
        receipt["account"] = "U999999"
    elif change == "instrument":
        row.set("conid", "9999")
    elif change == "policy":
        receipt["policy_hash"] = "another"
    elif change == "receipt_fill":
        receipt["executions"][0]["exec_id"] = "another"
    elif change == "statement_fill":
        row.set("tradePrice", "1000")
    elif change == "commission":
        receipt["commission_usd"] = "0"
    elif change in {"foreign_contract_trade", "duplicate"}:
        extra = deepcopy(row)
        if change == "foreign_contract_trade":
            extra.set("ibExecID", "unknown-buy-in")
            extra.set("orderReference", "")
        root.find(".//Trades").append(extra)
    elif change == "non_usd":
        row.set("ibCommissionCurrency", "EUR")
    elif change == "nan":
        receipt["cash_adjustments_usd"]["borrow"] = "NaN"
    elif change == "after_review":
        receipt["reviewed_at"] = "2020-01-01T00:00:00Z"
    raw = encode(root, receipt)
    if change == "hash":
        raw += b" "
    result = review_ticket(path, entry, receipt, raw)
    assert result["status"] == "discrepancy"
    assert all(
        result[field] is None
        for field in ("net_usd", "gross_usd", "commission_usd", "other_costs_usd")
    )


@pytest.mark.parametrize(
    "missing", ["review", "statement", "cost_line", "charges", "position", "order"]
)
def test_unresolved_cases_never_promote_to_settled(closed, missing):
    path, entry, receipt, root = closed
    raw = encode(root, receipt)
    if missing == "review":
        receipt = None
    elif missing == "statement":
        raw = None
    elif missing == "cost_line":
        del receipt["cash_adjustments_usd"]["borrow"]
    elif missing == "charges":
        receipt["charges_final"] = False
    elif missing == "position":
        with sqlite3.connect(path) as db:
            db.execute("UPDATE positions SET shares=4")
    elif missing == "order":
        with sqlite3.connect(path) as db:
            db.execute("UPDATE orders SET state='uncertain' WHERE ref=?", (entry,))
    result = review_ticket(path, entry, receipt, raw)
    assert result["status"] == "pending" and result["net_usd"] is None


@pytest.mark.parametrize(
    "external, expected",
    [
        ("replacement_obligation", "pending"),
        ("share_adjustment", "pending"),
        ("broker_position", "discrepancy"),
    ],
)
def test_external_obligation_or_share_change_never_becomes_net_cash(
    closed, external, expected
):
    path, entry, receipt, root = closed
    statement = root.find(".//FlexStatement")
    if external == "replacement_obligation":
        receipt["outstanding_obligations"] = [
            "fractional residual on replacement instrument"
        ]
    elif external == "share_adjustment":
        actions = ET.SubElement(statement, "CorporateActions")
        ET.SubElement(
            actions, "CorporateAction", oldConid="1001", newConid="5002", quantity="-5"
        )
    else:
        positions = ET.SubElement(statement, "OpenPositions")
        ET.SubElement(positions, "OpenPosition", conid="1001", position="-3")
    result = review_ticket(path, entry, receipt, encode(root, receipt))
    assert result["status"] == expected and result["net_usd"] is None


def test_settlement_uses_caller_snapshot_and_leaves_it_open(closed):
    path, entry, receipt, root = closed
    raw = encode(root, receipt)
    with sqlite3.connect(path) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        assert (
            review_ticket_snapshot(db, entry, receipt, raw)["status"]
            == "reviewed_settled"
        )
        with sqlite3.connect(path) as writer:
            writer.execute("UPDATE positions SET shares=1")
        assert (
            review_ticket_snapshot(db, entry, receipt, raw)["status"]
            == "reviewed_settled"
        )
        assert db.in_transaction
    assert review_ticket(path, entry, receipt, raw)["status"] == "pending"


@pytest.mark.parametrize(
    "field, replacement",
    [("client_id", 17), ("port", 4002), ("client_id", None), ("port", None)],
)
def test_unregistered_or_incomplete_recorded_endpoint_withholds_cash(
    closed, monkeypatch, field, replacement
):
    from _system.trading.rs_paper_executor.safety import LiveEndpoint

    path, entry, receipt, root = closed
    monkeypatch.setattr(
        LiveEndpoint,
        "runtime_guard",
        lambda *args: pytest.fail("unexpected runtime guard"),
    )
    raw = encode(root, receipt)
    assert review_ticket(path, entry, receipt, raw)["status"] == "reviewed_settled"
    with sqlite3.connect(path) as db:
        endpoint = json.loads(
            db.execute("SELECT value FROM meta WHERE key='endpoint'").fetchone()[0]
        )
        if replacement is None:
            del endpoint[field]
        else:
            endpoint[field] = replacement
        db.execute(
            "UPDATE meta SET value=? WHERE key='endpoint'", (json.dumps(endpoint),)
        )
    result = review_ticket(path, entry, receipt, raw)
    assert (
        result["status"] == "discrepancy"
        and result["reason"] == "recorded_live_endpoint_invalid"
    )
    assert all(
        result[key] is None
        for key in ("gross_usd", "commission_usd", "other_costs_usd", "net_usd")
    )


def test_aggregated_borrow_needs_allocation_while_a_deposit_does_not(closed):
    path, entry, receipt, root = closed
    section = root.find(".//CashTransactions")
    ET.SubElement(section, "CashTransaction", amount="500", type="Deposits/Withdrawals")
    assert (
        review_ticket(path, entry, receipt, encode(root, receipt))["status"]
        == "reviewed_settled"
    )
    ET.SubElement(
        root.find(".//BorrowFeeDetails"),
        "BorrowFeeDetail",
        currency="USD",
        borrowFee="-99",
    )
    assert (
        review_ticket(path, entry, receipt, encode(root, receipt))["status"]
        == "pending"
    )
