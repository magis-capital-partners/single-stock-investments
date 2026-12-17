"""Executable safety tests; no socket, Gateway or vendor is ever contacted."""

import asyncio
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta
import json
import socket
from types import SimpleNamespace

import pytest

from _system.trading.rs_paper_executor.borrow_budget import project, report
from _system.trading.rs_paper_executor.engine import Executor
from _system.trading.rs_paper_executor.ibkr import (
    PaperIBKR,
    account_values,
    positions_for_account,
)
from _system.trading.rs_paper_executor.journal import Journal
from _system.trading.rs_paper_executor.policy import Calendar, Policy
from _system.trading.rs_paper_executor.safety import PaperEndpoint, SafetyError, number

NOW = "2026-11-18T15:00:00+00:00"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    original = socket.socket.connect

    def forbidden(*args, **kwargs):
        # Windows asyncio creates its own local wake-up socketpair. Only that
        # stdlib implementation may connect; all application sockets fail.
        import sys

        caller = sys._getframe(1).f_code
        if (
            caller.co_name in ("socketpair", "_fallback_socketpair")
            and caller.co_filename == socket.__file__
        ):
            return original(*args, **kwargs)
        raise AssertionError("test attempted a real socket connection")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden)


def signal(**changes):
    result = dict(
        id="primary:one",
        action_id="issuer1:2026-11-25:10",
        cik="12345",
        ticker="TEST",
        expected_conid=1001,
        status="scheduled",
        ratio=10,
        action_day="2026-11-25",
        instrument_type="CS",
        currency="USD",
        identity_verified=True,
        conditions_resolved=True,
        source_sha256="a" * 64,
        published_at="2026-11-18T14:59:00Z",
        first_seen_at="2026-11-18T14:59:10Z",
        identity_known_at="2026-11-18T14:59:11Z",
        terms_known_at="2026-11-18T14:59:12Z",
        financial_known_at="2026-11-18T14:59:13Z",
        history_known_at="2026-11-18T14:59:14Z",
        ordinal_min=2,
        score=34,
        signal_count=5,
        period="2026-06-30",
    )
    return {**result, **changes}


class Broker:
    def __init__(self):
        self.clock = NOW
        self.sent, self.cancelled = [], []
        self.snap = dict(
            at=NOW,
            account="DU000000",
            complete=True,
            nav=10_000_000,
            available_funds=5_000_000,
            excess_liquidity=5_000_000,
            positions={},
            orders=[],
            executions=[],
        )
        self.book = dict(
            conid=1001,
            bid=10,
            ask=10.01,
            bid_size=10000,
            ask_size=10000,
            bid_at=NOW,
            ask_at=NOW,
            bid_size_at=NOW,
            ask_size_at=NOW,
            market_data_type=1,
            size_units="shares",
        )
        self.proof = dict(
            conid=1001,
            at=NOW,
            complete=True,
            source_verified=True,
            halted=False,
            ssr=False,
        )
        self.loan = dict(conid=1001, at=NOW, apr=0.5, available_shares=10000)
        self.preview = dict(
            at=NOW,
            account="DU000000",
            what_if=True,
            initial_change=10000,
            maintenance_change=10000,
            initial_after=20000,
            maintenance_after=20000,
            warning="",
        )
        self.fail_submit = False

    def now(self):
        return self.clock

    async def snapshot(self):
        return deepcopy(self.snap)

    async def qualify(self, s):
        return dict(conid=1001, ticker=s["ticker"], sec_type="STK", currency="USD")

    async def quote(self, conid):
        return deepcopy(self.book)

    async def eligibility(self, conid):
        return deepcopy(self.proof)

    async def borrow(self, conid):
        return deepcopy(self.loan)

    async def margin(self, conid, shares, price):
        return deepcopy(self.preview)

    async def submit(self, intent):
        self.sent.append(deepcopy(intent))
        if self.fail_submit:
            raise ConnectionError("ack lost after possible transmission")
        self.snap["orders"].append(
            {
                **intent,
                "client_id": 171,
                "state": "working",
                "filled": 0,
                "order_id": len(self.sent),
                "perm_id": 100 + len(self.sent),
            }
        )
        return dict(order_id=len(self.sent), perm_id=100 + len(self.sent))

    async def cancel(self, row):
        self.cancelled.append(deepcopy(row))

    def execute(self, index=0, shares=None, exec_id="fill1"):
        row = self.snap["orders"][index]
        qty = shares if shares is not None else row["shares"] - row["filled"]
        row["filled"] += qty
        row["state"] = "filled" if row["filled"] == row["shares"] else "working"
        delta = -qty if row["side"] == "SELL" else qty
        self.snap["positions"][1001] = self.snap["positions"].get(1001, 0) + delta
        self.snap["executions"].append(
            {
                **row,
                "shares": qty,
                "price": row["limit"],
                "exec_id": exec_id,
                "at": self.clock,
                "commission": 1,
            }
        )


@pytest.fixture
def setup(tmp_path):
    policy = Policy(spx_reserve=1_000_000, cash_buffer=100_000, daily_loss_limit=2500)
    journal = Journal(tmp_path / "paper.sqlite", policy.digest)
    broker = Broker()
    engine = Executor(PaperEndpoint("DU000000", 171, 4002), policy, journal, broker)
    yield engine, journal, broker
    journal.close()


def run(awaitable):
    return asyncio.run(awaitable)


def test_defaults_are_not_approved_capital():
    with pytest.raises(SafetyError):
        Policy().validate()


@pytest.mark.parametrize(
    "change",
    [
        dict(account="U123"),
        dict(host="ny4"),
        dict(port=7496),
        dict(port=4001),
        dict(mode="live"),
        dict(client_id=17),
        dict(client_id=50),
        dict(client_id=91),
        dict(client_id=0),
        dict(client_id=True),
    ],
)
def test_live_endpoints_and_production_ids_block_before_connect(change):
    with pytest.raises(SafetyError):
        replace(PaperEndpoint("DU000000", 171, 4002), **change).validate()


@pytest.mark.parametrize(
    "value", [None, "", "NaN", float("inf"), "1.7976931348623157E308", True]
)
def test_ib_unset_numbers_are_not_zero(value):
    with pytest.raises(SafetyError):
        number(value)


