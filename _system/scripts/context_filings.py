"""Narrow, filing-backed inputs for the weekly context check.

Only fixed issuer and metric pairs can enter these adapters. Preserve reporting
periods, SEC accession and source. A later unread filing invalidates the check.
"""
from __future__ import annotations

from datetime import date
from html import unescape
import hashlib
import math
import re

from buyback_facts import FilingFactsParser
from buyback_pipeline import request

CIKS = {"GYRO":"0001589061", "FICO":"0000814547", "ICE":"0001571949",
        "MSB":"0000065172", "TPL":"0001811074", "MLM":"0000916076"}
KEYS = {"GYRO":"liquidation_nav_per_share", "ICE":"owner_earnings_m",
        "MSB":"distribution_per_unit", "TPL":"trailing_owner_cash_m",
        "MLM":"aggregates_gross_profit_per_ton"}
REVENUE = "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax"


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def flat(raw):
    visible = re.sub(r"<(ix:header|script|head|style)\b[\s\S]+?</\1\s*>"," ",raw,flags=re.I)
    return " ".join(unescape(re.sub("<[^>]+>"," ",visible)).split())


def periodic(ticker,submissions,today):
    cik = CIKS[ticker]
    require(str(submissions["cik"]).zfill(10)==cik and ticker in submissions["tickers"],"issuer mismatch")
    recent = submissions["filings"]["recent"]
    forms = {"10-K"}
    if ticker=="GYRO":
        forms.add("10-Q")
    if ticker=="MLM":
        forms={"8-K"}
    reports=[]
    for i,form in enumerate(recent["form"]):
        if form.removesuffix("/A") not in forms:
            continue
        if ticker=="MLM" and "2.02" not in (recent["items"][i] or "").split(","):
            continue
        filed=date.fromisoformat(recent["filingDate"][i])
        end=date.fromisoformat(recent["reportDate"][i])
        if end<=filed<=today:
            reports.append((end,filed,i))
    require(reports,"no eligible disclosure")
    end,filed,i=max(reports)
    form=recent["form"][i]
    require(form in forms,"amendment needs review")
    require((today-end).days <= (450 if form=="10-K" else 160),"source expired")
    acc=recent["accessionNumber"][i]
    name=recent["primaryDocument"][i]
    require(re.fullmatch(r"\d{10}-\d{2}-\d{6}",acc) and re.fullmatch(r"[\w.-]+\.html?",name,re.I),
            "invalid filing name")
    url=f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace('-','')}/{name}"
    return {"url":url,"accession":acc,"filed":filed.isoformat(),"form":form,"end":end.isoformat()}


def read_report(ticker, today, submissions=None, fetch=request):
    if submissions is None:
        submissions=fetch(f"https://data.sec.gov/submissions/CIK{CIKS[ticker]}.json")
    report=periodic(ticker,submissions,today)
    raw=fetch(report["url"],raw=True)
    require(raw,"primary unavailable")
    if ticker in {"MLM","MSB"}:
        pattern=r"mlm-ex99_1\.htm" if ticker=="MLM" else r"msb-\d{8}xex13\.htm"
        names=set(re.findall(r'href=["\']('+pattern+r')["\']',raw,re.I))
        require(len(names)==1,"ambiguous earnings exhibit")
        report["primary_url"]=report["url"]
        report["url"]=report["url"].rsplit("/",1)[0]+"/"+names.pop()
        raw=fetch(report["url"],raw=True)
        require(raw,"exhibit unavailable")
    report["text_sha256"]=hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return report,raw


