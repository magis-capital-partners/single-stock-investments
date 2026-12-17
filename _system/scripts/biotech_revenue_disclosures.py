"""Verify explicit issuer statements for an omitted sales line in SEC facts.

The switch from a missing field to a reported zero needs the signed filing
itself AND independently matching operating losses and expenses. Never infer
zero from a missing tag or from the absence of *product* sales.
"""
from __future__ import annotations

import hashlib
import html
import re
import time
import urllib.error

TAG = "issuer_explicit_no_revenue"
SENTENCE = re.compile(
    r"\b(?:[Ww]e|[Tt]he [Cc]ompany) (?:have|has) (?:not(?: yet)?|never) "
    r"(?:generated|recognized|recorded) (?:any )?revenues?"
    r"(?:[.;]| to date[.,;]| since (?:our )?inception(?:[.,;]| and (?:do |does |we |the Company ))"
    r"| from (?:any sources?|product sales or (?:any )?other sources)[.,;]"
    r"| from product sales or (?:any )?other sources and (?:has |have |is |we )"
    r"|,? and (?:[Ww]e |[Tt]he [Cc]ompany |have |has |expect|do |does |incur))"
)
SUB = "https://data.sec.gov/submissions/CIK{}.json"
PREFIX = "https://www.sec.gov/Archives/edgar/data/{}/{}/"


def validate(proof, cik, accession):
    if not isinstance(proof, dict) or not re.fullmatch(r"\d{10}", cik or ""):
        return False
    prefix = PREFIX.format(int(cik), accession.replace("-", ""))
    return bool(proof.get("cik") == cik and proof.get("accession") == accession
                and re.fullmatch(re.escape(prefix)+r"[\w.-]+\.html?", proof.get("url") or "")
                and re.fullmatch("[0-9a-f]{64}", proof.get("sha256") or "")
                and SENTENCE.fullmatch(proof.get("statement") or ""))


def extract(raw, cik, accession, url):
    if not raw or len(raw) > 25_000_000:
        return None
    body = raw.decode("utf-8")
    # SEC inline XBRL filing identity and visible issuer text are both required.
    if not re.search(r"""(?is)<ix:nonnumeric\b[^>]*\bname=["']dei:EntityCentralIndexKey["'][^>]*>\s*0*"""
                     + str(int(cik)) + r"\s*</ix:nonnumeric>", body):
        return None
    clean = re.sub(r"(?is)<(script|style|ix:header|ix:hidden|head)\b[^>]*>.*?</\1>|<!--.*?-->", " ", body)
    text = " ".join(html.unescape(re.sub("<[^>]*>", " ", clean)).split())
    match = SENTENCE.search(text)
    return {"cik": cik, "accession": accession, "url": url,
            "sha256": hashlib.sha256(raw).hexdigest(),
            "statement": match.group() if match else None}


class Statements:
    """Keep verified receipts for immutable accessions. Cap work on a new release."""
    def __init__(self, client, previous, deadline, limit=36):
        self.client = client
        self.saved = dict(previous)
        self.deadline = deadline
        self.remaining = limit
        self.recent = {}

    def document(self, cik, accession, form, filed):
        if self.client is None or self.remaining <= 0 or time.monotonic() >= self.deadline:
            return None
        self.remaining -= 1
        try:
            if cik not in self.recent:
                sub = self.client.get_json(SUB.format(cik), timeout=10)
                if str(sub["cik"]).zfill(10) != cik:
                    return None
                rows = sub["filings"]["recent"]
                self.recent[cik] = {a: (p, f, d) for a, p, f, d in zip(
                    *(rows[k] for k in ("accessionNumber", "primaryDocument", "form", "filingDate")), strict=True)}
            path, kind, day = self.recent[cik][accession]
            if not re.fullmatch(r"[\w.-]+\.html?", path) or kind != form or filed != day:
                return None
            url = PREFIX.format(int(cik), accession.replace("-", ""))+path
            return url, self.client.get_bytes(url, timeout=12)
        except urllib.error.HTTPError as err:
            if err.code in (401, 403, 429) or err.code >= 500:
                self.remaining = 0
                raise
            return None
        except (ValueError, KeyError, TypeError, OSError, AttributeError):
            return None

    def proof(self, cik, accession, form, filed):
        key = cik + "/" + accession
        receipt = self.saved.get(key)
        if receipt is None or (not receipt.get("statement") and receipt.get("reader") != 2):
            document = self.document(cik, accession, form, filed)
            if not document:
                return None
            url, raw = document
            try:
                receipt = extract(raw, cik, accession, url)
            except (ValueError, TypeError):
                return None
            if receipt:
                if not receipt.get("statement"):
                    receipt["reader"] = 2
                self.saved[key] = receipt
        return receipt if validate(receipt, cik, accession) else None
