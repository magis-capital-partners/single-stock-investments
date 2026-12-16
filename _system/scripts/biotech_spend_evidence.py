"""Evidence for the current biotech spend factor. Never used for historical fills."""
from __future__ import annotations

import json
import math
import re
import sys
import time
import urllib.error
import urllib.request
from collections import Counter
from datetime import date, datetime, timedelta, timezone

from market_sessions import NEW_YORK, completed_session, session_close
from ownership_common import OWNERSHIP_DIR, SIGNALS_PATH, load_json, save_json
from sec_client import SecClient

PATH = OWNERSHIP_DIR / "biotech_spend_inputs.json"
TICKERS = "https://www.sec.gov/files/company_tickers.json"
FACTS = "https://data.sec.gov/api/xbrl/companyfacts/CIK{}.json"
CHART = "https://query1.finance.yahoo.com/v8/finance/chart/{}?interval=1d&range=6mo&events=splits"
REVENUES = ("Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax",
            "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueNet")
CASH = "NetCashProvidedByUsedInOperatingActivities"
SHARES = "EntityCommonStockSharesOutstanding"
FORMS = {"10-K", "10-Q", "10-K/A", "10-Q/A"}
SCHEMA = "biotech_spend_evidence.v1"


def finite(v):
    return type(v) in (float, int) and math.isfinite(v)


def stamp(s):
    try:
        return date.fromisoformat(s)
    except (TypeError, ValueError):
        return None


def records(doc, tag, cutoff):
    namespace, unit = ("dei", "shares") if tag == SHARES else ("us-gaap", "USD")
    rows = doc.get("facts", {}).get(namespace, {}).get(tag, {}).get("units", {}).get(unit, [])
    for r in rows:
        end, filed = stamp(r.get("end")), stamp(r.get("filed"))
        if (r.get("form") in FORMS and end and filed and end <= filed <= cutoff
                and re.fullmatch(r"\d{10}-\d{2}-\d{6}", r.get("accn") or "") and finite(r.get("val"))):
            yield r


def _periods(doc, cutoff):
    # Same accession, start, end, form and currency. YTD and Q3 often have
    # the same period end. Joining on the end alone overstates annual spend.
    matched = {}
    newest = None
    for tag in (*REVENUES, CASH):
        for r in records(doc, tag, cutoff):
            start, end = stamp(r.get("start")), stamp(r["end"])
            if not start or end <= start:
                continue
            days = (end - start).days + 1
            annual = r["form"].startswith("10-K")
            if not (350 <= days <= 380 if annual else 76 <= days <= 290):
                continue
            key = (start, end, r["filed"], r["accn"], annual)
            matched.setdefault(key, {}).setdefault(tag, set()).add(r["val"])
            if tag == CASH:
                newest = max(newest or end, end)
    out = {}
    for (start, end, filed, accession, annual), tags in sorted(matched.items()):
        revenue = next((t for t in REVENUES if t in tags), None)
        if not revenue or len(tags[revenue]) != 1 or len(tags.get(CASH, ())) != 1:
            continue
        rev, cfo = next(iter(tags[revenue])), next(iter(tags[CASH]))
        if rev < 0:
            continue
        out[start, end] = dict(start=str(start), end=str(end), annual=annual, accession=accession,
                               filed=filed, revenue_tag=revenue, revenue=rev, cfo=cfo)
    return out, newest


def basis(doc, cutoff):
    periods, latest = _periods(doc, cutoff)
    if not latest or (cutoff - latest).days > 180:
        return None
    # Work backwards from the current fiscal year. Require a complete fiscal
    # year and, for an interim period, the comparable prior YTD as well.
    years = sorted((k for k, v in periods.items() if v["annual"]), key=lambda k: k[1], reverse=True)
    if not years:
        return None
    first, last = years[0]
    sequence = [periods[first, last]]
    prior = current = None
    if latest != last:
        start = last + timedelta(days=1)
        current = periods.get((start, latest))
        if not current or current["annual"]:
            return None
        matches = [v for (a, b), v in periods.items() if a == first and not v["annual"]
                   and abs((b - a).days - (latest - start).days) <= 7 and b < last]
        if len(matches) != 1:
            return None
        prior = matches[0]
        sequence.append(current)
    for a, b in years[1:]:
        if b + timedelta(days=1) == first:
            sequence.insert(0, periods[a, b])
            first = a
    def trailing(field):
        return periods[years[0]][field] + (current[field] - prior[field] if current else 0)
    rev, cfo = trailing("revenue"), trailing("cfo")
    cumulative = sum(x["revenue"] - x["cfo"] for x in sequence)
    if rev < 0 or cumulative <= 0:
        return None
    return dict(observed_at=str(latest), revenue_ttm=rev, cfo_ttm=cfo, spend_ttm=rev-cfo,
                cumulative_spend=cumulative, periods=sequence, prior_ytd=prior, currency="USD")


