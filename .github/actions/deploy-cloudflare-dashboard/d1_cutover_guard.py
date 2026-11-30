"""Verify that a staged D1 split still matches the source before a production deploy."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
from urllib.request import Request, urlopen
from uuid import UUID


class CutoverError(RuntimeError):
    """An error whose message contains no credentials or database rows."""


def binding_ids(path: Path) -> dict[str, str]:
    config = json.loads(path.read_text(encoding="utf-8"))
    return {item["binding"]: item["database_id"] for item in config["d1_databases"]}


def verify(guard: dict, project: Path, require_migrations: bool, request) -> None:
    original = str(UUID(guard["source_id"]))
    dashboard = str(UUID(guard["dashboard_id"]))
    letters = str(UUID(guard["fund_letters_id"]))
    digest = guard["source_bookmark_sha256"]
    if len({original, dashboard, letters}) != 3 or not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise CutoverError("The guarded D1 cutover has invalid source and target identifiers")
    if binding_ids(project / "wrangler.jsonc") != {"DB": dashboard, "FUND_LETTERS_DB": letters}:
        raise CutoverError("Pages does not resolve to the verified split databases")
    if binding_ids(project / "wrangler.market-risk.jsonc") != {"DB": dashboard}:
        raise CutoverError("The market-risk Worker does not resolve to the verified SSI database")

    marker = request(f"{original}/time_travel/bookmark")["bookmark"]
    if hashlib.sha256(marker.encode("ascii")).hexdigest() != digest:
        raise CutoverError("The original D1 changed after catch-up. Keep the staged data and reconcile it again.")
    if require_migrations:
        directories = (
            (dashboard, project.parent / "dashboard" / "cloudflare" / "migrations"),
            (letters, project / "fund-letters-migrations"),
        )
        for target, directory in directories:
            expected = sorted(path.name for path in directory.glob("*.sql"))
            applied = request(f"{target}/query", {"sql": "SELECT name FROM d1_migrations ORDER BY id"})
            if not expected or [item["name"] for item in applied[0]["results"]] != expected:
                raise CutoverError("The current deployment's migrations do not match the staged database")


def api_request(path: str, body: dict | None = None):
    account = os.environ["CLOUDFLARE_ACCOUNT_ID"]
    if not re.fullmatch(r"[a-f0-9]{32}", account):
        raise CutoverError("The deployment Cloudflare account is invalid")
    token = os.environ["CLOUDFLARE_API_TOKEN"]
    base = f"https://api.cloudflare.com/client/v4/accounts/{account}/d1/database/"
    request = Request(base + path, data=json.dumps(body).encode() if body else None,
                      headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    with urlopen(request, timeout=25) as response:
        payload = json.load(response)
    if payload.get("success") is not True:
        raise CutoverError("Cloudflare did not verify the D1 cutover boundary")
    return payload["result"]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-migrations", action="store_true")
    args = parser.parse_args()
    try:
        guard = json.loads(os.environ["SSI_D1_CUTOVER"])
        verify(guard, Path("_cf_project"), args.check_migrations, api_request)
    except CutoverError as error:
        parser.exit(1, f"{error}\n")
    except (OSError, TypeError, KeyError, ValueError, IndexError) as error:
        parser.exit(1, f"Could not verify the D1 cutover ({type(error).__name__}).\n")
    print("Verified the original D1 bookmark and the resolved split bindings.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
