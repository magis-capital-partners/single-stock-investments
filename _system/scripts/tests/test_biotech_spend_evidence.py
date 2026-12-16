"""Regression coverage for as-reported company facts and price identity."""
import copy
from datetime import date, timedelta
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import biotech_spend_evidence as bio

SESSION = date(2026, 12, 15)
NAME = "Alpha Therapeutics Inc"
SIGNAL = {"company": NAME, "in_biotech_quant_universe": True}
CIK = "0000000123"


def inputs():
    flows, sales = [], []
    for key, start, end, filed, form, cfo, rev in [
        (1, "2025-01-01", "2025-12-31", "2026-02-17", "10-K", -10, 50),
        (2, "2025-01-01", "2025-09-30", "2026-11-04", "10-Q", -7, 35),
        (2, "2026-01-01", "2026-09-30", "2026-11-04", "10-Q", -8, 45),
    ]:
        row = dict(start=start, end=end, filed=filed, accn=f"{CIK}-26-{key:06d}", form=form)
        flows.append(dict(row, val=cfo))
        sales.append(dict(row, val=rev))
    shares = dict(end="2026-10-25", filed="2026-11-04", accn=flows[-1]["accn"], form="10-Q", val=100)
    facts = dict(cik=123, entityName=NAME.upper(), facts={
        "us-gaap": {bio.CASH: {"units": {"USD": flows}}, "Revenues": {"units": {"USD": sales}}},
        "dei": {bio.SHARES: {"units": {"shares": [shares]}}}})
    chart = dict(meta=dict(longName=NAME, currency="USD", exchangeTimezoneName="America/New_York",
                           instrumentType="EQUITY", symbol="ABC", regularMarketPrice=5,
                           regularMarketTime=bio.session_close(SESSION).timestamp()),
                 timestamp=[bio.session_close(SESSION - timedelta(days=120)).timestamp()])
    return facts, chart


def receipt():
    return bio.evidence("ABC", SIGNAL, CIK, *inputs(), SESSION)


def test_secondary_rights_units_and_warrants_are_not_counted_as_equity():
    def directory(*symbols):
        return {str(n): {"cik_str": 1628171, "ticker": name} for n, name in enumerate(symbols)}

    usable = directory("RVMD", "RVMDW")
    assert bio.common_issues(usable) == {"RVMD": "0001628171"}
    assert not bio.common_issues(directory("RVMD", "RVMDW", "OTHER"))
    assert not bio.common_issues(directory("RVMD", "RVMD", "RVMDW"))
    assert not bio.common_issues(directory("RVMDW"))
    assert not bio.common_issues(directory("RVMD", "OTHER"))
    assert "RVMD" not in bio.common_issues({**usable, "2": {"cik_str": 123, "ticker": "RVMD"}})


def test_short_name_must_be_the_complete_issuer_name_and_cannot_override_long_name():
    facts, chart = inputs()
    del chart["meta"]["longName"]
    chart["meta"]["shortName"] = facts["entityName"]
    assert bio.evidence("ABC", SIGNAL, CIK, facts, chart, SESSION)
    chart["meta"]["shortName"] = "Alpha"
    assert not bio.evidence("ABC", SIGNAL, CIK, facts, chart, SESSION)
    chart["meta"].update(shortName=facts["entityName"], longName="Another company")
    assert not bio.evidence("ABC", SIGNAL, CIK, facts, chart, SESSION)


def test_all_sources_is_distinct_from_product_sales():
    from biotech_revenue_disclosures import SENTENCE
    assert SENTENCE.search("The Company has not generated any revenues from any sources.")
    assert SENTENCE.search("We have not generated revenue since our inception and do not expect to.")
    assert SENTENCE.search("The Company has not generated revenue from product sales or other sources and has losses.")
    assert not SENTENCE.search("We have not generated revenue from product sales.")
    assert not SENTENCE.search("We have not generated revenue from any sources outside the US.")
    assert not SENTENCE.search("We have not generated revenue from product sales or services.")


def test_contiguous_periods_and_comparable_ytd():
    row = receipt()
    assert (row["revenue_ttm"], row["cfo_ttm"], row["spend_ttm"]) == (60, -11, 71)
    assert row["cumulative_spend"] == 113
    assert row["market_cap"] == 500
    assert bio.verified_inputs(row, "ABC", NAME, SESSION)
    assert not bio.verified_inputs(row, "ABC", NAME, date(2026, 12, 18))
    assert not bio.verified_inputs(row, "ABC", NAME, SESSION - timedelta(days=1))
    assert not bio.verified_inputs(row, "ABC", "Different", SESSION)
    row["market_cap"] += 1
    assert not bio.verified_inputs(row, "ABC", NAME, SESSION)


@pytest.mark.parametrize("field,bad", [
    ("start", "2026-07-01"), ("accn", "0000000123-26-000003"), ("form", "8-K"),
    ("filed", "2026-12-17"), ("val", None), ("val", float("nan"))])
def test_rejects_misaligned_or_unavailable_facts(field, bad):
    d, _ = inputs()
    d["facts"]["us-gaap"]["Revenues"]["units"]["USD"][-1][field] = bad
    assert bio.basis(d, SESSION) is None


