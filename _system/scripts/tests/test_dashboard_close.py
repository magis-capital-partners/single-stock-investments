"""A publication is current only if its data covers the right market session."""
from datetime import datetime
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dashboard_close import plan, valuation_current
from market_sessions import NEW_YORK
from criticality_universe import US_SYMBOLS


@pytest.mark.parametrize("time,expected", [
    ("2026-12-11T16:19", "2026-12-10"),
    ("2026-12-11T16:20", "2026-12-11"),
    ("2026-12-12T06:13", "2026-12-11"),
    ("2026-12-14T08:05", "2026-12-11"),
    ("2026-11-27T13:19", "2026-11-25"),
    ("2026-11-27T13:20", "2026-11-27"),
    ("2026-12-25T16:43", "2026-12-24"),
])
def test_after_close_cutoff_in_exchange_time(tmp_path, time, expected):
    result = plan(tmp_path, datetime.fromisoformat(time).replace(tzinfo=NEW_YORK))
    assert result['session'] == expected
    assert result['due'] and result['warrants'] and result['spac']


@pytest.mark.parametrize("condition", ["verified", "intraday", "other_session", "invalid", "existing"])
def test_recover_only_the_missing_settled_us_close(monkeypatch, condition):
    import build_technical_signals as technical
    stamp = lambda value: int(datetime.fromisoformat(value + "+00:00").timestamp())
    meta = {"symbol": "SPY", "exchangeName": "PCX", "exchangeTimezoneName": "America/New_York",
            "currency": "USD", "dataGranularity": "1d"}
    closes = [50, 75 if condition == "existing" else None]
    history = {"meta": meta, "timestamp": [stamp("2026-12-21T14:30"), stamp("2026-12-22T14:30")],
               "indicators": {"quote": [{"close": closes}]}}
    daily = {"meta": dict(meta), "timestamp": [stamp("2026-12-22T21:00")],
             "indicators": {"quote": [{"open": [65], "high": [72], "low": [61],
                                       "close": [70], "volume": [5000]}]}}
    if condition == "other_session":
        daily["timestamp"] = [stamp("2026-12-21T21:00")]
    if condition == "invalid":
        daily["meta"]["symbol"] = "OTHER"
    def request(url):
        assert condition not in ("existing", "intraday")
        assert "SPY?range=1d&interval=1d" in url
        return json.dumps({"chart": {"result": [daily]}}).encode()
    monkeypatch.setattr(technical, "_request", request)
    when = "2026-12-22T19:00" if condition == "intraday" else "2026-12-23T02:00"
    technical.recover_us_close("SPY", history, datetime.fromisoformat(when + "+00:00"))
    assert closes == [50, {"verified": 70, "existing": 75}.get(condition)]


def test_recover_just_the_missing_feeds(tmp_path):
    day = '2026-12-11'
    now = datetime(2026, 12, 12, 6, 13, tzinfo=NEW_YORK)
    files = {
        'spx_surface_latest': {'session_date': day},
        'vol_metrics_latest': {'session_date': day},
        'capitulation_daily': {'as_of': day},
        'criticality_summary': {'by_symbol': {s: {'as_of': day} for s in US_SYMBOLS}},
        'technical_summary': {'market_context': {'internal': {'as_of': day}}},
        'spac_tracker': {'health': {'prices': {'session': day, 'responses': 3}}},
        'warrants': {'rows': [{'lifecycle': 'active', 'market': {
            'common': {'quote_date': day}, 'warrant': {'quote_date': day}}}, {'lifecycle': 'expired'}]},
    }
    def publish():
        for key, value in files.items():
            (tmp_path / (key+'.json')).write_text(json.dumps(value))
        return plan(tmp_path, now)
    assert publish()['missing'] == []
    prices = files['spac_tracker']['health']['prices']
    prices['errors'] = 1
    retry = publish()
    assert retry['spac'] and not retry['due'] and not retry['warrants']
    assert retry['missing'] == []
    prices['recovery_attempted'] = True
    assert not publish()['spac']
    symbols = files['criticality_summary']['by_symbol']
    symbols['^N225'] = {'as_of': '2026-12-10'}
    assert publish()['missing'] == []
    symbols['XLF'] = {'as_of': '2026-12-10'}
    assert publish()['missing'] == ['criticality']
    del symbols['XLF']
    assert publish()['missing'] == ['criticality']
    symbols['XLF'] = {'as_of': day}
    files['spac_tracker']['health']['prices']['responses'] = 0
    files['warrants']['rows'][0]['market']['warrant'] = {}
    result = publish()
    assert result['spac'] and result['warrants'] and not result['due']
    files['technical_summary']['market_context']['internal']['as_of'] = '2026-12-10'
    assert publish()['due']


def test_valuation_uses_market_observations_and_expected_roster():
    day = '2026-12-11'
    report = {'companies': {str(i): {'market_sync': {'price_as_of': day}}
                            for i in range(20)}, 'summary': {'companies': 20}}
    assert valuation_current(report, day)
    assert not valuation_current(report, '2026-12-14')
    report['companies']['1'] = {}
    assert valuation_current(report, day)
    report['companies']['2'] = {}
    assert not valuation_current(report, day)
    del report['companies']['2']
    assert not valuation_current(report, day)
    assert not valuation_current({}, day)


