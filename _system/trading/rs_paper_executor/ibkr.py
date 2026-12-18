"""Opt-in IBKR PAPER adapter. Never imported by Box R or the live SPX process.

Account pinning, positionMultiEnd proof and request cleanup are adapted from
SPX live/ib_connection.py. No live endpoint or production registry ID is accepted.
"""

from __future__ import annotations

import asyncio
import math
from datetime import datetime, timezone
from types import SimpleNamespace

from .policy import Policy
from .execution_quality import quote_observation
from .safety import SafetyError, fresh, integer, number, owned_order, timestamp


def utc_now():
    return datetime.now(timezone.utc).isoformat()


async def positions_for_account(ib, account, timeout=10):
    """A completed future alone is not proof: require this request's end marker."""
    req = ib.client.getReqId()
    wrapper = ib.wrapper
    future = wrapper.startReq(req)
    rows, ended = [], False
    old_row, old_end = wrapper.positionMulti, wrapper.positionMultiEnd

    def row(request_id, acct, model, contract, position, average):
        if request_id == req and request_id in wrapper._futures:
            if acct != account:
                raise SafetyError("position returned for another account")
            rows.append(SimpleNamespace(contract=contract, position=position))

    def end(request_id):
        nonlocal ended
        if request_id == req:
            ended = request_id in wrapper._futures
            if ended:
                wrapper._endReq(request_id)

    wrapper.positionMulti, wrapper.positionMultiEnd = row, end
    try:
        ib.client.reqPositionsMulti(req, account, "")
        await asyncio.wait_for(future, timeout)
        if not ended:
            raise SafetyError("position snapshot ended without broker completion proof")
        return {
            integer(x.contract.conId, minimum=1): number(x.position, "position quantity")
            for x in rows
        }
    finally:
        try:
            ib.client.cancelPositionsMulti(req)
        finally:
            wrapper.positionMulti, wrapper.positionMultiEnd = old_row, old_end
            wrapper._futures.pop(req, None)
            wrapper._results.pop(req, None)


async def account_values(ib, account, timeout=10):
    req = ib.client.getReqId()
    future = ib.wrapper.startReq(req)
    values = {}
    old = ib.wrapper.accountSummary

    def receive(request_id, acct, tag, value, currency):
        if request_id == req and acct == account and currency == "USD":
            values[tag] = number(value, tag, minimum=0)
        old(request_id, acct, tag, value, currency)

    ib.wrapper.accountSummary = receive
    try:
        ib.client.reqAccountSummary(
            req, "All", "NetLiquidation,AvailableFunds,ExcessLiquidity"
        )
        await asyncio.wait_for(future, timeout)
        if set(values) != {"NetLiquidation", "AvailableFunds", "ExcessLiquidity"}:
            raise SafetyError("required account values missing")
        return values
    finally:
        try:
            ib.client.cancelAccountSummary(req)
        finally:
            ib.wrapper.accountSummary = old
            ib.wrapper._futures.pop(req, None)
            ib.wrapper._results.pop(req, None)


