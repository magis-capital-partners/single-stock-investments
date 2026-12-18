"""The World Model checks source dates before scoring a ledger entry."""
from datetime import date, timedelta
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import check_kpi_ledger as ledger  # noqa: E402


def day(age):
    return (date.today() - timedelta(days=age)).isoformat()


def item(source="theme:vix_level"):
    return {"source": source, "expected": {"op": "gte", "value": 8},
            "actual": {"value": 15, "as_of": day(90)}, "last_checked": day(90), "status": "stale"}


@pytest.mark.parametrize(("value","status"), [(14,"pass"), (7,"fail")])
def test_first_recovery_checks_the_new_observation_once(monkeypatch, value, status):
    row = {"latest": value, "as_of": day(1), "stale": False, "staleness_max_days": 10}
    monkeypatch.setattr(ledger.wm, "theme_series_lookup", lambda _: row)
    kpi = item()
    assert ledger.refresh_kpi("SAMPLE", kpi, mark_auto=True)
    assert kpi["actual"] == {"value": value, "as_of": day(1)}
    assert kpi["status"] == status
    assert kpi["last_checked"] == day(0)
    assert not ledger.refresh_kpi("SAMPLE", kpi, mark_auto=True)


@pytest.mark.parametrize("source", [
    None, {"latest": 12, "as_of": day(1), "stale": True},
    {"latest": 12, "as_of": day(11), "stale": False, "staleness_max_days": 10},
    {"latest": 12, "as_of": day(1), "stale": False, "error": "request failed"},
    {"latest": 12, "as_of": day(-1), "stale": False},
    {"latest": 12, "as_of": None, "stale": False},
    {"latest": None, "as_of": day(1), "stale": False},
])
def test_retry_never_promotes_bad_or_missing_evidence(monkeypatch, source):
    monkeypatch.setattr(ledger.wm, "theme_series_lookup", lambda _: source)
    kpi = dict(item(), status="pass", last_checked=day(1))
    for _ in range(2):
        ledger.refresh_kpi("SAMPLE", kpi, mark_auto=True)
        assert kpi["status"] == "stale"
        assert kpi["last_checked"] == day(1)


def test_annual_series_respects_its_own_age_limit(monkeypatch):
    row = {"latest": 15, "as_of": day(195), "stale": False, "staleness_max_days": 400}
    monkeypatch.setattr(ledger.wm, "theme_series_lookup", lambda _: row)
    kpi = item()
    ledger.refresh_kpi("SAMPLE", kpi, mark_auto=True)
    assert kpi["status"] == "pass"
    row["staleness_max_days"] = 180
    ledger.refresh_kpi("SAMPLE", kpi, mark_auto=True)
    assert kpi["status"] == "stale"


def test_manual_review_is_not_renewed_by_a_status_change():
    kpi = dict(item("manual:human"), status="pass")
    for _ in range(2):
        ledger.refresh_kpi("SAMPLE", kpi, mark_auto=True)
        assert kpi["status"] == "stale"
        assert kpi["last_checked"] == day(90)


@pytest.mark.parametrize(("source", "age", "status"), [
    ("valuation:inputs.price", 1, "pass"), ("valuation:inputs.price", 45, "stale"),
    ("operating:volume", 150, "pass"), ("operating:volume", 161, "stale"),
])
def test_other_automated_checks_use_the_source_period(monkeypatch, source, age, status):
    monkeypatch.setattr(ledger.wm, "resolve_source_actual", lambda *_: (10, day(age)))
    kpi = item(source)
    ledger.refresh_kpi("SAMPLE", kpi, mark_auto=True)
    assert kpi["status"] == status