def test_second_writer_and_policy_change_rejected(tmp_path):
    file = tmp_path / "state.sqlite"
    one = Journal(file, "a")
    with pytest.raises(SafetyError):
        Journal(file, "a")
    one.close()
    with pytest.raises(SafetyError):
        Journal(file, "b")


def test_successful_margin_checked_entry_and_dedup(setup):
    e, j, b = setup
    ref = run(e.enter(signal(), b.snap, NOW))
    assert b.sent[0]["side"] == "SELL" and b.sent[0]["shares"] == 500
    assert j.rows("orders")[0]["ref"] == ref
    assert j.db.execute("PRAGMA synchronous").fetchone()[0] == 2
    with pytest.raises(SafetyError):
        run(e.enter(signal(id="other-source"), b.snap, NOW))
    assert len(b.sent) == 1


def test_revised_source_with_same_refusal_is_recorded_once(setup):
    executor, journal, broker = setup
    proposal = signal()
    journal.set("blocked:" + proposal["id"], "SSR unknown")
    for source in ("a" * 64, "a" * 64, "b" * 64, "b" * 64):
        executor.note_blocked(NOW, {**proposal, "source_sha256": source}, "SSR unknown")
    rows = [json.loads(row["payload"]) for row in journal.rows("events") if row["kind"] == "proposal_blocked"]
    assert [row["source_sha256"] for row in rows] == ["a" * 64, "b" * 64]
    assert all(row["first_seen_at"] == proposal["first_seen_at"] for row in rows)
    assert not broker.sent


@pytest.mark.parametrize(
    "change",
    [
        dict(score=None),
        dict(signal_count=2),
        dict(period="2025-09-30"),
        dict(ordinal_min=1),
        dict(status="authorization"),
        dict(identity_verified=False),
        dict(instrument_type="ADR"),
        dict(conditions_resolved=False),
        dict(published_at="2026-11-18T14:00:00Z"),
        dict(financial_known_at="2026-11-18T16:00:00Z"),
    ],
)
def test_original_clock_and_financial_gates(setup, change):
    e, _, b = setup
    with pytest.raises(SafetyError):
        run(e.enter(signal(**change), b.snap, NOW))
    assert not b.sent


@pytest.mark.parametrize(
    "field,value",
    [
        ("initial_change", "NaN"),
        ("maintenance_change", "1.7976931348623157E308"),
        ("initial_after", None),
        ("account", "DUOTHER"),
        ("what_if", False),
        ("warning", "insufficient"),
    ],
)
def test_margin_missing_sentinel_or_warning_never_places(setup, field, value):
    e, _, b = setup
    b.preview[field] = value
    with pytest.raises(SafetyError):
        run(e.enter(signal(), b.snap, NOW))
    assert not b.sent


def test_margin_reserve_blocks_despite_large_nav(setup):
    e, _, b = setup
    b.snap["excess_liquidity"] = 1_105_000
    with pytest.raises(SafetyError, match="SPX reserve"):
        run(e.enter(signal(), b.snap, NOW))
    assert not b.sent


@pytest.mark.parametrize(
    "field,value",
    [
        ("market_data_type", 3),
        ("ask_at", "2026-11-18T14:58:00Z"),
        ("ask_size", 0),
        ("size_units", "lots"),
        ("ask", 12),
    ],
)
def test_quote_gates(setup, field, value):
    e, _, b = setup
    b.book[field] = value
    with pytest.raises(SafetyError):
        run(e.enter(signal(), b.snap, NOW))
    assert not b.sent


@pytest.mark.parametrize(
    "field,value", [("halted", True), ("ssr", True), ("ssr", None), ("complete", False)]
)
def test_unknown_or_restricted_eligibility(setup, field, value):
    e, _, b = setup
    b.proof[field] = value
    with pytest.raises(SafetyError):
        run(e.enter(signal(), b.snap, NOW))
    assert not b.sent


def test_partial_fills_duplicate_callbacks_and_scoped_cover(setup):
    e, j, b = setup
    run(e.enter(signal(), b.snap, NOW))
    b.execute(shares=100)
    run(e.reconcile(NOW))
    run(e.reconcile(NOW))
    assert j.rows("positions")[0]["shares"] == 100
    assert len(j.rows("fills")) == 1
    j.set("kill", True)
    b.snap["orders"].append(
        dict(
            ref="SPX0DTE|FOREIGN",
            side="SELL",
            state="working",
            account="DU000000",
            client_id=17,
        )
    )
    run(e.protect(b.snap, NOW))
    assert [r["ref"] for r in b.cancelled] == [j.rows("orders")[0]["ref"]]
    assert len(b.sent) == 1  # never cover while entry cancellation is uncertain
    b.snap["orders"][0]["state"] = "cancelled"
    run(e.reconcile(NOW))
    run(e.protect(b.snap, NOW))
    assert b.sent[-1]["side"] == "BUY" and b.sent[-1]["shares"] == 100
    b.execute(index=2, exec_id="cover1")
    run(e.reconcile(NOW))
    assert j.rows("positions")[0]["shares"] == 0


@pytest.mark.parametrize("side", ["SELL", "BUY"])
@pytest.mark.parametrize("recovers", [True, False])
def test_reconcile_waits_for_the_position_to_match_broker_fills(
    setup, monkeypatch, side, recovers
):
    engine, journal, broker = setup
    run(engine.enter(signal(), broker.snap, NOW))
    if side == "BUY":
        broker.execute()
        run(engine.reconcile(NOW))
        journal.set("kill", True)
        run(engine.protect(broker.snap, NOW))
    stale_positions = deepcopy(broker.snap["positions"])
    broker.execute(index=len(broker.sent) - 1, exec_id="new-fill")
    before = len(journal.rows("fills"))
    snapshots = 0

    async def snapshot():
        nonlocal snapshots
        snapshots += 1
        result = deepcopy(broker.snap)
        if snapshots == 1 or not recovers:
            result["positions"] = stale_positions
        return result

    monkeypatch.setattr(broker, "snapshot", snapshot)
    if recovers:
        run(engine.reconcile(NOW))
        assert snapshots == 2
        assert len(journal.rows("fills")) == before + 1
        assert journal.rows("positions")[0]["shares"] == (
            0 if side == "BUY" else broker.sent[0]["shares"]
        )
    else:
        with pytest.raises(SafetyError, match="position mismatch"):
            run(engine.reconcile(NOW))
        assert snapshots == 3
        assert len(journal.rows("fills")) == before
    assert len(broker.sent) == (2 if side == "BUY" else 1)


