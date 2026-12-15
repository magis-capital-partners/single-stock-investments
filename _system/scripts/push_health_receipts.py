"""Publish the two supervisor checkpoints without a second repository checkout.

Only the small, explicit health file set can leave the runner. A non-fast-forward
race is safe to retry when no receipt changed since the last checkpoint.
"""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time


LANES = "_system/data/lane_receipts"
STATE = "_system/data/repository_health_supervisor.json"
HEAD = """
query($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) {
    ref(qualifiedName: "refs/heads/main") { target { oid } }
  }
}"""
FILES = """
query($owner: String!, $name: String!, $lanes: String!, $state: String!) {
  repository(owner: $owner, name: $name) {
    receipts: object(expression: $lanes) { ... on Tree { entries { name oid mode } } }
    supervisor: object(expression: $state) { oid }
  }
}"""
PUBLISH = """
mutation($input: CreateCommitOnBranchInput!) {
  createCommitOnBranch(input: $input) { commit { oid } }
}"""


def api(query, **variables):
    response = subprocess.run(
        ["gh", "api", "graphql", "--input", "-"], capture_output=True,
        input=json.dumps({"query": query, "variables": variables}).encode(), timeout=30,
    )
    if response.returncode:
        # Never include the request or receipt contents in logs.
        raise RuntimeError("GitHub query failed: " + response.stderr.decode(errors="replace")[:200])
    data = json.loads(response.stdout)
    if data.get("errors"):
        raise RuntimeError("GitHub rejected the health checkpoint")
    return data["data"]


def initial(root):
    out = subprocess.check_output(["git", "ls-tree", "-r", "HEAD", "--", LANES, STATE],
                                  cwd=root, text=True, timeout=15)
    return {row.split("\t")[1]: row.split()[2] for row in out.splitlines()}


def load_files(root):
    blobs = {}
    if (root / LANES).is_symlink():
        raise ValueError("Unexpected receipts symlink")
    for path in [root / STATE, *(root / LANES).glob("*.json")]:
        if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
            raise ValueError("Unexpected health file location")
        key = path.relative_to(root).as_posix()
        if key != STATE and not re.fullmatch(r"[a-z0-9_-]+\.json", path.name):
            raise ValueError("Unexpected health receipt name")
        raw = path.read_bytes()
        if not isinstance(json.loads(raw), dict):
            raise ValueError("Expected a JSON object for " + key)
        blobs[key] = raw
    return blobs


def blob_id(raw):
    return hashlib.sha1(b"blob %d\0" % len(raw) + raw).hexdigest()


def publish(root, marker, repo):
    before = json.loads(marker.read_text()) if marker.exists() else initial(root)
    files = load_files(root)
    after = {key: blob_id(raw) for key, raw in files.items()}
    if before.keys() - after.keys():
        raise RuntimeError("Incomplete workspace. Refusing to delete health receipts.")
    owner, name = repo.split("/")
    for attempt in range(3):
        try:
            head = api(HEAD, owner=owner, name=name)["repository"]["ref"]["target"]["oid"]
            tree = api(FILES, owner=owner, name=name, lanes=f"{head}:{LANES}",
                       state=f"{head}:{STATE}")["repository"]
            remote = {f"{LANES}/{item['name']}": item["oid"]
                      for item in tree["receipts"]["entries"] if item["mode"] == 0o100644}
            remote[STATE] = tree["supervisor"]["oid"]
            if remote == after:
                print("Health checkpoint already published.")
                break
            if remote != before:
                raise ValueError("Supervisor receipts changed concurrently. Refusing an older checkpoint.")
            additions = [{"path": key, "contents": base64.b64encode(raw).decode()}
                         for key, raw in files.items() if before.get(key) != after[key]]
            result = api(PUBLISH, input={
                "branch": {"repositoryNameWithOwner": repo, "branchName": "main"},
                "expectedHeadOid": head, "fileChanges": {"additions": additions},
                "message": {"headline": "chore(health): refresh workflow receipts and healer state"},
            })
            print(f"Published {len(additions)} health files at", result["createCommitOnBranch"]["commit"]["oid"])
            break
        except (RuntimeError, subprocess.TimeoutExpired) as exc:
            if attempt == 2:
                raise
            print(f"Retrying checkpoint after {exc}")
            time.sleep((attempt + 1) * 5)
    marker.write_text(json.dumps(after))


if __name__ == "__main__":
    publish(Path.cwd(), Path(os.environ["RUNNER_TEMP"]) / "health-files.json", os.environ["GITHUB_REPOSITORY"])
