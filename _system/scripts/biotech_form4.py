"""Rolling public Form 4 evidence for Biotech Quant, separate from portfolio CSVs.

A zero requires a complete SEC submissions window and every relevant XML.
On an amendment, a filing gap or a failed source, keep the prior dated
snapshot. Do not advance it based on a partial check.
"""
from __future__ import annotations

import hashlib
import math
import re
import time
import urllib.error
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from xml.etree import ElementTree as ET

from biotech_spend_evidence import TICKERS, issuer_label, issues, name_key, stamp
from ownership_common import OWNERSHIP_DIR, SIGNALS_PATH, load_json, save_json
from sec_client import SecClient

SUB = "https://data.sec.gov/submissions/CIK{}.json"
DOC = "https://www.sec.gov/Archives/edgar/data/{}/{}/{}"
PATH = OWNERSHIP_DIR / "biotech_form4.json"
SCHEMA = "biotech.form4.v1"


def inventory(sub, ticker, company, cik, today):
    if (str(sub.get("cik")).zfill(10) != cik or sub.get("tickers") != [ticker]
            or not name_key(company) or name_key(company) == ticker
            or name_key(sub.get("name")) != name_key(issuer_label(ticker, cik, company))):
        raise ValueError("issuer")
    recent = sub["filings"]["recent"]
    forms = recent["form"]
    dates = [date.fromisoformat(s) for s in recent["filingDate"]]
    start = today - timedelta(days=89)
    if (not dates or min(dates) > start or max(dates) > today
            or not any(f in ("10-Q", "10-K") and 0 <= (today-d).days <= 180
                       for f, d in zip(forms, dates, strict=True))):
        raise ValueError("short or non-domestic history")
    out = {}
    for form, filed, acc, path in zip(forms, dates, recent["accessionNumber"], recent["primaryDocument"], strict=True):
        if filed < start or form not in ("4", "4/A"):
            continue
        if (form != "4" or not re.fullmatch(r"\d{10}-\d{2}-\d{6}", acc)
                or not re.fullmatch(r"(?:xslF345X\d+/)?[A-Za-z0-9_.-]+\.xml", path, re.I)
                or acc in out):
            raise ValueError("unreconciled amendment or unexpected filing")
        url = DOC.format(int(cik), acc.replace("-", ""), path.split("/")[-1])
        out[acc] = {"url": url, "filed": str(filed)}
    if len(out) > 64:
        raise ValueError("too many reports to verify in this batch")
    return out


def parse(raw, ticker, cik, filed):
    if len(raw) > 4_000_000 or b"<!DOCTYPE" in raw.upper():
        raise ValueError("unexpected document")
    doc = ET.fromstring(raw)
    roles = doc.findall("reportingOwner/reportingOwnerRelationship")
    if (doc.tag != "ownershipDocument" or doc.findtext("documentType") != "4"
            or (doc.findtext("issuer/issuerCik") or "").strip().zfill(10) != cik
            or (doc.findtext("issuer/issuerTradingSymbol") or "").strip().upper() != ticker
            or not roles or doc.find("ownerSignature") is None
            or not any(doc.findall(f"{name}Table/{name}{kind}") for name in ("nonDerivative", "derivative")
                       for kind in ("Transaction", "Holding"))):
        raise ValueError("unverified Form 4")
    purchases = []
    for i, tx in enumerate(doc.findall("nonDerivativeTable/nonDerivativeTransaction")):
        code = (tx.findtext("transactionCoding/transactionCode") or "").strip().upper()
        if not re.fullmatch("[A-Z]", code):
            raise ValueError("unverified transaction")
        if code != "P":
            continue
        acquired = tx.findtext("transactionAmounts/transactionAcquiredDisposedCode/value")
        day = stamp(tx.findtext("transactionDate/value"))
        shares = float(tx.findtext("transactionAmounts/transactionShares/value"))
        if (acquired != "A" or day is None or day > stamp(filed) or len(roles) != 1
                or not math.isfinite(shares) or shares <= 0):
            raise ValueError("ambiguous purchase")
        role = roles[0]
        officer = (role.findtext("isOfficer") or "").strip().lower()
        title = (role.findtext("officerTitle") or "").strip()
        if officer not in {"1", "true", "0", "false"} or (officer in {"true", "1"} and not title):
            raise ValueError("ambiguous role")
        purchases.append({"transaction_date": str(day), "title": title, "index": i})
    return {"sha256": hashlib.sha256(raw).hexdigest(), "purchases": purchases}


