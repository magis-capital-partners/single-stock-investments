"""Public evidence refresh tests. No external calls."""
from datetime import date
import io
import json
from pathlib import Path
import sys
import urllib.error

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build_biotech_clinical_profiles as clinical
import build_biotech_short_interest as short
from ci_rebuild_profile import PROFILES


def test_release_calendar_respects_publication_and_new_year():
    page = """<h2>2026&nbsp;Short Interest Reporting Dates</h2>
    November 30 (Monday) December 2 - 6:00 p.m. (Wednesday) December 9 (Wednesday)
    December 15(Tuesday)December 17 - 6:00 p.m.(Thursday)December 24(Thursday)
    December 31 (Thursday) January 5 - 6:00 p.m. (Tuesday) January 12 (Tuesday)"""
    assert short.published_settlements(page, date(2026, 12, 15)) == ["20261130"]
    assert short.published_settlements(page, date(2027, 1, 11))[0] == "20261215"
    assert short.published_settlements(page, date(2027, 1, 12))[0] == "20261231"
    assert short.published_settlements("maintenance", date(2027, 1, 12)) == []


def release(day):
    header = "settlementDate|symbolCode|currentShortPositionQuantity\n"
    return (header + "".join(f"{day}|A{i}|123\n" for i in range(1100))).encode()


def test_short_interest_checks_content_and_retains_prior(tmp_path, monkeypatch):
    monkeypatch.setattr(short, "SHORT_INTEREST_DIR", tmp_path)
    monkeypatch.setattr(short, "settlement_candidates", lambda: ["20250131", "20250115"])
    prior = tmp_path / "shrt20250115.csv"
    prior.write_bytes(release("2025-01-15"))
    for raw in (b"error", release("2025-01-15"), release("2025-01-31")[:400]):
        monkeypatch.setattr(short.urllib.request, "urlopen", lambda *a, **kw: io.BytesIO(raw))
        assert short.download_latest_csv() == (prior, "20250115")
    def denied(*a, **kw):
        raise urllib.error.HTTPError("file", 403, "denied", {}, None)
    monkeypatch.setattr(short.urllib.request, "urlopen", denied)
    assert short.download_latest_csv() == (prior, "20250115")
    monkeypatch.setattr(short.urllib.request, "urlopen", lambda *a, **kw: io.BytesIO(release("2025-01-31")))
    assert short.download_latest_csv()[1] == "20250131"
    assert short.download_latest_csv(offline=True)[1] == "20250131"


def test_clinical_requires_lead_sponsor_and_persists_across_outage(monkeypatch):
    def response(*a, **kw):
        return io.BytesIO(json.dumps({"studies": [{"protocolSection": {
            "identificationModule": {"nctId": "NCT12345678"},
            "sponsorCollaboratorsModule": {"leadSponsor": {"name": "Acme Inc."}},
            "conditionsModule": {"conditions": ["sample"]},
        }}]}).encode())
    monkeypatch.setattr(clinical.urllib.request, "urlopen", response)
    assert not clinical.fetch_trials_for_sponsor("Acme Therapeutics")
    monkeypatch.setattr(clinical.time, "sleep", lambda *_: None)
    universe = {"ABC": {"company": "Acme, Inc"}, "DEF": {"company": "Other"}}
    profiles = clinical.refresh_profiles(universe, {}, date(2026, 10, 1), 1)
    assert profiles["ABC"]["study_ids"] == ["NCT12345678"]
    assert "checked_at" not in profiles["DEF"]
    again = clinical.refresh_profiles(universe, profiles, date(2026, 10, 2), 1)
    assert not again["DEF"]["sponsor_match"]
    assert not again["DEF"]["indication_tags"]
    monkeypatch.setattr(clinical, "fetch_trials_for_sponsor", lambda *_: None)
    assert clinical.refresh_profiles(universe, again, date(2026, 10, 23), 1) == again


def test_peer_evidence_needs_full_closed_months_and_other_companies(tmp_path, monkeypatch):
    monkeypatch.setattr(clinical, "RETURNS_DIR", tmp_path)
    today = date(2026, 1, 10)
    profiles = {}
    for ticker in ("A", "B", "C", "D"):
        path = tmp_path / (ticker + ".csv")
        rows = "".join(f"2025-{i:02}-01,0.01\n" for i in range(1, 13))
        path.write_text("date,monthly_return\n" + rows + "2026-01-01,0.2\n")
        profiles[ticker] = dict(study_ids=["NCT12345678"], sponsor_match=True, known_at="2026-01-01",
                                checked_at="2026-01-01", indication_tags=["sample"], modalities=[])
    clinical.add_peer_returns(profiles, today)
    assert profiles["A"]["observed_at"] == "2025-12-31"
    assert profiles["A"]["peer_momentum_12m"] == pytest.approx(12.6825)
    assert profiles["A"]["peer_tickers"] == ["B", "C", "D"]
    path.write_text("date,monthly_return\n" + rows.split("\n", 1)[1])
    clinical.add_peer_returns(profiles, today)
    assert profiles["A"]["peer_momentum_12m"] is None
    assert clinical.dated_return("A", date(2026, 4, 1)) is None


def test_refresh_runs_nightly_and_reuses_cache_in_other_builds():
    for kind in ["short_interest", "clinical_profiles"]:
        name = f"_system/scripts/build_biotech_{kind}.py"
        assert any(cmd[0] == name and "--offline" not in cmd for cmd in PROFILES["full"])
        assert [name, "--offline"] in PROFILES["insights"]


def test_returns_ignore_open_month_and_reject_wrong_symbols_and_gaps(monkeypatch):
    from datetime import datetime, timezone

    today = date(2026, 1, 10)
    timestamps = [int(datetime(y, m, 1, tzinfo=timezone.utc).timestamp())
                  for y, m in [(2024, 12), *((2025, n) for n in range(1, 13)), (2026, 1)]]
    closes = [100.0] * 12 + [125.0, 300.0]
    result = {"meta": {"symbol": "AAA"}, "timestamp": timestamps,
              "indicators": {"adjclose": [{"adjclose": closes}]}}
    monkeypatch.setattr(clinical.urllib.request, "urlopen",
                        lambda *a, **kw: io.BytesIO(json.dumps({"chart": {"result": [result]}}).encode()))
    assert clinical.fetch_yahoo_monthly_returns("AAA", today)["return_12m"] == 25
    assert clinical.fetch_yahoo_monthly_returns("BBB", today) is None
    closes[2] = None
    assert clinical.fetch_yahoo_monthly_returns("AAA", today) is None
