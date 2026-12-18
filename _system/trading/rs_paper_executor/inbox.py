"""Read-only bridge from Box R's existing operations snapshot; no collector changes."""

from __future__ import annotations

import json
import re
from pathlib import Path
import urllib.request
import urllib.parse
from zoneinfo import ZoneInfo

from .operations_payload import MAX_OPERATIONS_BYTES, OPERATIONS_FRESH_SECONDS, decode_operations
from .safety import SafetyError, fresh, integer, number, timestamp
from .sec_split_terms import SEC_TERMS_BASIS, verified_sec_terms


def read_json(path):
    data = Path(path).read_bytes()
    if len(data) > MAX_OPERATIONS_BYTES:
        raise SafetyError("snapshot exceeds input limit")
    return json.loads(data)


def read_https(url, token):
    parsed = urllib.parse.urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.hostname != "api.cloudflare.com"
        or parsed.username
        or parsed.fragment
        or parsed.query
        or parsed.port not in (None, 443)
        or not parsed.path.endswith(
            "/r2/buckets/single-stock-reverse-splits-evidence/objects/collector-dashboard/operations.json"
        )
    ):
        raise SafetyError(
            "only the configured private Cloudflare HTTPS read is supported"
        )

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            raise SafetyError("snapshot redirect forbidden")

    request = urllib.request.Request(url, headers={"Authorization": "Bearer " + token})
    with urllib.request.build_opener(NoRedirect).open(request, timeout=10) as response:
        data = response.read(MAX_OPERATIONS_BYTES + 1)
    return json.loads(decode_operations(data))


def require_fresh_operations(operations, now, *, max_age_seconds=OPERATIONS_FRESH_SECONDS):
    """A recent report cannot make old saved research state fresh."""
    fresh(operations.get("generated_at"), now, max_age_seconds)
    # Legacy snapshots were evaluated at capture and carry a single clock.
    # New publications name their committed state separately; explicit null or
    # invalid state clocks must fail rather than fall back to the report time.
    if "state_at" in operations:
        fresh(operations["state_at"], now, max_age_seconds)


def candidate_proposal(candidate, evidence, generated_at, now):
    if reason := candidate.get("original_publication_blocker"):
        raise SafetyError(reason)
    ticker = candidate.get("ticker")
    checks = candidate.get("checks") or {}
    financials = candidate.get("financials") or {}
    if (candidate.get("status") != "scheduled" or candidate.get("implementation_conditions")
            or checks.get("announcement", {}).get("state") != "pass"):
        raise SafetyError("Selected, verified split terms required")
    if checks.get("repeat", {}).get("state") != "pass":
        raise SafetyError("Prior split is unverified")
    if "financial_source_conflict" in (checks.get("fundamentals", {}).get("reason"), financials.get("status")):
        raise SafetyError("Filed financial sources conflict")
    identity = evidence.get("identities", {}).get(ticker)
    if (not identity or candidate.get("cik") != identity.get("cik")
            or not identity.get("source_sha256") or not identity.get("source_url")):
        raise SafetyError("Verified stock contract mapping is missing")
    fresh(identity.get("at"), now, 86400)
    if timestamp(identity.get("valid_until")) < timestamp(now):
        raise SafetyError("Stock contract mapping expired")
    action_source = identity.get("action_source_sha256")
    if not action_source or action_source not in {row.get("sha256") for row in candidate.get("source_urls", [])}:
        raise SafetyError("Stock contract mapping lacks a verified announcement binding")
    if identity.get("terms_basis") == SEC_TERMS_BASIS:
        terms = verified_sec_terms(candidate, now, split_open=bool(identity.get("split_decision")))
        if (not terms or terms != (identity.get("proof") or {}).get("sec_terms")
                or action_source != terms["source_sha256"] or identity.get("action_id") != candidate.get("id")
                or identity.get("ratio") != terms["ratio"]
                or identity.get("action_day") != min(candidate["effective_date"], terms["legal_effective_date"], terms["trading_date"])):
            raise SafetyError("SEC split-terms proof is missing or changed")
    return {
        "id": candidate["id"],
        "action_id": identity.get("action_id", candidate["id"]),
        "cik": candidate["cik"],
        "ticker": ticker,
        "expected_conid": identity.get("conid"),
        "primary_exchange": identity.get("primary_exchange", ""),
        "status": candidate["status"],
        "ratio": identity.get("ratio"),
        "action_day": identity.get("action_day"),
        "trading_date": candidate.get("trading_date"),
        "isin": identity.get("isin"),
        "split_decision": identity.get("split_decision"),
        "instrument_type": identity.get("type"),
        "currency": identity.get("currency"),
        "identity_verified": identity.get("verified") is True,
        "conditions_resolved": identity.get("conditions_resolved") is True,
        "identity_known_at": identity.get("at"),
        "terms_basis": identity.get("terms_basis"),
        "terms_reviewed_at": (identity.get("proof", {}).get("review") or {}).get("reviewed_at"),
        "source_sha256": action_source,
        "first_analysis_at": candidate.get("first_analysis_at"),
        "first_scored_at": candidate.get("first_scored_at"),
        "first_scored_decision_id": candidate.get("first_scored_decision_id"),
        "published_at": candidate.get("published_at"),
        "publication_clock": candidate.get("publication_clock"),
        "first_seen_at": candidate.get("first_seen_at"),
        "terms_known_at": max(candidate.get("analyzed_at") or "", identity["at"]),
        "history_known_at": candidate.get("analyzed_at"),
        "financial_known_at": generated_at,
        "ordinal_min": candidate.get("ordinal_min"),
        "score": financials.get("score"),
        "signal_count": financials.get("signal_count"),
        "period": financials.get("period"),
    }


