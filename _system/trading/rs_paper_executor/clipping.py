"""Durable entry-plan data and conservative pacing for successive short clips."""
from dataclasses import dataclass
from datetime import timedelta
import json

from .journal import TERMINAL
from .safety import SafetyError, timestamp

BOUND_FIELDS = (
    "cik", "ticker", "action_id", "action_day", "ratio", "source_sha256",
    "published_at", "first_seen_at", "expected_conid",
)


@dataclass(frozen=True)
class EntryPlan:
    original: dict
    children: tuple

    @property
    def terms(self):
        return self.original["entry_plan"]

    def check_next(self, proposal, now, wait_seconds):
        if any(proposal.get(key) != self.original.get(key) for key in BOUND_FIELDS):
            raise SafetyError("entry clip identity or source changed")
        last = self.children[-1]
        if last["state"] not in TERMINAL or not last["terminal_at"]:
            raise SafetyError("prior clip outcome is unconfirmed")
        if timestamp(now) < timestamp(last["terminal_at"]) + timedelta(seconds=wait_seconds):
            raise SafetyError("entry clip cooldown")

    def check_bid(self, quote):
        last = json.loads(self.children[-1]["payload"])["signal"]["entry_evidence"]["quote"]
        if quote["bid"] < self.terms["minimum_bid"]:
            raise SafetyError("bid below the first clip's limit")
        if (
            timestamp(quote["bid_size_at"]) <= timestamp(last["bid_size_at"])
            or quote["bid"] == last["bid"] and quote["bid_size"] <= last["bid_size"]
        ):
            raise SafetyError("fresh bid replenishment is unconfirmed")


def open_entry_plans(journal, orders, now):
    grouped = {}
    for order in orders:
        grouped.setdefault(order["signal_id"], []).append(order)
    plans = {}
    for row in journal.rows("signals"):
        signal_id = row["id"]
        original = json.loads(row["payload"])
        terms = original.get("entry_plan")
        if not terms or timestamp(now) >= timestamp(terms["deadline"]):
            continue
        children = tuple(grouped.get(signal_id, ()))
        if (
            not children
            or len(children) >= terms["max_clips"]
            or any(x["side"] == "BUY" or x["state"] == "rejected" for x in children)
            or sum(x["filled"] for x in children) >= terms["max_shares"]
            or journal.get("clip_stop:" + signal_id)
        ):
            continue
        children = tuple(sorted(children, key=lambda x: json.loads(x["payload"])["clip_number"]))
        plans[signal_id] = EntryPlan(original, children)
    return plans