def parse(ticker, report, raw):
    parser=FilingFactsParser(report["accession"],report["filed"],report["url"])
    parser.feed(raw)
    require({c.get("identifier") for c in parser.contexts.values()}=={CIKS[ticker]},"unexpected XBRL issuer")
    observations=parser.observations()
    def amount(tag, start, end, scopes=("entity",), per_share=False):
        measures=["iso4217:USD","xbrli:shares"] if per_share else ["iso4217:USD"]
        rows=[r for r in observations if r["tag"]==tag and r["scope"] in scopes
              and r["start"]==start and r["end"]==end]
        require(rows and all(parser.measures.get(r["unit"])==measures for r in rows),"absent or incompatible unit")
        amounts={r["value"] for r in rows}
        require(len(amounts)==1,"conflicting XBRL facts")
        return amounts.pop()
    return amount


def annual_fico(today, submissions, fetch=request):
    report,raw=read_report("FICO",today,submissions,fetch)
    end=report["end"]
    year=int(end[:4])
    require(end==f"{year}-09-30","unexpected fiscal year")
    amount=parse("FICO",report,raw)
    start,prior=f"{year-1}-10-01",f"{year-1}-09-30"
    software=("fico:SoftwareMember","fico:SoftwareMember|us-gaap:OperatingSegmentsMember")
    scores=("fico:ScoresMember","fico:ScoresMember|us-gaap:OperatingSegmentsMember")
    current=amount(REVENUE,start,end,software)
    previous=amount(REVENUE,f"{year-2}-10-01",prior,software)
    sales=amount(REVENUE,start,end,scores)
    income=amount("us-gaap:OperatingIncomeLoss",start,end,scores)
    require(min(sales,current,previous)>0 and current+sales==amount(REVENUE,start,end),"segment totals disagree")
    return {**report,"software_growth_pct":round(100*(current/previous-1),2),
            "scores_operating_margin_pct":round(100*income/sales,2)}


def measure(ticker,today,fetch=request):
    report,raw=read_report(ticker,today,fetch=fetch)
    end=report["end"]
    year=int(end[:4])
    start=f"{year}-01-01"
    if ticker=="GYRO":
        amount=parse(ticker,report,raw)
        value=amount("gyro:LiquidationBasisOfAccountingCommonStockPerShareNet",None,end,per_share=True)
        require(value>=0,"invalid per-share liquidation estimate")
    elif ticker=="ICE":
        require(end==f"{year}-12-31","unexpected fiscal year")
        amount=parse(ticker,report,raw)
        cash=amount("us-gaap:NetCashProvidedByUsedInOperatingActivities",start,end)
        capex=amount("us-gaap:PaymentsToAcquirePropertyPlantAndEquipment",start,end)
        require(capex>=0,"ambiguous capex sign")
        value=(cash-capex)/1e6
    elif ticker=="TPL":
        require(end==f"{year}-12-31","unexpected fiscal year")
        amount=parse(ticker,report,raw)
        tag="us-gaap:AllocatedShareBasedCompensationExpense"
        comp=amount(tag,start,end,("tpl:LaborAndRelatedExpenseMember",))
        directors=amount(tag,start,end,("us-gaap:GeneralAndAdministrativeExpenseMember",))
        require(comp+directors==amount(tag,start,end),"employee and director amounts disagree")
        block=re.findall(rf"free cash flow for the years ended December 31, {year} and {year-1} "
                         r"\(in thousands\).{0,400}?Employee share-based compensation ([\d,]+) "
                         r".{0,350}?Free cash flow \$ ([\d,]+) ",flat(raw),re.I)
        require(len(block)==1,"ambiguous FCF reconciliation")
        stock,fcf=[int(x.replace(",",""))*1000 for x in block[0]]
        require(comp==stock,"stock compensation mismatch")
        value=(fcf-comp)/1e6
    elif ticker=="MSB":
        require(end==f"{year}-01-31" and "Mesabi Trust" in flat(raw),"unexpected annual distribution exhibit")
        matches=re.findall(r"The Trust declared Unitholders distributions of \$\s*([0-9]+\.\d+) "
                           rf"per Unit for the fiscal year ended January 31, {year}\b",flat(raw),re.I)
        require(len(matches)==1,"annual distribution not identified")
        value=float(matches[0])
    elif ticker=="MLM":
        text=flat(raw)
        require("MARTIN MARIETTA" in text[:350].upper(),"unexpected release")
        headers=re.findall(r"Quarter Ended (March 31|June 30|September 30|December 31),"
                           r"(?: (?:Six Months|Nine Months|Year) Ended \1,)? (20\d\d) (20\d\d) %",text,re.I)
        require(len(set(headers))==1 and int(headers[0][1])==int(headers[0][2])+1,"ambiguous quarter heading")
        md={"March 31":"03-31","June 30":"06-30","September 30":"09-30","December 31":"12-31"}
        end=headers[0][1]+"-"+md[headers[0][0]]
        require(0<=(date.fromisoformat(report["filed"])-date.fromisoformat(end)).days<=100
                and 0<=(today-date.fromisoformat(end)).days<=160,"earnings period mismatch")
        matches=re.findall(r"Aggregates product line Shipments \(tons\) ([\d.]+) .{0,350}?"
                           r"Gross profit (?:\d+ )?\$ ([\d,]+) .{0,100}?Gross profit per ton (?:\d+ )?\$ (\d+\.\d+)",text)
        require(len(matches)==1,"quarterly aggregates table missing")
        tons,profit,value=[float(x.replace(",","")) for x in matches[0]]
        require(tons>0 and abs(profit/tons-value)<0.04,"per-ton amount disagrees with shipments")
    else:
        raise ValueError("unsupported context request")
    require(math.isfinite(value),"non-finite observation")
    return {**report,"as_of":end,"value":value}