def test_reconcile_retries_a_lagging_order_status_without_duplicating_fills(
    setup, monkeypatch
):
    engine, journal, broker = setup
    run(engine.enter(signal(), broker.snap, NOW))
    stale = deepcopy(broker.snap["orders"])
    broker.execute()
    snapshots = 0

    async def snapshot():
        nonlocal snapshots
        snapshots += 1
        return {**deepcopy(broker.snap), "orders": stale} if snapshots == 1 else deepcopy(broker.snap)

    monkeypatch.setattr(broker, "snapshot", snapshot)
    run(engine.reconcile(NOW))
    assert snapshots == 2
    assert len(journal.rows("fills")) == len(broker.sent) == 1
    assert journal.rows("orders")[0]["state"] == "filled"


def test_lost_ack_is_durable_and_not_retried(setup):
    e, j, b = setup
    b.fail_submit = True
    with pytest.raises(ConnectionError):
        run(e.enter(signal(), b.snap, NOW))
    assert j.rows("orders")[0]["state"] == "uncertain"
    run(e.tick([signal()], NOW))
    assert len(b.sent) == 1 and j.get("entry_halt")


def test_stop_and_daily_loss_cover_from_live_ask(setup):
    e, j, b = setup
    run(e.enter(signal(), b.snap, NOW))
    b.execute()
    run(e.reconcile(NOW))
    b.book["ask"] = 16
    run(e.protect(b.snap, NOW))
    assert j.get("entry_halt") == "daily_loss_limit"
    assert b.sent[-1]["side"] == "BUY"


def test_foreign_broker_position_and_wrong_contract_rejected(setup):
    e, _, b = setup
    b.snap["positions"][1001] = 100
    with pytest.raises(SafetyError):
        run(e.enter(signal(), b.snap, NOW))
    b.snap["positions"].clear()
    with pytest.raises(SafetyError):
        run(e.enter(signal(expected_conid=1002), b.snap, NOW))


def test_journal_failure_happens_before_submission(setup, monkeypatch):
    e, j, b = setup

    def fail(*args):
        raise OSError("disk full")

    monkeypatch.setattr(j, "intent", fail)
    with pytest.raises(OSError):
        run(e.enter(signal(), b.snap, NOW))
    assert not b.sent


def test_calendar_half_day_and_out_of_range():
    c = Calendar()
    assert c.exit_at("2026-11-27T15:00:00Z", 1) == "2026-11-27T17:59:00+00:00"
    with pytest.raises(SafetyError):
        c.exit_at("2030-01-02T15:00:00Z", 5)


def test_endpoint_rejects_live_managed_account_even_on_paper_port():
    e = PaperEndpoint("DU000000", 171, 4002)
    with pytest.raises(SafetyError):
        e.prove_session(["DU000000", "U123"], 171)


def test_paper_connect_checks_session_before_requests():
    class WrongIB:
        def __init__(self):
            self.client = SimpleNamespace(clientId=171)
            self.closed = False

        async def connectAsync(self, *args, **kwargs):
            pass

        def isConnected(self):
            return True

        def managedAccounts(self):
            return ["U123"]

        def disconnect(self):
            self.closed = True

    ib = WrongIB()
    broker = PaperIBKR(PaperEndpoint("DU000000", 171, 4002), lambda: {}, ib=ib)
    with pytest.raises(SafetyError):
        run(broker.connect())
    assert ib.closed


def test_position_error_completion_is_not_complete_snapshot():
    async def scenario():
        cancelled = []

        class Wrapper:
            def __init__(self):
                self._futures, self._results = {}, {}

            def startReq(self, req):
                f = asyncio.get_running_loop().create_future()
                self._futures[req] = f
                self._results[req] = []
                return f

            def _endReq(self, req):
                self._futures.pop(req).set_result(None)

            def positionMulti(self, *args):
                pass

            def positionMultiEnd(self, *args):
                pass

        w = Wrapper()

        def request(req, *args):
            w._endReq(req)  # ib_insync error path can complete a future
            w.positionMultiEnd(req)  # late end must not upgrade it

        ib = SimpleNamespace(
            wrapper=w,
            client=SimpleNamespace(
                getReqId=lambda: 1,
                reqPositionsMulti=request,
                cancelPositionsMulti=cancelled.append,
            ),
        )
        with pytest.raises(SafetyError):
            await positions_for_account(ib, "DU000000")
        assert cancelled == [1] and not w._futures and not w._results

    run(scenario())


@pytest.mark.parametrize(
    "field,value",
    [
        ("apr", None),
        ("apr", 2),
        ("available_shares", 0),
        ("at", "2026-11-18T12:00:00Z"),
        ("conid", 999),
    ],
)
def test_borrow_is_quantity_rate_clock_and_identity_bound(setup, field, value):
    e, _, b = setup
    b.loan[field] = value
    with pytest.raises(SafetyError):
        run(e.enter(signal(), b.snap, NOW))
    assert not b.sent


def advance(b, seconds):
    b.clock = (datetime.fromisoformat(b.clock) + timedelta(seconds=seconds)).isoformat()
    b.snap["at"] = b.clock
    b.proof["at"] = b.clock
    b.loan["at"] = b.clock
    b.preview["at"] = b.clock
    for field in ["bid_at", "ask_at", "bid_size_at", "ask_size_at"]:
        b.book[field] = b.clock


def test_entry_cancel_expiry_does_not_assume_confirmation(setup):
    e, j, b = setup
    run(e.enter(signal(), b.snap, NOW))
    advance(b, 31)
    run(e.expire_orders(b.snap, b.clock))
    run(e.expire_orders(b.snap, b.clock))
    assert len(b.cancelled) == 1
    assert j.rows("orders")[0]["state"] == "working"
    advance(b, 31)
    run(e.expire_orders(b.snap, b.clock))
    assert j.get("entry_halt") == "cancellation_unconfirmed"


def test_unfilled_cover_is_cancelled_then_repriced_after_confirmation(setup):
    e, j, b = setup
    run(e.enter(signal(), b.snap, NOW))
    b.execute()
    run(e.reconcile(NOW))
    j.set("kill", True)
    run(e.protect(b.snap, NOW))
    advance(b, 16)
    run(e.expire_orders(b.snap, b.clock))
    run(e.protect(b.snap, b.clock))
    assert b.cancelled[-1]["side"] == "BUY" and len(b.sent) == 2
    b.snap["orders"][1]["state"] = "cancelled"
    run(e.reconcile(b.clock))
    run(e.protect(b.snap, b.clock))
    assert len(b.sent) == 3 and b.sent[-1]["shares"] == 500
    assert b.sent[1]["ref"] != b.sent[2]["ref"]


