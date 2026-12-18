"""SEC disclosure refreshes cannot silently switch company, period or metric."""
from datetime import date
from pathlib import Path
import sys
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import context_filings as filings

NOW=date(2026,12,16)


def sub(ticker, form="10-K", end="2026-09-30", filed="2026-11-06"):
    return {"cik":filings.CIKS[ticker],"tickers":[ticker],"filings":{"recent":{
        "form":[form],"reportDate":[end],"filingDate":[filed],"accessionNumber":["0000814547-26-000042"],
        "primaryDocument":["report.htm"],"items":["2.02,9.01"]}}}


def row(context, member, tag, value, year=2026, cik="0000814547"):
    dim=f'<xbrldi:explicitMember dimension="us-gaap:StatementBusinessSegmentsAxis">{member}</xbrldi:explicitMember>' if member else ""
    return f"""<xbrli:context id="{context}"><xbrli:entity>
        <xbrli:identifier scheme="http://www.sec.gov/CIK">{cik}</xbrli:identifier>{dim}</xbrli:entity>
        <xbrli:period><xbrli:startDate>{year-1}-10-01</xbrli:startDate>
        <xbrli:endDate>{year}-09-30</xbrli:endDate></xbrli:period></xbrli:context>
        <ix:nonFraction name="{tag}" unitRef="usd" contextRef="{context}">{value}</ix:nonFraction>"""


def test_fico_uses_only_reconciled_consolidated_segments():
    rev=filings.REVENUE
    doc=('<xbrli:unit id="usd"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>'+
        row("a","fico:SoftwareMember",rev,107)+row("b","fico:SoftwareMember",rev,100,2025)+
        row("c","fico:ScoresMember",rev,200)+row("d","fico:ScoresMember","us-gaap:OperatingIncomeLoss",170)+
        row("e","",rev,307))
    def read(text):
        return filings.annual_fico(NOW,sub("FICO"),fetch=lambda *a,**kw:text)
    annual=read(doc)
    assert annual["software_growth_pct"]==7 and annual["scores_operating_margin_pct"]==85
    gates=[{"kpi_id":"software_growth_pct","expected":{"op":"gte","value":8}},
           {"kpi_id":"bureau_revenue_share_pct","status":"stale","actual":63}]
    filings.apply_fico(gates,annual)
    assert gates[0]["status"]=="fail"
    assert gates[1]=={"kpi_id":"bureau_revenue_share_pct","status":"stale","actual":63}
    for bad in (doc.replace(">307<",">308<"),doc.replace("USD","EUR"),doc.replace("0000814547","99"),
                doc+row("x","fico:SoftwareMember",rev,109)):
        with pytest.raises(ValueError):
            read(bad)


def test_future_expired_amended_or_other_company_is_unavailable():
    for data in [sub("ICE"),sub("FICO","10-K/A"),sub("FICO",end="2024-09-30"),
                 sub("FICO",filed="2027-01-01")]:
        with pytest.raises(ValueError):
            filings.periodic("FICO",data,NOW)


def test_source_outage_keeps_actual_and_does_not_renew_check():
    kpi={"kpi_id":"liquidation_nav_per_share","actual":{"value":11.79,"as_of":"2026-03-31"},
         "last_checked":"2026-04-01","status":"pass"}
    assert filings.update_ledger("GYRO",kpi,NOW,fetch=lambda *a,**kw:None)
    assert kpi["status"]=="stale" and kpi["actual"]["value"]==11.79 and kpi["last_checked"]=="2026-04-01"


def test_earnings_attachment_must_match_primary_and_shipment_units():
    primary='<a href="mlm-ex99_1.htm">Earnings</a>'
    release=("MARTIN MARIETTA Quarter Ended September 30, Nine Months Ended September 30, 2026 2025 % "
             "Aggregates product line Shipments (tons) 67.1 57.9 Gross profit 2 $ 512 $ 531 "
             "Gross profit per ton 2 $ 7.62 Cash gross profit per ton $ 10.36")
    def fetch(url,raw=False):
        if not raw:
            return sub("MLM","8-K",end="2026-11-04")
        return release if url.endswith("mlm-ex99_1.htm") else primary
    receipt=filings.measure("MLM",NOW,fetch)
    assert (receipt["value"],receipt["as_of"])==(7.62,"2026-09-30")
    release=release.replace("7.62","10.36")
    with pytest.raises(ValueError):
        filings.measure("MLM",NOW,fetch)
    primary='<a href="https://other.example/mlm-ex99_1.htm">'
    with pytest.raises(ValueError):
        filings.measure("MLM",NOW,fetch)


def test_annual_migration_checks_amount_and_never_regresses(monkeypatch):
    verified={"url":"https://www.sec.gov/Archives/edgar/data/65172/x.htm","as_of":"2026-01-31","value":1.28}
    monkeypatch.setattr(filings,"measure",lambda *a,**kw:verified)
    row={"kpi_id":"distribution_per_unit","actual":{"value":1.28,"as_of":"2026-07-21"},
         "source":"valuation:component","expected":{"op":"gte","value":0.5}}
    filings.update_ledger("MSB",row,NOW)
    assert row["status"]=="pass" and row["actual"]["as_of"]=="2026-01-31"
    verified.update(as_of="2025-01-31",value=6.93)
    filings.update_ledger("MSB",row,NOW)
    assert row["status"]=="stale" and row["actual"]["value"]==1.28


SCHEDULE = (
    "Investor Presentation APPLIED DIGITAL November 2026 "
    "In negotiation 100 MW Not yet signed "
    "Contracted subtotal 1,560 MW $41.13B $98.36B Capital expansion 100 MW 2027 "
    "Total with expansion 1,660 MW Marked option. Not yet contracted "
    "Applied has secured $41.13 billion in contracted base-term lease value "
    "$41.13 billion in total contracted baseline revenue"
)


