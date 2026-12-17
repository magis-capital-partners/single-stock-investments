import sqlite3
import sys
from contextlib import closing
from datetime import datetime
from types import SimpleNamespace

import pytest

from _system.trading.rs_paper_executor.execution_quality import (
    execution_quality,
    quote_observation,
)
from _system.trading.rs_paper_executor.ibkr import PaperIBKR
from _system.trading.rs_paper_executor.journal import Journal
from _system.trading.rs_paper_executor.safety import PaperEndpoint
from _system.trading.tests import test_rs_paper_executor as fixtures
from _system.trading.tests.test_rs_paper_executor import NOW, run, signal

setup, no_network = fixtures.setup, fixtures.no_network


def book(bid=10, ask=10.1, at=NOW):
    return {"conid": 1001, "bid": bid, "ask": ask, "bid_size": 200, "ask_size": 300, "size_units": "shares",
            "market_data_type": 1, "bid_at": at, "ask_at": at, "bid_size_at": at, "ask_size_at": at}


def test_signed_cost_and_denominators_on_paper_and_live_journals(tmp_path):
    for prefix in ("RSPAPER|", "RSLIVE|"):
        path = tmp_path / (prefix[:-1] + ".sqlite")
        signal_row = {**signal(), "conid": 1001, "planned_exit_at": NOW}
        with closing(Journal(path, "test", prefix)) as j:
            decision = quote_observation(book(), NOW, "entry_decision")
            submission = quote_observation(book(9.75, 10), NOW, "ibkr_place_order")
            entry = j.intent(signal_row, "SELL", 8, 10, NOW, decision)
            j.acknowledge(entry, 1, submit_quote=submission)
            callback = quote_observation(book(10.25, 10.50), NOW, "ibkr_exec_details_callback")
            j.fill(entry, "a", 3, 9, NOW, 1, "estimate", callback)
            j.fill(entry, "b", 1, 11, NOW, 1)
            j.fill(entry, "a", 3, 9, NOW, .5, "broker", submission)
            with j.db:
                j.db.execute("UPDATE orders SET state='cancelled' WHERE ref=?", (entry,))
            cover = j.intent(signal_row, "BUY", 4, 9.5, NOW,
                             quote_observation(book(9, 9.5), NOW, "cover_decision"))
            j.acknowledge(cover, 2)
            j.fill(cover, "c", 1, 9.0, NOW, 1)
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            result = execution_quality(db)
            side = result["entry"]
            assert side["share_fill_rate"] == .5 and side["full_order_fill_rate"] == 0
            assert side["outstanding_shares"] == 0 and side["partially_filled_orders"] == 1
            assert side["benchmarks"]["decision"] == {
                "measured_fills": 2, "measured_shares": 4, "missing_shares": 0,
                "signed_cost_usd": 2, "signed_cost_per_share": .5, "signed_cost_bps": 500,
            }
            assert side["benchmarks"]["submit"]["signed_cost_usd"] == 1
            assert side["benchmarks"]["fill_observed"]["signed_cost_usd"] == 3.75
            assert side["benchmarks"]["fill_observed"]["missing_shares"] == 1
            assert result["cover"]["outstanding_shares"] == 3
            assert result["cover"]["benchmarks"]["decision"]["signed_cost_per_share"] == -.5
            assert result["cover"]["benchmarks"]["fill_observed"]["signed_cost_usd"] is None
            assert execution_quality(db, refs=[cover])["entry"]["orders"] == 0
            assert execution_quality(db, end=NOW)["cover"]["orders"] == 0
            assert execution_quality(db, start=NOW)["entry"]["orders"] == 1
            assert not db.in_transaction


def test_old_journal_and_invalid_or_late_quotes_do_not_fabricate_prices(tmp_path):
    path = tmp_path / "legacy.sqlite"
    signal_row = {**signal(), "conid": 1001, "planned_exit_at": NOW,
                  "entry_evidence": {"quote": book(9.5, 10)}}
    with closing(Journal(path, "test")) as j:
        entry = j.intent(signal_row, "SELL", 1, 9.5, NOW)
        j.fill(entry, "entry", 1, 9.5, NOW, 1)
        cover = j.intent(signal_row, "BUY", 1, 12, NOW)
        late = "2026-11-18T15:01:00+00:00"
        j.acknowledge(cover, 2, submit_quote=quote_observation(book(ask=float("nan")), NOW, "ibkr_place_order"))
        j.fill(cover, "cover", 1, 11, NOW, 1,
               quote_observation=quote_observation(book(at=late), late, "ibkr_exec_details_callback"))
        result = execution_quality(j.db)
        assert result["fills"][1]["fill_observed"]["quote"]["bid_size"] == 200
        assert all(v is None for v in result["fills"][1]["reference_price"].values())
        with j.db:
            j.db.execute("DROP TABLE execution_quotes")
        old = execution_quality(j.db)
        assert old["orders"][0]["decision"]["source"] == "legacy_entry_evidence"
        assert old["orders"][0]["decision"]["at"] is None
        assert old["fills"][0]["reference_price"] == {"decision": 9.5, "submit": None, "fill_observed": None}
        assert old["orders"][1]["decision"] is None  # A cover can carry the original SELL evidence.
        assert old["cover"]["benchmarks"]["decision"]["missing_shares"] == 1