def test_never_impute_missing_sales_or_combine_currencies():
    d, _ = inputs()
    rev = d["facts"]["us-gaap"]["Revenues"]["units"]
    rev["USD"][-1]["val"] = 0
    assert bio.basis(d, SESSION)["revenue_ttm"] == 15
    rev["EUR"] = rev.pop("USD")
    assert bio.basis(d, SESSION) is None


def test_no_implicit_split_or_class_aggregation():
    d, chart = inputs()
    chart["events"] = {"splits": {"s": {"date": chart["meta"]["regularMarketTime"]}}}
    assert bio.equity(d, "ABC", chart, SESSION) is None
    del chart["events"]
    rows = d["facts"]["dei"][bio.SHARES]["units"]["shares"]
    rows.append(dict(rows[0], val=1))
    assert bio.equity(d, "ABC", chart, SESSION) is None
    assert not bio.issues({"0": {"ticker": "ABC", "cik_str": 123}, "1": {"ticker": "ABD", "cik_str": 123}})


@pytest.mark.parametrize("field,bad", [("currency", "CAD"), ("regularMarketPrice", 0),
                                        ("symbol", "ABD"), ("instrumentType", "ETF"),
                                        ("longName", "Other issuer"), ("regularMarketTime", 1000)])
def test_price_and_issuer_must_match(field, bad):
    d, chart = inputs()
    chart["meta"][field] = bad
    assert bio.evidence("ABC", SIGNAL, CIK, d, chart, SESSION) is None


def test_same_session_is_idempotent_and_denial_preserves_original_clocks():
    directory = {"0": {"ticker": "ABC", "cik_str": 123}}
    f, chart = inputs()
    def fetch(url, **kw):
        return directory if url == bio.TICKERS else f
    result = bio.refresh({"ABC": SIGNAL}, SESSION, {}, fetch=fetch, get_chart=lambda _: chart)
    original = copy.deepcopy(result)
    assert result["by_ticker"]["ABC"]["session"] == str(SESSION)
    assert bio.refresh({"ABC": SIGNAL}, SESSION, result, fetch=fetch, get_chart=lambda _: pytest.fail()) == original
    def blocked(url, **kw):
        raise OSError("unavailable")
    assert bio.refresh({"ABC": SIGNAL}, SESSION + timedelta(days=1), result, fetch=blocked) == original


def no_revenue():
    import time
    import biotech_revenue_disclosures as d

    facts, chart = inputs()
    gaap = facts["facts"]["us-gaap"]
    empty = gaap.pop("Revenues")["units"]["USD"]
    for tag, val in (("OperatingExpenses", 20), ("OperatingIncomeLoss", -20)):
        gaap[tag] = {"units": {"USD": [dict(r, val=val) for r in empty]}}
    proofs = {}
    for r in empty:
        acc = r["accn"]
        url = d.PREFIX.format(123, acc.replace("-", "")) + "filing.htm"
        raw = (b'<ix:nonNumeric name="dei:EntityCentralIndexKey">0000000123</ix:nonNumeric>'
               b'<p>To date, we have not generated any revenue.</p>')
        proofs[CIK + "/" + acc] = d.extract(raw, CIK, acc, url)
    return facts, chart, d.Statements(None, proofs, time.monotonic()+20)


def test_explicit_statement_and_exact_operating_bridge():
    facts, chart, proofs = no_revenue()
    assert bio.basis(facts, SESSION) is None
    row = bio.evidence("ABC", SIGNAL, CIK, facts, chart, SESSION, proofs)
    assert row["revenue_ttm"] == 0 and row["spend_ttm"] == row["cumulative_spend"]-7 == 11
    assert bio.verified_inputs(row, "ABC", NAME, SESSION)
    row["periods"][0]["disclosure"]["cik"] = "0000000999"
    assert not bio.verified_inputs(row, "ABC", NAME, SESSION)
    assert not bio.basis(facts, SESSION, proofs)


@pytest.mark.parametrize("defect", ["partial", "mismatch", "other_income", "wrong_uri"])
def test_no_partial_or_contradictory_evidence(defect):
    facts, chart, proofs = no_revenue()
    gaap = facts["facts"]["us-gaap"]
    if defect == "partial":
        proofs.saved.popitem()
    elif defect == "mismatch":
        gaap["OperatingIncomeLoss"]["units"]["USD"][1]["val"] = -19
    elif defect == "other_income":
        gaap["LicenseRevenue"] = copy.deepcopy(gaap["OperatingExpenses"])
    else:
        next(iter(proofs.saved.values()))["url"] = "https://example.invalid/report.htm"
    assert not bio.basis(facts, SESSION, proofs)


@pytest.mark.parametrize("text", ["we have not generated any product revenue.",
                                  "we have not generated any revenue from drug sales.",
                                  "we do not expect to generate any revenue.",
                                  "we have not yet generated significant revenue.",
                                  "<ix:header>we have never generated any revenue.</ix:header>"])
def test_limited_or_hidden_disclosures_do_not_assert_zero(text):
    import biotech_revenue_disclosures as d
    doc = '<ix:nonNumeric name="dei:EntityCentralIndexKey">123</ix:nonNumeric>'+text
    receipt = d.extract(doc.encode(), CIK, "id", "url")
    assert receipt["statement"] is None
    assert d.extract(doc.encode(), "0000000099", "id", "url") is None
