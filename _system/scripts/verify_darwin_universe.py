"""Confirm current S&P 500 membership against the dated SPY disclosure.

The fund also holds cash and occasional rights. Accept only a complete,
matching set of listed ordinary tickers. Never add a name on announcement.
"""
from __future__ import annotations

from datetime import datetime
import hashlib
import io
import json
from pathlib import Path
import re
import urllib.request
import zipfile

from market_sessions import completed_session, sessions_behind
from marketdata.refresh_sp500_constituents import WIKI_URL, fetch_wikipedia_constituents

OUT_PATH = Path(__file__).resolve().parents[2] / "_system/reference/market-data/index/sp500_constituents.json"
HOLDINGS = "https://www.ssga.com/library-content/products/fund-data/etfs/us/holdings-daily-us-en-spy.xlsx"
SOURCE = "wikipedia_list_of_sp500_companies"
SYMBOL = re.compile(r"[A-Z]{1,6}(?:\.[A-Z])?")
MAX_AGE = 3


def download():
    req = urllib.request.Request(HOLDINGS, headers={"User-Agent": "Magis research dashboard data freshness"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        raw = resp.read(2_000_001)
    if len(raw) > 2_000_000:
        raise ValueError("Oversized holdings disclosure")
    return raw


def worksheet(raw):
    import openpyxl

    with zipfile.ZipFile(io.BytesIO(raw)) as book:
        if sum(m.file_size for m in book.infolist()) > 12_000_000:
            raise ValueError("Oversized workbook")
    book = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    try:
        yield from book.active.iter_rows(max_row=700, max_col=8, values_only=True)
    finally:
        book.close()


def corroborate(rows, sheet, expected):
    rows = list(rows)
    names = {r["ticker"]: r["company"] for r in rows}
    if (not 500 <= len(rows) <= 510 or len(names) != len(rows)
            or any(not SYMBOL.fullmatch(s) or not name for s, name in names.items())):
        raise ValueError("Invalid or duplicate constituent")
    sheet = iter(sheet)
    head = [next(sheet, ()) for _ in range(5)]
    if (not all(len(r) >= 2 for r in head)
            or head[1][:2] != ("Ticker Symbol:", "SPY") or "S&P 500" not in str(head[0][1])
            or head[2][0] != "Holdings:" or head[4][:5] != ("Name", "Ticker", "Identifier", "SEDOL", "Weight")):
        raise ValueError("Unexpected holdings workbook")
    as_of = datetime.strptime(head[2][1], "As of %d-%b-%Y").date().isoformat()
    if as_of != expected:
        raise ValueError(f"Expected holdings from {expected}, received {as_of}")

    holdings = set()
    total = 0
    for company, symbol, identifier, _, weight, _, shares, currency in sheet:
        if not company:
            break
        if symbol == "-" and company == "US DOLLAR":
            continue
        if str(company).startswith("CONTRA ") and re.fullmatch(r"\d[A-Z0-9]+", str(symbol)) and 0 <= weight < 0.1:
            continue
        if (symbol not in names or symbol in holdings or not identifier or currency != "USD"
                or not (0 < weight < 30 and shares > 0)):
            raise ValueError("Ambiguous fund holding or divergent membership")
        total += weight
        holdings.add(symbol)
    if holdings != set(names) or not 98 <= total <= 101:
        raise ValueError("Inconsistent holdings coverage")
    return {"as_of": as_of, "source": SOURCE, "count": len(rows), "tickers": list(names),
            "companies": names, "rows": rows}


def age(doc, expected):
    evidence = doc.get("verification") or {}
    names = doc.get("tickers") or []
    if (doc.get("source") != SOURCE or evidence.get("holdings_url") != HOLDINGS
            or evidence.get("constituents_url") != WIKI_URL or not re.fullmatch("[0-9a-f]{64}", evidence.get("sha256", ""))
            or not 500 <= len(names) <= 510 or doc.get("count") != len(names)
            or names != [r["ticker"] for r in doc["rows"]] or set(names) != set(doc["companies"])
            or len(names) != len(set(names))):
        return None
    return sessions_behind(doc.get("as_of"), expected)


def refresh(path: Path = OUT_PATH, *, fetch=download, members=fetch_wikipedia_constituents,
            parse=worksheet, expected=None):
    expected = expected or completed_session()
    prior = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    lag = age(prior, expected)
    if lag == 0:
        return prior
    if lag == -1:
        raise ValueError("Future constituent disclosure")
    try:
        raw = fetch()
        doc = corroborate(members(), parse(raw), expected)
    except Exception as exc:
        if lag is None or not 0 < lag <= MAX_AGE:
            raise RuntimeError("No recent corroborated S&P membership") from exc
        print(f"::warning::S&P confirmation failed ({type(exc).__name__}). Keeping {prior['as_of']} membership.")
        return prior
    doc["verification"] = {"constituents_url": WIKI_URL, "holdings_url": HOLDINGS,
                           "sha256": hashlib.sha256(raw).hexdigest()}
    temp = path.with_suffix(".json.tmp")
    temp.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    temp.replace(path)
    return doc


if __name__ == "__main__":
    verified = refresh()
    print(f"Confirmed {verified['count']} names through {verified['as_of']}")
