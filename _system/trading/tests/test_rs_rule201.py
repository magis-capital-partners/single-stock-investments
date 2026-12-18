"""Offline checks for the opt-in split-day policy. All API edges are fakes."""
import asyncio
import json
import sqlite3
from types import SimpleNamespace

import pytest

from _system.trading.rs_evidence.eligibility import build_eligibility
from _system.trading.rs_evidence.preopen_rule201 import cached_references, preopen, read_preopen
from _system.trading.rs_evidence.runner import Fetchers, Producers, load_config
from _system.trading.rs_paper_executor.ibkr import PaperIBKR
from _system.trading.rs_paper_executor.inbox import require_entry_eligibility
from _system.trading.rs_paper_executor.pilot_status import market_checks
from _system.trading.rs_paper_executor.policy import Calendar, Policy, SPLIT_FIVE
from _system.trading.rs_paper_executor.rule201 import entry_pricing, opening_reference
from _system.trading.rs_paper_executor.safety import SafetyError, timestamp
from _system.trading.tests.test_rs_evidence_producers import halt_feed, write_config
from _system.trading.tests.test_rs_live_guards import LiveBroker
from _system.trading.tests.test_rs_split_five import (
    BASE, DUE, OPEN, RULES, advance, prepare, status,
    isolated_held_watch as isolated_held_watch, no_network as no_network, ticket as ticket,
)

POLICY = Policy(**json.loads((BASE / "config.split-five-ssr.example.json").read_text())["policy"]).validate()


def evidence(ssr=None, now=OPEN):
    feed = None if ssr is None else {"as_of": now, "source": "licensed:test", "symbols": {"TEST": {"ssr": ssr}}}
    rows, _ = build_eligibility({1001: "TEST"}, now, halt_feed=halt_feed(as_of=now),
                                halt_feed_clears=True, status=feed)
    return rows["1001"]


def configure(ticket, monkeypatch, ssr=None, policy=POLICY):
    prepare(ticket)
    config, arm = (ticket.root.parent / f for f in ("config.json", "arm_file"))
    obj = json.loads(config.read_text())
    obj["policy"]["unknown_ssr_limit"] = policy.unknown_ssr_limit
    config.write_text(json.dumps(obj))
    arm.write_text(json.dumps({**json.loads(arm.read_text()), "policy_hash": policy.digest, "consolidated_nbbo": True}))
    b = ticket.broker
    b.proof.update(evidence(ssr))
    b.book.update(source="ibkr_stream", min_tick=0.01, adjusted_close=10, low=9.5, last=10.01)
    # Use the real halt-only BUY decision over the offline feed.
    b.tickers = {}
    b.evidence = lambda: ticket.evidence
    b.max_halt_age = 30
    monkeypatch.setattr(b, "exit_eligibility", lambda conid: PaperIBKR.exit_eligibility(b, conid))
    return b


@pytest.mark.parametrize("ssr,expected", [(True, "restricted_above_bid"), (None, "above_bid"), (False, "at_bid")])
def test_tick_policy_keeps_restricted_unknown_and_clear_distinct(ssr, expected):
    tick = Policy(**RULES, unknown_ssr_limit="nbb_plus_tick").validate()
    assert tick.digest != POLICY.digest
    assert require_entry_eligibility(evidence(ssr), OPEN, 1001, "TEST", tick) == expected


def test_policy_is_opt_in_and_rejects_wrong_strategy():
    strict = Policy(**RULES).validate()
    assert strict.digest == "978feb2e197775c331abd701e9caff0b2cb00b23ceb51afbbe36dbefc1c99a92"
    assert strict.digest != POLICY.digest
    with pytest.raises(SafetyError):
        require_entry_eligibility(evidence(), OPEN, 1001, "TEST", strict)
    with pytest.raises(SafetyError):
        Policy(unknown_ssr_limit="nbb_plus_cent").validate()
    with pytest.raises(SafetyError):
        Policy(**RULES, unknown_ssr_limit="at_bid").validate()