def equity(doc, ticker, chart, session):
    meta = chart.get("meta") or {}
    if (meta.get("symbol") != ticker or meta.get("currency") != "USD"
            or meta.get("instrumentType") != "EQUITY" or meta.get("exchangeTimezoneName") != "America/New_York"
            or not finite(meta.get("regularMarketTime")) or not finite(meta.get("regularMarketPrice"))
            or meta["regularMarketPrice"] <= 0):
        return None
    quote = datetime.fromtimestamp(meta["regularMarketTime"], NEW_YORK)
    if not 0 <= (quote - session_close(session)).total_seconds() <= 900:
        return None
    candidates = [r for r in records(doc, SHARES, session) if not r.get("start")]
    if not candidates:
        return None
    row = max(candidates, key=lambda r: (r["end"], r["filed"]))
    if ((session - stamp(row["end"])).days > 135 or row["val"] <= 0
            or len({r["val"] for r in candidates if r["end"] == row["end"]}) != 1):
        return None
    # Shares reported before a split cannot be multiplied by today's close.
    dates = chart.get("timestamp") or []
    if not dates or datetime.fromtimestamp(dates[0], NEW_YORK).date() > stamp(row["end"]):
        return None
    for split in ((chart.get("events") or {}).get("splits") or {}).values():
        if not finite(split.get("date")) or datetime.fromtimestamp(split["date"], NEW_YORK).date() > stamp(row["end"]):
            return None
    price = meta["regularMarketPrice"]
    return dict(price=price, price_at=quote.isoformat(), shares=row["val"], shares_as_of=row["end"],
                shares_filed=row["filed"], shares_accession=row["accn"], market_cap=price*row["val"],
                price_source=CHART.format(ticker))


def issues(ticker_map):
    rows = list(ticker_map.values())
    by_cik = Counter(int(r["cik_str"]) for r in rows)
    by_symbol = Counter(r["ticker"] for r in rows)
    return {r["ticker"]: str(r["cik_str"]).zfill(10) for r in rows
            if by_symbol[r["ticker"]] == by_cik[int(r["cik_str"])] == 1}


# Exact 13F issuer labels truncated by the source. Require the reviewed CIK
# and the complete issuer name from the filing and quote provider. Do not
# resolve reused tickers by prefix or fuzzy matching.
ISSUER_LABELS = {
    "ACHC": ("0001520697", "ACADIA HEALTHCARE COMPANY IN", "Acadia Healthcare Company, Inc."),
    "ADPT": ("0001478320", "ADAPTIVE BIOTECHNOLOGIES COR", "Adaptive Biotechnologies Corp"),
    "ALXO": ("0001810182", "ALX ONCOLOGY HLDGS INC", "ALX Oncology Holdings Inc."),
    "AVAH": ("0001832332", "AVEANNA HEALTHCARE HLDGS INC", "Aveanna Healthcare Holdings, Inc."),
    "BBOT": ("0001869105", "BRIDGEBIO ONCOLOGY THERAPEUT", "BridgeBio Oncology Therapeutics, Inc."),
    "CRBP": ("0001595097", "CORBUS PHARMACEUTICALS HLDGS", "Corbus Pharmaceuticals Holdings, Inc."),
    "FDMT": ("0001650648", "4D MOLECULAR THERAPEUTICS IN", "4D Molecular Therapeutics, Inc."),
    "LLY": ("0000059478", "Lilly (Eli)", "Eli Lilly and Company"),
    "MIST": ("0001408443", "MILESTONE PHARMACEUTICALS IN", "Milestone Pharmaceuticals Inc."),
    "OBIO": ("0001814114", "ORCHESTRA BIOMED HLDGS INC", "Orchestra BioMed Holdings, Inc."),
    "ORGO": ("0001661181", "ORGANOGENESIS HLDGS INC", "Organogenesis Holdings Inc."),
    "PRAX": ("0001689548", "PRAXIS PRECISION MEDICINES I", "Praxis Precision Medicines, Inc."),
    "PVLA": ("0001583648", "PALVELLA THERAPEUTICS INC NE", "Palvella Therapeutics, Inc."),
    "RARE": ("0001515673", "ULTRAGENYX PHARMACEUTICAL IN", "Ultragenyx Pharmaceutical Inc."),
}