def test_kill_during_margin_preview_never_places_entry(setup):
    e, j, b = setup

    async def preview(*args):
        j.set("kill", True)
        return b.preview

    b.margin = preview
    with pytest.raises(SafetyError):
        run(e.enter(signal(), b.snap, NOW))
    assert not b.sent


def test_margin_delay_rechecks_original_publication_window(setup):
    e, _, b = setup

    async def preview(*args):
        advance(b, 901)
        return b.preview

    b.margin = preview
    with pytest.raises(SafetyError):
        run(e.enter(signal(), b.snap, NOW))
    assert not b.sent


def test_wrong_or_old_account_snapshot_is_not_margin_permission(setup):
    e, _, b = setup
    for changes in [
        dict(account="DU999"),
        dict(at="2026-11-18T12:00:00Z"),
        dict(complete=False),
    ]:
        with pytest.raises(SafetyError):
            run(e.enter(signal(), {**b.snap, **changes}, NOW))
    assert not b.sent


def test_decision_time_inputs_are_saved_before_submit(setup):
    e, j, b = setup
    run(e.enter(signal(), b.snap, NOW))
    saved = json.loads(j.rows("orders")[0]["payload"])["signal"]
    assert saved["entry_evidence"]["quote"]["bid_size"] == 10000
    assert saved["entry_evidence"]["margin"]["what_if"] is True
    assert saved["entry_evidence"]["borrow"]["apr"] == 0.5


@pytest.mark.parametrize("bid, ask, expected", [(10, 10.01, "would_take"), (0.25, 0.251, "would_skip")])
def test_borrow_shadow_records_decision_without_changing_order(setup, tmp_path, bid, ask, expected):
    e, j, b = setup
    b.book.update(bid=bid, ask=ask)
    b.loan["available_shares"] = 137
    run(e.enter(signal(), b.snap, NOW))
    assert [(o["side"], o["shares"], o["limit"]) for o in b.sent] == [("SELL", 137, bid)]
    read = lambda: report(tmp_path / "paper.sqlite")
    before = read()
    row = before["entries"][0]["projection"]
    assert (row["decision"], row["shares"], row["calendar_days"]) == (expected, 137, 6)
    assert (row["entry_settlement"], row["projected_loan_return"]) == ("2026-11-19", "2026-11-25")
    assert before["paper_on_scored_entries"]["filled_entries"] == 0
    b.execute(shares=80)
    run(e.reconcile(NOW))
    run(e.reconcile(NOW))
    partial = read()
    assert len(partial["entries"]) == 1 and partial["entries"][0]["sold"] == 80
    assert partial["paper_on_scored_entries"]["open_positions"] == 1
    assert partial["shadow_on_same_entries"]["filled_entries"] == int(expected == "would_take")
    b.execute(shares=57, exec_id="short2")
    run(e.reconcile(NOW))
    j.set("kill", True)
    run(e.protect(b.snap, NOW))
    b.execute(index=1, exec_id="cover")
    run(e.reconcile(NOW))
    closed = read()
    assert closed["paper_on_scored_entries"]["closed_trades"] == 1
    assert closed["shadow_on_same_entries"]["closed_trades"] == int(expected == "would_take")
    costs = closed["entries"][0]
    assert costs["closed_pnl_less_projected_borrow"] == pytest.approx(
        costs["closed_pnl_after_recorded_commissions_before_borrow"] - row["projected_borrow"], abs=0.011)


def test_borrow_shadow_boundary_and_settlement_days():
    cal = Calendar()
    def estimate(entry, cover, apr=0.72):
        return project(cal, entry, cover, 137, 0.10, apr, entry)

    assert estimate(NOW, NOW)["decision"] == "would_take"  # exactly 2% with a one-day minimum
    assert estimate(NOW, NOW, 0.720001)["decision"] == "would_skip"
    assert estimate("2026-11-24T16:00:00Z", "2026-11-25T20:59:00Z")["calendar_days"] == 2
    weekend = estimate("2026-11-19T16:00:00Z", "2026-11-20T20:59:00Z")
    assert weekend["calendar_days"] == 3
    vets = estimate("2026-11-09T16:00:00Z", "2026-11-10T20:59:00Z")
    assert vets["projected_loan_return"] == "2026-11-12"
    assert estimate(NOW, cal.rows[-1]["open"])["decision"] == "unknown"


def test_borrow_shadow_missing_coverage_and_legacy_journal(setup, tmp_path):
    from _system.trading.rs_paper_executor.__main__ import main

    e, j, b = setup
    e.calendar.rows = [r for r in e.calendar.rows if r["day"] <= "2026-11-24"]
    run(e.enter(signal(), b.snap, NOW))
    assert len(b.sent) == 1
    # Old intents and mechanics controls can coexist with prospectively scored orders.
    for identifier in ("legacy", "synthetic-control:stage6"):
        j.intent(signal(id=identifier, conid=1001), "SELL", 1, 10, NOW)
    path = tmp_path / "paper.sqlite"
    result = report(path)
    assert result["decision_counts"] == dict(would_take=0, would_skip=0, unknown=1,
                                            unclassified=1, synthetic_excluded=1)
    assert result["paper_on_scored_entries"]["entry_intents"] == 0
    assert main(["borrow-budget-report", "--state", str(path)]) == 0


def test_recovery_imports_broker_fill_without_a_second_submission(tmp_path):
    p = Policy(spx_reserve=1_000_000, cash_buffer=100_000, daily_loss_limit=2500)
    file = tmp_path / "recovery.sqlite"
    j = Journal(file, p.digest)
    b = Broker()
    e = Executor(PaperEndpoint("DU000000", 171, 4002), p, j, b)
    run(e.enter(signal(), b.snap, NOW))
    j.close()
    b.execute()
    j = Journal(file, p.digest)
    try:
        recovered = Executor(e.endpoint, p, j, b)
        run(recovered.tick([signal()], NOW))
        assert len(b.sent) == 1 and j.rows("positions")[0]["shares"] == 500
    finally:
        j.close()


