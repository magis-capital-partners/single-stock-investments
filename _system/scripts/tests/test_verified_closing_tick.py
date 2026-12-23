"""A missing daily bar may use only a dated, settled regular closing tick."""
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from valuation_market_sync import collect_market, quote_gaps


def ts(value):
    return int(datetime.fromisoformat(value).replace(tzinfo=timezone.utc).timestamp())


def collect(*, tick_offset=2, price=102.5, bar=None, now='2026-10-26T22:00'):
    meta = {'symbol': 'TEST', 'currency': 'USD', 'exchangeName': 'NYQ',
            'exchangeTimezoneName': 'America/New_York', 'firstTradeDate': ts('2000-01-01T00:00'),
            'regularMarketTime': ts('2026-10-26T20:00')+tick_offset, 'regularMarketPrice': price}
    current = {'meta': meta, 'timestamp': [ts('2026-10-23T13:30'), ts('2026-10-26T13:30')],
               'indicators': {'quote': [{'close': [100, bar]}]}}
    history = {'meta': meta, 'timestamp': [ts('2020-01-02T14:30')], 'events': {}}
    return collect_market('TEST', '2026-10-26', '2020-01-01',
        lambda url: {'chart': {'result': [history if 'events=splits' in url else current]}},
        now=datetime.fromisoformat(now).replace(tzinfo=timezone.utc))


def test_exchange_specific_quote_aliases_use_correct_classes_and_units(monkeypatch):
    import autonomous_compounders as auto
    from valuation_market_sync import normalize_quote_units
    expected = {'BKRB': 'BRK-B', 'DC.A.TO': 'DC-A.TO', 'URB.A.TO': 'URB-A.TO',
                'TASE': 'TASE.TA', 'SUM': 'SUM.V'}
    assert {ticker: auto.SYMBOLS.get(ticker) for ticker in expected} == expected
    assert normalize_quote_units(14530, 'ILA') == (145.30, 'ILS')
    assert normalize_quote_units(145.30, 'ILS') == (145.30, 'ILS')
    assert normalize_quote_units(920, 'GBp') == (9.20, 'GBP')
    assert normalize_quote_units(100, 'CAD') == (100, 'CAD')
    monkeypatch.setattr(auto, "get_json", lambda _: {"chart": {"result": [{
        "meta": {"symbol": "TASE.TA", "currency": "ILA"},
        "timestamp": [ts("2026-10-26T13:00")], "indicators": {"quote": [{"close": [14530]}]},
    }]}})
    quote = auto.quote("TASE.TA", "2026-10-26")
    assert (quote["value"], quote["currency"]) == (145.30, "ILS")


@pytest.mark.parametrize("change", [None, "symbol", "calendar", "company_name", "actions",
                                    "currency", "expired", "identity", "new_bar", "failed"])
def test_never_rewind_a_verified_same_session_close_on_an_empty_bar(change):
    import copy
    from refresh_shared_forecasts import prefer_verified_close
    previous, actions = collect(bar=101)
    cached = {"quote": previous, "corporate_actions": copy.deepcopy(actions)}
    current = dict(previous, as_of="2026-10-23", value=100)
    if change in ("symbol", "calendar", "company_name", "currency"):
        current[change] = "OTHER"
    elif change == "actions":
        actions["events"] = [{"ratio": 2}]
    elif change == "expired":
        current["checked_at"] = "2026-10-27T22:00:00+00:00"
    elif change == "identity":
        cached["identity"] = {"status": "mismatch"}
    elif change == "new_bar":
        current["as_of"] = "2026-10-26"
    elif change == "failed":
        cached["error"] = "source failure"
    assert prefer_verified_close(current, actions, cached) is (current if change else previous)


@pytest.mark.parametrize("problem", [None, "untraded", "mismatch", "suspended", "holiday",
                                      "different_price", "not_open", "unsettled", "invalid", "timeout"])