def issuer_label(ticker, cik, company):
    reviewed = ISSUER_LABELS.get(ticker)
    return reviewed[2] if reviewed and reviewed[:2] == (cik, company) else company


def name_key(name):
    cleaned = re.sub(r"\s*/\s*[A-Z]{2,3}/?$", "", (name or "").strip().upper())
    cleaned = re.sub(r"&", " AND ", cleaned)
    return re.sub(r"[^A-Z0-9]", "", re.sub(
        r"\b(?:THE|INCORPORATED|INC|CORP(?:ORATION)?|LTD|LIMITED|PLC|CO|COMPANY|NV|SA)\b", "", cleaned))


def evidence(ticker, signal, cik, facts, chart, session):
    if (str(facts.get("cik")).zfill(10) != cik or not re.fullmatch("[A-Z]{1,5}", ticker)
            or not signal.get("company") or signal["company"].upper() == ticker):
        return None
    names = {name_key(x) for x in (signal.get("company"), signal.get("issuer"))} - {""}
    names.add(name_key(issuer_label(ticker, cik, signal["company"])))
    if name_key(facts.get("entityName")) not in names:
        return None
    flow = basis(facts, session)
    cap = equity(facts, ticker, chart, session)
    if not flow or not cap or name_key(chart["meta"].get("longName")) not in names:
        return None
    return dict(**flow, **cap, ticker=ticker, company=signal["company"], cik=cik, session=str(session),
                source_ref=FACTS.format(cik), schema=SCHEMA)


def verified_inputs(row, ticker, company, as_of):
    """Recheck cached dates and arithmetic at the point of use."""
    if (not row or row.get("schema") != SCHEMA or row.get("ticker") != ticker
            or row.get("company") != company or row.get("currency") != "USD"
            or not re.fullmatch(r"\d{10}", row.get("cik") or "")
            or row.get("source_ref") != FACTS.format(row["cik"])
            or row.get("price_source") != CHART.format(ticker)):
        return False
    session = stamp(row.get("session"))
    observed = stamp(row.get("observed_at"))
    if not session or not observed or not observed <= session <= as_of or (as_of-observed).days > 180:
        return False
    # A short outage may carry forward a verified close with its actual date.
    from market_sessions import sessions_behind
    if sessions_behind(str(session), str(as_of)) not in (0, 1, 2):
        return False
    try:
        market = datetime.fromisoformat(row["price_at"])
        if (not 0 <= (market - session_close(session)).total_seconds() <= 900
                or not stamp(row["shares_as_of"]) <= stamp(row["shares_filed"]) <= session
                or (session - stamp(row["shares_as_of"])).days > 135
                or not all(finite(row[k]) and row[k] > 0 for k in ("price", "shares", "market_cap", "cumulative_spend"))
                or row["market_cap"] != row["price"] * row["shares"]):
            return False
        periods = row["periods"]
        if not periods or not periods[0]["annual"] or periods[-1]["end"] != row["observed_at"]:
            return False
        dates = [*periods, *([row["prior_ytd"]] if row["prior_ytd"] else [])]
        for p in dates:
            days = (stamp(p["end"]) - stamp(p["start"])).days + 1
            if (not (350 <= days <= 380 if p["annual"] else 76 <= days <= 290)
                    or not stamp(p["end"]) <= stamp(p["filed"]) <= session
                    or not re.fullmatch(r"\d{10}-\d{2}-\d{6}", p["accession"])
                    or p["revenue_tag"] not in REVENUES or not finite(p["revenue"]) or not finite(p["cfo"])):
                return False
        if any(not a["annual"] or stamp(a["end"]) + timedelta(days=1) != stamp(b["start"])
               for a, b in zip(periods, periods[1:])):
            return False
        prior = row["prior_ytd"]
        if periods[-1]["annual"] != (prior is None):
            return False
        if prior and (prior["annual"] or prior["start"] != periods[-2]["start"]
                      or abs((stamp(prior["end"]) - stamp(prior["start"])).days
                             - (observed - stamp(periods[-1]["start"])).days) > 7):
            return False
        return (sum(p["revenue"] - p["cfo"] for p in periods) == row["cumulative_spend"]
                and all(row[key + "_ttm"] == periods[-1][key] + (periods[-2][key] - prior[key] if prior else 0)
                        for key in ("revenue", "cfo")))
    except (KeyError, IndexError, TypeError, ValueError, OverflowError):
        return False


