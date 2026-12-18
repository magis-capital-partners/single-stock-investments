"""Current receipts, dated period ends, and unit-preserving context sources."""
from datetime import date, datetime, timedelta, timezone
from io import BytesIO
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import check_kpi_ledger as ledger
import fetch_theme_panel as panel
import market_sessions


def workbook(title="New Privately-Owned Housing Units Started"):
    import openpyxl
    book=openpyxl.Workbook()
    sheet=book.active
    sheet.title="Seasonally Adjusted"
    for row in [(title,),("Thousands of units",),(),("Seasonally adjusted annual rate",),
                ("Month","United States"),(None,"Total","1 unit"),(datetime(2025,1,1),1200,845),
                (datetime(2025,2,1),1220,860),(datetime(2099,1,1),999,546)]:
        sheet.append(row)
    f=BytesIO()
    book.save(f)
    return f.getvalue()


def test_census_identity_and_units():
    r=panel.census_housing(workbook(),"starts")
    assert r[1][-1]==("2025-02-01",1220)
    assert r[2][-1]==("2025-02-01",860)
    with pytest.raises(ValueError):
        panel.census_housing(workbook(),"permits")


def test_census_recovers_an_outage_without_redating_the_observation(tmp_path,monkeypatch):
    monkeypatch.setattr(panel,"THEMES_DIR",tmp_path)
    monkeypatch.setattr(panel,"fetch_fred",lambda _: ([],"host_unreachable"))
    end=date.today().replace(day=1)-timedelta(days=1)
    label=end.replace(day=1).isoformat()
    age=(date.today()-end).days
    monkeypatch.setattr(panel,"census_series",lambda _: [(label,1309)])
    spec={"id":"housing_starts","fred_id":"HOUST","source":"fred","staleness_max_days":age}
    row=panel.process_series(spec,offline=False)
    assert row["latest"]==1309 and row["source"]=="census:HOUST"
    assert not row["stale"] and row["as_of"]==label and row["period_end"]==end.isoformat()
    monkeypatch.setattr(ledger.wm,"theme_series_lookup",lambda _:row)
    kpi={"source":"theme:housing_starts","expected":{"op":"gte","value":900}}
    assert ledger.refresh_kpi("T",kpi,mark_auto=True)
    assert kpi["actual"]["as_of"]==label and kpi["status"]=="pass"
    row["period_end"]=date.today().isoformat()
    ledger.refresh_kpi("T",kpi,mark_auto=True)
    assert kpi["status"]=="stale"
    monkeypatch.setattr(panel,"census_series",lambda _: [("2020-01-01",1)])
    failed=panel.process_series(spec,offline=False)
    assert failed["error"]=="host_unreachable" and failed["as_of"]==label


def test_null_last_bar_requires_matching_instrument_and_closing_clock(monkeypatch):
    monkeypatch.setattr(market_sessions,"completed_session",lambda:"2026-12-15")
    clock=market_sessions.session_close("2026-12-15").timestamp()
    meta={"symbol":"GLD","currency":"USD","exchangeTimezoneName":"America/New_York","instrumentType":"ETF",
          "regularMarketTime":clock,"regularMarketPrice":339.13}
    result={"meta":meta,"timestamp":[clock-3600],"indicators":{"quote":[{"close":[None]}]}}
    monkeypatch.setattr(panel,"_http_get",lambda *a,**kw:json.dumps({"chart":{"result":[result]}}))
    assert panel.verified_close("GLD")==([("2026-12-15",339.13)],None)
    assert not panel.verified_close("ICE")[0]
    meta["regularMarketTime"]=clock-420
    assert not panel.verified_close("GLD")[0]
    meta["regularMarketTime"]=clock
    result["indicators"]["quote"][0]["close"]=[101.0]
    assert panel.verified_close("GLD")[1]=="close_conflict"