@pytest.mark.parametrize("ssr,low,limit", [(None, 9.5, 10.01), (False, 9.5, 10.00), (False, 9.0, 10.01)])
def test_exact_limit_preview_entry_and_cover(ticket, monkeypatch, ssr, low, limit):
    b = configure(ticket, monkeypatch, ssr)
    b.book["low"] = low
    seen = []

    async def margin(conid, shares, price):
        seen.append((conid, shares, price))
        return b.preview

    monkeypatch.setattr(b, "margin", margin)
    checks = market_checks(1001, ticket.evidence, POLICY, OPEN, "TEST")
    assert checks["ssr_check"] == ("unknown_above_bid_only" if ssr is None else "pass")
    assert checks["borrow_check"] == "pass"
    assert ticket.launch(automatic=True) == 0
    assert len(b.sent) == 1
    assert seen == [(1001, b.sent[0]["shares"], limit)]
    assert b.sent[0]["limit"] == limit
    assert b.sent[0]["shares"] * b.book["ask"] <= 7500
    with sqlite3.connect(ticket.state) as db:
        payload = json.loads(db.execute("SELECT payload FROM orders").fetchone()[0])
        record = payload["signal"]["entry_evidence"]
        assert record["eligibility"]["ssr"] is ssr
        assert record["rule201"]["confirmed"]["limit"] == limit
    assert status(ticket, OPEN)["state"] == "holding"
    advance(ticket, DUE)
    b.proof.update(evidence(None, DUE))
    assert ticket.launch(automatic=True) == 0
    assert [(o["side"], o["limit"]) for o in b.sent] == [("SELL", limit), ("BUY", 10.01)]
    assert status(ticket, DUE)["state"] == "idle"


@pytest.mark.parametrize("failure", ["ssr", "halt", "no_halt", "missing", "stale", "ticker", "source",
                                      "listing", "borrow", "no_nbbo", "old_hash", "absent_arm", "false_clear"])
def test_fallback_never_bypasses_other_gates(ticket, monkeypatch, failure):
    b = configure(ticket, monkeypatch)
    arm = ticket.root.parent / "arm_file"
    if failure == "ssr":
        b.proof.update(evidence(True))
    if failure == "halt":
        b.proof["halted"] = True
    if failure == "no_halt":
        b.proof["halted"] = None
    if failure == "missing":
        del b.proof["ssr"]
    if failure == "stale":
        b.proof["halt_at"] = "2026-11-18T14:29:34Z"
    if failure == "ticker":
        b.proof["ticker"] = "ELSE"
    if failure == "source":
        b.proof["deciding_sources"]["halted"] = []
    if failure == "listing":
        b.proof["components"] = [{"kind": "ssr_listing"}]
    if failure == "borrow":
        b.loan["available_shares"] = 0
    if failure == "no_nbbo":
        arm.write_text(json.dumps({**json.loads(arm.read_text()), "consolidated_nbbo": False}))
    if failure == "old_hash":
        arm.write_text(json.dumps({**json.loads(arm.read_text()), "policy_hash": Policy(**RULES).digest}))
    if failure == "absent_arm":
        arm.unlink()
    if failure == "false_clear":
        b.proof.update(evidence(False))
        b.proof["deciding_sources"]["ssr"] = ["nasdaq_rule201_file"]
    assert ticket.launch(automatic=True) == 0
    assert not b.calls and not b.sent


@pytest.mark.parametrize("change", ["bid", "status", "restriction", "halt", "tick", "delayed"])
def test_changed_quote_or_proof_consumes_attempt_without_order(ticket, monkeypatch, change):
    b = configure(ticket, monkeypatch)
    b.book["ask"] = 10.03

    async def margin(conid, shares, price):
        if change == "bid":
            b.book["bid"] = 10.01
        if change == "status":
            b.proof.update(evidence(False))
        if change == "restriction":
            b.proof.update(evidence(True))
        if change == "halt":
            b.proof["halted"] = True
        if change == "tick":
            b.book["min_tick"] = 0.05
        if change == "delayed":
            b.book["market_data_type"] = 3
        return b.preview

    monkeypatch.setattr(b, "margin", margin)
    assert ticket.launch(automatic=True) == 2
    assert ticket.launch(automatic=True) == 0
    assert b.calls.count("connect") == 1 and not b.sent


