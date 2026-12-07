from __future__ import annotations

import sys
import types
from decimal import Decimal

import pytest

from _system.trading.portfolio_hub.allocation_policy import ReverseSplitOrderBlocked
from _system.trading.portfolio_hub.ib_bridge import (
    DEFAULT_BRIDGE_CLIENT_ID,
    BridgeProfile,
    BridgeUnavailable,
    IbOrderBridge,
    OrderOwnershipError,
)


# ib_async is not installed in CI; the bridge only imports it lazily inside the
# calls that build contracts and orders, so a tiny stub covers those paths.
class _Contract:
    def __init__(self, conId=0, **kw):
        self.conId, self.currency, self.multiplier = conId, "USD", None
        for k, v in kw.items():
            setattr(self, k, v)


class _LimitOrder:
    def __init__(self, action, quantity, price):
        self.action, self.totalQuantity, self.lmtPrice = action, quantity, price
        self.orderId, self.clientId, self.permId = 5001, 91, 900001
        self.orderRef, self.tif, self.outsideRth = "", "DAY", False
        self.account, self.transmit, self.whatIf = "", False, False


@pytest.fixture(autouse=True)
def _stub_ib_async(monkeypatch):
    module = types.ModuleType("ib_async")
    module.Contract = _Contract
    module.LimitOrder = _LimitOrder
    module.IB = object
    monkeypatch.setitem(sys.modules, "ib_async", module)
    return module


class FakeStatus:
    def __init__(self, status="Submitted", filled="0", remaining="10"):
        self.status, self.filled, self.remaining, self.avgFillPrice = status, filled, remaining, 0.0


class FakeTrade:
    def __init__(self, order, status=None):
        self.order, self.orderStatus, self.contract = order, status or FakeStatus(), _Contract(101)


class FakeOrder:
    def __init__(self, order_ref="", client_id=91, order_id=5001):
        self.orderRef, self.clientId, self.orderId, self.permId = order_ref, client_id, order_id, 900001


class FakeTicker:
    def __init__(self, bid=25.39, ask=25.41):
        self.bid, self.ask = bid, ask


class FakePosition:
    def __init__(self, conid, position):
        self.contract, self.position = _Contract(conid), position


class FakeIB:
    def __init__(self, *, open_orders=None, completed=None, ticker=None, positions=None):
        self._open = open_orders if open_orders is not None else []
        self._completed = completed or []
        self._ticker = ticker if ticker is not None else FakeTicker()
        self._positions = positions or []
        self.placed, self.cancelled, self.global_cancels = [], [], 0
        self.market_data_type = None

    def isConnected(self): return True
    def managedAccounts(self): return ["U123"]
    def reqMarketDataType(self, kind): self.market_data_type = kind
    def reqAllOpenOrders(self): return self._open
    def reqCompletedOrders(self, apiOnly=False): return self._completed
    def qualifyContracts(self, contract): return [_Contract(getattr(contract, "conId", 0) or 101, symbol=getattr(contract, "symbol", "MSFT"), secType=getattr(contract, "secType", "STK"))]

    def reqContractDetails(self, contract):
        # Contract details carry the contract itself; quote() reads minTick off
        # the detail while the resolver reads identity off detail.contract.
        resolved = _Contract(
            getattr(contract, "conId", 0) or 101,
            symbol=getattr(contract, "symbol", "MSFT"),
            secType=getattr(contract, "secType", "STK"),
            localSymbol=getattr(contract, "localSymbol", None) or getattr(contract, "symbol", "MSFT"),
            exchange=getattr(contract, "exchange", "SMART"),
            lastTradeDateOrContractMonth=getattr(contract, "lastTradeDateOrContractMonth", ""),
            strike=getattr(contract, "strike", 0.0),
            right=getattr(contract, "right", ""),
        )
        return [types.SimpleNamespace(minTick=0.01, contract=resolved, longName="Test Contract")]

    def reqSecDefOptParams(self, symbol, exchange, sec_type, conid):
        return [types.SimpleNamespace(
            tradingClass=symbol, exchange="SMART", multiplier="100",
            expirations={"20270129", "20260918"}, strikes={520.0, 540.0, 620.0},
        )]
    def reqMktData(self, *a, **kw): return self._ticker
    def cancelMktData(self, contract): pass
    def positions(self, account=None): return self._positions
    def sleep(self, seconds): pass
    def whatIfOrder(self, contract, order):
        return types.SimpleNamespace(
            initMarginChange="1250.00", maintMarginChange="750.00",
            equityWithLoanChange="-1.00", commission="1.00",
        )

    def placeOrder(self, contract, order):
        self.placed.append(order)
        return FakeTrade(order)

    def cancelOrder(self, order): self.cancelled.append(order)
    def reqGlobalCancel(self): self.global_cancels += 1  # must never be called
    def disconnect(self): pass