class PaperIBKR:
    MAX_DATA_LINES = 8

    def __init__(self, endpoint, evidence, *, ib=None, clock=utc_now, max_data_lines=MAX_DATA_LINES,
                 max_halt_age=Policy.evidence_age_seconds):
        self.endpoint = endpoint.validate()
        self.evidence = evidence
        self.ib = ib
        self.clock = clock
        self.max_halt_age = max_halt_age
        self.max_data_lines = integer(max_data_lines, minimum=1)
        if self.max_data_lines > self.MAX_DATA_LINES:
            raise SafetyError("paper data-line budget exceeds eight")
        self.contracts, self.tickers, self.components = {}, {}, {}
        self.observed_books, self.submit_quotes, self.fill_quotes = {}, {}, {}
        self.known_refs = set()
        self.position_cache = None
        self.listening = False

    def now(self):
        return self.clock()

    async def connect(self):
        self.endpoint.validate()  # before any socket, even a supposed paper port
        self.endpoint.runtime_guard()
        if self.ib is None:
            from ib_insync import IB

            self.ib = IB()
        if self.listening:
            self.ib.pendingTickersEvent -= self.receive_ticks
            if hasattr(self.ib, "execDetailsEvent"):
                self.ib.execDetailsEvent -= self.observe_fill
            self.listening = False
        # Handles/mappings from a previous connection are never a live book.
        self.contracts.clear()
        self.tickers.clear()
        self.components.clear()
        self.observed_books.clear()
        self.ib.MaxSyncedSubAccounts = 0
        self.ib.RaiseRequestErrors = True

        async def empty_positions():
            return []

        self.ib.reqPositionsAsync = empty_positions
        try:
            await self._connect_socket()
            self.prove()
            self.ib.pendingTickersEvent += self.receive_ticks
            if hasattr(self.ib, "execDetailsEvent"):
                self.ib.execDetailsEvent += self.observe_fill
            self.listening = True
            self.ib.reqMarketDataType(1)
        except Exception:
            self.ib.disconnect()
            raise

    async def _connect_socket(self):
        await self.ib.connectAsync(
            self.endpoint.host,
            self.endpoint.port,
            clientId=self.endpoint.client_id,
            account=self.endpoint.account,
            timeout=10,
        )

    def prove(self):
        if self.ib is None or not self.ib.isConnected():
            raise SafetyError("paper session disconnected")
        self.endpoint.prove_session(self.ib.managedAccounts(), self.ib.client.clientId)

    def receive_ticks(self, tickers):
        names = {
            0: "bid_size_at",
            1: "bid_at",
            2: "ask_at",
            3: "ask_size_at",
            4: "last_at",
            7: "low_at",
            9: "close_at",
            49: "halt_at",
            67: "delayed_ask_at",
            89: "shortable_at",
        }
        for ticker in tickers:
            conid = ticker.contract.conId
            clocks = self.components.setdefault(conid, {})
            for tick in ticker.ticks:
                if tick.tickType in names:
                    clocks[names[tick.tickType]] = tick.time.isoformat()
                # ib_insync's priceSizeTick contains both fields and drops a
                # duplicate size-only callback. Date only the actual matching
                # size, never a price-only update or the other side of the book.
                if tick.tickType in (1, 2) and getattr(ticker, "marketDataType", None) == 1:
                    side = "bid" if tick.tickType == 1 else "ask"
                    size = getattr(tick, "size", None)
                    if (type(size) in (int, float) and math.isfinite(size) and size > 0
                            and size == getattr(ticker, side + "Size", None)
                            and getattr(tick, "price", None) is not None
                            and tick.price == getattr(ticker, side, None)):
                        clocks[side + "_size_at"] = tick.time.isoformat()

            if conid in self.tickers:
                # The mutable ticker can contain a partial packet when execDetails fires.
                # Retain only completed observations alongside their component clocks.
                self.observed_books[conid] = self._ticker_book(conid, ticker)

    def _ticker_book(self, conid, ticker):
        # Optional fields on the same bounded subscription. Never open a second line.
        extras = {}
        for key, attr in (("min_tick", "minTick"), ("last", "last"), ("low", "low"),
                          ("adjusted_close", "close")):
            value = getattr(ticker, attr, None)
            if type(value) in (int, float) and math.isfinite(value) and 0 < value < 1e100:
                extras[key] = value
        return {
            **extras,
            "conid": conid, "bid": getattr(ticker, "bid", None), "ask": getattr(ticker, "ask", None),
            "bid_size": getattr(ticker, "bidSize", None), "ask_size": getattr(ticker, "askSize", None),
            "market_data_type": getattr(ticker, "marketDataType", None), "size_units": "shares",
            "source": "ibkr_stream", **self.components.get(conid, {}),
        }

    def observe_fill(self, trade, fill):
        e = fill.execution
        if (e.orderRef not in self.known_refs or e.acctNumber != self.endpoint.account
                or e.clientId != self.endpoint.client_id or trade.order.orderRef != e.orderRef
                or not e.execId or e.execId in self.fill_quotes):
            return
        self.fill_quotes[e.execId] = quote_observation(
            self.observed_books.get(fill.contract.conId), self.now(), "ibkr_exec_details_callback"
        )

    def pop_submit_quote(self, ref):
        return self.submit_quotes.pop(ref, None)

    def release_fill_quote(self, exec_id):
        self.fill_quotes.pop(exec_id, None)

    async def qualify(self, signal):
        self.prove()
        from ib_insync import Stock

        expected = integer(signal["expected_conid"], minimum=1)
        if expected not in self.contracts:
            contracts = await asyncio.wait_for(
                self.ib.qualifyContractsAsync(
                    Stock(
                        signal["ticker"],
                        "SMART",
                        "USD",
                        primaryExchange=signal.get("primary_exchange", ""),
                    )
                ),
                10,
            )
            if len(contracts) != 1 or contracts[0].conId != expected:
                raise SafetyError("qualified stock does not match reviewed contract ID")
            c = contracts[0]
            if (
                c.secType != "STK"
                or c.currency != "USD"
                or c.symbol != signal["ticker"]
            ):
                raise SafetyError("IB contract mismatch")
            self.contracts[expected] = c
        return {
            "conid": expected,
            "ticker": signal["ticker"],
            "sec_type": "STK",
            "currency": "USD",
        }

    async def smart_price_rule(self, conid):
        """One bounded lookup on the existing entry ticket, without a quote line."""
        self.prove()
        stock = self.contracts.get(conid)
        if stock is None or stock.conId != conid or stock.exchange != "SMART":
            raise SafetyError("verified SMART contract required")
        details = await asyncio.wait_for(self.ib.reqContractDetailsAsync(stock), 4)
        if not details or len(details) != 1:
            raise SafetyError("ambiguous SMART contract details")
        detail = details[0]
        c = detail.contract
        if (c.conId, c.symbol, c.currency, c.secType) != (conid, stock.symbol, "USD", "STK"):
            raise SafetyError("SMART market rule contract mismatch")
        exchanges = [v.strip() for v in (detail.validExchanges or "").split(",")]
        ids = (detail.marketRuleIds or "").split(",")
        if exchanges.count("SMART") != 1 or len(ids) != len(exchanges):
            raise SafetyError("unambiguous SMART market rule required")
        selected = ids[exchanges.index("SMART")].strip()
        if not selected.isdecimal() or not 0 < int(selected) < 2**31:
            raise SafetyError("SMART market rule ID missing")
        self.prove()
        bands = await asyncio.wait_for(self.ib.reqMarketRuleAsync(int(selected)), 2)
        if not bands:
            raise SafetyError("SMART price increments unavailable")
        return {"id": int(selected), "conid": conid,
                "bands": [[b.lowEdge, b.increment] for b in bands]}

    async def quote(self, conid):
        self.prove()
        if conid not in self.contracts:
            raise SafetyError("reviewed contract missing; qualify before subscribing")
        if conid not in self.tickers:
            if len(self.tickers) >= self.max_data_lines:
                raise SafetyError("paper quote budget exhausted")
            self.tickers[conid] = self.ib.reqMktData(
                self.contracts[conid], "236", False, False
            )
        ticker = self.tickers[conid]
        for _ in range(20):
            if {
                "bid_at",
                "ask_at",
                "bid_size_at",
                "ask_size_at",
            } <= self.components.get(conid, {}).keys():
                break
            await asyncio.sleep(0.1)
        return self._ticker_book(conid, ticker)

    async def borrow(self, conid):
        await self.quote(conid)
        try:
            source = dict(self.evidence()["borrow"][str(conid)])
        except (OSError, KeyError, TypeError, ValueError) as exc:
            raise SafetyError("local borrow evidence unavailable") from exc
        if source.get("conid") != conid:
            raise SafetyError("borrow evidence contract mismatch")
        fresh(self.components.get(conid, {}).get("shortable_at"), self.now(), 30)
        quantity = number(
            self.tickers[conid].shortableShares, "paper shortable shares", minimum=0
        )
        source["available_shares"] = min(
            integer(source.get("available_shares")), int(quantity)
        )
        source["paper_only_not_live_allocation"] = True
        return source

    async def eligibility(self, conid):
        row = dict(self.evidence()["eligibility"][str(conid)])
        if row.get("conid") != conid:
            raise SafetyError("eligibility evidence contract mismatch")
        ticker = self.tickers.get(conid)
        if ticker is not None and getattr(ticker, "halted", None) in (1, 2):
            row["halted"] = True
        return row

    async def exit_eligibility(self, conid):
        """A BUY needs an observed halt state. Any fresh restriction wins."""
        self.prove()
        now = self.now()
        observations = []

        def add(halted, at, source):
            if not isinstance(halted, bool):
                return
            try:
                fresh(at, now, self.max_halt_age)
            except SafetyError:
                return
            observations.append({"conid": conid, "at": at, "complete": True,
                                 "source_verified": True, "halted": halted,
                                 "ssr": None, "source": source})

        ticker = self.tickers.get(conid)
        if ticker is not None and ticker.marketDataType == 1 and ticker.halted in (0, 1, 2):
            add(ticker.halted != 0, self.components.get(conid, {}).get("halt_at"), "broker_tick_49")
        try:
            row = self.evidence()["eligibility"][str(conid)]
        except (OSError, KeyError, TypeError, ValueError):
            row = None  # The ticket's live line can protect it during a producer outage.
        recall = False
        if isinstance(row, dict):
            if row.get("conid") != conid:
                raise SafetyError("exit eligibility contract mismatch")
            if row.get("recall") is True and row.get("complete") is True and row.get("source_verified") is True:
                try:
                    fresh(row.get("at"), now, self.max_halt_age)
                    recall = True
                except SafetyError:
                    pass
            sources = row.get("deciding_sources")
            if row.get("halt_complete") is True and isinstance(sources, dict) and sources.get("halted"):
                add(row.get("halted"), row.get("halt_at"), "verified_halt_component")
            elif row.get("complete") is True and row.get("source_verified") is True:
                add(row.get("halted"), row.get("at"), "verified_eligibility")
        if not observations:
            raise SafetyError("no current verified halt observation for the cover")
        chosen = max(observations, key=lambda proof: (proof["halted"], timestamp(proof["at"])))
        return dict(chosen, recall=recall)

    async def margin(self, conid, shares, price):
        self.prove()
        from ib_insync import LimitOrder

        order = LimitOrder(
            "SELL",
            shares,
            price,
            account=self.endpoint.account,
            tif="DAY",
            whatIf=True,
            outsideRth=False,
        )
        state = await asyncio.wait_for(
            self.ib.whatIfOrderAsync(self.contracts[conid], order), 10
        )
        self.prove()
        return {
            "at": self.now(),
            "account": self.endpoint.account,
            "what_if": True,
            "initial_change": state.initMarginChange,
            "maintenance_change": state.maintMarginChange,
            "initial_after": state.initMarginAfter,
            "maintenance_after": state.maintMarginAfter,
            "warning": state.warningText,
        }

    @staticmethod
    def order_row(trade):
        order, status = trade.order, trade.orderStatus
        # IB error 201 is an explicit order rejection, distinct from SEC Rule 201.
        # Inactive or a missing order alone is never confirmation.
        rejected = (order.action == "SELL" and status.status in ("Cancelled", "Inactive")
                    and status.filled == 0 and not getattr(trade, "fills", ())
                    and any(getattr(event, "errorCode", None) == 201 for event in getattr(trade, "log", ())))
        states = {
            "Filled": "filled",
            "Cancelled": "cancelled",
            "ApiCancelled": "cancelled",
            "Inactive": "uncertain",
            "PendingSubmit": "working",
            "PreSubmitted": "working",
            "Submitted": "working",
            "PendingCancel": "working",
        }
        return {
            "ref": order.orderRef,
            "account": order.account,
            "client_id": order.clientId,
            "conid": trade.contract.conId,
            "side": order.action,
            "shares": integer(order.totalQuantity),
            "filled": integer(status.filled),
            "state": "rejected" if rejected else states.get(status.status, "uncertain"),
            "order_id": order.orderId,
            "perm_id": status.permId or order.permId,
        }

    async def _order_snapshot(self):
        from ib_insync import ExecutionFilter

        opened = await asyncio.wait_for(self.ib.reqAllOpenOrdersAsync(), 10)
        completed, fills = [], []
        if self.known_refs:
            completed = await asyncio.wait_for(self.ib.reqCompletedOrdersAsync(False), 10)
            fills = await asyncio.wait_for(
                self.ib.reqExecutionsAsync(ExecutionFilter(acctCode=self.endpoint.account)),
                10,
            )
        trades = {
            (
                x.order.clientId,
                x.order.orderId,
                x.orderStatus.permId or x.order.permId,
            ): x
            for x in [*self.ib.trades(), *opened, *completed]
            if x.order.orderRef in self.known_refs
        }
        # reqAllOpenOrders covers every client on the account. A working order in a
        # contract from another system (or a manual TWS order) blocks our entry.
        foreign_open = sorted(
            {
                integer(x.contract.conId, minimum=1)
                for x in opened
                if x.order.orderRef not in self.known_refs
                and x.orderStatus.status
                not in ("Filled", "Cancelled", "ApiCancelled", "Inactive")
            }
        )
        return trades.values(), fills, foreign_open

    async def snapshot(self):
        self.prove()
        # Every subscription created by a bounded request is cancelled in finally.
        values = await account_values(self.ib, self.endpoint.account)
        trades, fills, foreign_open = await self._order_snapshot()
        # A fill can appear in executions before positions. Prove positions last.
        positions = await positions_for_account(self.ib, self.endpoint.account)
        executions = []
        for fill in fills:
            e = fill.execution
            if e.orderRef not in self.known_refs:
                continue
            fee = fill.commissionReport.commission
            # Pending commission is a disclosed conservative estimate, not an
            # actually charged paper-position fee.
            reported = fill.commissionReport.execId == e.execId and math_is_set(fee)
            if not reported:
                fee = max(1, 0.005 * float(e.shares))
            executions.append(
                {
                    "ref": e.orderRef,
                    "account": e.acctNumber,
                    "client_id": e.clientId,
                    "conid": fill.contract.conId,
                    "side": {"SLD": "SELL", "BOT": "BUY"}.get(e.side, e.side),
                    "exec_id": e.execId,
                    "order_id": e.orderId,
                    "shares": e.shares,
                    "price": e.price,
                    "at": e.time.isoformat(),
                    "commission": fee,
                    "commission_source": "broker" if reported else "estimate",
                    "quote_observation": self.fill_quotes.get(e.execId),
                }
            )
        self.prove()
        return {
            "at": self.now(),
            "account": self.endpoint.account,
            "complete": True,
            "nav": values["NetLiquidation"],
            "available_funds": values["AvailableFunds"],
            "excess_liquidity": values["ExcessLiquidity"],
            "positions": positions,
            "orders": [self.order_row(t) for t in trades],
            "foreign_open_conids": foreign_open,
            "executions": executions,
        }

    async def submit(self, intent):
        self.prove()
        if (
            intent["account"] != self.endpoint.account
            or intent["conid"] not in self.contracts
        ):
            raise SafetyError("unverified submission identity")
        self.known_refs.add(intent["ref"])  # also retained if placeOrder raises
        from ib_insync import LimitOrder

        order = LimitOrder(
            intent["side"],
            intent["shares"],
            intent["limit"],
            account=self.endpoint.account,
            tif="DAY",
            outsideRth=False,
            orderRef=intent["ref"],
        )
        self.submit_quotes[intent["ref"]] = quote_observation(
            self.observed_books.get(intent["conid"]), self.now(), "ibkr_place_order"
        )
        trade = self.ib.placeOrder(self.contracts[intent["conid"]], order)
        return {"order_id": trade.order.orderId, "perm_id": trade.order.permId}

    async def cancel(self, row):
        self.prove()
        if not owned_order(row, self.endpoint, self.known_refs):
            raise SafetyError("foreign cancellation forbidden")
        trade = next(
            (
                x
                for x in self.ib.trades()
                if x.order.orderId == row["order_id"] and x.order.orderRef == row["ref"]
            ),
            None,
        )
        if trade is None or not owned_order(
            self.order_row(trade), self.endpoint, self.known_refs
        ):
            raise SafetyError("no current owned order handle")
        self.ib.cancelOrder(trade.order)

    def close(self):
        if self.ib:
            try:
                if self.ib.isConnected():
                    self.retain_quotes(set())
            finally:
                if self.listening:
                    self.ib.pendingTickersEvent -= self.receive_ticks
                    if hasattr(self.ib, "execDetailsEvent"):
                        self.ib.execDetailsEvent -= self.observe_fill
                    self.listening = False
                self.ib.disconnect()

    def retain_quotes(self, wanted):
        for conid in list(self.tickers):
            if conid not in wanted:
                self.ib.cancelMktData(self.contracts[conid])
                self.tickers.pop(conid, None)
                self.components.pop(conid, None)
                self.observed_books.pop(conid, None)


