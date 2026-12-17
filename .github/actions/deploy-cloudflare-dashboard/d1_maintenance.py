#!/usr/bin/env python3
"""Check storage and run SSI's existing retention policy without a Pages build."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import d1_budget

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "_system" / "scripts"))
from prune_cloudflare_d1 import QUOTA_PATTERN, WranglerD1, run_retention  # noqa: E402


ALERT_BYTES = 400_000_000
FREE_LIMIT_BYTES = 500_000_000
SSI_TABLES = {"ops_state", "portfolio_source_runs", "portfolio_ingest_nonces"}
CAP_ERROR = "Retention blocked at the Free database cap. Follow the SSI D1 recovery runbook."


def database_size(wrangler: Path, database: str) -> int:
    result = subprocess.run(
        ["node", str(wrangler), "d1", "info", database, "--json"],
        capture_output=True, encoding="utf-8", errors="replace", timeout=60, check=True,
    )
    metadata = json.loads(result.stdout)
    size = metadata.get("database_size")
    if metadata.get("name") != database or type(size) is not int or size <= 0:
        raise ValueError("D1 returned an unexpected database name or an invalid storage size")
    return size


def maintain(client: WranglerD1, budget: d1_budget.Budget, moment: datetime) -> tuple[str, bool]:
    if not budget.permits(reads=50_000, writes=5_000):
        return f"Retention deferred by the daily account budget. {budget.describe()}", False
    if not SSI_TABLES <= client.tables():
        return "Target is missing SSI portfolio tables. Verify the active Pages database.", False

    try:
        outcome = run_retention(client, today=moment.date().isoformat(), now=moment.strftime("%Y-%m-%dT%H:%M:%SZ"))
    except RuntimeError as error:
        if QUOTA_PATTERN.search(str(error)):
            return "Retention deferred because D1 reached its daily Free-tier quota.", False
        raise
    if outcome["status"] == "ran":
        return f"Retention completed. Deleted {outcome['deleted']:,} rows counted by the pruner.", True
    return f"Retention skipped. {outcome['reason']}.", True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wrangler", type=Path, required=True, help="Path to the pinned Wrangler JavaScript entry point")
    parser.add_argument("--database", required=True, help="Name of the active SSI D1 database")
    parser.add_argument("--check", action="store_true", help="Check storage without running retention")
    args = parser.parse_args(argv)

    moment = datetime.now(timezone.utc)
    completed = False
    size = None
    try:
        size = database_size(args.wrangler, args.database)
        if args.check:
            detail = "Storage check only."
        elif size >= FREE_LIMIT_BYTES:
            detail = CAP_ERROR
        else:
            budget = d1_budget.check(
                os.environ.get("CLOUDFLARE_ACCOUNT_ID", ""),
                os.environ.get("CLOUDFLARE_API_TOKEN", ""),
                moment.date().isoformat(),
            )
            if not budget.available:
                print("::warning::D1 account analytics unavailable. Retention will wait.")
            client = WranglerD1(args.wrangler, args.database, config=None)
            detail, completed = maintain(client, budget, moment)
    except (OSError, subprocess.SubprocessError, ValueError, RuntimeError) as error:
        # Wrangler errors can echo response bodies or query literals.
        detail = f"D1 maintenance failed ({type(error).__name__}). Check the database and Cloudflare access."

    size_text = "unavailable" if size is None else f"{size:,} bytes"
    lines = [f"SSI D1 storage is {size_text}.", detail]
    if size is not None and size >= ALERT_BYTES:
        lines.append(f"Storage reached the {ALERT_BYTES:,}-byte alert threshold.")
    message = "\n\n".join(lines)
    print(message)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(f"### SSI D1 maintenance\n\n{message}\n")
    if output := os.environ.get("GITHUB_OUTPUT"):
        with open(output, "a", encoding="utf-8") as handle:
            handle.write(f"utc_date={moment.date().isoformat()}\npruned={str(completed).lower()}\n")
    if size is None or size >= ALERT_BYTES or not (args.check or completed):
        print("::error::SSI D1 needs attention. See the maintenance summary.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