def test_rejected_entry_logged_without_bid_retry(ticket, monkeypatch):
    b = configure(ticket, monkeypatch)

    async def reject(intent):
        ack = await LiveBroker.submit(b, intent)
        b.snap["orders"][-1]["state"] = "rejected"
        b.updates.set()
        return ack

    monkeypatch.setattr(b, "submit", reject)
    assert ticket.launch(automatic=True) == 0
    b.proof.update(evidence(False))
    assert ticket.launch(automatic=True) == 0
    assert b.calls.count("connect") == 1 and [o["limit"] for o in b.sent] == [10.01]
    with sqlite3.connect(ticket.state) as db:
        assert db.execute("SELECT state FROM orders").fetchall() == [("rejected",)]
        assert db.execute("SELECT COUNT(*) FROM events WHERE kind='entry_rejected'").fetchone()[0] == 1


def test_inactive_alone_is_not_a_rejection():
    order = SimpleNamespace(orderRef="X", account="test", action="SELL", totalQuantity=10, orderId=1, clientId=60)
    trade = SimpleNamespace(order=order, contract=SimpleNamespace(conId=1), log=[],
                            orderStatus=SimpleNamespace(status="Inactive", filled=0, permId=1))
    assert PaperIBKR.order_row(trade)["state"] == "uncertain"
    trade.log.append(SimpleNamespace(errorCode=201))
    assert PaperIBKR.order_row(trade)["state"] == "rejected"
    trade.orderStatus.filled = 1
    assert PaperIBKR.order_row(trade)["state"] == "uncertain"


def test_split_threshold_uses_one_adjustment_and_any_warning_can_only_tighten():
    ref = opening_reference(2.2, 2, 2, 5)
    assert float(ref["prior_trigger"]) == 1.98 and ref["prior_possible_trigger"] is False
    assert float(ref["opening_trigger"]) == 9
    q = dict(bid=10.12, ask=10.15, source="ibkr_stream", min_tick=0.0001, adjusted_close=10, last=9.01)
    assert entry_pricing("at_bid", q, ref)["limit"] == 10.12
    assert entry_pricing("above_bid", q, ref)["limit"] == 10.13
    assert entry_pricing("at_bid", q, opening_reference(2.2, 1.98, 2, 5))["limit"] == 10.13
    assert entry_pricing("at_bid", {**q, "adjusted_close": 2}, ref)["reference_conflict"]
    for key in ("low", "last"):
        result = entry_pricing("at_bid", {**q, key: 9}, ref)
        assert result["limit"] == 10.13 and float(result["trigger"]) == 9
    for bad in ({"min_tick": None}, {"min_tick": 0.05}, {"ask": 10.12}, {"bid": 10.121}):
        with pytest.raises(SafetyError):
            entry_pricing("above_bid", {**q, **bad})


SMART = {"id": 26, "conid": 1001, "bands": [[0, 0.0001], [1, 0.01]]}
TICK = Policy(**json.loads((BASE / "config.split-five-tick.example.json").read_text())["policy"]).validate()


@pytest.mark.parametrize("ssr,expected,check", [(True, .6201, "restricted_above_bid_only"),
                                                (None, .6201, "unknown_above_bid_only"),
                                                (False, .62, "pass")])
def test_tick_ticket_and_fifth_close(ticket, monkeypatch, ssr, expected, check):
    b = configure(ticket, monkeypatch, ssr, TICK)
    b.book.update(bid=.62, ask=.622, min_tick=.0001, adjusted_close=.64, last=.62, low=.61)
    seen = []

    async def grid(conid):
        seen.append(conid)
        return SMART

    async def margin(conid, shares, price):
        seen.append((price, shares))
        return b.preview

    monkeypatch.setattr(b, "smart_price_rule", grid, raising=False)
    monkeypatch.setattr(b, "margin", margin)
    checks = market_checks(1001, ticket.evidence, TICK, OPEN, "TEST")
    assert checks["ssr_check"] == check and checks["halt_check"] == checks["borrow_check"] == "pass"
    assert ticket.launch(automatic=True) == 0
    assert len(b.sent) == 1 and b.sent[0]["limit"] == expected
    assert seen == [1001, (expected, b.sent[0]["shares"])]
    assert status(ticket, OPEN)["state"] == "holding"
    advance(ticket, DUE)
    b.proof.update(evidence(True, DUE))
    assert ticket.launch(automatic=True) == 0
    assert [(o["side"], o["limit"]) for o in b.sent] == [("SELL", expected), ("BUY", .622)]
    assert status(ticket, DUE)["state"] == "idle"
    assert len(seen) == 2


