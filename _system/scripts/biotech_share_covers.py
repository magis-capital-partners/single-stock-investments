"""Read common shares on reviewed SEC covers when company facts lacks a current total."""
from __future__ import annotations

import hashlib
import html
import json
import re
from datetime import date, datetime
from pathlib import Path

from biotech_revenue_disclosures import PREFIX, extract
from buyback_facts import FilingFactsParser, equivalent_cover_shares

ISSUERS = {
    "HIMS": "0001773751", "HNGE": "0001673743", "TXG": "0001770787",
    "SNDX": "0001395937", "ANIP": "0001023024", "FDMT": "0001650648",
}
COMMON = "us-gaap:CommonStockMember"
EXCLUDED = {"FDMT": "fdmt:PreFundedWarrantsMember", "ANIP": "anip:ClassCSpecialStockMember"}
NARRATIVE = {
    "SNDX": r"the registrant's common stock, par value \$0\.0001 per share, outstanding\.",
    "ANIP": r"common stock and ([\d,]+) shares of class C special stock of the registrant outstanding\.",
    "FDMT": (r"4D Molecular Therapeutics, Inc\. ?'s common stock outstanding\. This number does not include "
             r"([\d,]+) shares of common stock issuable upon the exercise of pre-funded warrants outstanding"),
}


def amounts(ticker, text, parser, rows, cik, form, body):
    pairs = [r for r in rows if r["tag"].lower() == "dei:entitycommonstocksharesoutstanding"]
    tags = [f for f in parser.facts if f["name"].lower() == "dei:entitycommonstocksharesoutstanding"]
    if len(pairs) != len(tags):
        return None
    if ticker not in NARRATIVE:
        policy = None
        if ticker == "HIMS":
            if not re.search(r"Class A and Class V common stock\. The rights are identical, including "
                             r"liquidation and dividend rights, except Class V common stock has "
                             r"additional voting rights\.", text, re.I):
                return None
            policy = json.loads(Path(__file__).with_name("buyback_policy.json").read_text(
                encoding="utf-8"))["issuers"][cik]
        cover = equivalent_cover_shares(parser, rows, cik, form, body, policy=policy)
        if not cover or len(pairs) != 2 or sum(r["value"] for r in pairs) != cover["value"]:
            return None
        return cover["end"], {r["scope"]: int(r["value"]) for r in pairs}
    # Require a single date and an explicit statement of outstanding shares on
    # the cover. We do not add issuable warrants or a separate special class.
    sentences = re.findall(r"As of ([A-Z][a-z]+ \d{1,2}, \d{4}), there were "
                           r"(\d{1,3}(?:,\d{3})+) shares of " + NARRATIVE[ticker], text[:5000], re.I)
    if len(sentences) != 1:
        return None
    stamp, quantity, *other = sentences[0]
    day = datetime.strptime(stamp, "%B %d, %Y").date().isoformat()
    common = int(quantity.replace(",", ""))
    if ticker == "SNDX":
        return (day, {COMMON: common}) if not tags else None
    parts = {COMMON: common, EXCLUDED[ticker]: int(other[0].replace(",", ""))}
    if len(pairs) != 2 or {r["scope"]: r["value"] for r in pairs} != parts:
        return None
    for tag, row in zip(tags, pairs):
        ctx = parser.contexts.get(tag.get("contextref"), {})
        if (ctx.get("identifier") != cik or ctx.get("invalid_class_scope") or tag.get("xsi:nil")
                or ctx.get("instant") != day or row["end"] != day or row.get("start")
                or parser.measures.get(row["unit"]) != ["xbrli:shares"]):
            return None
    return day, parts


def valid(receipt, ticker, cik, period):
    if not isinstance(receipt, dict) or ISSUERS.get(ticker) != cik or not cik:
        return False
    try:
        parts = receipt["components"]
        expected = {COMMON}
        if ticker in EXCLUDED:
            expected.add(EXCLUDED[ticker])
        if ticker not in NARRATIVE:
            expected = {"us-gaap:CommonClassAMember", "hims:CommonClassVMember" if ticker == "HIMS"
                        else "us-gaap:CommonClassBMember"}
        prefix = PREFIX.format(int(cik), period["accession"].replace("-", ""))
        return (receipt["ticker"] == ticker and receipt["cik"] == cik
                and receipt["accession"] == period["accession"] and receipt["filed"] == period["filed"]
                and bool(re.fullmatch(r"\d{10}-\d{2}-\d{6}", receipt["accession"]))
                and receipt["form"] == ("10-K" if period["annual"] else "10-Q")
                and period["end"] <= receipt["end"] <= period["filed"]
                and (date.fromisoformat(period["filed"]) - date.fromisoformat(receipt["end"])).days <= 90
                and bool(re.fullmatch(re.escape(prefix) + r"[\w.-]+\.html?", receipt["url"]))
                and bool(re.fullmatch("[0-9a-f]{64}", receipt["sha256"]))
                and isinstance(parts, dict) and set(parts) == expected
                and all(type(n) is int and 0 < n < 2**52 for n in parts.values())
                and receipt["shares"] == (parts[COMMON] if ticker in NARRATIVE else sum(parts.values())))
    except (KeyError, TypeError, ValueError):
        return False


def read(ticker, cik, period, statements, previous=None):
    if ISSUERS.get(ticker) != cik or not cik:
        return None
    if valid(previous, ticker, cik, period):
        return previous
    if not hasattr(statements, "document"):
        return None
    form = "10-K" if period["annual"] else "10-Q"
    accession = period["accession"]
    doc = statements.document(cik, accession, form, period["filed"])
    if not doc:
        return None
    url, raw = doc
    if not extract(raw, cik, accession, url):
        return None
    body = raw.decode("utf-8")
    visible = re.sub(r"(?is)<(script|style|ix:header|ix:hidden|head)\b[^>]*>.*?</\1>|<!--.*?-->", " ", body)
    symbols = re.findall(r"""(?is)<ix:nonnumeric\b[^>]*\bname=["']dei:TradingSymbol["'][^>]*>"""
                         r"(.*?)</ix:nonnumeric>", visible)
    if [re.sub(r"</?span(?:\s+[^>]*)?>", "", s, flags=re.I).strip() for s in symbols] != [ticker]:
        return None
    text = " ".join(html.unescape(re.sub("<[^>]*>", " ", visible)).replace("’", "'").split())
    parser = FilingFactsParser(accession, period["filed"], url)
    parser.feed(body)
    result = amounts(ticker, text, parser, parser.observations(), cik, form, body)
    if not result:
        return None
    end, parts = result
    receipt = dict(ticker=ticker, cik=cik, accession=accession, form=form, filed=period["filed"], end=end,
                   url=url, sha256=hashlib.sha256(raw).hexdigest(), components=parts,
                   shares=parts[COMMON] if ticker in NARRATIVE else sum(parts.values()))
    return receipt if valid(receipt, ticker, cik, period) else None
