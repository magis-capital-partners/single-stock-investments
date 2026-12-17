"""Adversarial edits to the otherwise reconciled broker statement fixture."""

import xml.etree.ElementTree as ET

import pytest

from _system.trading.rs_paper_executor.ticket_settlement import review_ticket
from _system.trading.tests import test_rs_ticket_settlement as fixtures

closed, ticket, no_network = fixtures.closed, fixtures.ticket, fixtures.no_network


@pytest.mark.parametrize(
    "change",
    [
        "unposted_credit",
        "unattributed_payment_in_lieu",
        "zero_share_cash_in_lieu",
        "sell_with_positive_quantity",
        "proceeds_wrong_sign",
        "cancelled_execution",
        "corrected_execution",
        "wrong_statement_period",
    ],
)
def test_contradictory_or_unproven_cash_cannot_settle(closed, change):
    path, entry, receipt, root = closed
    assert review_ticket(path, entry, receipt, fixtures.encode(root, receipt))["status"] == "reviewed_settled"
    statement = root.find(".//FlexStatement")
    sell = next(
        trade
        for trade in statement.findall("./Trades/Trade")
        if trade.get("buySell") == "SELL"
    )
    if change == "unposted_credit":
        receipt["cash_adjustments_usd"]["borrow"] = "+100000"
    elif change == "unattributed_payment_in_lieu":
        cash = statement.find("CashTransactions")
        if cash is None:
            cash = ET.SubElement(statement, "CashTransactions")
        ET.SubElement(
            cash,
            "CashTransaction",
            transactionID="added-pil",
            accountId=receipt["account"],
            conid=str(receipt["conid"]),
            type="Payment In Lieu Of Dividends",
            amount="-999",
            currency="USD",
            reportDate=statement.get("toDate", "20261118"),
        )
    elif change == "zero_share_cash_in_lieu":
        actions = statement.find("CorporateActions")
        if actions is None:
            actions = ET.SubElement(statement, "CorporateActions")
        ET.SubElement(
            actions,
            "CorporateAction",
            actionID="added-ci",
            accountId=receipt["account"],
            conid=str(receipt["conid"]),
            type="DW",
            actionDescription="CASH IN LIEU",
            quantity="0",
            amount="-250",
            currency="USD",
            reportDate=statement.get("toDate", "20261118"),
        )
    elif change == "sell_with_positive_quantity":
        sell.set("quantity", sell.get("quantity").lstrip("-"))
    elif change == "proceeds_wrong_sign":
        sell.set("proceeds", "-91385.00")
    elif change == "cancelled_execution":
        sell.set("transactionType", "ExchTradeCancel")
        sell.set("notes", "Ca")
    elif change == "corrected_execution":
        sell.set("origTradeID", "unmatched-original-trade")
        sell.set("notes", "Co")
    elif change == "wrong_statement_period":
        statement.set("fromDate", "20010101")
        statement.set("toDate", "20010102")
    result = review_ticket(path, entry, receipt, fixtures.encode(root, receipt))
    assert result["status"] in {"pending", "discrepancy"}
    assert result["net_usd"] is None