def test_closed_paper_borrow_estimate_is_not_erased(setup):
    e, j, b = setup
    run(e.enter(signal(), b.snap, NOW))
    b.execute()
    run(e.reconcile(NOW))
    j.set("kill", True)
    run(e.protect(b.snap, NOW))
    b.execute(index=1, exec_id="cover1")
    run(e.reconcile(NOW))
    run(e.protect(b.snap, NOW))
    assert j.get("last_pnl") < -2  # spread + commission + retained modeled borrow


def test_missing_box_r_proposals_does_not_prevent_time_exit(setup):
    e, j, b = setup
    run(e.enter(signal(), b.snap, NOW))
    b.execute()
    run(e.reconcile(NOW))
    with j.db:
        j.db.execute("UPDATE positions SET exit_at=?", (NOW,))
    run(e.tick([], NOW))
    assert b.sent[-1]["side"] == "BUY"


def test_box_r_runtime_refuses_before_adapter_connect(monkeypatch):
    monkeypatch.setenv("RS_COLLECTOR_HOST", "lightsail")
    with pytest.raises(SafetyError, match="Box R"):
        run(PaperIBKR(PaperEndpoint("DU000000", 171, 4002), lambda: {}).connect())


def test_real_adapter_margin_builds_only_a_whatif_stock_sell(monkeypatch):
    import sys

    orders = []

    def limit_order(action, qty, price, **kwargs):
        x = SimpleNamespace(action=action, totalQuantity=qty, lmtPrice=price, **kwargs)
        orders.append(x)
        return x

    monkeypatch.setitem(
        sys.modules, "ib_insync", SimpleNamespace(LimitOrder=limit_order)
    )

    class IB:
        client = SimpleNamespace(clientId=171)

        def isConnected(self):
            return True

        def managedAccounts(self):
            return ["DU000000"]

        async def whatIfOrderAsync(self, contract, order):
            return SimpleNamespace(
                initMarginChange="123",
                maintMarginChange="124",
                initMarginAfter="200",
                maintMarginAfter="201",
                warningText="",
            )

    b = PaperIBKR(
        PaperEndpoint("DU000000", 171, 4002), lambda: {}, ib=IB(), clock=lambda: NOW
    )
    b.contracts[1001] = SimpleNamespace(conId=1001)
    preview = run(b.margin(1001, 73, 2.55))
    assert preview["initial_change"] == "123"
    assert (
        orders[0].action,
        orders[0].totalQuantity,
        orders[0].whatIf,
        orders[0].account,
    ) == ("SELL", 73, True, "DU000000")


def test_complete_positions_cancel_subscription_on_success():
    async def scenario():
        cancelled = []

        class Wrapper:
            def __init__(self):
                self._futures, self._results = {}, {}

            def startReq(self, req):
                f = asyncio.get_running_loop().create_future()
                self._futures[req] = f
                self._results[req] = []
                return f

            def _endReq(self, req):
                self._futures.pop(req).set_result(None)

            def positionMulti(self, *args):
                pass

            def positionMultiEnd(self, *args):
                pass

        w = Wrapper()

        def request(req, account, model):
            w.positionMulti(req, account, model, SimpleNamespace(conId=1001), -73, 2)
            w.positionMulti(req, account, model, SimpleNamespace(conId=2001), 1.25, 3)
            w.positionMulti(req, account, model, SimpleNamespace(conId=2002), -0.5, 3)
            w.positionMultiEnd(req)

        ib = SimpleNamespace(
            wrapper=w,
            client=SimpleNamespace(
                getReqId=lambda: 1,
                reqPositionsMulti=request,
                cancelPositionsMulti=cancelled.append,
            ),
        )
        assert await positions_for_account(ib, "DU000000") == {
            1001: -73, 2001: 1.25, 2002: -0.5,
        }
        assert cancelled == [1] and not w._futures

    run(scenario())


def test_account_snapshot_cannot_reuse_missing_cached_margin():
    async def scenario():
        cancelled = []

        class Wrapper:
            def __init__(self):
                self._futures, self._results = {}, {}

            def startReq(self, req):
                f = asyncio.get_running_loop().create_future()
                self._futures[req] = f
                return f

            def _endReq(self, req):
                self._futures.pop(req).set_result(None)

            def accountSummary(self, *args):
                pass

        w = Wrapper()

        def request(req, group, tags):
            w.accountSummary(req, "DU000000", "NetLiquidation", "10000000", "USD")
            w._endReq(req)  # two mandatory account fields never arrived

        ib = SimpleNamespace(
            wrapper=w,
            client=SimpleNamespace(
                getReqId=lambda: 1,
                reqAccountSummary=request,
                cancelAccountSummary=cancelled.append,
            ),
        )
        with pytest.raises(SafetyError):
            await account_values(ib, "DU000000")
        assert cancelled == [1]

    run(scenario())


def test_inbox_uses_existing_box_r_snapshot_without_mutating_it():
    from _system.trading.rs_paper_executor.inbox import proposals

    candidate = {
        "id": "sec:one",
        "ticker": "TEST",
        "cik": "12345",
        "status": "scheduled",
        "checks": {"announcement": {"state": "pass"}, "repeat": {"state": "pass"}},
        "implementation_conditions": [],
        "source_urls": [{"sha256": "a" * 64}],
        "analyzed_at": "2026-11-18T14:59:20Z",
        "published_at": "2026-11-18T14:59:00Z",
        "first_seen_at": "2026-11-18T14:59:10Z",
        "ordinal_min": 2,
        "financials": {"score": 34, "signal_count": 5, "period": "2026-06-30"},
    }
    operations = {"generated_at": NOW, "candidates": [candidate]}
    original = deepcopy(operations)
    proof = {
        "identities": {
            "TEST": {
                "cik": "12345",
                "conid": 1001,
                "type": "CS",
                "currency": "USD",
                "verified": True,
                "at": "2026-11-18T14:59:30Z",
                "valid_until": "2026-11-18T21:00:00Z",
                "source_url": "https://example.invalid/verified-reference",
                "source_sha256": "b" * 64,
                "action_source_sha256": "a" * 64,
                "action_day": "2026-11-25",
                "ratio": 10,
                "conditions_resolved": True,
                "action_id": "canonical-action",
            }
        }
    }
    rows = proposals(operations, proof, NOW)
    assert len(rows) == 1 and rows[0]["expected_conid"] == 1001
    assert operations == original
    proof["identities"]["TEST"]["action_source_sha256"] = "c" * 64
    assert not proposals(operations, proof, NOW)
    with pytest.raises(SafetyError):
        proposals({**operations, "generated_at": "2026-11-18T13:00:00Z"}, proof, NOW)


