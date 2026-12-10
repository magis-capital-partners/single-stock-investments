"""Entry clocks shared by the supervised pilot and its read-only report."""

from dataclasses import dataclass
from datetime import datetime, time, timedelta
import re
from zoneinfo import ZoneInfo

from .policy import CANCEL_CONFIRM_SECONDS, entry_cutoff_time
from .safety import SafetyError, timestamp

ET = ZoneInfo("America/New_York")
PRETRADE_SECONDS = 60


@dataclass(frozen=True)
class EntryWindow:
    kind: str
    opens_at: datetime
    deadline: datetime
    exclusive_deadline: bool = True

    def expired(self, now):
        at = timestamp(now)
        return at >= self.deadline if self.exclusive_deadline else at > self.deadline


def latest_start(session, policy):
    cover_budget = policy.max_cover_attempts * (
        policy.cover_order_ttl_seconds + CANCEL_CONFIRM_SECONDS
    )
    close = timestamp(session["close"])
    last = close - timedelta(
        seconds=60 + policy.entry_order_ttl_seconds + CANCEL_CONFIRM_SECONDS
        + cover_budget + PRETRADE_SECONDS,
    )
    cutoff = entry_cutoff_time(policy.entry_cutoff_et)
    if cutoff is None:
        return last
    return min(last, datetime.combine(close.astimezone(ET).date(), cutoff, ET))


def observation_deadline(calendar, now):
    at = timestamp(now)
    session = calendar.for_day(at.astimezone(ET).date().isoformat())
    if session:
        end = timestamp(session["close"]) + timedelta(minutes=13)
        if timestamp(session["open"]) - timedelta(minutes=35) <= at < end:
            return end
    return None


def entry_window(candidate, calendar, policy):
    published = timestamp(candidate.get("published_at"))
    received = timestamp(candidate.get("first_seen_at"))
    if received < published - timedelta(seconds=2):
        raise SafetyError("Receipt precedes publication")
    clock = candidate.get("publication_clock")
    if clock not in (None, "timestamp"):
        raise SafetyError("Original publication time is unverified")
    local = published.astimezone(ET)
    session = calendar.for_day(local.date().isoformat())
    if not session:
        raise SafetyError("Publication was on a non-session day")
    opens = timestamp(session["open"])
    latest = latest_start(session, policy)
    if time(4) <= local.time() and published < opens:
        if clock != "timestamp":
            raise SafetyError("Original premarket publication time is unverified")
        if local.weekday() == 4:
            raise SafetyError("Friday premarket announcements are outside the pilot policy")
        return EntryWindow("premarket", opens, min(opens + timedelta(seconds=policy.opening_window_seconds), latest))
    if not opens <= published < timestamp(session["close"]):
        raise SafetyError("Publication was outside the pilot announcement periods")
    deadline = min(published, received) + timedelta(seconds=policy.entry_window_seconds)
    return EntryWindow("regular", max(published, received), min(deadline, latest), latest <= deadline)


def require_entry_window(candidate, calendar, policy, now):
    window = entry_window(candidate, calendar, policy)
    if window.expired(now):
        raise SafetyError("Pilot entry window expired")
    if timestamp(now) < window.opens_at:
        raise SafetyError("Pilot entry window has not opened")
    return window


def opening_research_blocker(candidate, window, now):
    checks = candidate.get("checks") or {}
    financials = candidate.get("financials") or {}
    if "financial_source_conflict" in (checks.get("fundamentals", {}).get("reason"), financials.get("status")):
        return "Filed financial sources conflict"
    dates = [candidate.get(field) for field in ("effective_date", "legal_effective_date", "trading_date")
             if candidate.get(field)]
    day = window.opens_at.astimezone(ET).date().isoformat()
    if dates and min(dates) <= day:
        return "The split is effective by this opening session"
    if (candidate.get("status") != "scheduled" or candidate.get("implementation_conditions") or not dates
            or checks.get("announcement", {}).get("state") != "pass"):
        return "Split terms are unverified or unresolved"
    if candidate.get("metadata_error") or checks.get("repeat", {}).get("state") != "pass":
        return "Prior split or research inputs are unverified"
    if candidate.get("result") != "passes_screen" or checks.get("fundamentals", {}).get("state") != "pass":
        return "Financial screen has no verified passing score"
    proof = candidate.get("opening_research") or {}
    try:
        completed = timestamp(proof.get("completed_at"))
        received = timestamp(candidate.get("first_seen_at"))
        if (received <= completed < window.opens_at and completed <= timestamp(now)
                and re.fullmatch(r"[a-f0-9]{64}", proof.get("decision_id") or "")
                and proof.get("source_sha256s")):
            return None
    except SafetyError:
        pass
    return "Verified research was unavailable before the open"


def require_opening_research(candidate, proposal, window, now):
    reason = opening_research_blocker(candidate, window, now)
    if reason:
        raise SafetyError(reason)
    days = [candidate[field] for field in ("effective_date", "legal_effective_date", "trading_date")
            if candidate.get(field)]
    if (candidate.get("published_at") != proposal["published_at"]
            or candidate.get("first_seen_at") != proposal["first_seen_at"]
            or candidate.get("ratio") != proposal.get("ratio")
            or min(days) != proposal.get("action_day")
            or proposal["source_sha256"] not in candidate["opening_research"]["source_sha256s"]):
        raise SafetyError("Verified pre-open terms do not match the current contract review")
    if proposal.get("terms_basis") == "owner_review" and (
        not proposal.get("terms_reviewed_at") or timestamp(proposal["terms_reviewed_at"]) >= window.opens_at
    ):
        raise SafetyError("Owner terms review was unavailable before the open")
