"""Validate the collector's source-bound SEC terms against the current ticket."""

from datetime import date
import math
import re

from .safety import SafetyError, timestamp

SEC_TERMS_BASIS = "sec_verified"
SCHEMA = "rs_sec_split_terms.v1"
SEC_SUBMISSION = re.compile(
    r"https://www\.sec\.gov/Archives/edgar/data/(\d{1,10})/(\d{18})/(\d{10}-\d{2}-\d{6})\.txt"
)
HASH = re.compile(r"[a-f0-9]{64}")
SHARES = re.compile(r"(?:class [a-z] )?(?:common|ordinary) shares")


def verified_sec_terms(candidate, now, *, split_open=False):
    proof = candidate.get("split_open_sec_terms" if split_open else "sec_split_terms")
    if not isinstance(proof, dict) or proof.get("schema") != SCHEMA:
        return None
    cik = str(candidate.get("cik", ""))
    match = SEC_SUBMISSION.fullmatch(str(proof.get("source_url", "")))
    digest = proof.get("source_sha256")
    ratio = proof.get("ratio")
    if (not re.fullmatch(r"\d{1,10}", cik) or not match or int(match[1]) != int(cik)
            or match[3] != proof.get("accession") or match[2] != match[3].replace("-", "")
            or str(proof.get("cik")) != cik or proof.get("ticker") != candidate.get("ticker")
            or not HASH.fullmatch(str(digest))
            or not SHARES.fullmatch(str(proof.get("security_class", "")))
            or not re.fullmatch(r"[A-Z0-9]{8}\d", str(proof.get("new_cusip", "")))
            or type(ratio) not in (int, float) or not math.isfinite(ratio) or ratio <= 1
            or ratio != candidate.get("ratio")
            or candidate.get("status") != "scheduled" or candidate.get("implementation_conditions")
            or candidate.get("publication_clock") != "timestamp"
            or (candidate.get("checks") or {}).get("announcement", {}).get("state") != "pass"):
        return None
    if not any(isinstance(row, dict) and row.get("url") == match[0] and row.get("sha256") == digest
               for row in candidate.get("source_urls") or []):
        return None
    try:
        legal, trading = proof["legal_effective_date"], proof["trading_date"]
        if not all(isinstance(day, str) and date.fromisoformat(day).isoformat() == day
                   for day in (legal, trading, candidate.get("effective_date"))):
            return None
        if legal != candidate.get("legal_effective_date") or trading != candidate.get("trading_date") or legal > trading:
            return None
        published, received, captured = (timestamp(proof.get(field)) for field in
                                         ("published_at", "received_at", "captured_at"))
        if not (timestamp(candidate.get("published_at")) <= published <= received <= captured <= timestamp(now)
                and timestamp(candidate.get("first_seen_at")) <= received):
            return None
    except (KeyError, SafetyError, TypeError, ValueError):
        return None
    return proof