def bridge(ib, *, recovered=True):
    b = IbOrderBridge(BridgeProfile(account_id="U123", account_alias="primary"), ib=ib)
    if recovered:
        b.recover()
    return b


def ticket(**overrides):
    base = {
        "conid": 101, "action": "BUY", "quantity_decimal": "10",
        "limit_price_decimal": "25.40", "tif": "DAY", "outside_rth": False,
        "order_ref": "MAGIS|single_stock|drew|abc-123",
        # These tests drive the one call that reaches the exchange, and it now
        # refuses anything not explicitly live.
        "mode": "live",
    }
    return {**base, **overrides}


def test_recovery_refuses_hub_orderrefs_owned_by_another_client():
    # A MAGIS ref from a client id that is not the bridge means a second session is
    # transmitting into the hub namespace; commands must not be accepted.
    ib = FakeIB(open_orders=[FakeTrade(FakeOrder("MAGIS|single_stock|drew|x", client_id=77))])
    with pytest.raises(OrderOwnershipError):
        bridge(ib, recovered=False).recover()


def test_recovery_classifies_hub_and_foreign_orders():
    ib = FakeIB(open_orders=[
        FakeTrade(FakeOrder("MAGIS|single_stock|drew|x", client_id=91)),
        FakeTrade(FakeOrder("", client_id=0, order_id=7)),
    ])
    result = bridge(ib, recovered=False).recover()
    assert result["hub_orders"] == ["MAGIS|single_stock|drew|x"]
    assert result["foreign_orders"] == ["order:7"]


def test_commands_are_refused_before_recovery_completes():
    with pytest.raises(BridgeUnavailable):
        bridge(FakeIB(), recovered=False).quote(101)


def test_quote_reports_live_nbbo_tick_and_position():
    ib = FakeIB(positions=[FakePosition(101, 25)])
    quote = bridge(ib).quote(101)
    assert (quote["bid"], quote["ask"]) == ("25.39", "25.41")
    assert quote["min_tick"] == "0.01"
    assert quote["current_position"] == "25"
    assert quote["as_of"].endswith("Z")


def test_quote_fails_closed_without_a_two_sided_market():
    # A missing side must raise, not degrade into a one-sided price that the
    # price-band check would then happily accept.
    ib = FakeIB(ticker=FakeTicker(bid=float("nan"), ask=25.41))
    with pytest.raises(BridgeUnavailable):
        bridge(ib).quote(101)


def test_what_if_returns_broker_margin_not_an_estimate():
    preview = bridge(FakeIB()).what_if(ticket())
    assert preview["value_kind"] == "ibkr_what_if"
    assert preview["initial_margin_change"] == "1250.00"
    assert preview["transmitted"] is False


def test_place_limit_stamps_the_hub_orderref_and_transmits():
    ib = FakeIB()
    result = bridge(ib).place_limit(ticket())
    assert result["transmitted"] is True
    assert result["order_ref"] == "MAGIS|single_stock|drew|abc-123"
    assert ib.placed[0].transmit is True
    assert ib.placed[0].orderRef == "MAGIS|single_stock|drew|abc-123"
    assert ib.placed[0].account == "U123"