def proposals(operations, evidence, now):
    require_fresh_operations(operations, now)
    result = []
    for candidate in operations.get("candidates", []):
        try:
            result.append(candidate_proposal(candidate, evidence, operations["generated_at"], now))
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
    return result


def require_eligibility(proof, now, conid, max_age, *, require_ssr_clear=True):
    if proof.get("conid") != conid:
        raise SafetyError("Halt and SSR evidence for the verified contract is missing")
    if proof.get("complete") is not True or proof.get("source_verified") is not True:
        raise SafetyError("fresh eligibility source required")
    fresh(proof.get("at"), now, max_age)
    if proof.get("halted") is not False or require_ssr_clear and proof.get("ssr") is not False:
        raise SafetyError("halt/SSR unknown or restricted")


def require_entry_eligibility(proof, now, conid, ticker, policy):
    """Return the required SELL pricing route without ever changing the SSR decision."""
    if not policy.price_unknown_ssr:
        require_eligibility(proof, now, conid, policy.evidence_age_seconds)
        return "at_bid"

    sources = proof.get("deciding_sources")
    components = proof.get("components")
    if (proof.get("producer") != "rs_eligibility_producer.v1"
            or proof.get("conid") != conid or not ticker or proof.get("ticker") != ticker
            or proof.get("halt_complete") is not True or proof.get("halted") is not False
            or not isinstance(sources, dict) or not isinstance(sources.get("halted"), list)
            or not sources["halted"] or not all(isinstance(s, str) and s for s in sources["halted"])
            or not isinstance(components, list)
            or any(not isinstance(c, dict) for c in components) or "ssr" not in proof):
        raise SafetyError("verified halt clearance and SSR evidence required")
    for clock in ("observed_at", "halt_at"):
        fresh(proof.get(clock), now, policy.evidence_age_seconds)
    listings = [c for c in components if c.get("kind") == "ssr_listing"]
    if proof["ssr"] is True and policy.tick_pricing:
        # Positive listings remain binding all session. Only the independent
        # halt observation and the assembled row must be fresh to the second.
        origins = sources.get("ssr")
        eastern = ZoneInfo("America/New_York")
        ssr_at = timestamp(proof.get("ssr_at"))
        if (proof.get("complete") is not True or proof.get("source_verified") is not True
                or proof.get("missing") != [] or not isinstance(origins, list) or not origins
                or not all(isinstance(s, str) and s for s in origins)
                or ("nasdaq_rule201_file" in origins and not listings)
                or any(not c.get("trigger") or not c.get("source_url")
                       or not re.fullmatch(r"[a-f0-9]{64}", c.get("source_sha256") or "") for c in listings)
                or timestamp(proof.get("at")) != min(timestamp(proof["halt_at"]), ssr_at)
                or ssr_at.astimezone(eastern).date() != timestamp(now).astimezone(eastern).date()
                or ssr_at > timestamp(now)):
            raise SafetyError("verified in-session restriction required")
        if not {"nasdaq_rule201_file", "same_session_restriction"}.intersection(origins):
            fresh(proof["ssr_at"], now, policy.evidence_age_seconds)
        return "restricted_above_bid"
    if listings or proof["ssr"] is True:
        raise SafetyError("verified halt clearance required and listed SSR blocks entry")
    fresh(proof.get("at"), now, policy.evidence_age_seconds)
    if proof["ssr"] is False:
        require_eligibility(proof, now, conid, policy.evidence_age_seconds)
        if (not isinstance(sources.get("ssr"), list) or not sources["ssr"] or proof.get("missing") != []
                or not all(isinstance(s, str) and s and s != "nasdaq_rule201_file" for s in sources["ssr"])):
            raise SafetyError("verified intraday SSR clearance required for at-bid entry")
        return "at_bid"
    if (proof["ssr"] is not None or sources.get("ssr") != []
            or proof.get("complete") is not False or proof.get("source_verified") is not False
            or proof.get("missing") not in (["intraday_ssr_clearance_source_absent"],
                                            ["intraday_ssr_state_unknown_or_stale"])):
        raise SafetyError("entry requires a current eligibility row with only SSR unknown")
    return "above_bid"


def require_local_market_evidence(proposal, evidence, now, policy):
    conid = integer(proposal.get("expected_conid"), "reviewed contract", minimum=1)
    route = require_entry_eligibility(evidence.get("eligibility", {}).get(str(conid), {}),
                                      now, conid, proposal.get("ticker"), policy)
    borrow = evidence.get("borrow", {}).get(str(conid), {})
    if borrow.get("conid") != conid:
        raise SafetyError("Borrow evidence for the verified contract is missing")
    fresh(borrow.get("at"), now, policy.borrow_age_seconds)
    integer(borrow.get("available_shares"), "borrow quantity", minimum=1)
    if number(borrow.get("apr"), "borrow APR", minimum=0) > policy.max_borrow_apr:
        raise SafetyError("borrow APR exceeds policy")
    return route
