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


@pytest.mark.parametrize("tag", ["ProceedsFromSalesOfBusinessAffiliateAndProductiveAssets",
                                 "GainLossOnSalesOfAssetsAndAssetImpairmentCharges"])
def test_disposals_are_not_operating_sales(tag):
    facts, chart, proofs = no_revenue()
    gaap = facts["facts"]["us-gaap"]
    gaap[tag] = copy.deepcopy(gaap["OperatingExpenses"])
    assert bio.basis(facts, SESSION, proofs)["revenue_ttm"] == 0
    assert bio.basis(facts, SESSION) is None
    gaap["SalesRevenueGoodsNet"] = copy.deepcopy(gaap["OperatingExpenses"])
    assert bio.basis(facts, SESSION, proofs) is None


def morning():
    facts, chart = inputs()
    opening = bio.session_close(SESSION).replace(hour=9, minute=30)
    chart["timestamp"].extend([opening.timestamp(), (opening + timedelta(days=1)).timestamp()])
    chart["meta"].update(dataGranularity="1d", priceHint=2, regularMarketPrice=99,
                         regularMarketTime=(opening + timedelta(days=1, hours=1)).timestamp())
    chart["indicators"] = dict(quote=[dict(close=[4, 5.00999975, 99], volume=[100, 200, 300],
                                          low=[3, 5, 98], high=[9, 6, 100])])
    return facts, chart


def test_delayed_job_uses_only_latest_finished_bar():
    facts, chart = morning()
    row = bio.evidence("ABC", SIGNAL, CIK, facts, chart, SESSION)
    assert row["price"] == 5.01 and row["market_cap"] == 501
    assert row["price_at"] == bio.session_close(SESSION).isoformat()
    assert row["price_bar_at"].startswith("2026-12-15T09:30")
    assert bio.verified_inputs(row, "ABC", NAME, SESSION)
    row["price_bar_at"] = row["next_session_quote_at"]
    assert not bio.verified_inputs(row, "ABC", NAME, SESSION)


@pytest.mark.parametrize("defect", ["duplicate", "missing", "misaligned", "no_trade", "split",
                                     "other_session", "adjusted_only", "weekly", "bad_price"])
def test_reject_ambiguous_or_incomplete_closes(defect):
    facts, chart = morning()
    q = chart["indicators"]["quote"][0]
    if defect == "duplicate":
        chart["timestamp"][0] = chart["timestamp"][1]
    if defect == "missing":
        q["close"][1] = None
    if defect == "misaligned":
        q["close"].pop()
    if defect == "no_trade":
        q["volume"][1] = 0
    if defect == "split":
        chart["events"] = {"splits": {"s": {"date": chart["timestamp"][-1]}}}
    if defect == "other_session":
        chart["meta"]["regularMarketTime"] += 86400
    if defect == "adjusted_only":
        q["adjclose"] = q.pop("close")
    if defect == "weekly":
        chart["meta"]["dataGranularity"] = "1wk"
    if defect == "bad_price":
        q["close"][1] = 7
    assert bio.equity(facts, "ABC", chart, SESSION) is None


def test_timeout_resumes_after_unresolved_symbols_then_wraps(monkeypatch):
    f, chart = inputs()
    signals = {s: SIGNAL for s in ("AAA", "ABC")}
    directory = {"0": {"ticker": "AAA", "cik_str": 122}, "1": {"ticker": "ABC", "cik_str": 123}}
    clock = [0]
    monkeypatch.setattr(bio.time, "monotonic", lambda: clock[0])
    seen = []

    def fetch(url, **kwargs):
        if url == bio.TICKERS:
            return directory
        seen.append(url)
        clock[0] += 10
        return f if url == bio.FACTS.format(CIK) else {}

    old = dict(by_ticker={"ABC": receipt()})
    next_day = SESSION + timedelta(days=1)
    first = bio.refresh(signals, next_day, old, seconds=5, fetch=fetch)
    assert first["resume_from"] == "ABC" and first["by_ticker"] == old["by_ticker"]
    chart["meta"]["regularMarketTime"] = bio.session_close(next_day).timestamp()
    result = bio.refresh(signals, next_day, first, seconds=30, fetch=fetch, get_chart=lambda t: chart)
    assert result["by_ticker"]["ABC"]["session"] == str(next_day) and "resume_from" not in result
    assert seen[1] == bio.FACTS.format(CIK) and seen[0] == seen[2]