def test_place_limit_refuses_an_order_without_a_hub_orderref():
    ib = FakeIB()
    with pytest.raises(OrderOwnershipError):
        bridge(ib).place_limit(ticket(order_ref="manual-123"))
    assert ib.placed == []


def test_place_limit_checks_the_claims_at_the_last_transmitting_boundary(monkeypatch, tmp_path):
    monkeypatch.setenv("IB_ACCOUNT_SYMBOL_CLAIMS_DIR", str(tmp_path))
    ib = FakeIB()
    with pytest.raises(ReverseSplitOrderBlocked, match="unreadable"):
        bridge(ib).place_limit(ticket())
    assert ib.placed == []


def test_cancel_requires_proven_ownership():
    ref = "MAGIS|single_stock|drew|abc-123"
    ib = FakeIB(open_orders=[FakeTrade(FakeOrder(ref, client_id=91, order_id=5001))])
    b = bridge(ib)

    with pytest.raises(OrderOwnershipError):
        b.cancel_owned_order("manual-1", 91, 5001)          # not a hub ref
    with pytest.raises(OrderOwnershipError):
        b.cancel_owned_order(ref, 77, 5001)                 # another client's order
    with pytest.raises(OrderOwnershipError):
        b.cancel_owned_order(ref, 91, 9999)                 # no matching working order
    assert ib.cancelled == []

    assert b.cancel_owned_order(ref, 91, 5001)["status"] == "PendingCancel"
    assert len(ib.cancelled) == 1
    assert ib.global_cancels == 0


def test_uncertain_send_is_resolved_by_orderref_across_open_and_completed():
    ref = "MAGIS|single_stock|drew|abc-123"
    completed = FakeTrade(FakeOrder(ref), FakeStatus("Filled", filled="10", remaining="0"))
    b = bridge(FakeIB(completed=[completed]))
    found = b.find_owned_order(ref)
    assert found["status"] == "Filled" and found["filled"] == "10"
    assert b.find_owned_order("MAGIS|single_stock|drew|missing") is None


def test_bridge_never_calls_global_cancel():
    # reqGlobalCancel would cancel manual and producer orders the hub does not own,
    # so no call site may exist. The prose ban in the module docstring is allowed;
    # an actual invocation is not.
    import inspect
    import re

    from _system.trading.portfolio_hub import ib_bridge

    assert not hasattr(IbOrderBridge, "cancel_all")
    assert not re.search(r"\.reqGlobalCancel\s*\(", inspect.getsource(ib_bridge))


def test_a_lost_acknowledgement_is_never_retried_by_the_bridge():
    """Transport failure after placeOrder must surface, not resend.

    GuardedOrderService moves the intent to SubmitUncertain and resolves it by
    reconciliation; a retry here could double the position.
    """
    class ExplodingIB(FakeIB):
        def placeOrder(self, contract, order):
            self.placed.append(order)
            raise ConnectionError("gateway dropped after transmit")

    ib = ExplodingIB()
    with pytest.raises(ConnectionError):
        bridge(ib).place_limit(ticket())
    assert len(ib.placed) == 1  # transmitted once, never retried here


def test_bridge_satisfies_the_guarded_service_order_broker_protocol():
    from _system.trading.portfolio_hub.orders import GuardedOrderService  # noqa: F401

    for method in ("quote", "what_if", "place_limit", "find_owned_order", "cancel_owned_order"):
        assert callable(getattr(IbOrderBridge, method))


def test_limit_order_quantity_is_always_positive():
    ib = FakeIB()
    bridge(ib).place_limit(ticket(action="SELL", quantity_decimal="-10"))
    assert ib.placed[0].totalQuantity == 10.0
    assert ib.placed[0].action == "SELL"
    assert Decimal(str(ib.placed[0].lmtPrice)) == Decimal("25.4")