def usable(row, ticker, company, today):
    day = stamp(row.get("observed_at"))
    if (row.get("schema") != SCHEMA or row.get("ticker") != ticker or row.get("company") != company
            or not day or not 0 <= (today - day).days <= 7 or not re.fullmatch(r"\d{10}", row.get("cik") or "")
            or row.get("source_ref") != SUB.format(row["cik"])
            or row.get("from") != str(day-timedelta(days=89))
            or not isinstance(row.get("reports"), dict) or row.get("count") != len(row["reports"])):
        return False
    for acc, r in row["reports"].items():
        prefix = DOC.format(int(row["cik"]), acc.replace("-", ""), "")
        if (not re.fullmatch(r"\d{10}-\d{2}-\d{6}", acc) or not r.get("url", "").startswith(prefix)
                or not re.fullmatch("[a-f0-9]{64}", r.get("sha256", ""))
                or not stamp(r.get("filed")) or not row["from"] <= r["filed"] <= row["observed_at"]
                or not isinstance(r.get("purchases"), list)):
            return False
        if any(not stamp(tx.get("transaction_date")) or tx["transaction_date"] > r["filed"]
               or not isinstance(tx.get("title"), str) for tx in r["purchases"]):
            return False
    return True


def refresh(signals, previous, today, client, budget=150, max_requests=410):
    prior = previous.get("by_ticker", {})
    deadline = time.monotonic()+budget
    try:
        ids = issues(client.get_json(TICKERS, timeout=12))
    except (OSError, TypeError, ValueError, KeyError, AttributeError):
        print("Issuer map unavailable. Retaining previous Form 4 evidence.")
        return previous
    if not ids:
        return previous
    universe = {t: s["company"] for t, s in signals.items() if s.get("in_biotech_quant_universe")
                and re.fullmatch("[A-Z]{1,5}", t) and t in ids and s.get("company")}
    rows = {t: row for t, row in prior.items()
            if row.get("company") == universe.get(t) and row.get("cik") == ids.get(t)}
    checked = previous.get("attempted", {}).copy()
    counts = Counter()
    for t in sorted(universe, key=lambda k: (checked.get(k, ""), k)):
        if time.monotonic() >= deadline or max_requests <= 0:
            break
        old, company, cik = rows.get(t, {}), universe[t], ids[t]
        if old.get("observed_at") == str(today) and usable(old, t, company, today):
            continue
        url = SUB.format(cik)
        try:
            max_requests -= 1
            sub = client.get_json(url, timeout=10)
            checked[t] = str(today)
            reports = inventory(sub, t, company, cik, today)
            cache = old["reports"] if usable(old, t, company, today) else {}
            if cache and any(k not in reports and v["filed"] >= str(today-timedelta(days=89))
                             for k, v in cache.items()):
                raise ValueError("filing disappeared")
            for acc, meta in reports.items():
                item = cache.get(acc) or {}
                if all(item.get(k) == v for k, v in meta.items()):
                    meta.update(item)
                    continue
                if time.monotonic() >= deadline or max_requests <= 0:
                    raise TimeoutError()
                max_requests -= 1
                raw = client.get_bytes(meta["url"], timeout=10)
                meta.update(parse(raw, t, cik, meta["filed"]))
            row = {"ticker": t, "cik": cik, "schema": SCHEMA, "company": company, "source_ref": url,
                   "observed_at": str(today), "from": str(today-timedelta(days=89)),
                   "reports": reports, "count": len(reports)}
            if usable(row, t, company, today):
                counts["verified"] += 1
                rows[t] = row
        except urllib.error.HTTPError as exc:
            counts["http_" + str(exc.code)] += 1
            if exc.code in (401, 403, 429) or exc.code >= 500:
                break
        except (IndexError, KeyError, ValueError, TypeError, AttributeError, ET.ParseError, OverflowError):
            counts["incomplete"] += 1
        except OSError:
            counts["unavailable"] += 1
            break
    print("Biotech Form 4", dict(counts))
    return {"by_ticker": rows, "attempted": {t: v for t, v in checked.items() if t in universe}}


if __name__ == "__main__":
    result = refresh(load_json(SIGNALS_PATH, {}).get("by_ticker", {}), load_json(PATH, {}),
                     datetime.now(timezone.utc).date(), SecClient(max_attempts=1, min_interval=0.30))
    if result.get("by_ticker"):
        save_json(PATH, result)