@pytest.mark.parametrize("failure", ["no_grid", "contract", "off_grid", "wide", "locked", "stale", "delayed",
                                     "tick_change", "bid_change", "status_change", "halt", "no_nbbo", "cent_arm"])
def test_restricted_ticket_never_reprices_or_retries(ticket, monkeypatch, failure):
    b = configure(ticket, monkeypatch, True, TICK)
    b.book.update(bid=.62, ask=.622, min_tick=.0001)
    if failure == "off_grid":
        b.book["bid"] = .62001
    if failure == "wide":
        b.book["ask"] = .63
    if failure == "locked":
        b.book["ask"] = .62
    if failure in ("no_nbbo", "cent_arm"):
        path = ticket.root.parent / "arm_file"
        edit = {"consolidated_nbbo": False} if failure == "no_nbbo" else {"policy_hash": POLICY.digest}
        path.write_text(json.dumps({**json.loads(path.read_text()), **edit}))

    async def grid(conid):
        if failure == "no_grid":
            return None
        return dict(SMART, conid=123 if failure == "contract" else conid)

    async def margin(conid, shares, price):
        if failure == "status_change":
            b.proof.update(evidence(None))
        if failure == "halt":
            b.proof["halted"] = True
        if failure == "stale":
            async def stale_quote(conid):
                return dict(b.book, bid_at="2026-11-18T14:30:00Z")
            monkeypatch.setattr(b, "quote", stale_quote)
        if failure == "delayed":
            b.book["market_data_type"] = 3
        if failure == "tick_change":
            b.book["min_tick"] = .01
        if failure == "bid_change":
            b.book["bid"] = .6201
        return b.preview

    monkeypatch.setattr(b, "smart_price_rule", grid, raising=False)
    monkeypatch.setattr(b, "margin", margin)
    local = failure in ("no_nbbo", "cent_arm")
    assert ticket.launch(automatic=True) == (0 if local else 2)
    assert ticket.launch(automatic=True) == 0
    assert b.calls.count("connect") == (0 if local else 1) and not b.sent


def test_smart_order_increments_use_only_reviewed_contract_and_routing_exchange():
    stock = SimpleNamespace(conId=1001, symbol="TEST", currency="USD", secType="STK", exchange="SMART")
    details = SimpleNamespace(contract=stock, validExchanges="ARCA,SMART,NYSE", marketRuleIds="1,26,72")

    async def get_details(c):
        assert c is stock
        return [details]

    async def rule(rule_id):
        assert rule_id == 26
        return [SimpleNamespace(lowEdge=0, increment=.0001), SimpleNamespace(lowEdge=1, increment=.01)]

    b = SimpleNamespace(prove=lambda: None, contracts={1001: stock}, ib=SimpleNamespace(
        reqContractDetailsAsync=get_details, reqMarketRuleAsync=rule))
    assert asyncio.run(PaperIBKR.smart_price_rule(b, 1001)) == SMART
    for invalid in ("1,26", "1,,72", "1,0,72"):
        details.marketRuleIds = invalid
        with pytest.raises(SafetyError):
            asyncio.run(PaperIBKR.smart_price_rule(b, 1001))
    details.marketRuleIds = "1,26,72"
    details.contract = SimpleNamespace(**{**vars(stock), "conId": 1234})
    with pytest.raises(SafetyError):
        asyncio.run(PaperIBKR.smart_price_rule(b, 1001))


@pytest.mark.parametrize("bid,ask,expected", [(0.62, 0.622, 0.6201), (0.9999, 1.0, 1.0),
                                              (1.00, 1.01, 1.01), (10.01, 10.04, 10.02)])
def test_first_legal_price_above_bid_on_smart(bid, ask, expected):
    q = dict(bid=bid, ask=ask, source="ibkr_stream", min_tick=0.0001, conid=1001)
    for route, state in (("restricted_above_bid", "restricted"), ("above_bid", "unknown")):
        result = entry_pricing(route, q, smart_rule=SMART)
        assert result["limit"] == expected and result["status"] == state
        assert result["pricing"] == "nbb_plus_tick"
    assert entry_pricing("at_bid", q, smart_rule=SMART)["limit"] == bid
    assert entry_pricing("at_bid", dict(q, low=0.1, adjusted_close=2), smart_rule=SMART)["limit"] == expected


