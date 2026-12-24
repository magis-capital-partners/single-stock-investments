"""Darwin Covered Call builder: parsing, contract selection, scoring and the public-data rule."""
from __future__ import annotations

import io
import json
import math
import sys
import urllib.error
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import build_darwin_covered_call as cc  # noqa: E402

TODAY = date(2026, 10, 16)
NOW = datetime(2026, 10, 16, 20, 0, tzinfo=timezone.utc)
LOOKUP = json.loads(cc.LOOKUP.read_text(encoding="utf-8"))


def _ncdf(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def chain(symbol: str, spot: float = 100.0, iv: float = 0.30, call_skew: float = 0.0, oi: float = 2000.0) -> dict:
    """A synthetic Cboe-shaped chain: calls and puts, five expiries, $1 strikes, Black-Scholes deltas."""
    options = []
    for dte in (7, 14, 21, 35, 42):
        exp = TODAY + timedelta(days=dte)
        t = dte / 365
        for k in range(int(spot * 0.8), int(spot * 1.2) + 1):
            d1 = (math.log(spot / k) + 0.5 * iv * iv * t) / (iv * math.sqrt(t))
            for cp, delta in (("C", _ncdf(d1)), ("P", _ncdf(d1) - 1)):
                vol = iv + (call_skew if cp == "C" and k > spot else 0.0)
                intrinsic = max(0.0, spot - k if cp == "C" else k - spot)
                mid = intrinsic + max(0.05, spot * vol * math.sqrt(t) * 0.4 * math.exp(-abs(math.log(k / spot)) * 8))
                options.append({"option": f"{symbol}{exp:%y%m%d}{cp}{int(k * 1000):08d}",
                                "bid": round(mid * 0.97, 2), "ask": round(mid * 1.03, 2), "iv": vol,
                                "delta": delta, "open_interest": oi})
    return {"current_price": spot, "options": options}


def tech(beta: float, dd_pct: float, vol_pct: float = 25.0) -> dict:
    return {"context": {"beta_252d": beta}, "measures": {"drawdown_1y_pct": dd_pct},
            "outlook": {"risk": {"expected_vol_21d_pct": vol_pct}}}


def test_occ_symbols_parse_and_filter_by_dte():
    spot, rows = cc.parse_chain(chain("BRK.B"), TODAY)
    assert spot == 100.0
    assert {r["dte"] for r in rows} == {7, 14, 21, 35, 42}
    assert all(r["right"] in "CP" for r in rows)
    far = {"current_price": 100, "options": [{"option": "XYZ271217C00100000", "bid": 1, "ask": 1.1, "iv": .3, "delta": .5}]}
    assert cc.parse_chain(far, TODAY)[1] == [], "expiries beyond 50 days are not candidates"
    dead = {"current_price": 100, "options": [{"option": "XYZ261023C00100000", "bid": 0, "ask": .1, "iv": .3, "delta": .5}]}
    assert cc.parse_chain(dead, TODAY)[1] == [], "a zero bid cannot be sold"


def _listed_calls(symbol: str, dtes: list[int], spot: float = 100.0) -> dict:
    """One expiry per requested DTE, with a call near each delta target."""
    options = []
    for dte in dtes:
        exp = TODAY + timedelta(days=dte)
        for delta, strike in ((0.50, 100), (0.40, 102), (0.30, 105), (0.20, 108), (0.10, 112)):
            mid = 2.0
            options.append({"option": f"{symbol}{exp:%y%m%d}C{int(strike * 1000):08d}",
                            "bid": round(mid * 0.97, 2), "ask": round(mid * 1.03, 2),
                            "iv": 0.30, "delta": delta, "open_interest": 2000})
    return {"current_price": spot, "options": options}


def test_research_windows_stay_put_and_the_monthly_hole_is_filled():
    for tenor, (lo, hi) in cc.TENORS.items():
        for dte in range(lo, hi + 1):
            assert cc.tenor_for_dte(dte) == tenor, (dte, tenor)
    # 25-27 are closer to the 21-day centre (21) than to the 35-day centre (34).
    # 28-29 are closer to 34. 22 Oct 2026 was the first session the November
    # monthly (20 Nov) sat in this hole, at 29 days.
    assert [cc.tenor_for_dte(d) for d in (25, 26, 27, 28, 29)] == ["21d", "21d", "21d", "35d", "35d"]
    for dte in (1, 2, 3, 47, 48, 49, 50):
        assert cc.tenor_for_dte(dte) is None


def test_monthly_expiry_in_the_tenor_hole_is_scored_without_displacing_a_window_expiry():
    spot, rows = cc.parse_chain(_listed_calls("MON", [29]), TODAY)
    calls = cc.candidate_calls(rows, spot)
    assert {c["tenor"] for c in calls} == {"35d"}
    assert {c["dte"] for c in calls} == {29}

    spot, rows = cc.parse_chain(_listed_calls("MON", [26]), TODAY)
    calls = cc.candidate_calls(rows, spot)
    assert {c["tenor"] for c in calls} == {"21d"}
    assert {c["dte"] for c in calls} == {26}

    # A weekly already inside the research window keeps the bucket. The hole expiry is only a fallback.
    spot, rows = cc.parse_chain(_listed_calls("BOTH", [28, 35]), TODAY)
    by_tenor = {c["tenor"]: c["dte"] for c in cc.candidate_calls(rows, spot)}
    assert by_tenor["35d"] == 35

    spot, rows = cc.parse_chain(_listed_calls("BOTH", [21, 26]), TODAY)
    by_tenor = {c["tenor"]: c["dte"] for c in cc.candidate_calls(rows, spot)}
    assert by_tenor["21d"] == 21

    # The nearest hole day still loses to the nearest in-window day (30 is closer to the 35-day centre than 29).
    spot, rows = cc.parse_chain(_listed_calls("NEAR", [29, 30]), TODAY)
    by_tenor = {c["tenor"]: c["dte"] for c in cc.candidate_calls(rows, spot)}
    assert by_tenor["35d"] == 30
    spot, rows = cc.parse_chain(_listed_calls("NEAR", [24, 25]), TODAY)
    by_tenor = {c["tenor"]: c["dte"] for c in cc.candidate_calls(rows, spot)}
    assert by_tenor["21d"] == 24

    # Outside the outer windows stays excluded, same as before the hole was filled.
    spot, rows = cc.parse_chain(_listed_calls("EDGE", [3, 47]), TODAY)
    assert rows, "parse keeps 3-day and 47-day contracts; the tenor map is what drops them"
    assert cc.candidate_calls(rows, spot) == []

    out = cc.build_payload(["MON"], {"MON": tech(0.5, -5)}, {"MON": _listed_calls("MON", [29])},
                           {}, LOOKUP, today=TODAY, now=NOW)
    assert out["names"][0]["status"] == "ok"
    assert out["universe"]["scored"] == 1 and out["universe"]["coverage"] == 1.0
    assert out["names"][0]["calls"]
    assert all(c["tenor"] == "35d" and c["dte"] == 29 for c in out["names"][0]["calls"])


def test_one_expiry_per_bucket_and_delta_within_tolerance():
    spot, rows = cc.parse_chain(chain("AAA"), TODAY)
    calls = cc.candidate_calls(rows, spot)
    assert {c["tenor"] for c in calls} == set(cc.TENORS)
    for c in calls:
        lo, hi = cc.TENORS[c["tenor"]]
        assert lo <= c["dte"] <= hi
        assert c["otm_pct"] >= -5


def test_scoring_veto_and_published_fields():
    universe = ["LOWB", "HIGHB", "EARN", "NOCHAIN"]
    technicals = {"LOWB": tech(0.4, -2), "HIGHB": tech(1.8, -35), "EARN": tech(0.5, -3)}
    chains = {"LOWB": chain("LOWB", call_skew=0.02), "HIGHB": chain("HIGHB", call_skew=-0.02),
              "EARN": chain("EARN", call_skew=0.02)}
    earnings = {"EARN": (TODAY + timedelta(days=10)).isoformat()}
    out = cc.build_payload(universe, technicals, chains, earnings, LOOKUP, today=TODAY, now=NOW)

    names = {n["symbol"]: n for n in out["names"]}
    assert names["NOCHAIN"]["status"] == "no_chain"
    assert names["LOWB"]["conditions"]["low_beta"] and names["LOWB"]["conditions"]["near_52w_high"]
    assert not names["HIGHB"]["conditions"]["low_beta"]
    assert names["LOWB"]["score"] > names["HIGHB"]["score"]

    # Earnings in 10 days: every call expiring on or after it is vetoed and never listed.
    earn = names["EARN"]
    assert earn["vetoed_calls"] > 0
    assert all(c["expiry"] < earnings["EARN"] for c in earn["calls"])
    assert all(r["symbol"] != "EARN" or r["expiry"] < earnings["EARN"] for r in out["top"])

    # The cross-index list only carries liquid, positive, well-evidenced calls that meet every condition.
    for r in out["top"]:
        assert r["value_bp"] > 0 and r["liquid"] and r["cell_t"] >= cc.MIN_TOP_CELL_T
        assert r["score"] == len(cc.CONDITIONS) and r["cover_pct"] > 0 and r["blocked"] is None

    # Public-data rule: no raw quote fields anywhere in the published document.
    text = json.dumps(out)
    for raw in ('"bid"', '"ask"', '"iv"', '"open_interest"', '"oi"', '"mid"', '"rel_spread"'):
        assert raw not in text, f"raw quote field {raw} leaked into the payload"
    assert out["universe"]["scored"] == 3 and out["universe"]["missing"] == ["NOCHAIN"]


def _dated_chain(symbol, today, dte, spot, quotes, *, spread=0.10, oi=1000):
    """Calls at one expiry from (strike, midpoint, delta, iv)."""
    exp = today + timedelta(days=dte)
    return {"current_price": spot, "options": [
        {"option": f"{symbol}{exp:%y%m%d}C{int(strike * 1000):08d}", "bid": mid * (1 - spread / 2),
         "ask": mid * (1 + spread / 2), "iv": iv, "delta": delta, "open_interest": oi}
        for strike, mid, delta, iv in quotes]}


def test_costar_quotes_of_23_dec_2026_cannot_name_a_115_dollar_call_on_a_31_dollar_stock():
    # The published January calls that day. Midpoints are rebuilt from the published premiums, so no
    # vendor quote is stored here. The $115 and $125 strikes were priced above the $32 and $33 ones.
    day, spot = date(2026, 12, 23), 31.22
    published = ((32, 3.45, 0.48, 0.45), (33, 2.35, 0.39, 0.44), (115, 9.65, 0.30, 0.60), (125, 6.95, 0.21, 0.60))
    chain_ = _dated_chain("CSGP", day, 23, spot, [(k, spot * pct / 100, d, iv) for k, pct, d, iv in published])
    out = cc.build_payload(["CSGP", "OTHER"], {"CSGP": tech(0.4, -20), "OTHER": tech(1.2, -30)},
                           {"CSGP": chain_, "OTHER": chain_}, {}, LOOKUP, today=day, now=NOW)
    csgp = out["names"][0]
    assert csgp["status"] == "ok" and csgp["calls"]
    assert {c["strike"] for c in csgp["calls"]} == {32, 33}
    assert all(r["strike"] < 40 for r in out["top"])


def test_a_chain_with_only_impossible_strikes_is_not_scored():
    # Fastenal on 2026-12-23: a $51.60 stock whose only quotes were 40% to 94% above the price. They
    # agree with each other, so only the volatility forecast (25% here) shows they are not a market.
    day, spot = date(2026, 12, 23), 51.60
    chain_ = _dated_chain("FAST", day, 23, spot, [(72.5, 11.66, 0.40, 3.4), (87.5, 7.35, 0.30, 3.4), (100, 4.21, 0.20, 3.3)])
    assert len(cc.parse_chain(chain_, day)[1]) == 3
    out = cc.build_payload(["FAST", "AAA"], {"FAST": tech(0.4, -5), "AAA": tech(1.0, -20)},
                           {"FAST": chain_, "AAA": _dated_chain("AAA", day, 23, 100, [(105, 1.2, 0.2, 0.3)])},
                           {}, LOOKUP, today=day, now=NOW)
    fast = out["names"][0]
    assert fast["status"] == "no_liquid_calls" and fast["rejected_quotes"] == 3 and "calls" not in fast


def test_a_consistent_chain_loses_no_quotes():
    listed = chain("AAA")
    assert len(cc.parse_chain(listed, TODAY)[1]) == len(listed["options"])
    # One stale put, bid above a higher strike's ask, goes; the rest stay.
    exp = TODAY + timedelta(days=21)
    for o in listed["options"]:
        if o["option"] == f"AAA{exp:%y%m%d}P{85000:08d}":
            o.update(bid=9.0, ask=9.2)
    left = cc.parse_chain(listed, TODAY)[1]
    assert len(left) == len(listed["options"]) - 1
    assert not [r for r in left if r["right"] == "P" and r["strike"] == 85 and r["dte"] == 21]


def test_one_contract_shows_one_value():
    # S&P Global's $490 call sat near both 20 and 30 delta and was published twice, at +22 and +18 bp.
    for delta, target in ((0.26, 0.30), (0.24, 0.20), (0.25, 0.20)):
        spot, rows = cc.parse_chain(_dated_chain("SPGI", TODAY, 21, 468.0, [(490, 3.6, delta, 0.2)]), TODAY)
        calls = cc.candidate_calls(rows, spot)
        assert [(c["strike"], c["delta_target"]) for c in calls] == [(490, target)]


def test_a_call_is_valued_at_its_own_quote():
    cell = {"owed_share": 0.45}
    # $1.00 bid, $1.10 midpoint on a $100 stock: 45% of $1.10 plus $0.0065 is owed or paid away.
    at_bid, at_mid, floor = cc.own_value({"bid": 1.00, "mid": 1.10}, cell, 100.0)
    assert floor == pytest.approx(0.5015)
    assert at_bid == pytest.approx(49.85) and at_mid == pytest.approx(59.85)
    # The same midpoint behind a wide spread is worth less to a seller now, and is asked the same floor.
    wide = cc.own_value({"bid": 0.80, "mid": 1.10}, cell, 100.0)
    assert wide[0] == pytest.approx(29.85) and wide[2] == floor


def test_cover_rises_with_value_and_is_measured_per_month():
    assert cc.cover_pct(-5, 35) == cc.cover_pct(0, 35) == 0
    assert [cc.cover_pct(bp, 30) for bp in (3.5, 17.5, 35, 500)] == [10, 50, 100, 100]
    assert cc.cover_pct(17.5, 60) == 30 and cc.cover_pct(17.5, 15) == 100
    steps = [cc.cover_pct(bp / 2, 35) for bp in range(0, 120)]
    assert steps == sorted(steps)


def _all_four(symbol, mid=1.6, **kw):
    """Low beta, near its high, rich skew, dear volatility: every condition holds next to a weak name."""
    return _dated_chain(symbol, TODAY, 35, 100.0, [(100, 3.6, 0.52, 0.28), (106, mid, 0.21, 0.34), (111, 0.9, 0.11, 0.36)], **kw)


def _weak(symbol):
    return _dated_chain(symbol, TODAY, 35, 100.0, [(100, 3.0, 0.52, 0.30), (106, 1.0, 0.21, 0.24), (111, 0.4, 0.11, 0.22)])


def test_every_no_carries_its_reason():
    technicals = {"GOOD": tech(0.4, -2), "THIN": tech(0.4, -2), "SOON": tech(0.4, -2), "POOR": tech(0.4, -2),
                  **{f"W{i}": tech(1.6, -35) for i in range(6)}}
    chains = {"GOOD": _all_four("GOOD"), "THIN": _all_four("THIN", oi=40), "SOON": _all_four("SOON"),
              # A spread of 24% passes the liquidity check, but on a 45%-owed call it eats the value.
              "POOR": _dated_chain("POOR", TODAY, 35, 100.0, [(100, 3.6, 0.52, 0.28), (106, 0.02, 0.21, 0.34)], spread=0.24),
              **{f"W{i}": _weak(f"W{i}") for i in range(6)}}
    out = cc.build_payload(sorted(chains), technicals, chains, {"SOON": (TODAY + timedelta(days=12)).isoformat()},
                           LOOKUP, today=TODAY, now=NOW)
    names = {n["symbol"]: n for n in out["names"]}
    assert {s: n["blocked"] for s, n in names.items()} == {
        "GOOD": None, "THIN": "thin", "SOON": "earnings", "POOR": "value", **{f"W{i}": "score" for i in range(6)}}
    assert [r["symbol"] for r in out["top"]] == ["GOOD"]
    good = names["GOOD"]["calls"][0]
    assert good["score"] == 4 and good["cover_pct"] == 100 and good["value_mid_bp"] > good["value_bp"] > 0
    assert good["floor_price"] == 0.75 and good["floor_price"] / 0.05 == pytest.approx(round(good["floor_price"] / 0.05))
    # A thin quote never shows a value, even though the call meets all four conditions.
    for c in names["THIN"]["calls"]:
        assert c["value_bp"] is None and c["value_mid_bp"] is None and c["floor_price"] is None and c["cover_pct"] == 0
    # Three of four conditions lost money after the spread, so they never earn any cover.
    assert all(c["cover_pct"] == 0 for n in out["names"] for c in n["calls"] if c["score"] < 4)


def test_a_name_with_no_date_cannot_run_past_a_day_the_calendar_failed_to_load():
    technicals = {"GOOD": tech(0.4, -2), "DATED": tech(0.4, -2), **{f"W{i}": tech(1.6, -35) for i in range(6)}}
    chains = {"GOOD": _all_four("GOOD"), "DATED": _all_four("DATED"), **{f"W{i}": _weak(f"W{i}") for i in range(6)}}
    later = {"DATED": (TODAY + timedelta(days=60)).isoformat()}

    def scan(*failed):
        meta = {"source": "nasdaq_earnings_calendar", "failed_days": [(TODAY + timedelta(days=d)).isoformat() for d in failed]}
        out = cc.build_payload(sorted(chains), technicals, chains, later, LOOKUP, today=TODAY, now=NOW, earnings_meta=meta)
        return {n["symbol"]: n for n in out["names"]}, [r["symbol"] for r in out["top"]]
    names, top = scan(20)
    assert names["GOOD"]["blocked"] == "earnings" and names["GOOD"]["earnings_unknown"] and names["GOOD"]["vetoed_calls"] > 0
    assert names["GOOD"]["next_earnings"] is None and not any(c["cover_pct"] for c in names["GOOD"]["calls"])
    assert names["DATED"]["blocked"] is None and "earnings_unknown" not in names["DATED"], "its own date is known"
    assert top == ["DATED"]
    names, top = scan(36, -3)
    assert names["GOOD"]["blocked"] is None and "earnings_unknown" not in names["GOOD"], "the failed days are past, or after expiry"
    assert sorted(top) == ["DATED", "GOOD"]


def test_outside_names_are_scored_without_moving_the_index():
    technicals = {"GOOD": tech(0.4, -2), "BN": tech(0.3, -1), **{f"W{i}": tech(1.6, -35) for i in range(6)}}
    chains = {"GOOD": _all_four("GOOD"), "BN": _all_four("BN", mid=1.7), **{f"W{i}": _weak(f"W{i}") for i in range(6)}}
    index = [s for s in chains if s != "BN"]
    alone = cc.build_payload(index, technicals, chains, {}, LOOKUP, today=TODAY, now=NOW)
    both = cc.build_payload(index, technicals, chains, {}, LOOKUP, today=TODAY, now=NOW, extra=["BN", "RGLD", "GOOD"])
    assert both["medians"] == alone["medians"] and both["top"] == alone["top"]
    assert both["universe"] == alone["universe"] and both["score_histogram"] == alone["score_histogram"]
    assert both["outside_index"] == {"count": 2, "scored": 1, "missing": ["RGLD"]}
    names = {n["symbol"]: n for n in both["names"]}
    assert names["BN"]["outside_index"] and names["BN"]["blocked"] is None and names["BN"]["calls"][0]["cover_pct"] == 100
    assert "outside_index" not in names["GOOD"]


def test_extra_names_are_listed_once_and_skip_the_toronto_listing():
    # One that joins the index later is not counted twice. The test above covers that.
    extra = cc.load_extra()
    assert "CSU" not in extra and len(extra) == len(set(extra)) >= 20


def test_premium_and_value_are_rounded_to_five_basis_points():
    spot, rows = cc.parse_chain(chain("AAA"), TODAY)
    out = cc.build_payload(["AAA", "BBB"], {"AAA": tech(0.5, -5), "BBB": tech(1.0, -20)},
                           {"AAA": chain("AAA"), "BBB": chain("BBB")}, {}, LOOKUP, today=TODAY, now=NOW)
    for n in out["names"]:
        for c in n.get("calls", []):
            assert abs(c["premium_pct"] / 0.05 - round(c["premium_pct"] / 0.05)) < 1e-6
            for key in ("value_bp", "value_mid_bp"):
                assert c[key] is None or c[key] % 5 == 0


class _FakeNasdaq:
    """Stands in for urlopen: each call pops the next scripted answer (an HTTP status or a body)."""

    def __init__(self, script):
        self.script = list(script)
        self.requests = []

    def __call__(self, req, timeout=None):
        self.requests.append(req)
        answer = self.script.pop(0) if self.script else self.default
        if isinstance(answer, int):
            raise urllib.error.HTTPError(req.full_url, answer, "blocked", {}, None)
        if isinstance(answer, Exception):
            raise answer
        return io.BytesIO(answer if isinstance(answer, bytes) else json.dumps(answer).encode())

    default = 503


def _day(*symbols):
    rows = [{"symbol": s} for s in symbols] or None
    return {"data": {"rows": rows}, "status": {"rCode": 200}}


def test_daily_calendar_stops_on_denial(monkeypatch):
    for code in (401, 403, 429):
        fake = _FakeNasdaq([code])
        monkeypatch.setattr(cc.urllib.request, "urlopen", fake)
        found, meta = cc.fetch_earnings(TODAY, sleep=lambda _: None, now=NOW)
        assert not found and not cc.calendar_loaded(meta)
        assert len(fake.requests) == 1 and meta["attempts"] == {f"http_{code}": 1}


def _event(symbol="AAA", **overrides):
    return dict({"symbol": symbol, "quoteType": "EQUITY", "exchangeTimezoneName": "America/New_York",
                 "regularMarketTime": NOW.timestamp(), "isEarningsDateEstimate": True,
                 "earningsTimestampStart": (NOW + timedelta(days=1)).timestamp(),
                 "earningsTimestampEnd": (NOW + timedelta(days=5)).timestamp()}, **overrides)


def test_verified_symbol_windows_exclude_unknowns_and_preserve_earliest_veto():
    def fetch(batch):
        return {"quoteResponse": {"result": [_event(sym) for sym in batch if sym != "BBB"]}}

    universe = ["AAA", "BBB", "CCC", "DDD", "BRK.B"]
    dates, meta = cc.fetch_earnings_windows(universe, TODAY, fetch=fetch, clock=lambda: NOW, sleep=lambda _: None)
    assert cc.calendar_loaded(meta) and dates["BRKB"] == "2026-10-17"
    assert not cc.calendar_loaded(dict(meta, universe=6))
    assert meta["estimated"] == sorted(dates)
    doc = cc.build_payload(universe, {s: tech(0.5, -3) for s in universe}, {s: chain(s) for s in universe},
                           dates, LOOKUP, today=TODAY, now=NOW, earnings_meta=meta)
    by_sym = {n["symbol"]: n for n in doc["names"]}
    assert by_sym["BBB"]["status"] == "no_earnings_window" and "score" not in by_sym["BBB"]
    assert by_sym["AAA"]["earnings_estimate"] and by_sym["AAA"]["vetoed_calls"] > 0
    assert not by_sym["AAA"]["calls"]
    assert cc.previous_calendar(doc, universe, NOW) is None


def test_invalid_evidence_never_supplies_an_earnings_window():
    for row in [_event(exchangeTimezoneName="Europe/London"), _event(quoteType="ETF"),
                _event(earningsTimestampStart=(NOW - timedelta(days=1)).timestamp()),
                _event(regularMarketTime=(NOW - timedelta(days=6)).timestamp()),
                _event(regularMarketTime=(NOW + timedelta(minutes=2)).timestamp()),
                _event(isEarningsDateEstimate=None), _event(earningsTimestampEnd=0),
                _event(earningsTimestampEnd=(NOW + timedelta(days=95)).timestamp()),
                _event(earningsTimestamp=(NOW + timedelta(days=9)).timestamp())]:
        assert cc.earnings_window(row, TODAY, NOW) is None
    actual = _event(isEarningsDateEstimate=False, earningsTimestampEnd=_event()["earningsTimestampStart"])
    assert cc.earnings_window(actual, TODAY, NOW) == ("2026-10-17", False)
    for rows in ([_event(), _event()], [_event("BAD")], [], [None]):
        dates, meta = cc.fetch_earnings_windows(["AAA"], TODAY, clock=lambda: NOW, sleep=lambda _: None,
                                                fetch=lambda _: {"quoteResponse": {"result": rows}})
        assert not dates and not cc.calendar_loaded(meta)


def test_calendar_day_retries_through_transient_failures(monkeypatch):
    fake = _FakeNasdaq([503, 502, b"", _day("AAPL")])
    monkeypatch.setattr(cc.urllib.request, "urlopen", fake)
    sleeps = []
    data, tried = cc.fetch_calendar_day("https://api.nasdaq.com/x", sleep=sleeps.append)
    assert data == {"rows": [{"symbol": "AAPL"}]}
    assert tried == ["http_503", "http_502", "empty_body", "ok"]
    assert len(sleeps) == 3
    for attempt, wait in enumerate(sleeps):
        base = min(cc.EARNINGS_BACKOFF_CAP, cc.EARNINGS_BACKOFF_BASE * 2 ** attempt)
        assert base <= wait <= min(2 * base, cc.EARNINGS_BACKOFF_CAP), "exponential backoff with jitter"
    headers = {k.lower(): v for k, v in fake.requests[0].header_items()}
    assert "mozilla" in headers["user-agent"].lower()
    assert headers["referer"] == "https://www.nasdaq.com/" and "accept-language" in headers


def test_calendar_day_gives_up_after_the_attempt_budget(monkeypatch):
    monkeypatch.setattr(cc.urllib.request, "urlopen", _FakeNasdaq([]))
    data, tried = cc.fetch_calendar_day("https://api.nasdaq.com/x", sleep=lambda s: None)
    assert data is None and tried == ["http_503"] * cc.EARNINGS_ATTEMPTS


def test_a_blocked_answer_with_no_data_block_is_not_a_loaded_day(monkeypatch):
    monkeypatch.setattr(cc.urllib.request, "urlopen",
                        _FakeNasdaq([{"data": None, "status": {"rCode": 400}}] * cc.EARNINGS_ATTEMPTS))
    data, tried = cc.fetch_calendar_day("https://api.nasdaq.com/x", sleep=lambda s: None)
    assert data is None and set(tried) == {"no_data"}


def test_fetch_earnings_recovers_from_a_transient_failure(monkeypatch):
    start = date(2026, 11, 9)  # Monday: 5 business days in the first week
    script = [503, _day("AAPL", "BRK.B"), _day(), _day("MSFT"), _day("AAPL"), _day()]
    monkeypatch.setattr(cc.urllib.request, "urlopen", _FakeNasdaq(script))
    found, meta = cc.fetch_earnings(start, days=5, sleep=lambda s: None, now=NOW)
    assert meta["days_requested"] == 5 and meta["days_ok"] == 5 and meta["failed_days"] == []
    assert found == {"AAPL": "2026-11-09", "BRKB": "2026-11-09", "MSFT": "2026-11-11"}
    assert meta["attempts"] == {"http_503": 1, "ok": 5}
    assert meta["fetched_at"] == "2026-10-16T20:00:00Z"
    assert cc.calendar_loaded(meta)


def test_fetch_earnings_names_the_days_that_did_not_load(monkeypatch):
    script = [_day("AAPL"), *[503] * cc.EARNINGS_ATTEMPTS, _day("MSFT"), _day(), _day()]
    monkeypatch.setattr(cc.urllib.request, "urlopen", _FakeNasdaq(script))
    found, meta = cc.fetch_earnings(date(2026, 11, 9), days=5, sleep=lambda s: None, now=NOW)
    assert found == {"AAPL": "2026-11-09", "MSFT": "2026-11-11"}
    assert meta["days_ok"] == 4 and meta["failed_days"] == ["2026-11-10"] and cc.calendar_loaded(meta)


def test_fetch_earnings_stops_once_the_guard_cannot_pass(monkeypatch):
    fake = _FakeNasdaq([])
    monkeypatch.setattr(cc.urllib.request, "urlopen", fake)
    found, meta = cc.fetch_earnings(date(2026, 11, 10), days=50, sleep=lambda s: None, now=NOW)
    requested = meta["days_requested"]
    allowed_failures = requested - math.ceil(cc.MIN_EARNINGS_DAYS * requested)
    assert found == {} and meta["days_ok"] == 0 and len(meta["failed_days"]) == requested, "days never asked for count too"
    assert len(fake.requests) == (allowed_failures + 1) * cc.EARNINGS_ATTEMPTS
    assert not cc.calendar_loaded(meta)


def _published(fetched_at: str, names: dict[str, str | None], **meta) -> dict:
    earnings = {"source": "nasdaq_earnings_calendar", "days_requested": 36, "days_ok": 36,
                "symbols": 1800, "fetched_at": fetched_at, **meta}
    return {"earnings": earnings,
            "names": [{"symbol": s, "status": "ok", "next_earnings": d} for s, d in names.items()]}


BLIND = {"source": "nasdaq_earnings_calendar", "days_requested": 36, "days_ok": 0, "symbols": 0,
         "fetched_at": "2026-10-16T20:00:00Z", "attempts": {"http_403": 144}}


def test_fresh_previous_calendar_is_used_when_nasdaq_is_blind():
    previous = _published("2026-10-16T02:00:00Z", {"AAPL": "2026-10-30", "BRK.B": "2026-11-01", "KO": None})
    chosen = cc.choose_earnings({}, BLIND, previous, ["AAPL", "BRK.B", "KO"], NOW)
    assert chosen is not None
    dates, meta = chosen
    assert dates == {"AAPL": "2026-10-30", "BRKB": "2026-11-01"}
    assert meta["fallback"] == "previous_publish" and meta["age_hours"] == 18.0
    assert meta["fetched_at"] == "2026-10-16T02:00:00Z", "age keeps counting from the original fetch"
    assert meta["live_attempt"]["attempts"] == {"http_403": 144}

    # The fallback still drives the veto exactly as a live calendar would.
    out = cc.build_payload(["AAPL"], {"AAPL": tech(0.5, -3)}, {"AAPL": chain("AAPL")}, dates, LOOKUP,
                           today=TODAY, now=NOW, earnings_meta=meta)
    aapl = out["names"][0]
    assert aapl["next_earnings"] == "2026-10-30" and aapl["vetoed_calls"] > 0
    assert out["earnings"]["fallback"] == "previous_publish"

    # A run that published from the fallback cannot extend it: the next run measures from 02:00.
    republished = {"earnings": meta, "names": previous["names"]}
    later = NOW + timedelta(hours=6)
    assert cc.choose_earnings({}, BLIND, republished, ["AAPL"], later) is None


def test_live_calendar_wins_over_the_fallback():
    previous = _published("2026-10-16T19:00:00Z", {"AAPL": "2026-10-30"})
    live_meta = dict(BLIND, days_ok=36, symbols=1)
    assert cc.choose_earnings({"AAPL": "2026-10-29"}, live_meta, previous, ["AAPL"], NOW) == (
        {"AAPL": "2026-10-29"}, live_meta)


def test_guard_still_refuses_when_calendar_is_empty_and_fallback_stale_or_missing():
    universe = ["AAPL"]
    assert cc.choose_earnings({}, BLIND, None, universe, NOW) is None, "no previous signal"
    stale = _published("2026-10-15T20:00:00Z", {"AAPL": "2026-10-30"})  # exactly 24 hours old
    assert cc.choose_earnings({}, BLIND, stale, universe, NOW) is None
    legacy = _published("2026-10-16T19:00:00Z", {"AAPL": "2026-10-30"})
    del legacy["earnings"]["fetched_at"]
    assert cc.choose_earnings({}, BLIND, legacy, universe, NOW) is None, "no fetch time, no fallback"
    partial = _published("2026-10-16T19:00:00Z", {"AAPL": "2026-10-30"}, days_ok=10)
    assert cc.choose_earnings({}, BLIND, partial, universe, NOW) is None, "previous load was itself blind"
    unnamed = _published("2026-10-16T19:00:00Z", {"AAPL": "2026-10-30"}, days_ok=34)
    assert cc.choose_earnings({}, BLIND, unnamed, universe, NOW) is None, "two days are missing and nothing says which"
    named = _published("2026-10-16T19:00:00Z", {"AAPL": "2026-10-30"}, days_ok=34, failed_days=["2026-10-20", "2026-10-21"])
    assert cc.choose_earnings({}, BLIND, named, universe, NOW)[1]["failed_days"] == ["2026-10-20", "2026-10-21"]
    future = _published("2026-10-16T21:00:00Z", {"AAPL": "2026-10-30"})
    assert cc.choose_earnings({}, BLIND, future, universe, NOW) is None
    fresh = _published("2026-10-16T19:00:00Z", {"AAPL": "2026-10-30"})
    assert cc.choose_earnings({}, BLIND, fresh, ["AAPL", "NEWCO"], NOW) is None, "a new member has no date"


def test_main_refuses_to_publish_without_a_fresh_fallback(monkeypatch, tmp_path, capsys):
    out_path = tmp_path / "darwin_cc.json"
    stale = _published("2026-10-14T20:00:00Z", {"AAA": "2026-10-30"})
    out_path.write_text(json.dumps(stale), encoding="utf-8")
    _patch_main(monkeypatch, BLIND)
    assert cc.main(["--output", str(out_path)]) == 1
    assert "refusing to publish: insufficient dated earnings coverage" in capsys.readouterr().err
    assert json.loads(out_path.read_text(encoding="utf-8")) == stale, "nothing was published"


def test_main_publishes_from_a_fresh_fallback_and_says_so(monkeypatch, tmp_path, capsys):
    out_path = tmp_path / "darwin_cc.json"
    fetched = (datetime.now(timezone.utc) - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
    out_path.write_text(json.dumps(_published(fetched, {"AAA": "2099-01-01"})), encoding="utf-8")
    _patch_main(monkeypatch, BLIND)
    assert cc.main(["--output", str(out_path)]) == 0
    assert "::warning title=Darwin CC earnings fallback::" in capsys.readouterr().out
    doc = json.loads(out_path.read_text(encoding="utf-8"))
    assert doc["earnings"]["fallback"] == "previous_publish" and doc["earnings"]["fetched_at"] == fetched
    assert doc["names"][0]["next_earnings"] == "2099-01-01"


def test_the_paper_record_gets_every_35_day_call_and_the_page_gets_no_quote(monkeypatch, tmp_path):
    out_path, reference = tmp_path / "darwin_cc.json", tmp_path / "reference.json"
    fetched = (datetime.now(timezone.utc) - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
    out_path.write_text(json.dumps(_published(fetched, {"AAA": "2099-01-01"}, days_ok=35, failed_days=["2099-01-05"])), encoding="utf-8")
    _patch_main(monkeypatch, BLIND)
    assert cc.main(["--output", str(out_path), "--reference", str(reference)]) == 0
    got, doc = json.loads(reference.read_text(encoding="utf-8")), json.loads(out_path.read_text(encoding="utf-8"))
    assert got["trading_date"] == doc["trading_date"] and got["coverage"] == 1 and got["failed_days"] == ["2099-01-05"]
    assert {r["delta"] for r in got["rows"]} >= {0.1, 0.2} and all(r["bid"] > 0 and r["stock"] == 100 for r in got["rows"])
    shown = {(c["expiry"], c["strike"]): c["blocked"] for c in doc["names"][0]["calls"]}
    assert all(shown[(r["expiry"], r["strike"])] == r["blocked"] for r in got["rows"] if (r["expiry"], r["strike"]) in shown)
    assert '"bid"' not in out_path.read_text(encoding="utf-8")


def _patch_main(monkeypatch, live_meta):
    import darwin_technicals
    monkeypatch.setattr(darwin_technicals, "prepare",
                        lambda symbols, doc, now: (doc["by_ticker"], {"as_of": str(TODAY)}))
    monkeypatch.setattr(cc, "load_universe", lambda: ["AAA"])
    monkeypatch.setattr(cc, "fetch_chains", lambda symbols, workers=3: {"AAA": _live_chain("AAA")})
    monkeypatch.setattr(cc, "fetch_earnings", lambda start, now=None: ({}, dict(live_meta)))
    monkeypatch.setattr(cc, "fetch_earnings_windows", lambda *a: ({}, dict(BLIND)))
    real_read = Path.read_text

    def read_text(self, *a, **k):
        if self == cc.UNIVERSE:
            return json.dumps({"tickers": ["AAA"], "as_of": str(TODAY), "verification": {"fixture": True}})
        if self == cc.TECHNICALS:
            return json.dumps({"by_ticker": {"AAA": tech(0.5, -3)}})
        return real_read(self, *a, **k)
    monkeypatch.setattr(Path, "read_text", read_text)


def _live_chain(symbol: str) -> dict:
    """chain() dated from the real clock, since main() scores against today."""
    today = datetime.now(ZoneInfo("America/New_York")).date()
    out = chain(symbol)
    shift = today - TODAY
    for o in out["options"]:
        m = cc.OCC.match(o["option"])
        exp = date(2000 + int(m["yy"]), int(m["mm"]), int(m["dd"])) + shift
        o["option"] = f"{m['root']}{exp:%y%m%d}{m['cp']}{m['strike']}"
    return out


def test_lookup_cells_cover_every_bucket_delta_and_score():
    keys = {(c["tenor"], round(c["delta"], 2), c["score"]) for c in LOOKUP["cells"]}
    for tenor in cc.TENORS:
        for delta in cc.DELTAS:
            for score in range(5):
                assert (tenor, round(delta, 2), score) in keys
    for c in LOOKUP["cells"]:
        assert 0 < c["owed_share"] < 2 and c["bid_bp"] < c["ev_bp"], "selling at the bid earns less than at mid"


def test_chain_outage_is_bounded_and_keeps_the_coverage_gate():
    import darwin_nasdaq as nas
    from types import SimpleNamespace
    seen = []
    def get(url, **kw):
        seen.append(url)
        if "treasury.gov/" in url:
            return SimpleNamespace(ok=True, content=b"<feed><properties><NEW_DATE>2026-10-15</NEW_DATE>"
                                    b"<BC_1MONTH>4.2</BC_1MONTH></properties></feed>")
        return SimpleNamespace(status_code=403, ok=False)
    assert nas.fetch_nasdaq(["NEW", "MSFT", "AAPL", "NVDA", "ABC"],workers=1,get=get,
                            clock=lambda:NOW,pause=lambda _:None)=={}
    assert len(seen)==2 and "api.nasdaq.com" in seen[1]
    assert cc.MIN_COVERAGE==0.80


def _option_list():
    # Independent pricing of a matched forward, with a known 30% volatility.
    rows=[{"expirygroup":"November 20, 2026"}]
    # November closes at 21:00 UTC, an hour later than October after DST ends.
    y=(35*24+1)/(365*24)
    forward=100*math.exp(.04*y)
    for strike in [95,100,105,110]:
        sd=.3*math.sqrt(y)
        d1=math.log(forward/strike)/sd+sd/2
        call=100*_ncdf(d1)-math.exp(-.04*y)*strike*_ncdf(d1-sd)
        put=call-100+math.exp(-.04*y)*strike
        rows.append({"expiryDate":"Nov 20","strike":str(strike),
                     "drillDownURL":f"/market-activity/stocks/aaa/option-chain/call-put-options/aaa---261120c{strike*1000:08d}",
                     "c_Bid":str(call-.02),"c_Ask":str(call+.02),"p_Bid":str(put-.02),"p_Ask":str(put+.02)})
    return {"status":{"rCode":200},"data":{"lastTrade":"LAST TRADE: $100.00 (AS OF OCT 16, 2026)",
                                          "totalRecord":len(rows),"table":{"rows":rows}}}


def test_nasdaq_model_reprices_quotes_and_discloses_its_method():
    import darwin_nasdaq as nas
    chain=nas.parse_nasdaq("AAA",_option_list(),NOW,(TODAY,.04))
    assert len(chain["options"])==8
    assert all(abs(o["iv"]-.3)<.00001 for o in chain["options"])
    for call,put in zip(chain["options"][::2],chain["options"][1::2]):
        assert 0<call["delta"]<1 and abs(call["delta"]-put["delta"]-1)<.00001
    doc=cc.build_payload(["AAA"],{},{"AAA":chain},{},LOOKUP,today=TODAY,now=NOW)
    assert "Modeled" in doc["quote_source"]
    assert doc["quote_method"]["rate_date"]==TODAY.isoformat()
    assert "c_Bid" not in json.dumps(doc)


def test_nasdaq_rejects_mismatched_contracts_clocks_and_missing_quotes():
    import darwin_nasdaq as nas
    def read(payload,now=NOW,rate_day=TODAY):
        return nas.parse_nasdaq("AAA",payload,now,(rate_day,.04))
    assert read(_option_list(),now=NOW.replace(hour=12)) is None
    assert read(_option_list(),now=NOW+timedelta(hours=1)) is None
    assert read(_option_list(),rate_day=TODAY-timedelta(days=8)) is None
    assert not nas.quote_window(datetime(2026,11,27,19,tzinfo=timezone.utc))
    assert not nas.quote_window(datetime(2026,12,25,17,tzinfo=timezone.utc))
    for bad in ["$100 (AS OF OCT 16, 2026)","LAST TRADE: $100 (AS OF OCT 15, 2026)",
                "LAST TRADE: $100 (AS OF OCT 16, 2026 11:03 AM ET)"]:
        payload=_option_list()
        payload["data"]["lastTrade"]=bad
        assert read(payload) is None
    for field,bad in [("c_Bid","--"),("p_Bid","99"),("strike","111"),("expiryDate","Nov 19"),
                      ("drillDownURL","/market-activity/stocks/aaa/option-chain/call-put-options/aaa1--261120c00100000")]:
        payload=_option_list()
        for row in payload["data"]["table"]["rows"][1:]:
            row[field]=bad
        assert read(payload) is None
    payload=_option_list()
    payload["data"]["totalRecord"]+=1
    assert read(payload) is None


def test_snapshot_entitlement_failure_stops_entire_fallback():
    requests = []
    def denied(req, timeout):
        requests.append(req)
        raise cc.urllib.error.HTTPError(req.full_url, 403, "denied", {}, None)
    assert cc.fetch_snapshot_chains(["MSFT", "AAPL"], cc.date(2026, 12, 15), "unit-test", open_url=denied) == {}
    assert len(requests) == 1 and "unit-test" not in requests[0].full_url
    assert requests[0].get_header("Authorization") == "Bearer unit-test"


def test_snapshot_requires_dated_quote_spot_iv_and_reported_delta():
    today = cc.date(2026, 12, 15)
    now = cc.datetime(2026, 12, 15, 18, tzinfo=cc.timezone.utc).timestamp()
    item = {"details": {"ticker": "O:ABC261218C00100000", "expiration_date":"2026-12-18", "shares_per_contract":100},
            "underlying_asset":{"ticker":"ABC","price":99.0}, "last_quote":{"bid":1.2,"ask":1.3,"last_updated":int(now*1e9)},
            "implied_volatility":0.35, "greeks":{"delta":0.31}}
    spot, rows = cc.snapshot_rows("ABC", [item], today, now)
    assert spot == 99 and rows[0]["option"] == "ABC261218C00100000"
    for k in ("greeks","last_quote","underlying_asset","implied_volatility"):
        assert not cc.snapshot_rows("ABC", [{**item,k:None}], today, now)[1]
    assert not cc.snapshot_rows("XYZ", [item], today, now)[1]
    assert not cc.snapshot_rows("ABC", [item], today, now+90000)[1]


def monthly_fixture():
    from darwin_monthly import monthly_expiry
    day=monthly_expiry(TODAY)
    clock=int(datetime.combine(day,datetime.min.time(),timezone.utc).timestamp())
    call={"contractSymbol":f"AAA{day:%y%m%d}C00100000","strike":100,"expiration":clock,
          "bid":3.45,"ask":3.75,"contractSize":"REGULAR","currency":"USD","openInterest":650}
    underlying={"regularMarketTime":int(NOW.timestamp()),"quoteType":"EQUITY","market":"us_market",
                "currency":"USD","regularMarketPrice":100,"regularMarketPreviousClose":100,
                "trailingAnnualDividendYield":.015,"trailingAnnualDividendRate":1.5,"symbol":"AAA"}
    series={"expirationDate":clock,"hasMiniOptions":False,"calls":[call],"puts":[]}
    data={"underlyingSymbol":"AAA","expirationDates":[clock],"quote":underlying,"options":[series]}
    return {"optionChain":{"result":[data],"error":None}},day,underlying,series,call


def test_monthly_supplement_reprices_standard_quotes_without_assuming_zero_carry():
    import darwin_monthly as mo
    payload,exp,q,series,call=monthly_fixture()
    def parse():
        return mo.parse_monthly("AAA",payload,exp,NOW,(TODAY,.04))
    assert exp==date(2026,11,20)
    original=parse()
    assert original["provider"]==mo.SOURCE
    assert 0.2<original["options"][0]["iv"]<0.4
    spot,rows=cc.parse_chain(original,TODAY)
    assert cc.candidate_calls(rows,spot)
    for obj,key,value in [
        (call,"contractSymbol","AAA1261120C00100000"),(call,"currency","EUR"),
        (call,"contractSize","MINI"),(call,"bid",0),(call,"ask",1),(call,"strike",102),
        (call,"expiration",int(NOW.timestamp())),(q,"trailingAnnualDividendYield",None),
        (q,"trailingAnnualDividendRate",0),(q,"symbol","CCC"),
        (q,"regularMarketTime",int(NOW.timestamp())-1300),(series,"hasMiniOptions",True),
        (series,"calls",[call,call])]:
        old=obj[key]
        obj[key]=value
        assert parse() is None,(key,value)
        obj[key]=old
    q.update(trailingAnnualDividendYield=0,trailingAnnualDividendRate=0)
    assert parse()["options"][0]["delta"]!=original["options"][0]["delta"]
    doc=cc.build_payload(["AAA"],{},{"AAA":original},{},LOOKUP,today=TODAY,now=NOW)
    assert doc["quote_method"]["providers"]=={mo.SOURCE:1}
    assert "dividend" in doc["quote_source"]
    assert "contractSymbol" not in json.dumps(doc)
    assert call["contractSymbol"] not in json.dumps(doc)


def test_monthly_clocks_and_provider_stop():
    import darwin_monthly as mo
    data,exp,*_=monthly_fixture()
    seen=[]
    def read(sym,stamp):
        seen.append(sym)
        assert stamp==int(datetime.combine(exp,datetime.min.time(),timezone.utc).timestamp())
        if sym=="BBB":
            raise urllib.error.HTTPError("https://test.invalid/",429,"denied",{},None)
        return NOW,data
    opts=dict(rate_point=(TODAY,.04),clock=lambda:NOW,pause=lambda _:None)
    chains=mo.fetch_monthly(["AAA","AAA","BBB","CCC"],read=read,**opts)
    assert seen==["AAA","BBB"]
    assert list(chains)==["AAA"]
    assert mo.fetch_monthly(["AAA"],read=lambda *_:(NOW-timedelta(hours=1),data),**opts)=={}
    # A holiday on the third Friday moves the monthly to Thursday.
    assert mo.monthly_expiry(date(2026,5,21))==date(2026,6,18)


def test_slow_nasdaq_symbol_does_not_starve_other_symbols(monkeypatch):
    import darwin_nasdaq as nas
    from types import SimpleNamespace
    from email.utils import format_datetime
    calls=[]
    waits=[]
    def get(url,**kwargs):
        sym=url.split("/quote/")[1].split("/")[0]
        calls.append(sym)
        if sym=="DDD" and calls.count("DDD")==1:
            raise TimeoutError
        return SimpleNamespace(headers={"Date":format_datetime(NOW)},ok=True,status_code=200,content=b"{}",
                               json=lambda:{})
    monkeypatch.setattr(nas,"treasury_rate",lambda *_:(TODAY,.04))
    monkeypatch.setattr(nas,"parse_nasdaq",lambda s,*args:{"symbol":s})
    symbols=["AAA","BBB","CCC","DDD","EEE","FFF"]
    actual=nas.fetch_nasdaq(symbols,workers=1,get=get,clock=lambda:NOW,pause=waits.append)
    assert sorted(actual)==symbols
    assert calls==symbols+["DDD"]
    assert all(0<=w<=.7 for w in waits)


def test_slow_calendar_cannot_exhaust_the_backup_window(monkeypatch):
    ticks=[0.]
    def timeout(url,budget):
        ticks[0]+=budget
        return None,"timeout",None
    monkeypatch.setattr(cc.time,"monotonic",lambda:ticks[0])
    monkeypatch.setattr(cc,"_calendar_attempt",timeout)
    def sleep(seconds):
        ticks[0]+=seconds
    dates,meta=cc.fetch_earnings(TODAY,sleep=sleep,now=NOW)
    assert not dates and not cc.calendar_loaded(meta)
    assert meta["attempts"]["deadline"]==1
    assert ticks[0]<=120


def test_session_catchup_requires_a_missing_or_unusable_live_session(tmp_path):
    import json
    path = tmp_path / "current.json"
    when = datetime(2026, 12, 16, 15, tzinfo=timezone.utc)
    assert cc.session_catchup_due(when, path)
    assert not cc.session_catchup_due(when.replace(hour=14, minute=49), path)
    assert cc.session_catchup_due(when.replace(hour=14, minute=50), path)
    assert not cc.session_catchup_due(when.replace(hour=21), path)
    assert not cc.session_catchup_due(datetime(2026, 11, 27, 18, tzinfo=timezone.utc), path)
    assert not cc.session_catchup_due(when.replace(day=25), path)
    assert not cc.session_catchup_due(when.replace(day=19), path)
    assert cc.session_catchup_due(datetime(2026, 7, 7, 13, 50, tzinfo=timezone.utc), path)
    row = {"trading_date": "2026-12-16", "generated_at": "2026-12-16T14:58:00Z",
           "universe": {"count": 503, "scored": 448}}
    path.write_text(json.dumps(row))
    assert not cc.session_catchup_due(when, path)
    for patch in [{"trading_date": "2026-12-15"}, {"generated_at": "2026-12-15T14:59:00Z"},
                  {"generated_at": "2026-12-16T15:01:00Z"}, {"universe": {"count": 503, "scored": 402}}]:
        path.write_text(json.dumps({**row, **patch}))
        assert cc.session_catchup_due(when, path)
    path.write_text("invalid")
    assert cc.session_catchup_due(when, path)


def test_the_workflow_checks_out_every_script_the_job_imports():
    # An import inside a function only fails on the day that branch runs.
    import ast
    import re
    root = Path(__file__).resolve().parents[3]
    workflow = (root / ".github/workflows/darwin-covered-call.yml").read_text(encoding="utf-8")
    checked_out = set(re.findall(r"^\s+/(_system/scripts/\S+\.py)$", workflow, re.M))
    pending, needed = re.findall(r"python (_system/scripts/\S+\.py)", workflow), set()
    assert {"_system/scripts/build_darwin_covered_call.py", "_system/scripts/covered_call_paper.py"} <= set(pending)
    while pending:
        path = pending.pop()
        if path in needed:
            continue
        needed.add(path)
        for node in ast.walk(ast.parse((root / path).read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module, *(f"{node.module}.{alias.name}" for alias in node.names)]
            else:
                continue
            modules = ("_system/scripts/" + name.replace(".", "/") + ".py" for name in names)
            pending += [module for module in modules if (root / module).is_file()]
    assert "_system/scripts/valuation_market_sync.py" in needed
    assert needed <= checked_out
