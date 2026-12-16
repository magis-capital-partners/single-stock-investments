"""Observe current Fannie Mae pricing and manual underwriting publications."""
from __future__ import annotations

from datetime import date, datetime
import hashlib
from html import unescape
import re
import urllib.request

GRID = "https://singlefamily.fanniemae.com/media/9391/display"
MANUAL = "https://singlefamily.fanniemae.com/originating-underwriting/credit-score-models"


def read(url):
    request = urllib.request.Request(url, headers={"User-Agent": "Magis research dashboard data freshness"})
    with urllib.request.urlopen(request, timeout=15) as response:
        raw = response.read(5_000_001)
        if response.geturl() != url or len(raw) > 5_000_000:
            raise ValueError("Unexpected Fannie Mae publication")
        return raw


def extract_pages(raw):
    import fitz
    if not raw.startswith(b"%PDF-"):
        raise ValueError("Unavailable price grid")
    with fitz.open(stream=raw, filetype="pdf") as doc:
        if not 4 <= len(doc) <= 30:
            raise ValueError("Unexpected pricing document length")
        return [doc[i].get_text() for i in range(4)]


def grid_date(pages):
    first, *tables = [" ".join(text.replace("®", "").split()) for text in pages]
    if ("Loan-Level Price Adjustment Matrix" not in first or "Fannie Mae" not in first
            or "supersedes any earlier dated version" not in first):
        raise ValueError("Unrecognized matrix")
    issued, = re.findall(r"\b\d{2}\.\d{2}\.20\d{2}\b", first[:220])
    labels = ["Purchase Money Loans", "Limited Cash-out Refinances", "Cash-out Refinance Loans"]
    heading = "LLPA by Credit Score/LTV Ratio Classic FICO or VantageScore 4.0 LTV Range"
    for label, table in zip(labels, tables, strict=True):
        if (issued not in table[:220] or label not in table[:250] or heading not in table[:350]
                or "780" not in table or len(re.findall(r"\d+\.\d+%", table)) < 20):
            raise ValueError("Unconfirmed price grid")
    return datetime.strptime(issued, "%m.%d.%Y").date()


def manual_date(raw):
    s = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", raw.decode("utf-8"))
    text = " ".join(unescape(re.sub("<[^>]+>", " ", s)).replace("®", "").split())
    if "Vantage Score 4.0 and Classic FICO are now both eligible for manually underwritten loans." not in text:
        raise ValueError("Manual eligibility changed")
    issued, = re.findall(r"([A-Z][a-z]{2})\. (\d{1,2}), (20\d\d) Fannie Mae-approved lenders can now deliver "
                         r"manually underwritten loans using VantageScore 4\.0 or Classic FICO\.", text)
    return datetime.strptime(" ".join(issued), "%b %d %Y").date()


def refresh(today: date, previous=None, fetch=read, pages=extract_pages):
    result = {}
    for key, url in (("single_llpa_grid", GRID), ("manual_underwrite", MANUAL)):
        old = (previous or {}).get(key) or {}
        try:
            raw = fetch(url)
            published = grid_date(pages(raw)) if url == GRID else manual_date(raw)
            if published > today or published.isoformat() < (old.get("as_of") or "2026-09-28"):
                raise ValueError("Policy date outside evaluation window")
            result[key] = {"as_of": published.isoformat(), "source": url, "checked_at": today.isoformat(),
                           "sha256": hashlib.sha256(raw).hexdigest(), "verified": True}
        except (OSError, ImportError, ValueError, TypeError, RuntimeError, IndexError, OverflowError) as exc:
            print(f"FICO {key} check unavailable ({type(exc).__name__})")
            if old.get("source") == url and old.get("sha256"):
                result[key] = {**old, "verified": False}
    return result


def apply_grid(gates, proof):
    from world_model_common import eval_expected
    for gate in gates:
        if gate["kpi_id"] != "mortgage_exclusivity":
            continue
        gate.update(actual=1, as_of=proof["as_of"], source=proof["source"], policy=proof,
                    label="Shared mortgage price grid",
                    display="One grid. Classic FICO and VantageScore 4.0 are both listed.",
                    note="A value of 1 means the two scores share the grid for purchases and refinances.",
                    status=eval_expected(gate["expected"], 1) if proof["verified"] else "stale")


def policy_row(row, proof):
    display, note = (("Classic FICO and VantageScore 4.0 share the price grid.",
                      "Fannie Mae lists both scores on its purchase and refinance pricing tables.")
                     if row["id"] == "single_llpa_grid" else
                     ("Both scores are eligible at Fannie Mae.",
                      "Fannie Mae permits either Classic FICO or VantageScore 4.0 on manually underwritten loans."))
    return {**row, "as_of": proof["as_of"], "source": proof["source"], "display": display, "note": note}
