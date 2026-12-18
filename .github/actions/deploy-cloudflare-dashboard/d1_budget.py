#!/usr/bin/env python3
"""Today's D1 usage for the whole account, from Cloudflare's GraphQL analytics.

The Workers Free plan allows 100k rows written and 5M rows read per UTC day,
account-wide. A deploy that starts its write stages above 70% of either limit
defers them until the quota resets, instead of discovering the limit mid-stage
(code 7500) with a partial retention pass behind it.

Analytics may lag. Leave room for essential work and count projected batch
costs before discretionary writes. Callers defer these when usage is unavailable.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Callable

GRAPHQL_URL = "https://api.cloudflare.com/client/v4/graphql"
WRITE_LIMIT = 100_000
READ_LIMIT = 5_000_000
WRITE_THRESHOLD = 70_000
READ_THRESHOLD = 3_500_000

QUERY = """
query D1DailyUsage($accountTag: string!, $date: Date!) {
  viewer {
    accounts(filter: { accountTag: $accountTag }) {
      d1AnalyticsAdaptiveGroups(limit: 10000, filter: { date_geq: $date, date_leq: $date }) {
        sum { rowsRead rowsWritten }
      }
    }
  }
}
""".strip()

# (status, body) for a POST of ``body`` with ``headers`` to ``url``.
Poster = Callable[[str, dict, bytes], "tuple[int, str]"]


@dataclass(frozen=True)
class Budget:
    available: bool
    rows_read: int = 0
    rows_written: int = 0
    reason: str = ""

    @property
    def over(self) -> bool:
        return self.available and (
            self.rows_written > WRITE_THRESHOLD or self.rows_read > READ_THRESHOLD
        )

    def describe(self) -> str:
        if not self.available:
            return f"budget guard unavailable: {self.reason}"
        return (
            f"today {self.rows_written:,} rows written (defer above {WRITE_THRESHOLD:,} "
            f"of {WRITE_LIMIT:,}), {self.rows_read:,} rows read (defer above "
            f"{READ_THRESHOLD:,} of {READ_LIMIT:,})"
        )

    def permits(self, *, reads: int, writes: int) -> bool:
        if reads < 0 or writes < 0:
            raise ValueError("Expected row counts cannot be negative")
        return (self.available and self.rows_read + reads < READ_THRESHOLD
                and self.rows_written + writes < WRITE_THRESHOLD)


def sync_blocked(budget: Budget, *, reserve: int = 0) -> str | None:
    """Warning when a sync must wait for the daily quota, otherwise None.

    The defer thresholds stay 70,000 rows written and 3,500,000 rows read.
    ``reserve`` is the caller's own expected writes, so a sync that would
    cross 70,000 still waits. An unavailable analytics reading is not a
    deferral; the caller decides that case.
    """
    if not budget.available:
        return None
    if budget.over or budget.rows_written + reserve > WRITE_THRESHOLD:
        return (
            "Database sync deferred by the shared free-tier guard; "
            "the dated file capture is preserved. " + budget.describe()
        )
    return None


def _post(url: str, headers: dict, body: bytes) -> tuple[int, str]:
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=20) as response:  # noqa: S310 - fixed https URL
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode("utf-8", "replace")


def _unauthorized(messages: list[str]) -> bool:
    text = " ".join(messages).lower()
    return any(word in text for word in ("auth", "permission", "not authorized", "access", "forbidden"))


def check(account_id: str, token: str, date: str, post: Poster | None = None) -> Budget:
    """Rows read/written across all of the account's D1 databases on ``date`` (UTC)."""
    if not account_id or not token:
        return Budget(False, reason="CLOUDFLARE_ACCOUNT_ID or CLOUDFLARE_API_TOKEN is not set")
    body = json.dumps({"query": QUERY, "variables": {"accountTag": account_id, "date": date}}).encode()
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    try:
        status, text = (post or _post)(GRAPHQL_URL, headers, body)
    except Exception as error:  # noqa: BLE001 - network, TLS, timeout, IncompleteRead, ...
        return Budget(False, reason=f"analytics request failed ({type(error).__name__})")
    try:
        return _parse(status, text)
    except Exception as error:  # noqa: BLE001 - any unexpected shape means "unavailable"
        return Budget(False, reason=f"unexpected analytics response ({type(error).__name__})")


def _parse(status: int, text: str) -> Budget:
    if status in (401, 403):
        return Budget(False, reason=f"HTTP {status}: the API token cannot read Account Analytics")
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return Budget(False, reason=f"HTTP {status}: analytics returned non-JSON")
    errors = [str(item.get("message", item)) for item in (payload.get("errors") or []) if item]
    if errors:
        kind = "the API token cannot read Account Analytics" if _unauthorized(errors) else "analytics error"
        return Budget(False, reason=f"{kind}: {errors[0][:160]}")
    if status != 200:
        return Budget(False, reason=f"HTTP {status} from analytics")
    accounts = (((payload.get("data") or {}).get("viewer") or {}).get("accounts")) or []
    if not accounts:
        return Budget(False, reason="the API token cannot see this account's analytics")
    rows_read = rows_written = 0
    groups = accounts[0].get("d1AnalyticsAdaptiveGroups")
    if not isinstance(groups, list) or len(groups) >= 10000:
        return Budget(False, reason="incomplete daily usage")
    for group in groups:
        totals = group.get("sum") or {}
        if not all(type(totals.get(key)) is int and totals[key] >= 0 for key in ("rowsRead", "rowsWritten")):
            return Budget(False, reason="incomplete daily row counts")
        rows_read += totals["rowsRead"]
        rows_written += totals["rowsWritten"]
    return Budget(True, rows_read=rows_read, rows_written=rows_written)
