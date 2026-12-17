"""NY4 decision evidence for the first adjusted trading session only."""

from datetime import timedelta
import hashlib
import json
import re

from .policy import SCREEN_VERSION, score_multiplier
from .safety import SafetyError, integer, timestamp
from .sec_split_terms import SEC_TERMS_BASIS, verified_sec_terms


def passes_split_screen(row):
    """Only the announcement-day timing filter is superseded by split-day timing."""
    checks = row.get("checks") or {}
    state = checks.get("timing", {}).get("state")
    result = row.get("result")
    if not ((result == "passes_screen" and state == "pass")
            or (result == "fails_screen" and state == "fail" and row.get("effective_date")
                and row.get("trading_date") and row["effective_date"] <= row["trading_date"])):
        return False
    return (all(checks.get(k, {}).get("state") == "pass" for k in ("announcement", "repeat", "fundamentals"))
            and all(k == "timing" or v.get("state") == "pass" for k, v in checks.items())
            and not any(row.get(k) for k in ("terms_conflict", "action_conflict", "metadata_error",
                                             "implementation_conditions", "duplicate_of"))
            and row.get("primary_content_complete") is not False)


def decision_digest(row, conid, isin, now):
    terms = verified_sec_terms(row, now, split_open=True)
    if not terms or not passes_split_screen(row):
        raise SafetyError("Missing verified split-day terms or screen")
    if not isinstance(isin, str) or len(isin) != 12 or isin[2:11] != terms["new_cusip"]:
        raise SafetyError("Post-split security identifier mismatch")
    f = row["financials"]
    check = row["checks"]["fundamentals"]
    if (f.get("status") != "scored" or check.get("policy") != SCREEN_VERSION
            or check.get("score") != f.get("score")
            or check.get("multiplier") != score_multiplier(f["score"])):
        raise SafetyError("Split-day financial evidence mismatch")
    age = (timestamp(row["trading_date"] + "T00:00:00Z") - timestamp(f["period"] + "T00:00:00Z")).days
    if not 0 <= age <= 200:
        raise SafetyError("Financial period stale or future")
    basis = [row["id"], row["cik"], row["ticker"], row["effective_date"], row["trading_date"],
             row["legal_effective_date"], row["ratio"], integer(row["ordinal_min"], minimum=2),
             row["published_at"], row["first_seen_at"], f["period"], f["score"],
             integer(f["signal_count"], minimum=3), terms["source_sha256"], terms["new_cusip"],
             integer(conid, minimum=1), isin]
    return hashlib.sha256(json.dumps(basis, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def freeze_decision(row, identity, previous, window, receipt_hash, now):
    """Only the local producer can witness a decision. Never synthesize an earlier receipt."""
    if (not identity.get("verified") or identity.get("terms_basis") != SEC_TERMS_BASIS
            or not re.fullmatch("[a-f0-9]{64}", receipt_hash or "")):
        raise SafetyError("Split-day verification requires a source-bound generation")
    at = timestamp(now)
    cutoff = window.opens_at - timedelta(minutes=5)
    digest = decision_digest(row, identity["conid"], identity["isin"], now)
    old = (previous or {}).get("split_decision") or {}
    if old.get("digest") == digest and timestamp(old["at"]) <= at and timestamp(old["at"]) < cutoff:
        return old
    if at >= cutoff or any(timestamp(row[k]) > at for k in ("published_at", "first_seen_at", "analyzed_at")):
        raise SafetyError("No verified decision strictly before the split-day cutoff")
    return {"digest": digest, "at": now, "report_sha256": receipt_hash}


def require_split_decision(row, proposal, window, now):
    frozen = proposal.get("split_decision") or {}
    known = timestamp(frozen.get("at"))
    if (proposal.get("terms_basis") != SEC_TERMS_BASIS or proposal.get("action_id") != row["id"]
            or proposal.get("trading_date") != row["trading_date"]
            or not re.fullmatch("[a-f0-9]{64}", frozen.get("report_sha256") or "")
            or known >= window.opens_at - timedelta(minutes=5) or known > timestamp(now)
            or any(timestamp(row[k]) > known for k in ("published_at", "first_seen_at"))
            or timestamp(row["split_open_sec_terms"]["captured_at"]) > known
            or frozen.get("digest") != decision_digest(row, proposal["expected_conid"], proposal["isin"], now)):
        raise SafetyError("Missing or changed pre-cutoff split-day decision")