def test_registry_checks_sessions_instead_of_weekend_wall_time():
    from build_feed_status import session_status
    now = datetime(2026, 12, 14, 8, tzinfo=NEW_YORK)
    assert session_status("2026-12-11", now) == "fresh"
    assert session_status("2026-12-10", now) == "stale"
    assert session_status("2026-12-12", now) == "unreadable"
    assert session_status(None, now) == "unreadable"


def test_roster_check_retains_dates_and_flags_reassigned_ids():
    from check_roster_sources import listing_check
    source = {"source_updated": "2026-11-12", "companies": [
        {"source_id": "one", "source_ticker": "AAA"},
        {"source_id": "two", "source_ticker": "BBB"}]}
    data = {"updated": "2026-11-12", "companies": [
        {"id": "two", "ticker": "BBB"}, {"id": "one", "ticker": "AAA"}]}
    assert listing_check(source, data)["matches"]
    data["companies"][0]["ticker"] = "CCC"
    data["companies"][1]["id"] = "three"
    diff = listing_check(source, data)
    assert not diff["matches"] and diff["changed"] == ["two"]
    assert diff["added"] == ["three"] and diff["removed"] == ["one"]


def test_buyback_total_and_supported_coverage_are_separate():
    from dashboard_data_coverage import surface_coverage
    doc = {"counts": {"companies": 8, "verified": 4, "source_exclusions": 2,
                      "gap_reasons": {"unsupported_market_source": 2, "share_observation_overdue": 2}}}
    result = surface_coverage("buyback-radar", doc)
    assert result["total_rows"] == 8 and result["complete_rows"] == 4
    assert result["supported_rows"] == 6 and result["excluded_rows"] == 2
    assert result["missing_by_field"] == doc["counts"]["gap_reasons"]


def test_exchange_expiry_controls_early_international_close():
    from datetime import datetime, timezone
    now = datetime(2026, 12, 22, 19, tzinfo=timezone.utc)
    sync = {"price_as_of": "2026-12-22", "valid_until": "2026-12-23T06:40:00Z"}
    audit = {"companies": {"A": {"market_sync": sync}}, "summary": {"companies": 1}}
    assert valuation_current(audit, "2026-12-21", now)
    sync["valid_until"] = None
    assert not valuation_current(audit, "2026-12-21", now)


def test_an_exchange_shut_on_the_us_session_date_keeps_its_latest_close():
    from datetime import datetime, timezone
    from market_sessions import valuation_close_current as current
    # Stockholm did not trade on 2026-12-24; its next close is Monday the 28th.
    evening = datetime(2026, 12, 24, 23, tzinfo=timezone.utc)
    stockholm = "2026-12-28T16:40:00+00:00"
    assert current("2026-12-23", stockholm, "2026-12-24", evening)
    assert not current("2026-12-23", stockholm, "2026-12-24", datetime(2026, 12, 28, 16, 40, tzinfo=timezone.utc))
    # New York did trade, so the 23rd's close expired and cannot pass.
    assert not current("2026-12-23", "2026-12-24T18:10:00+00:00", "2026-12-24", evening)
    # No verified expiry, no timezone, or a future date still fails.
    assert not current("2026-12-23", None, "2026-12-24", evening)
    assert not current("2026-12-23", "2026-12-28T16:40:00", "2026-12-24", evening)
    assert not current("2026-12-25", stockholm, "2026-12-24", evening)


def test_one_expired_listing_is_renewed_before_coverage_fails():
    from datetime import datetime, timezone
    now = datetime(2026, 12, 24, 4, tzinfo=timezone.utc)
    companies = {str(i): {"market_sync": {"price_as_of": "2026-12-23", "valid_until": "2026-12-24T18:10:00Z"}}
                 for i in range(100)}
    audit = {"companies": companies, "summary": {"companies": 100}}
    assert valuation_current(audit, "2026-12-23", now)
    # A price that could not be collected has no expiry. Retrying it all night would not help.
    companies["0"]["market_sync"] = {"price_as_of": None, "valid_until": None}
    assert valuation_current(audit, "2026-12-23", now)
    companies["1"]["market_sync"]["valid_until"] = "2026-12-24T03:20:00Z"
    assert not valuation_current(audit, "2026-12-23", now)


def test_only_the_post_close_schedule_runs_the_full_collection():
    import yaml
    from pathlib import Path
    path = Path(__file__).resolve().parents[3] / ".github/workflows/autonomous-compounders.yml"
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    crons = [row["cron"] for row in doc[True]["schedule"]]
    full = "github.event.schedule == '37 16 * * 1-5'"
    assert crons[0] == "37 16 * * 1-5" and len(crons) == 6
    steps = {step.get("name"): step for step in doc["jobs"]["refresh"]["steps"]}
    for name in ("Collect, validate and publish every core compounder", "Validate source-bound replay and complete universe"):
        assert full in steps[name]["if"] and "github.event_name == 'schedule'" not in steps[name]["if"]
    env = steps["Refresh shared forecasts for the complete coverage universe"]["env"]["FULL"]
    assert full in env and "github.event_name == 'schedule'" not in env
    quote_only = "(github.event_name == 'schedule' && github.event.schedule != '37 16 * * 1-5')"
    assert quote_only in steps["Avoid repricing a session already covered by the full collection"]["if"]
    assert quote_only in steps["Retry a validated publication from fresh main"]["env"]["REFRESH_PRICES_ONLY"]
