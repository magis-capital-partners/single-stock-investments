"""Synthetic Flex fixtures. These tests do not connect to any data service."""
from decimal import Decimal as D

import pytest

from _system.trading.sleeves.borrow_pnl import (
    allocate, category, make_lots, project, read_charges, split_amount, statement_reconciliation,
)
from _system.trading.sleeves.realized_cli import publication


def fixture():
    row = dict(owner="michael", conid="11", model="", currency="USD", sec_type="STK", symbol="AAA")
    closed = dict(row, trade_date="2026-01-06", settlement_date="2026-01-07", quantity="-40",
                  price="45", opening_transaction_id="s", opening_date="2026-01-02", realized_usd="200",
                  event_type="ExchTrade", record_kind="closure", lot_matched=True, cost_basis="-2000")
    history = dict(account="test", through="2026-01-08", ownership_version="same", policy_version="v1",
                   records=[closed], generation_id="old", source_reports=[],
                   coverage={"from": "2026-01-01", "through": "2026-01-08", "gaps": []},
                   reconciliation=dict(differences=[], exceptions=[], owner_difference_counts={"michael": 0}))
    allocation = dict(owner="michael", conid=11, model_code="", quantity_decimal="-60",
                      position=dict(quantity_decimal="-60", average_cost_native_decimal="50",
                                    unrealized_pnl_base_decimal="120"))
    snapshot = dict(complete=True, source_run_id="source", account_alias="test", base_currency="USD",
                    positions=[dict(row, mark_native="48")],
                    completeness=dict(session_date=history["through"],
                                      ownership=dict(version="same", through=history["through"],
                                                     allocations=[allocation])))
    events = [dict(row, event_id="short", transaction_id="s", is_open=True,
                   trade_date="2026-01-02", settlement_date="2026-01-05")]
    positions = [dict(row, quantity="-60", cost_basis="-3000", openDateTime="20260102;120000",
                      originatingTransactionID="s")]
    charges = dict(daily={(("11", "", "USD"), "2026-01-05"): [D(100), D(30), D(30)]}, links={},
                   audit={"from": "2026-01-01", "through": history["through"], "fee_through": "2026-01-05",
                          "checked_months": 0, "unposted": []})
    return history, snapshot, events, positions, charges


def test_partial_cover_follows_settlement_and_conserves_actual_cost():
    h, b, events, positions, charges = fixture()
    result = project(h, b, events, positions, charges)
    panel = result["borrow"]
    assert panel["realized"]["total"]["net"] == "188"
    assert panel["open"]["total"]["net"] == "102"
    assert panel["combined"]["total"]["net"] == "290"
    assert panel["active"][0]["adjusted"] == panel["covered"][0]["adjusted"] == "49.7"
    assert panel["active"][0]["adjusted_total"] == "2982"
    manifest, batches = publication(h)
    assert manifest["borrow"]["active"][0]["borrow"] == "18"
    assert manifest["borrow_audit"]["account_cost_usd"] == "30"
    assert batches[0][0]["realized_usd"] == "200"
    assert batches[0][0]["cost_basis"] == "-2000"
    assert batches[0][0]["borrow_usd"] == "12"
    assert batches[0][0]["after_borrow_usd"] == "188"
    assert not any(k.startswith("_") for k in batches[0][0])
    assert project(*fixture())["generation_id"] == result["generation_id"]


def test_cover_settlement_and_prior_contract():
    h, b, events, positions, ch = fixture()
    events[0]["conid"] = "9"
    ch["links"][("11", "", "USD")] = ("2026-01-06", ("9", "", "USD"), D(200), D(100))
    ch["daily"] = {
        (("9", "", "USD"), "2026-01-05"): [D(200), D(30), D(30)],
        (("11", "", "USD"), "2026-01-07"): [D(60), D(6), D(6)],
    }
    panel = project(h, b, events, positions, ch)["borrow"]
    assert panel["active"][0]["prior"] == ["9"]
    assert panel["active"][0]["adjusted"] == "49.6"
    assert panel["covered"][0]["borrow"] == "12"
    assert panel["active"][0]["borrow"] == "24"


def test_missing_borrow_is_not_a_zero_and_verified_zero_is_visible():
    for mode in ("absent", "unknown", "prior", "pending", "zero"):
        h, b, events, positions, ch = fixture()
        if mode == "absent":
            ch["daily"].clear()
        if mode == "unknown":
            next(iter(ch["daily"].values()))[0] = D("98")
        if mode == "prior":
            h["records"][0]["opening_date"] = "2025-12-10"
        if mode == "pending":
            h["records"][0]["settlement_date"] = "2026-01-12"
        if mode == "zero":
            next(iter(ch["daily"].values()))[1:] = [D(0), D(0)]
        panel = project(h, b, events, positions, ch)["borrow"]
        assert panel["realized"]["total"]["gross"] == "200"
        if mode == "zero":
            assert panel["realized"]["total"]["net"] == "200"
            assert panel["covered"][0]["adjusted"] == "50"
        else:
            assert panel["realized"]["total"]["net"] is None
            assert panel["covered"][0]["adjusted"] is None
            assert panel["covered"][0]["issue"]
            assert panel["combined"] is None