class LeakTrackingIB(FakeIB):
    """Counts market-data lines so a leak is visible instead of theoretical."""

    def __init__(self, *, explode_on_sleep=False, **kw):
        super().__init__(**kw)
        self.open_lines = 0
        self.peak_lines = 0
        self.snapshot_flags = []
        self.explode_on_sleep = explode_on_sleep

    def reqMktData(self, contract, generic="", snapshot=False, regulatory=False):
        self.snapshot_flags.append(snapshot)
        self.open_lines += 1
        self.peak_lines = max(self.peak_lines, self.open_lines)
        return self._ticker

    def cancelMktData(self, contract):
        self.open_lines -= 1

    def sleep(self, seconds):
        if self.explode_on_sleep:
            raise TimeoutError("gateway stalled mid-quote")


def test_quote_requests_a_snapshot_not_a_streaming_line():
    # A streaming line is held until cancelled and is drawn from the account-wide
    # pool shared with the SPX 0DTE and LS producers on the same Gateway.
    ib = LeakTrackingIB(positions=[FakePosition(101, 25)])
    bridge(ib).quote(101)
    assert ib.snapshot_flags == [True]


def test_quote_releases_its_market_data_line_even_when_it_fails():
    ib = LeakTrackingIB(explode_on_sleep=True)
    with pytest.raises(TimeoutError):
        bridge(ib).quote(101)
    assert ib.open_lines == 0, "a failed quote leaked a market-data line"


def test_repeated_quotes_never_accumulate_market_data_lines():
    ib = LeakTrackingIB(positions=[FakePosition(101, 25)])
    b = bridge(ib)
    for _ in range(50):
        b.quote(101)
    assert ib.open_lines == 0
    assert ib.peak_lines == 1, f"held {ib.peak_lines} lines at once; the pool is shared with SPX"


def test_bridge_client_id_avoids_every_reserved_producer_id():
    # _system/trading/sleeves/config.yaml reserves 0, 17 (SPX), 41 (ls-algo),
    # 87 and 90, and the sleeves themselves take 71-73. A collision would
    # disconnect whichever process connected first.
    # Fixed IDs: 0 + 41 + 77 + 90 + 197/207 (ls-algo), 17 (SPX live executor),
    # 71-73 (sleeves), 82 (hub observer), 87 (historical). Ranges are ls-algo
    # worker pools: 241-273 (41+200+i), 341-373 (41+300+i), 551 (41+510),
    # 1041+ (41+1000+16i+leg). See CLAUDE.md (IB Gateway coexistence).
    # 18 is spx-0dte's ibc_guard handshake probe (read-only connect/disconnect,
    # never subscribes or transmits) -- added to the contract 2026-08-20.
    reserved = {0, 17, 18, 41, 77, 87, 90, 197, 207, 71, 72, 73, 82}
    reserved_ranges = [(241, 273), (341, 373), (551, 551), (1041, 2100)]

    def clear(client_id):
        return client_id not in reserved and not any(
            low <= client_id <= high for low, high in reserved_ranges
        )

    assert clear(DEFAULT_BRIDGE_CLIENT_ID)
    assert clear(BridgeProfile().client_id)
    assert clear(81)  # collector default (broker.py)


def test_bridge_never_binds_orders_created_by_other_clients():
    # reqAutoOpenOrders(True) would bind TWS-created orders to this client,
    # which is how a hub session could end up owning an SPX order.
    import inspect
    import re

    from _system.trading.portfolio_hub import ib_bridge

    assert not re.search(r"\.reqAutoOpenOrders\s*\(", inspect.getsource(ib_bridge))