@pytest.mark.parametrize(
    "url",
    [
        "http://api.cloudflare.com/x",
        "https://evil.invalid/x",
        "https://api.cloudflare.com/wrong-path",
        "https://user@api.cloudflare.com/x",
    ],
)
def test_inbox_rejects_untrusted_hosts_before_network(url):
    from _system.trading.rs_paper_executor.inbox import read_https

    with pytest.raises(SafetyError):
        read_https(url, "not-a-token")


def test_cli_preflight_and_missing_connect_flag_open_no_socket(tmp_path, capsys):
    from _system.trading.rs_paper_executor.__main__ import main
    from dataclasses import asdict

    config = tmp_path / "paper.json"
    config.write_text(
        json.dumps(
            {
                "endpoint": asdict(PaperEndpoint("DU000000", 171, 4002)),
                "policy": asdict(
                    Policy(
                        spx_reserve=1_000_000, cash_buffer=100000, daily_loss_limit=2500
                    )
                ),
            }
        )
    )
    assert main(["preflight", "--config", str(config)]) == 0
    assert json.loads(capsys.readouterr().out)["connection_opened"] is False
    assert main(["run", "--config", str(config)]) == 2
    assert "no connection was opened" in capsys.readouterr().out


def test_notification_outbox_redacts_retries_and_never_loses_event(setup):
    from _system.trading.rs_paper_executor.notify import deliver_alerts

    _, j, _ = setup
    j.event(
        NOW, "entry_halt", {"account": "DO-NOT-SEND", "error": "SECRET-DO-NOT-SEND"}
    )
    calls = []

    def failed(url, body):
        raise OSError("network unavailable")

    with pytest.raises(OSError):
        deliver_alerts(j, "https://hooks.slack.com/services/test", NOW, post=failed)
    assert j.get("alert_cursor", 0) == 0
    later = (datetime.fromisoformat(NOW) + timedelta(seconds=61)).isoformat()
    deliver_alerts(
        j,
        "https://hooks.slack.com/services/test",
        later,
        post=lambda url, body: calls.append(body),
    )
    assert len(calls) == 1
    assert "DO-NOT-SEND" not in json.dumps(calls)
    assert j.get("alert_cursor") > 0
    with pytest.raises(SafetyError):
        deliver_alerts(j, "https://evil.invalid/services/test", later, post=failed)


def test_reconnect_discards_old_quotes_and_uses_one_listener():
    class Event:
        def __init__(self):
            self.listeners = []

        def __iadd__(self, handler):
            self.listeners.append(handler)
            return self

        def __isub__(self, handler):
            self.listeners.remove(handler)
            return self

    class IB:
        def __init__(self):
            self.pendingTickersEvent = Event()
            self.client = SimpleNamespace(clientId=171)

        async def connectAsync(self, *args, **kwargs):
            pass

        def isConnected(self):
            return True

        def managedAccounts(self):
            return ["DU000000"]

        def reqMarketDataType(self, value):
            assert value == 1

        def disconnect(self):
            pass

    ib = IB()
    b = PaperIBKR(PaperEndpoint("DU000000", 171, 4002), lambda: {}, ib=ib)
    run(b.connect())
    b.tickers[1001] = object()
    b.components[1001] = {"bid_at": NOW}
    run(b.connect())
    assert not b.tickers and not b.components
    assert len(ib.pendingTickersEvent.listeners) == 1
    b.close()
    assert not ib.pendingTickersEvent.listeners


def test_cover_halt_clock_survives_quote_updates_and_uses_verified_halt_only_fallback():
    class IB:
        client = SimpleNamespace(clientId=171)

        def isConnected(self):
            return True

        def managedAccounts(self):
            return ["DU000000"]

    evidence = {}
    def read_evidence():
        if not evidence:
            raise OSError("Box R unavailable")
        return evidence

    b = PaperIBKR(
        PaperEndpoint("DU000000", 171, 4002), read_evidence, ib=IB(), clock=lambda: NOW
    )
    ticker = SimpleNamespace(marketDataType=1, halted=0, contract=SimpleNamespace(conId=1001))
    b.tickers[1001] = ticker
    def tick(kind, at):
        ticker.ticks = [SimpleNamespace(tickType=kind, time=datetime.fromisoformat(at))]
        b.receive_ticks([ticker])

    at = "2026-11-18T14:59:55+00:00"
    tick(49, at)
    tick(1, NOW)
    assert run(b.exit_eligibility(1001))["at"] == at
    ticker.halted = 1
    tick(49, NOW)
    assert run(b.exit_eligibility(1001))["halted"] is True
    b.clock = lambda: "2026-11-18T15:00:35+00:00"
    tick(1, b.now())
    with pytest.raises(SafetyError):
        run(b.exit_eligibility(1001))
    evidence["eligibility"] = {"1001": dict(
        conid=1001, halted=False, ssr=None, complete=False, source_verified=False,
        halt_complete=True, halt_at=b.now(), deciding_sources={"halted": ["approved_feed"]},
    )}
    assert run(b.exit_eligibility(1001))["halted"] is False
    assert not run(b.eligibility(1001))["complete"]
    tick(49, b.now())  # A current broker halt prevails over a local clear.
    assert run(b.exit_eligibility(1001))["halted"] is True
    b.components[1001].pop("halt_at")
    evidence["eligibility"]["1001"].update(complete=True, source_verified=True, at=b.now(), recall=True)
    local = run(b.exit_eligibility(1001))
    assert local["recall"] and not local["halted"]
    def corrupt():
        raise ValueError("invalid local evidence JSON")
    b.evidence = corrupt
    ticker.halted = 0
    tick(49, b.now())
    assert run(b.exit_eligibility(1001))["halted"] is False