def test_combined_price_size_callback_dates_only_exact_received_sizes():
    # ib_insync suppresses a separate 0/3 event for the same size.
    stream = SimpleNamespace(components={}, tickers={})
    ticker = SimpleNamespace(contract=SimpleNamespace(conId=1), marketDataType=1,
                             bid=.62, ask=.622, bidSize=200, askSize=300)
    ticker.ticks = [SimpleNamespace(tickType=1, price=.62, size=200, time=timestamp(OPEN)),
                    SimpleNamespace(tickType=2, price=.622, size=300, time=timestamp(OPEN))]
    PaperIBKR.receive_ticks(stream, [ticker])
    first = PaperIBKR._ticker_book(stream, 1, ticker)
    assert first["bid_size_at"] == first["bid_at"] == first["ask_size_at"] == first["ask_at"]
    later = timestamp("2026-11-18T14:30:08Z")
    for value in (None, 0, float("nan"), 199):
        ticker.ticks = [SimpleNamespace(tickType=1, price=.62, size=value, time=later),
                        SimpleNamespace(tickType=2, price=.625, size=300, time=later)]
        PaperIBKR.receive_ticks(stream, [ticker])
        book = PaperIBKR._ticker_book(stream, 1, ticker)
        assert book["bid_size_at"] == book["ask_size_at"] == first["bid_at"]
        assert book["bid_at"] == later.isoformat()


def test_existing_stream_exposes_optional_prices_and_ticks():
    stream = SimpleNamespace(components={}, tickers={})
    ticker = SimpleNamespace(contract=SimpleNamespace(conId=1), low=9.0, last=10.0, close=10, minTick=0.01,
                             ticks=[SimpleNamespace(tickType=i, time=timestamp(OPEN)) for i in (4, 7, 9)])
    PaperIBKR.receive_ticks(stream, [ticker])
    q = PaperIBKR._ticker_book(stream, 1, ticker)
    assert q["last"] == q["adjusted_close"] == 10 and q["low"] == 9
    assert q["last_at"] == q["low_at"] == q["close_at"] and q["min_tick"] == 0.01


DAY = "2026-12-18"
EARLY = DAY + "T09:16:00Z"
FRIDAY = DAY + "T14:30:02Z"
FILE = (b"Symbol,Security Name,Market Category,Trigger Time\n"
        b"DCX,Example,R,12/17/2026 9:30:01 AM\n20261218041518\n")


@pytest.mark.parametrize("mode", ["unavailable", "absent", "same"])
def test_preopen_positive_survives_refresh_and_expires_next_session(tmp_path, mode):
    config = load_config(write_config(tmp_path, entry_policy=SPLIT_FIVE, terms_mode="sec_verified",
                                      extra_watch={"1001": "DCX", "1002": "TEST"}))
    fetched = []

    def fetch(url, **kwargs):
        fetched.append(url)
        return FILE, EARLY

    assert preopen(config, EARLY, fetch)["status"] == "saved"
    assert preopen(config, EARLY, fetch)["status"] == "cached"
    assert preopen(config, "2026-12-19T09:16:00Z", fetch)["status"] == "closed"
    assert len(fetched) == 1 and fetched[0].endswith("shorthalts20261218.txt")
    assert read_preopen(config, "2026-12-21T14:30:00Z") is None

    def refresh(url):
        if mode == "unavailable":
            raise OSError()
        return (FILE if mode == "same" else FILE.replace(b"DCX", b"ABC")), FRIDAY

    producers = Producers(config, Fetchers(https=refresh))
    producers.state.halt_feed = halt_feed(as_of=FRIDAY)
    producers.refresh_restriction(FRIDAY)
    rows, _ = producers.run_eligibility(FRIDAY)
    assert rows["1001"]["ssr"] is True and rows["1002"]["ssr"] is None
    with pytest.raises(SafetyError):
        require_entry_eligibility(rows["1001"], FRIDAY, 1001, "DCX", POLICY)
    assert require_entry_eligibility(rows["1002"], FRIDAY, 1002, "TEST", POLICY) == "above_bid"