# etf-0dte (spx-0dte's SPY / QQQ / TSLA / NVDA / AMZN 0DTE executors, clients
# 50-54, and their dead-executor watchdogs 130-134) stamps every order SPY0DTE|,
# QQQ0DTE|, TSLA0DTE|, NVDA0DTE| or AMZN0DTE|.
# Rule 7: an order is the hub's only with a MAGIS| ref, client 91 and the
# configured account. These pin that every etf-0dte order is foreign to the
# bridge -- visible, never modified, never cancelled, never resolved as ours --
# with no etf-0dte special case in the bridge to drift.
ETF_0DTE_ORDERS = [
    ("SPY0DTE|ORB|2026-10-27|t1", 50),
    ("QQQ0DTE|ORB|2026-10-27|t1", 51),
    ("SPY0DTE|CLOSEOUT|2026-10-27|1557", 130),
    ("QQQ0DTE|WATCHDOG|2026-10-27", 131),
    ("SPY0DTE|UNWIND|2026-10-28", 50),
    ("TSLA0DTE|ORB|2026-11-09|t1", 52),
    ("TSLA0DTE|WATCHDOG|2026-11-09", 132),
    ("TSLA0DTE|UNWIND|2026-11-10", 52),
    ("NVDA0DTE|ORB|2026-11-11|t1", 53),
    ("NVDA0DTE|WATCHDOG|2026-11-11", 133),
    ("NVDA0DTE|UNWIND|2026-11-12", 53),
    ("AMZN0DTE|ORB|2026-11-11|t1", 54),
    ("AMZN0DTE|WATCHDOG|2026-11-11", 134),
    ("AMZN0DTE|UNWIND|2026-11-12", 54),
]


def test_recovery_lists_every_etf_0dte_order_as_foreign():
    trades = [FakeTrade(FakeOrder(ref, client_id=cid, order_id=6000 + i)) for i, (ref, cid) in enumerate(ETF_0DTE_ORDERS)]
    # Even one on the bridge's own client id: the stamp, not the id, decides.
    trades.append(FakeTrade(FakeOrder("SPY0DTE|ORB|odd", client_id=91, order_id=6999)))
    result = bridge(FakeIB(open_orders=trades), recovered=False).recover()
    assert result["hub_orders"] == []
    assert result["foreign_orders"] == [ref for ref, _ in ETF_0DTE_ORDERS] + ["SPY0DTE|ORB|odd"]


def test_an_etf_0dte_order_is_never_cancelled_even_by_its_own_ids():
    trades = [FakeTrade(FakeOrder(ref, client_id=cid, order_id=6000 + i)) for i, (ref, cid) in enumerate(ETF_0DTE_ORDERS)]
    ib = FakeIB(open_orders=trades)
    b = bridge(ib)
    for i, (ref, cid) in enumerate(ETF_0DTE_ORDERS):
        for client_id in (cid, DEFAULT_BRIDGE_CLIENT_ID):
            with pytest.raises(OrderOwnershipError):
                b.cancel_owned_order(ref, client_id, 6000 + i)
    assert ib.cancelled == []
    assert ib.global_cancels == 0


def test_an_etf_0dte_order_is_never_resolved_or_transmitted_as_the_hubs():
    completed = [FakeTrade(FakeOrder(ref, client_id=cid), FakeStatus("Filled", filled="1", remaining="0"))
                 for ref, cid in ETF_0DTE_ORDERS]
    ib = FakeIB(open_orders=list(completed), completed=completed)
    b = bridge(ib)
    for ref, _ in ETF_0DTE_ORDERS:
        with pytest.raises(OrderOwnershipError):
            b.find_owned_order(ref)
        with pytest.raises(OrderOwnershipError):
            b.place_limit(ticket(order_ref=ref))
    # A MAGIS| prefix is required at the start, so an etf-0dte ref that merely
    # contains it is still foreign.
    with pytest.raises(OrderOwnershipError):
        b.place_limit(ticket(order_ref="SPY0DTE|MAGIS|single_stock|drew|x"))
    assert ib.placed == []


# reverse-split (small-cap stock shorts, client 60, watchdog 140 reserved)
# stamps every order RSLIVE|. Same rule 7, same absence of a special case: its
# orders are foreign to the bridge, its entries and covers never the hub's.
RS_ORDERS = [
    ("RSLIVE|ENTRY|ABCD|2026-11-18|1", 60),
    ("RSLIVE|COVER|ABCD|2026-11-19|2", 60),
    ("RSLIVE|STOP|WXYZ|2026-11-19|3", 60),
    ("RSLIVE|WATCHDOG|FLATTEN|2026-11-19", 140),
]


