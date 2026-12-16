"""Synthetic issuer and settlement fixtures. No network."""
from datetime import date, datetime, timezone, timedelta
from pathlib import Path
import sys
from urllib.error import HTTPError

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import biotech_form4 as f
import build_biotech_insider_scores as ins
import build_biotech_short_interest as si
from ci_rebuild_profile import PROFILES

DAY = date(2026, 12, 16)
CIK = "0000000123"
TICKER = "EXMP"
ACC = "0000111111-26-000123"
ISSUER = "Example Medicines Inc."
UNIVERSE = {TICKER: {"company": ISSUER, "in_biotech_quant_universe": True}}


def report(title="CFO", code="P"):
    return f"""<ownershipDocument><documentType>4</documentType>
    <issuer><issuerCik>123</issuerCik><issuerTradingSymbol>EXMP</issuerTradingSymbol></issuer>
    <reportingOwner><reportingOwnerRelationship><isOfficer>1</isOfficer>
    <officerTitle>{title}</officerTitle></reportingOwnerRelationship></reportingOwner>
    <nonDerivativeTable><nonDerivativeTransaction>
    <transactionDate><value>2026-12-01</value></transactionDate>
    <transactionCoding><transactionCode>{code}</transactionCode></transactionCoding>
    <transactionAmounts><transactionShares><value>400</value></transactionShares>
    <transactionAcquiredDisposedCode><value>A</value></transactionAcquiredDisposedCode></transactionAmounts>
    </nonDerivativeTransaction></nonDerivativeTable><ownerSignature/></ownershipDocument>""".encode()


class Client:
    def __init__(self):
        self.recent = {"form": ["4", "10-Q", "8-K"],
                       "filingDate": ["2026-12-02", "2026-11-01", "2026-03-31"],
                       "accessionNumber": [ACC, "", ""], "primaryDocument": ["xslF345X06/doc.xml", "", ""]}
        self.files = 0
        self.xml = report()

    def get_json(self, url, timeout):
        if url == f.TICKERS:
            return {"0": {"cik_str": 123, "ticker": TICKER}}
        return {"cik": CIK, "name": ISSUER, "tickers": [TICKER], "filings": {"recent": self.recent}}

    def get_bytes(self, url, timeout):
        self.files += 1
        assert url.endswith("/123/000011111126000123/doc.xml")
        if self.xml is None:
            raise HTTPError(url, 403, "", {}, None)
        return self.xml


def test_truncated_issuer_must_match_reviewed_ticker_cik_and_label():
    tag = "ACADIA HEALTHCARE COMPANY IN"
    assert f.issuer_label("ACHC", "0001520697", tag) == "Acadia Healthcare Company, Inc."
    assert f.issuer_label("ACHC", CIK, tag) == tag
    assert f.issuer_label("ACHC", "0001520697", tag[:-1]) == tag[:-1]
    assert f.issuer_label("ACAD", "0001520697", tag) == tag


def test_inventory_reuses_verified_xml_and_handles_amendments():
    client = Client()
    first = f.refresh(UNIVERSE, {}, DAY, client)
    current = f.refresh(UNIVERSE, first, DAY+timedelta(days=1), client)
    row = current["by_ticker"][TICKER]
    assert client.files == 1 and row["observed_at"] == "2026-12-17"
    assert ins.from_filings(row)["insider_score"] == 30
    client.recent["form"][0] = "4/A"
    assert f.refresh(UNIVERSE, current, DAY+timedelta(days=2), client)["by_ticker"][TICKER] == row
    assert not f.usable(row, TICKER, ISSUER, DAY+timedelta(days=9))
    assert not f.usable(row, TICKER, "Another company", DAY+timedelta(days=1))


@pytest.mark.parametrize("bad", [None, b"<html/>", b"<ownershipDocument/>", report(""),
                                 report().replace(b"EXMP", b"OTHER"), report().replace(b"123", b"321"),
                                 report().replace(b"2026-12-01", b"2026-12-08")])
def test_unverifiable_xml_never_zero(bad):
    client = Client()
    client.xml = bad
    assert not f.refresh(UNIVERSE, {}, DAY, client)["by_ticker"]


def test_no_filings_is_zero_only_with_complete_window():
    client = Client()
    client.recent["form"][0] = "8-K"
    row = f.refresh(UNIVERSE, {}, DAY, client)["by_ticker"][TICKER]
    assert row["count"] == 0 and ins.from_filings(row)["insider_score"] == 0
    client.recent["filingDate"][-1] = "2026-10-31"
    assert not f.refresh(UNIVERSE, {}, DAY, client)["by_ticker"]
    client.recent["form"].pop()
    assert not f.refresh(UNIVERSE, {}, DAY, client)["by_ticker"]


@pytest.mark.parametrize("title,code", [("CEO", "P"), ("Director", "A")])
def test_no_ceo_or_grants(title, code):
    client = Client()
    client.xml = report(title, code)
    row = f.refresh(UNIVERSE, {}, DAY, client)["by_ticker"][TICKER]
    assert ins.from_filings(row)["insider_score"] == 0


def quote(shares=12, pct=0.04, name=ISSUER, symbol=TICKER, day=30):
    stamp = int(datetime(2026, 11, day, tzinfo=timezone.utc).timestamp())
    return {"quoteSummary": {"result": [{"price": {"symbol": symbol, "longName": name, "quoteType": "EQUITY"},
            "defaultKeyStatistics": {"sharesShort": {"raw": shares}, "dateShortInterest": {"raw": stamp},
                                     "shortPercentOfFloat": {"raw": pct}}}]}}


@pytest.mark.parametrize("args", [{"shares": 11}, {"name": "Another company"}, {"day": 15},
                                  {"symbol": "OTHER"}, {"pct": None}, {"pct": True}, {"pct": float("nan")}])
def test_float_requires_exact_join(args):
    assert si.published_float(quote(**args), TICKER, ISSUER, {"short_interest_shares": 12}, "2026-11-30") is None


def test_float_same_settlement_only_and_no_replacement_with_proxy():
    hit = {"source": "finra_biweekly", "settlement_ymd": "2026-11-30", "short_interest_shares": 12}
    rows = {TICKER: dict(hit)}
    si.attach_float(rows, UNIVERSE, {}, DAY, online=True, fetch=lambda t: quote())
    assert rows[TICKER]["short_interest_pct"] == 4
    prior = rows
    rows = {TICKER: dict(hit)}
    si.attach_float(rows, UNIVERSE, prior, DAY, online=False)
    assert rows == prior
    rows = {TICKER: dict(hit, settlement_ymd="2026-12-15")}
    si.attach_float(rows, UNIVERSE, prior, DAY, online=False)
    assert rows[TICKER].get("short_interest_pct") is None


def test_only_full_intake_polls_form4():
    cmd = ["_system/scripts/biotech_form4.py"]
    assert PROFILES["full"].index(cmd) < PROFILES["full"].index(["_system/scripts/build_biotech_insider_scores.py"])
    assert cmd not in PROFILES["insights"]