def test_verify_provider_previous_close_only_for_the_exact_prior_traded_session(problem):
    from valuation_market_sync import recover_previous_close
    old = {'symbol': 'TEST', 'calendar': 'XNYS', 'exchange': 'NYQ', 'currency': 'USD',
           'exchange_timezone': 'America/New_York', 'checked_at': '2026-10-26T15:00:00+00:00',
           'as_of': '2026-10-22', 'expected_close': '2026-10-23', 'value': 100}
    opening = ts('2026-10-26T13:30')
    if problem == 'not_open':
        old["checked_at"] = "2026-10-26T13:29:00+00:00"
    if problem == 'unsettled':
        old["expected_close"] = '2026-10-26'
    def get(url):
        if problem == 'timeout':
            raise TimeoutError
        meta = {'symbol': 'OTHER' if problem == 'mismatch' else 'TEST',
                'currency': 'USD', 'exchangeName': 'NYQ', 'exchangeTimezoneName': 'America/New_York',
                'dataGranularity': url.split('interval=')[-1],
                'currentTradingPeriod': {'regular': {'start': opening, 'end': ts('2026-10-26T20:00')}},
                'previousClose': True if problem == 'invalid' else 103,
                'chartPreviousClose': 104 if problem == 'different_price' else 103}
        last = ts('2026-10-23T19:55')
        if problem == 'holiday':
            last = ts('2026-10-24T19:55')
        stamps = [last] if 'range=5d' in url else [opening]
        if problem == 'suspended':
            stamps = [last]
        return {'chart': {'result': [{'meta': meta, 'timestamp': stamps,
                                     'indicators': {'quote': [{'volume': [0 if problem == 'untraded' else 50],
                                                               'close': [999]}]}}]}}
    recovered = recover_previous_close(old, get)
    if problem:
        assert recovered is old
    else:
        assert recovered["as_of"] == "2026-10-23" and recovered["value"] == 103
        assert recovered["close_basis"] == "provider_previous_close"
        assert len(recovered["previous_close_evidence"]["sources"]) == 3
        assert old["as_of"] == "2026-10-22"


def test_missing_bar_uses_the_verified_closing_tick_and_records_its_provenance():
    quote, _ = collect()
    assert quote['as_of'] == '2026-10-26'
    assert quote['value'] == 102.5
    assert quote['close_basis'] == 'provider_regular_closing_tick'
    assert quote['closing_tick_evidence']['regular_market_time'] == ts('2026-10-26T20:00')+2
    assert quote_gaps(quote, '2026-10-26', '2026-10-26T22:00:00+00:00') == []


@pytest.mark.parametrize('tick_offset', [-1, -60, -3*86400, 121, 3600])
def test_earlier_stale_and_extended_hours_ticks_cannot_be_presented_as_a_close(tick_offset):
    quote, _ = collect(tick_offset=tick_offset)
    assert quote['as_of'] == '2026-10-23'
    assert quote_gaps(quote, '2026-10-26', '2026-10-26T22:00:00+00:00') == ['completed_session_quote_missing']


@pytest.mark.parametrize('price', [0, -1, True, float('nan'), float('inf'), '102.5', None])
def test_bad_metadata_prices_cannot_fill_the_missing_bar(price):
    assert collect(price=price)[0]['as_of'] == '2026-10-23'


def test_the_daily_bar_still_takes_precedence_and_the_settlement_delay_is_preserved():
    assert collect(bar=101)[0]['value'] == 101
    before_settlement, _ = collect(now='2026-10-26T20:05')
    assert before_settlement['as_of'] == before_settlement['expected_close'] == '2026-10-23'


@pytest.mark.parametrize('filename', ['valuation_market_sync.py', 'valuation_earnings.py',
    'autonomous_compounders.py', 'refresh_shared_forecasts.py', 'private_dashboard_assets.py',
    'underwriting_foreign_financials.py'])
def test_collector_repairs_release_build_retry_holds_without_invalidating_paid_stage_cache(tmp_path, filename):
    from test_underwriting_pipeline import company_root, packet
    from underwriting_pipeline import processing_version, stage_hash
    company_root(tmp_path)
    version, paid = processing_version(tmp_path), stage_hash(tmp_path, 'author', {'packet': packet()})
    (tmp_path/'_system/scripts').mkdir(parents=True, exist_ok=True)
    (tmp_path/'_system/scripts'/filename).write_text('Verified collection repair.\n', encoding='utf-8')
    assert processing_version(tmp_path) != version
    assert stage_hash(tmp_path, 'author', {'packet': packet()}) == paid