def test_fresh_completed_order_beats_stale_working_cache(monkeypatch):
    import sys
    import _system.trading.rs_paper_executor.ibkr as adapter

    async def positions(*args):
        return {}

    async def values(*args):
        return {
            "NetLiquidation": 10000000,
            "AvailableFunds": 5000000,
            "ExcessLiquidity": 5000000,
        }

    monkeypatch.setattr(adapter, "positions_for_account", positions)
    monkeypatch.setattr(adapter, "account_values", values)
    monkeypatch.setitem(
        sys.modules,
        "ib_insync",
        SimpleNamespace(ExecutionFilter=lambda **kwargs: kwargs),
    )
    ref = "RSPAPER|" + "a" * 20
    order = SimpleNamespace(
        orderRef=ref,
        account="DU000000",
        clientId=171,
        action="SELL",
        totalQuantity=73,
        orderId=1,
        permId=101,
    )

    def trade(status):
        return SimpleNamespace(
            order=order,
            contract=SimpleNamespace(conId=1001),
            orderStatus=SimpleNamespace(status=status, filled=0, permId=101),
        )

    class IB:
        client = SimpleNamespace(clientId=171)

        def isConnected(self):
            return True

        def managedAccounts(self):
            return ["DU000000"]

        async def reqAllOpenOrdersAsync(self):
            return []

        async def reqCompletedOrdersAsync(self, *args):
            return [trade("Cancelled")]

        async def reqExecutionsAsync(self, *args):
            return []

        def trades(self):
            return [trade("Submitted")]

    b = PaperIBKR(
        PaperEndpoint("DU000000", 171, 4002), lambda: {}, ib=IB(), clock=lambda: NOW
    )
    b.known_refs = {ref}
    assert run(b.snapshot())["orders"][0]["state"] == "cancelled"


def test_daily_loss_latch_survives_secondary_error(setup):
    e, j, b = setup
    run(e.enter(signal(), b.snap, NOW))
    b.execute()
    run(e.reconcile(NOW))
    b.book["ask"] = 16
    run(e.protect(b.snap, NOW))
    assert j.get("daily_loss_day") == "2026-11-18"
    e.halt(NOW, "secondary_source_failure")
    with pytest.raises(SafetyError, match="daily-loss"):
        run(e.resume_entries(NOW))


def test_inactive_status_is_not_proof_of_rejection():
    order = SimpleNamespace(
        orderRef="RSPAPER|" + "a" * 20,
        account="DU000000",
        clientId=171,
        action="SELL",
        totalQuantity=73,
        orderId=1,
        permId=101,
    )
    trade = SimpleNamespace(
        order=order,
        contract=SimpleNamespace(conId=1001),
        orderStatus=SimpleNamespace(status="Inactive", filled=0, permId=101),
    )
    assert PaperIBKR.order_row(trade)["state"] == "uncertain"


def clipped_policy(**overrides):
    return Policy(**{
        "target_notional": 5000, "max_name_notional": 5000, "max_gross_notional": 50000,
        "max_names": 10, "spx_reserve": 1_000_000, "cash_buffer": 100_000,
        "daily_loss_limit": 2500, "entry_clip_notional": 1000, "max_orders_per_session": 60,
        **overrides,
    })


class ClipBroker(Broker):
    max_data_lines = 10

    def __init__(self):
        super().__init__()
        self.book["ask"] = self.book["bid"]

    async def qualify(self, proposal):
        return {**await super().qualify(proposal), "conid": proposal["expected_conid"]}

    async def quote(self, conid):
        return {**await super().quote(conid), "conid": conid}

    async def eligibility(self, conid):
        return {**await super().eligibility(conid), "conid": conid}

    async def borrow(self, conid):
        return {**await super().borrow(conid), "conid": conid}

    def execute(self, index=0, shares=None, exec_id="fill1"):
        conid = self.snap["orders"][index]["conid"]
        first_position = self.snap["positions"].get(1001, 0)
        super().execute(index, shares, exec_id)
        if conid != 1001:
            delta = self.snap["positions"][1001] - first_position
            self.snap["positions"][1001] = first_position
            self.snap["positions"][conid] = self.snap["positions"].get(conid, 0) + delta

    def advance(self, second, *, bid_size=None, ask=None):
        self.clock = (datetime.fromisoformat(NOW) + timedelta(seconds=second)).isoformat()
        self.book.update({key: self.clock for key in ("bid_at", "ask_at", "bid_size_at", "ask_size_at")})
        if bid_size is not None:
            self.book["bid_size"] = bid_size
        if ask is not None:
            self.book["ask"] = ask
        for record in (self.snap, self.proof, self.loan, self.preview):
            record["at"] = self.clock


@pytest.fixture
def clipped_setup(tmp_path):
    policy = clipped_policy()
    broker = ClipBroker()
    endpoint = PaperEndpoint("DU000000", 171, 4002)
    journal = Journal(tmp_path / "clips.sqlite", policy.digest)
    engine = Executor(endpoint, policy, journal, broker)
    yield engine, journal, broker
    journal.close()


def test_clipped_policy_preserves_the_legacy_hash_and_checks_quote_capacity(tmp_path):
    assert Policy().digest == "dd3f3e9c53134c2ced49eada620990f70d37ef8c5e154fb59cbc3b83a7c3dcc1"
    with pytest.raises(SafetyError, match="portfolio limit"):
        clipped_policy(entry_clip_notional=None).validate()
    policy = clipped_policy().validate()
    broker = ClipBroker()
    broker.max_data_lines = 8
    journal = Journal(tmp_path / "clips.sqlite", policy.digest)
    try:
        with pytest.raises(SafetyError, match="10 protected quote lines"):
            Executor(PaperEndpoint("DU000000", 171, 4002), policy, journal, broker)
        assert broker.sent == []
    finally:
        journal.close()


def test_clips_wait_for_cancel_confirmation_cooldown_and_new_depth(clipped_setup):
    engine, journal, broker = clipped_setup
    proposal = signal()
    run(engine.tick([proposal], broker.now()))
    assert [order["shares"] for order in broker.sent] == [100]
    broker.advance(1)
    broker.execute(shares=80)
    broker.advance(31, bid_size=11000)
    run(engine.tick([proposal], broker.now()))
    assert len(broker.cancelled) == 1 and len(broker.sent) == 1
    assert journal.rows("positions")[0]["shares"] == 80
    broker.advance(35, bid_size=11000)
    broker.snap["orders"][0]["state"] = "cancelled"
    run(engine.tick([proposal], broker.now()))
    assert journal.rows("orders")[0]["terminal_at"] == broker.now()
    broker.advance(54, bid_size=11000)
    run(engine.tick([proposal], broker.now()))
    assert len(broker.sent) == 1
    broker.advance(55, bid_size=10000)
    run(engine.tick([proposal], broker.now()))
    assert len(broker.sent) == 1
    broker.advance(56, bid_size=11000)
    run(engine.tick([proposal], broker.now()))
    assert [order["shares"] for order in broker.sent] == [100, 100]
    assert len(journal.rows("signals")) == 1
    assert [json.loads(order["payload"])["clip_number"] for order in journal.rows("orders")] == [1, 2]
    broker.advance(57)
    broker.execute(index=1, exec_id="fill2")
    run(engine.reconcile(broker.now()))
    position = journal.rows("positions")[0]
    assert position["shares"] == 180
    assert json.loads(position["payload"])["entry_maintenance_margin"] == 20_000


