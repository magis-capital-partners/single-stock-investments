"""Resolve disjoint immutable publication receipts without materializing private data."""
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import subprocess

MANIFEST = "dashboard/private-assets.json"
SECTIONS = ("assets", "repository_assets")


def merge(base, upstream, incoming):
    for document in (base, upstream, incoming):
        if document.get("schema_version") != 1 or document.get("publication_format") != "metadata-only-v1":
            raise ValueError("Unsupported publication receipt format")
        if any(not isinstance(document.get(name), dict) for name in SECTIONS):
            raise ValueError("Incomplete publication receipt")
    # A history migration or other policy change must be reviewed separately.
    def header(document):
        return {k: v for k, v in document.items() if k not in SECTIONS}

    result = header(base)
    if header(upstream) != result or header(incoming) != result:
        raise ValueError("Publication metadata changed during rebase")
    changed = {}
    for section in SECTIONS:
        old, main, new = base[section], upstream[section], incoming[section]
        if old.keys() - main.keys() or old.keys() - new.keys():
            raise ValueError("Refusing to remove a protected publication entry")
        entries = dict(main)
        for key, item in new.items():
            if item == old.get(key) or item == main.get(key):
                continue
            if main.get(key) != old.get(key):
                raise ValueError(f"Competing private revisions of {section}/{key}")
            entries[key] = item
            if item.get("public_sha256") != (old.get(key) or {}).get("public_sha256"):
                path = "dashboard/" + key if section == "assets" else key
                changed[path] = item.get("public_sha256")
        for key, item in entries.items():
            path = PurePosixPath(key)
            if (not key or path.is_absolute() or ".." in path.parts or str(path) != key
                    or any(c in key for c in "\\\r\n:")):
                raise ValueError("Unexpected publication path")
            if (set(item) != {"public_sha256", "private_sha256"} or
                    not all(re.fullmatch("[a-f0-9]{64}", value) for value in item.values())):
                raise ValueError("Invalid publication digests")
        result[section] = entries
    return result, changed


def resolve():
    def read(*args):
        return subprocess.check_output(["git", "show", *args])

    result, changed = merge(*(json.loads(read(f":{stage}:{MANIFEST}")) for stage in (1, 2, 3)))
    # Only compare staged public placeholders. A hydrated worktree is never proof.
    for key, expected in changed.items():
        if hashlib.sha256(read(f":0:{key}")).hexdigest() != expected:
            raise ValueError(f"Redacted content does not match its receipt for {key}")
    Path(MANIFEST).write_text(json.dumps(result, sort_keys=True, separators=(",", ":")) + "\n",
                              encoding="utf-8", newline="\n")


if __name__ == "__main__":
    resolve()