@pytest.mark.parametrize("decision,intent,submit,filled,callback,measured", [
    ("19:01:00", "15:00:00", "19:01:00", "15:00:00", "15:00:00.150", (False, False, True)),
    ("15:00:00.101", "15:00:00.100", "15:00:00.120", "15:00:00.140", "15:00:00.145", (False, True, True)),
    ("15:00:00.090", "15:00:00.100", "15:00:00.099", "15:00:00.140", "15:00:00.145", (True, False, True)),
    ("15:00:00", "15:00:00", "15:00:00.151", "15:00:00.150", "15:00:00.180", (True, False, True)),
    ("15:00:00", "15:00:00", "15:00:00.001", "15:00:00.000", "15:00:00.180", (True, False, True)),
    ("15:00:00", "15:00:00", "15:00:00.999999", "15:00:00", "15:00:01.010", (True, True, True)),
    ("15:00:00", "15:00:00", "15:00:01", "15:00:00", "15:00:01.010", (True, False, True)),
    ("15:00:00", "15:00:00", "15:00:00.300", "15:00:00", "15:00:00.290", (True, False, True)),
    ("15:00:00", "15:00:00", "15:00:00.010", "15:00:00.100", "15:00:00.080", (True, True, False)),
    ("15:00:00", "15:00:00", "15:00:00.010", "15:00:00.100", "15:00:02.101", (True, True, False)),
    ("15:00:00", "15:00:00", "15:00:00", "15:00:00", "15:00:03", (True, True, False)),
    ("15:00:00", "15:00:02", "15:00:02", "15:00:00", "15:00:00.5", (False, False, False)),
])
def test_require_observation_clocks_in_execution_order(tmp_path, decision, intent, submit, filled, callback, measured):
    def stamp(clock):
        return "2026-11-18T" + clock + "+00:00"

    def observed(clock, source):
        return quote_observation(book(at=stamp(clock)), stamp(clock), source)

    signal_row = {**signal(), "conid": 1001, "planned_exit_at": NOW}
    with closing(Journal(tmp_path / "clock.sqlite", "test")) as j:
        ref = j.intent(signal_row, "SELL", 1, 10, NOW, observed(decision, "entry_decision"), stamp(intent))
        j.acknowledge(ref, 1, submit_quote=observed(submit, "ibkr_place_order"))
        j.fill(ref, "one", 1, 10, stamp(filled), 1, quote_observation=observed(callback, "ibkr_exec_details_callback"))
        result = execution_quality(j.db)
    row = result["fills"][0]
    assert tuple(row["reference_price"][stage] is not None for stage in ("decision", "submit", "fill_observed")) == measured
    assert row["fill_observed"]["at"] == stamp(callback)
    assert result["orders"][0]["submit"]["at"] == stamp(submit)
    assert result["orders"][0]["decision"]["at"] == stamp(decision)
    if not (measured[1] and measured[2]):
        assert row["submit_to_observed_seconds"] is None


def test_later_partial_cannot_rehabilitate_send_after_first_execution(tmp_path):
    signal_row = {**signal(), "conid": 1001, "planned_exit_at": NOW}
    late = "2026-11-18T15:00:01.100+00:00"
    with closing(Journal(tmp_path / "partials.sqlite", "test")) as j:
        ref = j.intent(signal_row, "SELL", 2, 10, NOW, quote_observation(book(), NOW, "entry_decision"))
        j.acknowledge(ref, 1, submit_quote=quote_observation(book(at=late), late, "ibkr_place_order"))
        j.fill(ref, "arrived_first", 1, 10, "2026-11-18T15:00:02+00:00", 0)
        j.fill(ref, "executed_first", 1, 10, NOW, 0)
        result = execution_quality(j.db)
    assert result["entry"]["benchmarks"]["submit"]["missing_shares"] == 2
    assert result["entry"]["benchmarks"]["decision"]["measured_shares"] == 2
    assert result["orders"][0]["decision_to_submit_seconds"] is None