def quote(ticker):
    request = urllib.request.Request(CHART.format(ticker), headers={
        "User-Agent": "Magis research dashboard data freshness / python requests", "Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.load(response)["chart"]["result"][0]


def refresh(signals, session, previous, *, seconds=480, fetch=None, get_chart=quote):
    fetch = fetch or SecClient(min_interval=0.45, max_attempts=2).get_json
    deadline = time.monotonic() + seconds
    rows, counts = {}, Counter()
    try:
        ids = issues(fetch(TICKERS, timeout=18))
    except (OSError, TypeError, KeyError, ValueError, AttributeError):
        print("::warning::Issuer directory unavailable. Retaining previous evidence.", file=sys.stderr)
        return previous
    # Start each refresh at the least recent checked ticker. Bound both origins.
    order = sorted(signals.items(), key=lambda item: (
        previous.get("by_ticker", {}).get(item[0], {}).get("session", ""), item[0]))
    invalid = set()
    for ticker, signal in order:
        if not signal.get("in_biotech_quant_universe") or ticker not in ids:
            continue
        prior = previous.get("by_ticker", {}).get(ticker) or {}
        cik = ids[ticker]
        if (prior.get("cik") == cik and verified_inputs(prior, ticker, signal.get("company"), session)):
            rows[ticker] = prior
        if (prior.get("session") == str(session) and prior.get("cik") == cik
                and ticker in rows):
            rows[ticker] = prior
            counts["same_session"] += 1
            continue
        if time.monotonic() >= deadline:
            counts["deadline"] += 1
            break
        try:
            facts = fetch(FACTS.format(cik), timeout=12)
            if not basis(facts, session):
                rows.pop(ticker, None)
                invalid.add(ticker)
                counts["periods_unavailable"] += 1
                continue
            row = evidence(ticker, signal, cik, facts, get_chart(ticker), session)
        except urllib.error.HTTPError as e:
            counts["http_" + str(e.code)] += 1
            if e.code in (401, 403, 429):
                break
            continue
        except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError, OverflowError):
            counts["invalid_response"] += 1
            continue
        if row and verified_inputs(row, ticker, signal.get("company"), session):
            rows[ticker] = row
            counts["verified"] += 1
        else:
            invalid.add(ticker)
            rows.pop(ticker, None)
            counts["capitalization_or_identity"] += 1
    print("Biotech filings and prices", dict(counts))
    for ticker, old in previous.get("by_ticker", {}).items():
        if (ticker in signals and ticker not in invalid and ticker not in rows and old.get("cik") == ids.get(ticker)
                and verified_inputs(old, ticker, signals[ticker].get("company"), session)):
            rows[ticker] = old
    if rows == previous.get("by_ticker"):
        return previous
    return {"schema": SCHEMA, "session": str(session), "by_ticker": rows, "checks": dict(counts)}


if __name__ == "__main__":
    signals = load_json(SIGNALS_PATH, {}).get("by_ticker", {})
    day = date.fromisoformat(completed_session(datetime.now(timezone.utc)))
    prior = load_json(PATH, {})
    result = refresh(signals, day, prior)
    if result != prior and result.get("by_ticker"):
        save_json(PATH, result)