def test_base_lease_and_unsigned_option_are_distinct_and_reconciled():
    values, signed = filings.parse_apld_schedule(SCHEDULE, date(2026,11,25))
    assert values == {"contracted_backlog_m":41130, "uncontracted_mw":100}
    assert signed == 1560


@pytest.mark.parametrize("change", [
    ("$41.13B", "$98.36B"), ("1,660 MW", "1,650 MW"), ("negotiation 100", "negotiation 15"),
    ("Not yet contracted", "Contracted"), ("November 2026", "June 2026"),
    ("total contracted baseline", "including uncontracted"),
])
def test_apld_requires_independent_totals_and_consistent_period(change):
    with pytest.raises(ValueError):
        filings.parse_apld_schedule(SCHEDULE.replace(*change),date(2026,11,25))


def test_apld_uses_posting_date_and_withholds_when_a_newer_filing_arrives():
    from copy import deepcopy
    report={"form":["8-K"],"reportDate":["2026-11-25"],"filingDate":["2026-11-27"],
            "items":["7.01,9.01"],"accessionNumber":["0001144879-26-000069"],
            "primaryDocument":["apld-20261125.htm"]}
    def fetch(url,raw=False):
        if not raw:
            return {"cik":1144879,"tickers":["APLD"],"filings":{"recent":report}}
        if url.endswith("/apld-20261125.htm"):
            return ('On November 25, 2026, the Company posted an updated investor presentation '
                    '<a href="apldpresentation11232026.htm">Exhibit</a>')
        assert url.endswith('/apldpresentation11232026.htm')
        return SCHEDULE
    rows=[{"kpi_id":key,"unit":unit,"expected":{"op":"gte","value":1},"in_base_irr":False}
          for key,unit in filings.APLD_KEYS.items()]
    untouched={"kpi_id":"agi_years_ahead","status":"stale"}
    assert filings.refresh_apld([*rows, untouched],NOW,fetch)
    assert untouched=={"kpi_id":"agi_years_ahead","status":"stale"}
    assert rows[0]["actual"]=={"value":41130,"as_of":"2026-11-25"}
    assert rows[1]["status"]=="pass"
    assert not filings.refresh_apld(rows,NOW,fetch)
    originals=deepcopy(rows)
    for k,v in report.items():
        v.append({"form":"10-Q","filingDate":"2026-12-15","reportDate":"2026-11-30"}.get(k,v[0]))
    assert filings.refresh_apld(rows,NOW,fetch)
    assert all(a==dict(b,status="stale") for a,b in zip(rows, originals))


def bureau_doc(count=63):
    members=["us-gaap:CustomerConcentrationRiskMember","fico:TransUnionEquifaxAndExperianCustomersMember",
             "us-gaap:RevenueFromContractWithCustomerMember"]
    dims="".join(f"<xbrldi:explicitMember>{m}</xbrldi:explicitMember>" for m in reversed(members))
    fact=row("b",None,"us-gaap:ConcentrationRiskPercentage1",count/100)
    return ('<xbrli:unit id="usd"><xbrli:measure>xbrli:pure</xbrli:measure></xbrli:unit>'
            +fact.replace("</xbrli:identifier>","</xbrli:identifier>"+dims)
             .replace("2025-10-01","2026-04-01").replace("2026-09-30","2026-06-30"))


def test_fico_quarterly_concentration_uses_exact_quarter_and_bureaus():
    report=sub("FICO","10-Q","2026-06-30","2026-07-29")
    today=date(2026,8,1)
    def fetch(url,raw):
        assert raw and "/edgar/data/814547/" in url
        return bureau_doc(72)+bureau_doc(50).split("</xbrli:unit>")[1].replace(
            'id="b"', 'id="y"').replace('contextRef="b"','contextRef="y"').replace("2026-04-01","2025-10-01")
    receipt=filings.quarterly_bureau_share(today,report,fetch)
    assert receipt["value"]==72 and receipt["end"]=="2026-06-30"
    gate={"kpi_id":"bureau_revenue_share_pct","expected":{"op":"lte","value":70}}
    filings.apply_bureau_share([gate],receipt)
    assert gate["status"]=="fail" and gate["actual"]==72
    assert gate["source"]==receipt["url"] and gate["filing"]["accession"]==receipt["accession"]
    assert filings.quarterly_bureau_share(NOW,sub("FICO"),fetch) is None
    for form in ["10-Q/A","10-K/A"]:
        with pytest.raises(ValueError):
            filings.quarterly_bureau_share(today,sub("FICO",form,"2026-06-30","2026-07-29"),fetch)
    with pytest.raises(ValueError):
        filings.quarterly_bureau_share(NOW,report,fetch)


@pytest.mark.parametrize("before,after",[
    ("2026-04-01","2025-10-01"),("2026-06-30","2026-06-29"),("xbrli:pure","iso4217:USD"),
    ("0000814547","0000814549"),("fico:TransUnionEquifaxAndExperianCustomersMember","fico:ExperianMember"),
    ("RevenueFromContractWithCustomerMember","AccountsReceivableMember"),(">0.63<",">63<"),
])
def test_bureau_share_rejects_unmatched_or_mis_scaled_facts(before,after):
    with pytest.raises(ValueError):
        filings.quarterly_bureau_share(date(2026,8,1),sub("FICO","10-Q","2026-06-30","2026-07-29"),
            lambda url,raw: bureau_doc().replace(before,after))