def test_quality_uses_actual_intent_time_without_moving_order_expiry_clock(setup):
    engine, j, broker = setup
    tick = "2026-11-18T14:59:59+00:00"
    signal_row = {**signal(), "conid": 1001, "planned_exit_at": NOW}
    run(engine.submit(signal_row, "SELL", 1, 10, tick,
                      decision_quote=quote_observation(book(), NOW, "entry_decision")))
    assert j.db.execute("SELECT json_extract(payload, '$.at') FROM orders").fetchone()[0] == tick
    broker.execute(exec_id="entry")
    run(engine.reconcile(NOW))
    measured = execution_quality(j.db)
    assert measured["orders"][0]["intent_at"] == NOW
    assert measured["fills"][0]["reference_price"]["decision"] == 10


def test_normal_entry_and_cover_keep_each_decision_book(setup):
    engine, j, broker = setup
    run(engine.enter(signal(), broker.snap, NOW))
    broker.execute(exec_id="entry")
    run(engine.reconcile(NOW))
    broker.book = book(10.5, 11)
    j.set("kill", True)
    run(engine.protect(broker.snap, NOW))
    broker.execute(index=1, exec_id="cover")
    run(engine.reconcile(NOW))
    result = execution_quality(j.db)
    assert [o["decision"]["source"] for o in result["orders"]] == ["entry_decision", "cover_decision"]
    assert result["orders"][1]["decision"]["reason"] == "operator_flatten"
    assert result["fills"][0]["reference_price"]["decision"] == 10
    assert result["fills"][1]["reference_price"]["decision"] == 11
    assert result["fills"][1]["fill_observed"] is None  # A snapshot alone is not a contemporaneous callback.


def test_submit_observation_survives_missing_ack_without_retry(setup, monkeypatch):
    engine, j, broker = setup
    broker.fail_submit = True
    observed = quote_observation(book(), NOW, "ibkr_place_order")
    monkeypatch.setattr(broker, "pop_submit_quote", lambda ref: observed, raising=False)
    with pytest.raises(ConnectionError):
        run(engine.enter(signal(), broker.snap, NOW))
    result = execution_quality(j.db)
    assert len(broker.sent) == 1
    assert result["orders"][0]["submit"] == observed
    assert result["entry"]["uncertain_orders"] == 1
    assert result["entry"]["outstanding_shares"] == result["entry"]["requested_shares"]


def test_adapter_samples_existing_subscription_without_requests(monkeypatch):
    class IB:
        def isConnected(self):
            return True

        def managedAccounts(self):
            return ["DU000000"]

        def placeOrder(self, contract, order):
            return SimpleNamespace(order=SimpleNamespace(orderId=1, permId=2))

    ib = IB()
    ib.client = SimpleNamespace(clientId=171)
    endpoint = PaperEndpoint("DU000000", 171, 4002)
    adapter = PaperIBKR(endpoint, dict, ib=ib, clock=lambda: NOW)
    contract = SimpleNamespace(conId=1001)
    adapter.contracts[1001] = contract
    tick = datetime.fromisoformat(NOW)
    ticker = SimpleNamespace(contract=contract, bid=10, ask=11, bidSize=2, askSize=3,
                             marketDataType=1, ticks=[SimpleNamespace(tickType=i, time=tick) for i in range(4)])
    adapter.tickers[1001] = ticker
    adapter.receive_ticks([ticker])
    monkeypatch.setitem(sys.modules, "ib_insync", SimpleNamespace(LimitOrder=lambda *args, **kw: SimpleNamespace(**kw)))
    ref = "RSPAPER|" + "a" * 20
    run(adapter.submit({"ref": ref, "account": endpoint.account, "conid": 1001, "side": "SELL", "shares": 1, "limit": 10}))
    assert adapter.pop_submit_quote(ref)["quote"]["bid_size"] == 2
    ticker.bid = 8  # Not in a completed quote update yet.
    trade = SimpleNamespace(order=SimpleNamespace(orderRef=ref))
    e = SimpleNamespace(execId="1", orderRef=ref, acctNumber=endpoint.account, clientId=171)
    fill = SimpleNamespace(execution=e, contract=contract)
    adapter.observe_fill(trade, fill)
    assert adapter.fill_quotes["1"]["quote"]["bid"] == 10
    adapter.receive_ticks([ticker])
    adapter.observe_fill(trade, fill)
    assert adapter.fill_quotes["1"]["quote"]["bid"] == 10
    e.execId, e.clientId = "2", 1
    adapter.observe_fill(trade, fill)
    assert "2" not in adapter.fill_quotes
    adapter.release_fill_quote("1")
    assert not adapter.fill_quotes
