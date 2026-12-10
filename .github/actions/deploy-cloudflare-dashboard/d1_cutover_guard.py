"""Verify that a staged D1 split still matches the source before a production deploy."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from urllib.request import Request, urlopen
from uuid import UUID


class CutoverError(RuntimeError):
    """An error whose message contains no credentials or database rows."""


def binding_ids(path: Path) -> dict[str, str]:
    config = json.loads(path.read_text(encoding="utf-8"))
    return {item["binding"]: item["database_id"] for item in config["d1_databases"]}


def file_fingerprint(path: Path) -> dict:
    with path.open("rb") as handle:
        return {"sha256": hashlib.file_digest(handle, "sha256").hexdigest(), "bytes": path.stat().st_size}


def export_fingerprint(name: str, wrangler: Path | None = None) -> dict:
    if wrangler is None:
        root = Path(__file__).resolve().parents[3]
        wrangler = root / "dashboard/cloudflare/node_modules/wrangler/bin/wrangler.js"
    with TemporaryDirectory(prefix="ssi-d1-cutover-") as directory:
        output = Path(directory) / "source.sql"
        try:
            result = subprocess.run(
                ["node", str(wrangler.resolve()), "d1", "export", name,
                 "--remote", "--skip-confirmation", "--output", str(output)],
                cwd=directory, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, timeout=360, check=False,
                env={**os.environ, "WRANGLER_SEND_METRICS": "false"},
            )
        except (OSError, subprocess.TimeoutExpired):
            raise CutoverError("The fresh D1 export did not finish") from None
        if result.returncode or not output.is_file():
            raise CutoverError("Cloudflare did not return the fresh D1 export")
        return file_fingerprint(output)


def source_unchanged(source: str, bookmark_sha256: str, receipt: dict | None, request, export) -> bool:
    path = f"{source}/time_travel/bookmark"
    bookmark = request(path)["bookmark"]
    if hashlib.sha256(bookmark.encode("ascii")).hexdigest() == bookmark_sha256:
        return True
    if not receipt:
        return False
    if (
        not re.fullmatch(r"[a-f0-9]{64}", receipt.get("sha256", ""))
        or type(receipt.get("bytes")) is not int
        or receipt["bytes"] <= 0
    ):
        raise CutoverError("The verified D1 export receipt is invalid")
    # Cloudflare also advances the bookmark during storage maintenance. A fresh
    # export can establish the same source data if the short export is stable.
    original = request(source)
    name = original["name"]
    if original["uuid"] != source or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", name):
        raise CutoverError("The source D1 identity changed before checking its contents")
    return export(name) == receipt and request(path)["bookmark"] == bookmark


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

    if not source_unchanged(original, digest, guard.get("source_export"), request, export_fingerprint):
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
    print("Verified the original D1 data and the resolved split bindings.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