def test_only_new_triggers_carry_from_the_prior_exchange_session(tmp_path):
    config = load_config(write_config(tmp_path, entry_policy=SPLIT_FIVE, terms_mode="sec_verified",
                                      extra_watch={"1001": "DCX", "1002": "TEST"}))
    thursday = (b"Symbol,Security Name,Market Category,Trigger Time\n"
                b"DCX,Example,R,12/17/2026 9:30:01 AM\n"
                b"DCX,Example,R,12/16/2026 9:30:01 AM\n"
                b"TEST,Example,R,12/16/2026 9:30:01 AM\n20261217163018\n")
    observed = "2026-12-18T00:15:30Z"
    preopen(config, observed, lambda *a, **kw: (thursday, observed))

    def offline(url):
        raise OSError("no Friday download")

    producer = Producers(config, Fetchers(https=offline))
    producer.state.halt_feed = halt_feed(as_of=FRIDAY)
    producer.refresh_restriction(FRIDAY)
    rows, _ = producer.run_eligibility(FRIDAY)
    proof = rows["1001"]
    assert proof["ssr"] is True and proof["components"][0]["trigger"].startswith("12/17/")
    assert rows["1002"]["ssr"] is None
    assert require_entry_eligibility(proof, FRIDAY, 1001, "DCX", TICK) == "restricted_above_bid"
    for changes in ({"halt_at": EARLY}, {"observed_at": EARLY}, {"ssr": False}, {"components": []}):
        with pytest.raises(SafetyError):
            require_entry_eligibility({**proof, **changes}, FRIDAY, 1001, "DCX", TICK)
    monday = "2026-12-21T14:30:01Z"
    producer.state.halt_feed = halt_feed(as_of=monday)
    producer.refresh_restriction(monday)
    rows, _ = producer.run_eligibility(monday)
    assert rows["1001"]["ssr"] is None


def test_known_restriction_cannot_fall_back_to_unknown_during_same_session():
    prior = {"1001": evidence(True)}
    for now in ("2026-11-18T14:30:45Z", "2026-11-18T15:30:45Z", "2026-11-19T14:30:01Z"):
        rows, _ = build_eligibility({1001: "TEST"}, now, halt_feed=halt_feed(as_of=now),
                                    halt_feed_clears=True, previous=prior)
        if now[:10] == OPEN[:10]:
            assert rows["1001"]["ssr"] is True and rows["1001"]["ssr_at"] == OPEN
            with pytest.raises(SafetyError):
                require_entry_eligibility(rows["1001"], now, 1001, "TEST", POLICY)
        else:
            assert rows["1001"]["ssr"] is None
        prior = rows


def test_never_use_different_day_file_or_reference(tmp_path):
    cfg = load_config(write_config(tmp_path))
    with pytest.raises(SafetyError):
        preopen(cfg, EARLY, lambda *args, **kwargs: (FILE.replace(b"20261218", b"20261217"), EARLY))
    assert read_preopen(cfg, EARLY) is None
    path = tmp_path / "prices.json"
    cfg["eligibility"]["rule201_prices_file"] = str(path)
    prices = dict(schema="rs_rule201_prices.v1", trading_day=DAY, prior_day="2026-12-17", previous_day="2026-12-16",
                  observed_at=EARLY, symbols={"DCX": dict(source="ibkr_rth", official_closes_verified=True,
                  conid=123, ratio=5, previous_close=2.2, prior_low=2.0, prior_close=2)})
    identities = {"DCX": dict(conid=123, ratio=5, verified=True, action_day="2026-12-17",
                              proof={"sec_terms": {"trading_date": DAY}})}
    path.write_text(json.dumps(prices))
    cal = Calendar()
    assert float(cached_references(cfg, cal, EARLY, identities)["123"]["opening_trigger"]) == 9
    for change in ({"prior_day": "2026-12-16"}, {"previous_day": "2026-12-15"}, {"observed_at": FRIDAY}):
        path.write_text(json.dumps({**prices, **change}))
        assert cached_references(cfg, cal, FRIDAY, identities) == {}