def test_recovery_lists_every_rs_order_as_foreign():
    trades = [FakeTrade(FakeOrder(ref, client_id=cid, order_id=7000 + i)) for i, (ref, cid) in enumerate(RS_ORDERS)]
    trades.append(FakeTrade(FakeOrder("RSLIVE|ENTRY|odd", client_id=91, order_id=7999)))
    result = bridge(FakeIB(open_orders=trades), recovered=False).recover()
    assert result["hub_orders"] == []
    assert result["foreign_orders"] == [ref for ref, _ in RS_ORDERS] + ["RSLIVE|ENTRY|odd"]


def test_an_rs_order_is_never_cancelled_resolved_or_transmitted_as_the_hubs():
    trades = [FakeTrade(FakeOrder(ref, client_id=cid, order_id=7000 + i), FakeStatus("Filled", filled="1", remaining="0"))
              for i, (ref, cid) in enumerate(RS_ORDERS)]
    ib = FakeIB(open_orders=list(trades), completed=trades)
    b = bridge(ib)
    for i, (ref, cid) in enumerate(RS_ORDERS):
        for client_id in (cid, DEFAULT_BRIDGE_CLIENT_ID):
            with pytest.raises(OrderOwnershipError):
                b.cancel_owned_order(ref, client_id, 7000 + i)
        with pytest.raises(OrderOwnershipError):
            b.find_owned_order(ref)
        with pytest.raises(OrderOwnershipError):
            b.place_limit(ticket(order_ref=ref))
    with pytest.raises(OrderOwnershipError):
        b.place_limit(ticket(order_ref="RSLIVE|MAGIS|single_stock|michael|x"))
    assert ib.cancelled == [] and ib.placed == [] and ib.global_cancels == 0


def test_the_hub_service_only_ever_stamps_its_own_prefix():
    # The bridge refuses anything without MAGIS|; this is why it never sees one:
    # GuardedOrderService.create overwrites whatever ref a ticket arrives with.
    import inspect

    from _system.trading.portfolio_hub import orders

    source = inspect.getsource(orders.GuardedOrderService.create)
    assert 'ticket["order_ref"] = f"MAGIS|' in source


def test_start_limit_keys_live_in_the_unit_section_where_systemd_reads_them():
    """A restart brake in the wrong section is not a brake, and says so quietly.

    systemd logged `Unknown key name 'StartLimitIntervalSec' in section
    'Service', ignoring` on every start of the bridge, so the burst cap meant to
    stop a restart storm -- the fault that masked the collector -- was never in
    force. The warning was in the journal the whole time and nobody was reading
    the journal for warnings, which is why this is a test.
    """
    import configparser
    from pathlib import Path

    deploy = Path(__file__).resolve().parents[1] / "deploy"
    units = sorted(deploy.rglob("*.service"))
    assert units, "no unit files found to check"

    for unit in units:
        parser = configparser.ConfigParser(strict=False, allow_no_value=True)
        parser.optionxform = str
        parser.read(unit, encoding="utf-8")
        for key in ("StartLimitIntervalSec", "StartLimitBurst"):
            assert not parser.has_option("Service", key), (
                f"{unit.name} puts {key} in [Service], where systemd ignores it; "
                "it belongs in [Unit]"
            )

    bridge = deploy / "user" / "portfolio-hub-bridge.service"
    parser = configparser.ConfigParser(strict=False, allow_no_value=True)
    parser.optionxform = str
    parser.read(bridge, encoding="utf-8")
    assert parser.has_option("Unit", "StartLimitBurst"), \
        "the deployed bridge unit must actually carry a burst cap, not merely not misplace one"
    assert parser.has_option("Service", "Restart"), \
        "a burst cap is only meaningful against a Restart= policy"
