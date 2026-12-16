"""The covered-call screener may add members without changing the portfolio."""
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import urllib.error

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build_technical_signals as signals
from darwin_technicals import prepare
from market_sessions import is_session

ASOF = "2026-12-15"
NOW = datetime(2026, 12, 16, 16, tzinfo=timezone.utc)
ROW = {"as_of": ASOF, "model_version": signals.MODEL_VERSION, "benchmark": "SPY"}


def doc():
    return {"model_version": signals.MODEL_VERSION,
            "market_context": {"internal": {"as_of": ASOF, "scores": {"panic": 40.0},
                                            "state": next(iter(signals.STATE_CODES))}},
            "by_ticker": {"OLD": dict(ROW), "MIS": dict(ROW, as_of="2026-11-01"),
                          "ERR": dict(ROW, fetch_status="preserved_after_fetch_failure")}}


def prices():
    start = date(2025, 1, 1)
    return [{"date": str(start + timedelta(days=i))} for i in range((NOW.date() - start).days + 1)
            if is_session(start + timedelta(days=i))]


def test_members_are_aligned_and_never_added_to_registry_or_breadth(monkeypatch):
    calls = []
    def fetch(symbol, *, require_us):
        assert require_us
        calls.append(symbol)
        return prices(), "public"
    def calculate(symbol, rows, *, benchmark_rows, **kwargs):
        assert rows[-1]["date"] == benchmark_rows[-1]["date"] == ASOF
        return dict(ROW, _model_inputs={"ticker": symbol})

    monkeypatch.setattr(signals, "fetch_yahoo_history", fetch)
    monkeypatch.setattr(signals, "calculate_snapshot", calculate)
    monkeypatch.setattr(signals, "_load_model_config", lambda: {"model": "test"})
    monkeypatch.setattr(signals, "calibrated_risk", lambda x, panic, config: {"expected_vol_21d_pct": panic})
    payload = doc()
    rows, source = prepare(["OLD", "NEW"], payload, NOW, sleep=lambda _: None)
    assert calls == ["SPY", "NEW"] and source["additional"] == ["NEW"]
    assert rows["NEW"]["outlook"] == {"risk": {"expected_vol_21d_pct": 40}}
    assert payload == doc()


@pytest.mark.parametrize("bad", ["denied", "stale", "short", "repeated"])
def test_do_not_score_unverifiable_history_or_preserved_rows(monkeypatch, bad):
    calls = []
    def fetch(symbol, **kwargs):
        calls.append(symbol)
        data = prices()
        if symbol == "SPY":
            return data, "public"
        if bad == "denied":
            raise urllib.error.HTTPError("url", 403, "blocked", {}, None)
        return {"short": data[-50:], "stale": data[:-2], "repeated": data[:1] + data}[bad], "public"

    monkeypatch.setattr(signals, "fetch_yahoo_history", fetch)
    rows, info = prepare(["OLD", "MIS", "ERR"], doc(), NOW, sleep=lambda _: None)
    assert list(rows) == ["OLD"] and not info["additional"]
    if bad == "denied":
        assert calls == ["SPY", "ERR"]


def test_expired_benchmark_refuses_publication():
    with pytest.raises(ValueError):
        prepare(["OLD"], doc(), NOW + timedelta(days=3))


def test_only_matching_us_listing_is_accepted(monkeypatch):
    meta = {"symbol": "OTHER", "instrumentType": "EQUITY", "currency": "USD",
            "exchangeTimezoneName": "America/New_York"}
    monkeypatch.setattr(signals, "_request", lambda url: json.dumps({"chart": {"result": [{"meta": meta}]}}))
    with pytest.raises(ValueError, match="Unconfirmed US listing"):
        signals.fetch_yahoo_history("NEW", require_us=True)
