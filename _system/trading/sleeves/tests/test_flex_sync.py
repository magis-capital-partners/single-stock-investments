from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT))

from _system.trading.sleeves.book import build_book  # noqa: E402
from _system.trading.sleeves.flex_positions import parse_flex_positions  # noqa: E402
from _system.trading.sleeves.store import SleeveStore  # noqa: E402
from _system.trading.sleeves.sync_ib import ingest_payloads, merge_flex_marks, sync_holdings  # noqa: E402

FIXTURE = Path(__file__).with_name("fixtures") / "flex_positions_sample.xml"


def test_merge_flex_marks_replaces_cost_as_mark():
    ib_rows = [{
        "conId": 1, "symbol": "MSFT", "mark": 300, "avgCost": 300,
        "marketValue": 3000, "costUsd": 3000, "name": "MSFT",
    }]
    flex_rows = [{
        "conId": 1, "symbol": "MSFT", "mark": 400, "marketValue": 4000,
        "costUsd": 3000, "name": "MICROSOFT CORP",
    }]
    merged = merge_flex_marks(ib_rows, flex_rows)
    assert merged[0]["mark"] == 400
    assert merged[0]["marketValue"] == 4000
    assert merged[0]["name"] == "MICROSOFT CORP"
    rows = parse_flex_positions(FIXTURE, account_id="TEST_ACCOUNT")
    assert {r["symbol"] for r in rows} >= {"CSU", "TQQQ", "APLD"}
    csu = next(r for r in rows if r["symbol"] == "CSU")
    assert csu["marketValue"] == 4000


def test_sync_from_flex_fills_michael_and_leaves_drew_empty(tmp_path):
    store = SleeveStore(tmp_path)
    result = sync_holdings(store, flex_path=FIXTURE, ingest=False, write_dashboard=False)
    assert result["source"].startswith("flex:")
    michael_tickers = {p["ticker"] for p in result["michael"]["positions"]}
    assert "CSU" in michael_tickers
    assert "APLD" not in michael_tickers
    assert "TQQQ" not in michael_tickers
    assert result["drew"]["positions"] == []
    assert result["drew"]["header"]["open_names"] == 0
    assert result["buckets"].get("index_put_hedge", 0) >= 1
    assert result["buckets"].get("etf_ls", 0) >= 2


def _flex_xml(tmp_path, *report_dates):
    lots = "".join(
        f'<OpenPosition accountId="TEST_ACCOUNT" symbol="CSU" assetCategory="STK" conid="{i}" position="10" '
        f'markPrice="400" positionValue="4000" costBasisPrice="300" costBasisMoney="3000" currency="USD" '
        f'reportDate="{day}"/>'
        for i, day in enumerate(report_dates, 1)
    )
    path = tmp_path / "flex_positions.xml"
    path.write_text(f"<FlexQueryResponse><OpenPositions>{lots}</OpenPositions></FlexQueryResponse>", encoding="utf-8")
    return path


def test_book_is_dated_by_the_statement_not_the_day_it_is_published(tmp_path):
    # 2026-12-25 published the 12-23 statement and both owner pages said 12-25.
    # A real statement also carries one row from the session before.
    store = SleeveStore(tmp_path / "store")
    path = _flex_xml(tmp_path, "20201222", "20201223")
    result = sync_holdings(store, flex_path=path, ingest=False, write_dashboard=False)
    assert result["michael"]["as_of"] == "2020-12-23"
    assert result["drew"]["as_of"] == "2020-12-23"  # dated even with nothing of Drew's in it
    assert ingest_payloads("michael", result["michael"], [])[0]["book"]["as_of"] == "2020-12-23"
    # The desk page rebuilds the book later from the saved positions.
    assert build_book("michael", SleeveStore(tmp_path / "store"))["as_of"] == "2020-12-23"


def test_live_positions_without_a_statement_date_are_dated_today(tmp_path):
    before = date.today().isoformat()
    result = sync_holdings(
        SleeveStore(tmp_path),
        positions=[{"symbol": "CSU", "qty": 10, "mark": 400, "marketValue": 4000, "secType": "STK"}],
        ingest=False, write_dashboard=False,
    )
    assert result["michael"]["as_of"] in {before, date.today().isoformat()}