def update_ledger(ticker, row, today, fetch=request):
    """Replace an actual only after verifying the selected current disclosure."""
    from world_model_common import eval_expected
    if KEYS.get(ticker)!=row.get("kpi_id"):
        return False
    before=dict(row)
    try:
        receipt=measure(ticker,today,fetch=fetch)
        previous=row.get("actual") or {}
        if receipt["as_of"]<str(previous.get("as_of") or ""):
            # These initial values used the write date of the valuation or
            # the filing date. Accept the true fiscal end only for the same
            # evidence and amount, including the original rounding precision.
            migrations={
                "ICE":("2026-07-20","2025-12-31","valuation:",2),
                "TPL":("2026-02-18","2025-12-31","manual:fy2025_fcf",1),
                "MSB":("2026-07-21","2026-01-31","valuation:",2),
            }
            require(ticker in migrations and not row.get("filing"),"period regression")
            old,target,prefix,decimals=migrations[ticker]
            require(previous["as_of"]==old and receipt["as_of"]==target and
                    str(row.get("source") or "").startswith(prefix) and
                    round(receipt["value"],decimals)==previous.get("value"),"fiscal basis mismatch")
    except (OSError,TypeError,KeyError,ValueError,IndexError,OverflowError) as exc:
        print(f"{ticker} filing check unavailable ({type(exc).__name__})")
        row["status"]="stale"
    else:
        row.update(actual={"value":receipt["value"],"as_of":receipt["as_of"]},
                   source=receipt["url"],evidence_tier="filing",last_checked=today.isoformat(),
                   status=eval_expected(row.get("expected"),receipt["value"]),
                   filing={k:v for k,v in receipt.items() if k not in {"value","as_of"}})
    return row!=before


def apply_fico(gates, annual):
    """Update the annual segment checks independently of the quarterly narrative."""
    from world_model_common import eval_expected
    for gate in gates:
        key=gate["kpi_id"]
        if key not in {"software_growth_pct","scores_operating_margin_pct"}:
            continue
        value=annual[key]
        status=eval_expected(gate["expected"],value)
        gate.update(actual=value,as_of=annual["end"],source=annual["url"],status=status,
                    display=f"{value:g}% in fiscal {annual['end'][:4]}",
                    note=("Year-over-year Software segment revenue growth." if key=="software_growth_pct"
                          else "Scores operating income divided by Scores segment revenue."),
                    filing={k:annual[k] for k in ("accession","filed","form","text_sha256")})