def test_shared_contract_and_reopened_short():
    h, b, events, positions, charges = fixture()
    h["records"].append(dict(h["records"][0], owner="excluded", quantity="-10"))
    events.append(dict(events[0], transaction_id="new", event_id="later", settlement_date="2026-01-08"))
    positions[0].update(originatingTransactionID="new", openDateTime="20260107")
    next(iter(charges["daily"].values()))[:] = [D(50), D(20), D(20)]
    lots, opened = make_lots(h, b, events, positions, charges)
    assert not allocate(lots, charges)
    assert h["records"][0]["_usd"] == D(16)
    assert "_usd" not in opened[0]
    assert charges["audit"]["allocation"]["outside"] == "4"
    assert sum(split_amount(D(1), [D(1)] * 3)) == D(1)


def test_statement_dates_keep_trade_dates_and_unrelated_differences():
    h, *_ = fixture()
    h["source_reports"] = [{"report_id": "r", "from": "2026-01-01", "through": "2026-01-08"}]
    h["records"][0].update(trade_date="2025-12-31", event_type="FracShare", report_id="r")
    diff = dict(conid="11", period_from="2026-01-01", period_through="2026-01-08",
                difference_usd="200.00001", owners=["michael"])
    h["reconciliation"]["differences"] = [diff, dict(diff, conid="12")]
    statement_reconciliation(h)
    assert h["reconciliation"]["statement_bridges"][0]["residual_usd"] == "0.00001"
    assert h["reconciliation"]["owner_difference_counts"]["michael"] == 1
    assert h["records"][0]["trade_date"] == "2025-12-31"


def test_fail_closed_for_ownership_drift_and_exclude_short_options():
    h, b, events, positions, charges = fixture()
    assert category(dict(h["records"][0], sec_type="OPT")) == "option"
    assert category(dict(h["records"][0], quantity="1")) == "long"
    assert category(dict(h["records"][0], quantity="1", lot_matched=False)) == "short"
    h["ownership_version"] = "mismatch"
    with pytest.raises(ValueError, match="inconsistent"):
        project(h, b, events, positions, charges)


def test_actual_reversals_dated_fx_cash_tie_and_windows(tmp_path):
    fee, cash = tmp_path / "fee.xml", tmp_path / "cash.xml"
    head = '<FlexStatement accountId="test" fromDate="20260101" toDate="20260205">'
    template = ('<HardToBorrowDetail conid="2" assetCategory="STK" currency="CAD" quantity="10" '
                'fxRateToBase="0.70" valueDate="20260120" code="{}" borrowFee="{}"/>')
    fee.write_text(head + '<HardToBorrowDetails>' + template.format("Po", "-3") +
                   template.format("Re", "3") + template.format("Po", "-2") +
                   '</HardToBorrowDetails></FlexStatement>')
    cash.write_text(head + '<CashTransactions><CashTransaction currency="CAD" amount="-2" '
                    'description="BORROW FEES FOR JAN-2026"/></CashTransactions></FlexStatement>')
    ch = read_charges([fee], [cash], "test", "2026-02-05")
    assert ch["audit"]["checked_months"] == 1
    assert list(ch["daily"].values()) == [[D(10), D(2), D("1.40")]]
    with pytest.raises(ValueError, match="overlap"):
        read_charges([fee, fee], [cash], "test", "2026-02-05")
    with pytest.raises(ValueError, match="Stale"):
        read_charges([fee], [cash], "test", "2026-02-06")
    with pytest.raises(ValueError, match="account"):
        read_charges([fee], [cash], "wrong", "2026-02-05")
    cash.write_text(cash.read_text().replace('amount="-2"', 'amount="-4"'))
    with pytest.raises(ValueError, match="cash mismatch"):
        read_charges([fee], [cash], "test", "2026-02-05")


def test_monthly_detail_preserves_negative_basis_and_credits():
    h, b, events, positions, ch = fixture()
    ch["daily"] = {
        (("11", "", "USD"), "2026-01-05"): [D(100), D(5500), D(5500)],
        (("11", "", "USD"), "2026-01-06"): [D(100), D(-100), D(-100)],
    }
    panel = project(h, b, events, positions, ch)["borrow"]
    assert panel["active"][0]["months"] == [["2026-01", "3240"]]
    assert panel["active"][0]["adjusted"] == "-4"
    assert panel["covered"][0]["adjusted"] == "-4"
    assert panel["realized"]["short"]["net"] == "-1960"


def test_ownership_split_and_same_day_settlement():
    h, b, events, positions, ch = fixture()
    b["completeness"]["ownership"]["allocations"].append(
        dict(owner="drew", conid=11, model_code="", quantity_decimal="-10"))
    positions[0]["_lot_owner"] = "michael"
    positions.append(dict(positions[0], _lot_owner="drew", quantity="-10", cost_basis="-500"))
    next(iter(ch["daily"].values()))[:] = [D(110), D(33), D(33)]
    panel = project(h, b, events, positions, ch)["borrow"]
    assert panel["open"]["short"]["borrow"] == "18"
    assert panel["realized"]["short"]["borrow"] == "12"
    assert ch["audit"]["allocation"]["outside"] == "3"
    h, b, events, positions, ch = fixture()
    h["records"][0]["settlement_date"] = "2026-01-05"
    next(iter(ch["daily"].values()))[0] = D(60)
    panel = project(h, b, events, positions, ch)["borrow"]
    assert panel["realized"]["short"]["net"] == "200"
    assert panel["open"]["short"]["borrow"] == "30"