def test_reviewed_cover_uses_the_exact_filing_and_keeps_the_split_gate():
    cik = bio.covers.ISSUERS["SNDX"]
    accn = cik + "-26-000002"
    url = bio.disclosures.PREFIX.format(int(cik), accn.replace("-", "")) + "report.htm"
    symbol = '<ix:nonNumeric name="dei:TradingSymbol"><span style="color:black">SNDX</span></ix:nonNumeric>'
    markup = ('<ix:nonNumeric name="dei:EntityCentralIndexKey">' + cik + '</ix:nonNumeric>' + symbol +
              "As of October 29, 2026, there were 90,028,256 shares of the registrant&#8217;s "
              "Common Stock, par value $0.0001 per share, outstanding.")

    class Filing:
        text = markup

        def document(self, identity, key, form, filed):
            assert (identity, key, form, filed) == (cik, accn, "10-Q", "2026-11-04")
            return url, self.text.encode()

    f = Filing()
    company = "Syndax Pharmaceuticals Inc."
    facts, chart = inputs()
    facts["cik"] = int(cik)
    facts["entityName"] = company
    facts["facts"]["dei"] = {}
    for rows in facts["facts"]["us-gaap"].values():
        for item in rows["units"]["USD"]:
            item["accn"] = item["accn"].replace(CIK, cik)
    chart["meta"].update(symbol="SNDX", longName=company)

    def run():
        return bio.evidence("SNDX", {"company": company}, cik, facts, chart, SESSION, f)

    row = run()
    assert row["shares"] == 90028256 and row["share_cover"]["url"] == url
    assert bio.verified_inputs(row, "SNDX", company, SESSION)
    for wrong in [dict(ticker="XYZ"), dict(url=url + "/other"), dict(accession="x"),
                  dict(sha256="wrong"), dict(shares=1), dict(components={"wrong": 90028256})]:
        bad = dict(row, share_cover={**row["share_cover"], **wrong})
        assert not bio.verified_inputs(bad, "SNDX", company, SESSION)
    for changed in [markup.replace("SNDX", "XYZ"), markup.replace(cik, "0000000003"),
                    markup.replace("outstanding.", "issuable."), markup + symbol,
                    markup.replace("October 29", "November 19")]:
        f.text = changed
        assert run() is None
    f.text = markup
    chart["events"] = {"splits": {"x": {"date": chart["meta"]["regularMarketTime"]}}}
    assert run() is None


@pytest.mark.parametrize("ticker", ["HNGE", "HIMS", "TXG", "ANIP", "FDMT"])
def test_cover_counts_are_checked_against_the_reviewed_class_set(ticker):
    cov = bio.covers
    cik = cov.ISSUERS[ticker]
    period = {"accession": cik + "-26-000002", "filed": "2026-11-09",
              "annual": False, "end": "2026-09-30"}
    url = bio.disclosures.PREFIX.format(int(cik), period["accession"].replace("-", "")) + "report.htm"
    if ticker in cov.EXCLUDED:
        components = {cov.COMMON: 4000000, cov.EXCLUDED[ticker]: 25000}
        total = 4000000
    else:
        second = "hims:CommonClassVMember" if ticker == "HIMS" else "us-gaap:CommonClassBMember"
        components = {"us-gaap:CommonClassAMember": 4000000, second: 25000}
        total = 4025000
    receipt = dict(ticker=ticker, cik=cik, form="10-Q", accession=period["accession"], end="2026-11-02",
                   filed=period["filed"], url=url, sha256="a"*64, shares=total, components=components)
    assert cov.valid(receipt, ticker, cik, period)
    assert not cov.valid(dict(receipt, shares=4025000 if total == 4000000 else 4000000), ticker, cik, period)
    assert not cov.valid(dict(receipt, components={**components, "other": 1}), ticker, cik, period)
    assert not cov.valid(receipt, ticker, cik, dict(period, filed="2026-11-18"))