def math_is_set(value):
    try:
        number(value, minimum=0)
        return True
    except SafetyError:
        return False


class LiveIBKR(PaperIBKR):
    """Open one socket without ib_insync's automatic account subscriptions."""

    link_interrupted = False
    order_updates = None
    quote_updates = None
    ticket_transmitted = False

    async def _connect_socket(self):
        # ib_insync's high-level connect also requests account updates and
        # order history. Start with only the handshake for a bounded check.
        # Disable its automatic account-summary resubscribe after an outage.
        self.link_interrupted = False
        self.ticket_transmitted = False
        self.ib.errorEvent -= self.ib._onError
        self.ib.errorEvent += self._link_error
        self.ib.wrapper.clientId = self.endpoint.client_id
        await self.ib.client.connectAsync(
            self.endpoint.host, self.endpoint.port, self.endpoint.client_id, timeout=10
        )

    def _link_error(self, _req_id, code, _message, _contract):
        if code in (1100, 1101, 1102, 1300):
            self._link_lost()

    def _link_lost(self):
        self.link_interrupted = True
        if self.order_updates is not None:
            self.order_updates.set()
        if self.quote_updates is not None:
            self.quote_updates.set()

    def prove(self):
        if self.link_interrupted:
            raise SafetyError("broker connectivity was interrupted")
        super().prove()

    def watch_orders(self, updates, quote_updates):
        self.order_updates, self.quote_updates = updates, quote_updates
        self.ib.orderStatusEvent += self._notify_owned_order
        self.ib.execDetailsEvent += self._notify_owned_order
        self.ib.disconnectedEvent += self._link_lost

    async def submit(self, intent):
        self.ticket_transmitted = True
        return await super().submit(intent)

    async def _order_snapshot(self):
        if not self.ticket_transmitted:
            return await super()._order_snapshot()
        # The current ticket receives orderStatus and execDetails on its own
        # socket. Do not re-request account-wide order and execution history.
        # A completed-order reply also omits IDs supplied by live callbacks.
        trades = [t for t in self.ib.trades() if t.order.orderRef in self.known_refs]
        return trades, self.ib.fills(), []

    def _notify_owned_order(self, trade, *_):
        if (
            trade.order.clientId == self.endpoint.client_id
            and trade.order.account == self.endpoint.account
            and trade.order.orderRef in self.known_refs
            and (trade.isDone() or trade.orderStatus.status == "Inactive"
                 or trade.filled() >= trade.order.totalQuantity)
        ):
            self.order_updates.set()

    def receive_ticks(self, tickers):
        super().receive_ticks(tickers)
        if self.quote_updates is not None and any(t.contract.conId in self.tickers for t in tickers):
            self.quote_updates.set()

    def close(self):
        if self.ib is not None and self.order_updates is not None:
            self.ib.orderStatusEvent -= self._notify_owned_order
            self.ib.execDetailsEvent -= self._notify_owned_order
            self.ib.disconnectedEvent -= self._link_lost
            self.order_updates = None
            self.quote_updates = None
        try:
            super().close()
        finally:
            self.ib = None


class ShadowIBKR(LiveIBKR):
    """Allow read-only evidence and WhatIf previews for a zero-order journal."""

    async def submit(self, intent):
        raise SafetyError("shadow broker forbids order submission")

    async def cancel(self, row):
        raise SafetyError("shadow broker forbids order cancellation")
