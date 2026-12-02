"""Get the redacted RS status, or expose the same read-only tool over MCP stdio."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys

TOOL = {
    "name": "get_rs_pilot_status",
    "description": "Read the dated reverse-split pilot status from the Box R reporting relay.",
    "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
}
PROTOCOLS = {"2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"}


def fetch_status():
    ssh_config = Path.home() / ".ssh"
    proc = subprocess.run(
        [
            "ssh", "-F", "none",
            "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-o", "ConnectTimeout=8",
            "-o", "StrictHostKeyChecking=yes",
            "-o", "UserKnownHostsFile=" + str(ssh_config / "ssi-rs-box-r.known_hosts"),
            "-i", str(ssh_config / "ssi-rs-pilot-reader"), "-T",
            "rs-pilot-view@100.51.253.151", "read-rs-pilot-summary",
        ],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=12,
        check=False,
    )
    if proc.returncode != 0 or len(proc.stdout) > 4096:
        raise ValueError("The authorized RS summary is unavailable")
    status = json.loads(proc.stdout)
    if status.get("schema") != "rs_pilot_bot_status.v1":
        raise ValueError("Unexpected RS summary identity")
    observed = datetime.fromisoformat(status["observed_at"])
    if not -5 <= (datetime.now(timezone.utc) - observed).total_seconds() <= 120:
        status["current"] = False
    return status


def serve():
    for line in sys.stdin:
        try:
            request = json.loads(line)
            if not isinstance(request, dict) or "id" not in request:
                continue
            method = request.get("method")
            params = request.get("params") or {}
            reply = {"jsonrpc": "2.0", "id": request["id"]}
            if method == "initialize":
                version = params.get("protocolVersion")
                reply["result"] = {
                    "protocolVersion": version if version in PROTOCOLS else "2025-06-18",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "ssi-rs-pilot-status", "version": "1.0.0"},
                }
            elif method == "tools/list":
                reply["result"] = {"tools": [TOOL]}
            elif method == "tools/call" and params.get("name") == TOOL["name"] and not params.get("arguments"):
                try:
                    content = json.dumps(fetch_status(), separators=(",", ":"))
                    reply["result"] = {"content": [{"type": "text", "text": content}]}
                except (OSError, ValueError, subprocess.SubprocessError):
                    reply["result"] = {"isError": True, "content": [{
                        "type": "text", "text": "The read-only RS pilot status is currently unavailable.",
                    }]}
            elif method == "ping":
                reply["result"] = {}
            else:
                reply["error"] = {"code": -32601, "message": "Unknown RS status method"}
            print(json.dumps(reply, separators=(",", ":")), flush=True)
        except (AttributeError, KeyError, TypeError, ValueError):
            print("Ignored an invalid RS status request", file=sys.stderr, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mcp", action="store_true")
    args = parser.parse_args()
    if args.mcp:
        serve()
    else:
        try:
            print(json.dumps(fetch_status(), indent=2))
        except (OSError, ValueError, subprocess.SubprocessError):
            raise SystemExit("The read-only RS pilot status is currently unavailable") from None


if __name__ == "__main__":
    main()