def test_clipped_parent_reserves_unused_dollars_against_other_names(tmp_path):
    policy = clipped_policy(max_gross_notional=5000)
    journal = Journal(tmp_path / "clips.sqlite", policy.digest)
    broker = ClipBroker()
    engine = Executor(PaperEndpoint("DU000000", 171, 4002), policy, journal, broker)
    try:
        run(engine.tick([signal(), signal(id="second", cik="2", expected_conid=1002)], broker.now()))
        assert len(broker.sent) == 1 and broker.sent[0]["shares"] == 100
        stored = json.loads(journal.rows("signals")[0]["payload"])
        assert stored["entry_plan"]["notional"] == 5000
        assert any(
            "no supported capacity" in row["payload"]
            for row in journal.rows("events") if row["kind"] == "proposal_blocked"
        )
    finally:
        journal.close()


def test_ten_clip_plans_fill_and_are_protectable_together(clipped_setup):
    engine, journal, broker = clipped_setup
    proposals = [signal(id=f"parent:{i}", action_id=f"action:{i}", cik=str(i + 1),
                        ticker=f"TEST{i}", expected_conid=1001 + i) for i in range(11)]
    run(engine.tick(proposals, broker.now()))
    assert len(broker.sent) == len(journal.rows("signals")) == 10
    assert sum(json.loads(row["payload"])["entry_plan"]["notional"] for row in journal.rows("signals")) == 50000
    broker.advance(1)
    for i in range(10):
        broker.execute(i, exec_id=f"fill{i}")
    run(engine.tick([], broker.now()))
    assert len(journal.rows("positions")) == 10
    assert not journal.get("entry_halt")


def test_cover_trigger_stops_unsubmitted_clips_permanently(clipped_setup):
    engine, journal, broker = clipped_setup
    run(engine.tick([signal()], broker.now()))
    broker.advance(1)
    broker.execute()
    broker.advance(22, bid_size=11000, ask=12.01)
    run(engine.tick([signal()], broker.now()))
    assert [order["side"] for order in broker.sent] == ["SELL", "BUY"]
    assert journal.get("clip_stop:" + signal()["id"]) == "stop_trigger"
    broker.advance(23, ask=10.01)
    broker.execute(index=1, exec_id="cover1")
    broker.advance(45, bid_size=12000)
    run(engine.tick([signal()], broker.now()))
    assert len(broker.sent) == 2


def test_clipped_parent_survives_a_restart_and_counts_each_sell_once(tmp_path):
    path = tmp_path / "clips.sqlite"
    policy = clipped_policy()
    broker = ClipBroker()
    endpoint = PaperEndpoint("DU000000", 171, 4002)
    journal = Journal(path, policy.digest)
    try:
        engine = Executor(endpoint, policy, journal, broker)
        run(engine.tick([signal()], broker.now()))
        broker.advance(1)
        broker.execute()
        run(engine.reconcile(broker.now()))
    finally:
        journal.close()
    recovered = Journal(path, policy.digest)
    try:
        engine = Executor(endpoint, policy, recovered, broker)
        broker.advance(20, bid_size=12000)
        run(engine.tick([signal()], broker.now()))
        assert len(broker.sent) == 1
        broker.advance(21)
        run(engine.tick([signal(source_sha256="b" * 64)], broker.now()))
        assert len(broker.sent) == 1
        for i in range(1, 5):
            broker.advance(21 * i, bid_size=12000 + i * 1000)
            run(engine.tick([signal()], broker.now()))
            assert len(broker.sent) == i + 1
            broker.advance(21 * i + 1)
            broker.execute(i, exec_id=f"fill_{i}")
            run(engine.reconcile(broker.now()))
        broker.advance(106, bid_size=20000)
        run(engine.tick([signal()], broker.now()))
        assert len(broker.sent) == len(recovered.rows("fills")) == 5
        assert sum(order["shares"] * order["limit"] for order in broker.sent) <= 5000
        assert len(recovered.rows("positions")) == 1
        assert len({order["ref"] for order in broker.sent}) == 5
    finally:
        recovered.close()


def test_clip_dollar_cap_uses_the_ask_with_a_sell_limit_at_the_bid(clipped_setup):
    engine, journal, broker = clipped_setup
    broker.advance(0, ask=10.02)
    run(engine.tick([signal()], broker.now()))
    assert broker.sent[0]["shares"] == 99
    assert broker.sent[0]["limit"] == 10
    plan = json.loads(journal.rows("signals")[0]["payload"])["entry_plan"]
    assert plan["max_shares"] == 499


def test_working_clip_cancels_at_the_parent_expiry_even_before_its_order_ttl(clipped_setup):
    engine, journal, broker = clipped_setup
    broker.advance(839)
    run(engine.tick([signal()], broker.now()))
    assert len(broker.sent) == 1
    broker.advance(840)
    run(engine.tick([], broker.now()))
    assert [order["ref"] for order in broker.cancelled] == [broker.sent[0]["ref"]]
    assert journal.rows("orders")[0]["state"] == "working"


def test_clip_waits_when_the_bid_moves_below_its_original_limit(clipped_setup):
    engine, journal, broker = clipped_setup
    run(engine.tick([signal()], broker.now()))
    broker.advance(1)
    broker.execute()
    run(engine.reconcile(broker.now()))
    broker.advance(25, bid_size=12000, ask=9.99)
    broker.book["bid"] = 9.98
    run(engine.tick([signal()], broker.now()))
    assert len(broker.sent) == 1
    assert journal.get("blocked:" + signal()["id"])["reason"] == "bid below the first clip's limit"
