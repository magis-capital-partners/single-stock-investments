#!/usr/bin/env python3
"""Build a Cloudflare Pages artifact from the sharded dashboard payload."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
from pathlib import Path

from build_dashboard_shards import TICKER_SHARD_MAX_BYTES, compact_ticker_shard
from private_dashboard_assets import overlay_manifest, private_source, restore_managed_input

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SOURCE = ROOT / "dashboard"
DEFAULT_OUTPUT = ROOT / "_cf_project" / "site"
MAX_FILE_BYTES = 24 * 1024 * 1024
LETTERS_COMPACT_TARGET_BYTES = 8 * 1024 * 1024
SKIP_DIRS = {"oauth-proxy", "functions", "cloudflare"}
BUILD_INTERMEDIATES = {"data/dashboard_data.json", "data/insights.json"}
SKIP_SUFFIXES = {".parquet", ".arrow"}
ALLOWED_SUFFIXES = {".html", ".js", ".css", ".json", ".jsonl", ".svg", ".png", ".jpg", ".jpeg", ".webp", ".ico", ".woff", ".woff2", ".csv", ".xml"}
PRIVATE_STATIC_PATHS = {
    "data/sleeves_drew.json",
    "data/sleeves_michael.json",
}
PRIVATE_STATIC_PREFIXES = ("data/portfolio/", "data/account/")


def _private_static_path(relative: str) -> bool:
    return relative in PRIVATE_STATIC_PATHS or (
        relative.startswith("data/sleeves_") and relative.endswith(".json")
    ) or relative.startswith(PRIVATE_STATIC_PREFIXES)


ASSET_QUERY_RE = re.compile(
    r'(?P<attr>(?:src|href)=")(?P<file>[A-Za-z0-9._/-]+\.(?:js|css))\?v=(?P<ver>[^"]*)"'
)


_SNAPSHOT_ID = re.compile(r"[a-f0-9]{20}")
_DETAIL_NAME = re.compile(r"[A-Za-z0-9_-]+\.json")


def pack_coverage_packets(output: Path, *, max_bytes: int = 2 * 1024 * 1024) -> dict:
    """Bound the physical file count while preserving every audited packet byte.

    The browser verifies the original SHA-256, including whitespace and line
    endings. The owner-only Pages route returns that exact UTF-8 text.
    """
    directory = output / "data/shorts_coverage_packets"
    destination = output / "data/shorts_coverage_bundles"
    groups: dict[str, list[Path]] = {}
    for path in sorted(directory.glob("*.json")):
        if not re.fullmatch(r"[0-9a-f]{24}\.json", path.name):
            raise ValueError(f"Invalid coverage packet name: {path.name}")
        groups.setdefault(path.name[:2], []).append(path)
    if not groups:
        return {"packets": 0, "bundles": 0}
    destination.mkdir(parents=True, exist_ok=False)
    for group, paths in groups.items():
        entries = {}
        for path in paths:
            original = path.read_bytes().decode("utf-8")
            if not isinstance(json.loads(original), dict):
                raise ValueError(f"Invalid coverage packet: {path.name}")
            entries[path.name] = original
        payload = json.dumps(entries, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(payload) > max_bytes:
            raise ValueError(f"Coverage bundle {group} exceeds {max_bytes} bytes")
        target = destination / f"{group}.json"
        target.write_bytes(payload)
        if json.loads(target.read_bytes()) != entries:
            raise ValueError(f"Coverage bundle {group} failed read-back")
    # Only discard staged copies after every replacement passes read-back.
    for paths in groups.values():
        for path in paths:
            path.unlink()
    return {"packets": sum(map(len, groups.values())), "bundles": len(groups)}


def pack_published_buyback_details(output: Path, *, max_bytes: int = 8 * 1024 * 1024) -> dict:
    """Ship one snapshot's issuer histories in bounded bundles.

    The reader loads ``detail_bundles.json`` and then the named bundle. Older
    snapshot directories stay in git for the local dashboard, but Pages only
    has room for the snapshot named by the published manifest.
    """
    manifest_path = output / "data" / "buyback_manifest.json"
    root = output / "data" / "buyback_snapshots"
    empty = {"packed_details": 0, "detail_bundles": 0, "omitted_snapshots": []}
    if not manifest_path.is_file() or not root.is_dir():
        return empty
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    snapshot_id = manifest.get("snapshot_id")
    if not isinstance(snapshot_id, str) or _SNAPSHOT_ID.fullmatch(snapshot_id) is None:
        raise RuntimeError("Buyback manifest snapshot id is not a published snapshot")
    omitted = []
    for child in sorted(path for path in root.iterdir() if path.is_dir()):
        if child.name == snapshot_id:
            continue
        shutil.rmtree(child)
        omitted.append(child.name)

    details = root / snapshot_id / "details"
    if not details.is_dir():
        return {"packed_details": 0, "detail_bundles": 0, "omitted_snapshots": omitted}
    paths = sorted(path for path in details.glob("*.json") if path.is_file())
    unexpected = [path.name for path in details.iterdir() if path.name not in {item.name for item in paths} or _DETAIL_NAME.fullmatch(path.name) is None]
    if unexpected:
        raise RuntimeError("Buyback detail directory has files outside the published name pattern")

    def bundle_bytes(assets: dict) -> int:
        body = json.dumps({"assets": assets}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return len(body)

    groups: list[dict] = []
    current: dict = {}
    for path in paths:
        relative = f"buyback_snapshots/{snapshot_id}/details/{path.name}"
        payload = json.loads(path.read_text(encoding="utf-8"))
        trial = {**current, relative: payload}
        if bundle_bytes({relative: payload}) > max_bytes:
            raise RuntimeError(f"Buyback detail exceeds bundle size bound: {relative}")
        if current and bundle_bytes(trial) > max_bytes:
            groups.append(current)
            current = {relative: payload}
        else:
            current = trial
    if current:
        groups.append(current)

    mapping = {}
    for group in groups:
        body = json.dumps({"assets": group}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(body) > max_bytes:
            raise RuntimeError("Buyback detail bundle exceeds size bound")
        relative = f"buyback_snapshots/{snapshot_id}/bundles/{hashlib.sha256(body).hexdigest()}.json"
        target = output / "data" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body)
        mapping.update(dict.fromkeys(group, relative))
    (root / snapshot_id / "detail_bundles.json").write_text(
        json.dumps(mapping, ensure_ascii=False, sort_keys=True),
        encoding="utf-8",
    )
    for path in paths:
        path.unlink()
    if not any(details.iterdir()):
        details.rmdir()
    return {
        "packed_details": len(mapping),
        "detail_bundles": len(groups),
        "omitted_snapshots": omitted,
    }


def stamp_asset_versions(output: Path) -> int:
    """Rewrite ``?v=`` on local js/css to a hash of each file's own contents.

    The versions were hand-written, so they only changed when someone
    remembered. A fix to insights-viz.js shipped under a stamp last touched a
    week earlier, and because browsers cache on the full URL including the
    query, returning visitors kept the old file and the fix looked broken.
    Hashing the file means the stamp changes exactly when the asset does — and
    never when it doesn't, so caching still works.
    """
    index = output / "index.html"
    if not index.is_file():
        return 0
    html = index.read_text(encoding="utf-8")
    stamped = 0

    def replace(match: re.Match) -> str:
        nonlocal stamped
        asset = output / match.group("file")
        if not asset.is_file():
            # Leave unknown/remote assets exactly as they were.
            return match.group(0)
        digest = hashlib.sha256(asset.read_bytes()).hexdigest()[:12]
        stamped += 1
        return f'{match.group("attr")}{match.group("file")}?v={digest}"'

    updated = ASSET_QUERY_RE.sub(replace, html)
    if updated != html:
        index.write_text(updated, encoding="utf-8")
    return stamped


def _inside_workspace(path: Path) -> bool:
    try:
        path.resolve().relative_to(ROOT.resolve())
        return True
    except ValueError:
        return False


def _clean_output(output: Path) -> None:
    resolved = output.resolve()
    if not _inside_workspace(resolved) or resolved in {ROOT.resolve(), DEFAULT_SOURCE.resolve()}:
        raise ValueError(f"refusing to clean unsafe output path: {resolved}")
    if resolved.exists():
        shutil.rmtree(resolved)
    resolved.mkdir(parents=True, exist_ok=True)


def _truncate_str(val: object, limit: int) -> object:
    if isinstance(val, str) and len(val) > limit:
        return val[: max(0, limit - 3)] + "..."
    return val


def _slim_insights_profiles(payload: dict, max_comm: int = 220) -> dict:
    """Compact fund_profiles so profiles.json stays well under Cloudflare Pages' 25 MiB limit.

    renderFundDetail only reads lead_summary/themes/risks/catalysts on letters[0]
    and slices commentary to 220 chars; consensusMention only reads ticker, action,
    and commentary (sliced to 280 chars in tooltips) across historical letters.
    """
    fp = payload.get("fund_profiles")
    if not isinstance(fp, dict):
        return payload
    keep_hist_letter = ("quarter", "letter_date", "duplicate_count", "evidence_url", "evidence_label", "positions")
    slim_fp: dict = {}
    for fid, prof in fp.items():
        if not isinstance(prof, dict):
            slim_fp[fid] = prof
            continue
        p2 = dict(prof)
        letters = p2.get("letters")
        if isinstance(letters, list):
            new_letters = []
            for i, lt in enumerate(letters):
                if not isinstance(lt, dict):
                    new_letters.append(lt)
                    continue
                lt2 = dict(lt) if i == 0 else {k: lt[k] for k in keep_hist_letter if k in lt}
                if i == 0 and isinstance(lt2.get("lead_summary"), str):
                    lt2["lead_summary"] = _truncate_str(lt2["lead_summary"], 600)
                if isinstance(lt2.get("positions"), list):
                    new_pos = []
                    for pos in lt2["positions"]:
                        if isinstance(pos, dict):
                            comm = str(pos.get("commentary") or pos.get("thesis") or "")
                            pos2: dict = {"ticker": pos.get("ticker")}
                            if pos.get("action"):
                                pos2["action"] = pos["action"]
                            if comm and max_comm > 0:
                                pos2["commentary"] = _truncate_str(comm, max_comm)
                            new_pos.append(pos2)
                        else:
                            new_pos.append(pos)
                    lt2["positions"] = new_pos
                new_letters.append(lt2)
            p2["letters"] = new_letters
        slim_fp[fid] = p2
    return {**payload, "fund_profiles": slim_fp}


def _slim_insights_tickers(payload: dict, per_ticker_limit: int = 15, max_text: int = 220) -> dict:
    """Compact by_ticker so data/insights/tickers.json fits comfortably under 25 MiB."""
    bt = payload.get("by_ticker")
    if not isinstance(bt, dict):
        return payload
    keep_fields = (
        "title", "claim", "summary", "source", "event_type", "direction", "action",
        "as_of", "date", "quarter", "evidence_ref", "evidence_url", "evidence_label",
        "materiality", "in_base_irr", "confidence",
    )
    slim_bt: dict = {}
    for tk, items in bt.items():
        if isinstance(items, list):
            rows = []
            for it in items[:per_ticker_limit]:
                if isinstance(it, dict):
                    r = {k: it[k] for k in keep_fields if k in it and it[k] is not None}
                    for tf in ("claim", "summary", "title"):
                        if tf in r:
                            r[tf] = _truncate_str(r[tf], max_text)
                    rows.append(r)
            if rows:
                slim_bt[tk] = rows
        else:
            slim_bt[tk] = items
    return {**payload, "by_ticker": slim_bt}


def _slim_oversized_insights_letters(payload: dict, max_summary: int | None = None) -> dict:
    """Drop bulky full-text fields from static letters.json while retaining index & consensus metadata."""
    heavy_fields = {"body", "full_text", "raw_text", "text", "content", "passages", "excerpts", "quotes"}
    slimmed = dict(payload)
    letters = slimmed.get("letter_index")
    if isinstance(letters, list):
        out = []
        for row in letters:
            if isinstance(row, dict):
                r2 = {k: v for k, v in row.items() if k not in heavy_fields}
                if max_summary and isinstance(r2.get("lead_summary"), str):
                    r2["lead_summary"] = _truncate_str(r2["lead_summary"], max_summary)
                out.append(r2)
            else:
                out.append(row)
        slimmed["letter_index"] = out
    return slimmed


def _encode_compact(payload: object) -> bytes:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _compact_data_asset(rel_posix: str, copy_source: Path, size: int, max_file_bytes: int) -> tuple[bytes | None, int]:
    if rel_posix == "data/insights/profiles.json" and (size >= LETTERS_COMPACT_TARGET_BYTES or size >= max_file_bytes):
        raw_doc = json.loads(copy_source.read_bytes())
        for max_comm in (220, 120, 60, 0):
            compact = _encode_compact(_slim_insights_profiles(raw_doc, max_comm=max_comm))
            if len(compact) < max_file_bytes:
                return compact, len(compact)
        return compact, len(compact)
    if rel_posix == "data/insights/tickers.json" and (size >= LETTERS_COMPACT_TARGET_BYTES or size >= max_file_bytes):
        raw_doc = json.loads(copy_source.read_bytes())
        for limit, max_txt in ((15, 220), (8, 160), (4, 120)):
            compact = _encode_compact(_slim_insights_tickers(raw_doc, per_ticker_limit=limit, max_text=max_txt))
            if len(compact) < max_file_bytes:
                return compact, len(compact)
        return compact, len(compact)
    if rel_posix == "data/insights/letters.json" and (size >= LETTERS_COMPACT_TARGET_BYTES or size >= max_file_bytes):
        raw_doc = json.loads(copy_source.read_bytes())
        for max_sum in (None, 280, 140):
            compact = _encode_compact(_slim_oversized_insights_letters(raw_doc, max_summary=max_sum))
            if len(compact) < max_file_bytes:
                return compact, len(compact)
        return compact, len(compact)
    if rel_posix.startswith("data/") and rel_posix.endswith(".json") and size >= max_file_bytes:
        payload = json.loads(copy_source.read_bytes())
        if rel_posix == "data/insights/events.json" and isinstance(payload, dict) and isinstance(payload.get("events_by_ticker"), dict):
            payload = {
                **payload,
                "events_by_ticker": {k: (v[:20] if isinstance(v, list) else v) for k, v in payload["events_by_ticker"].items()},
            }
        compact = _encode_compact(payload)
        return compact, len(compact)
    if rel_posix.startswith("data/") and rel_posix.endswith(".jsonl") and size >= max_file_bytes:
        lines = [ln for ln in copy_source.read_bytes().splitlines() if ln.strip()]
        kept: list[bytes] = []
        total = 0
        for ln in reversed(lines):
            if total + len(ln) + 1 >= max_file_bytes:
                break
            kept.append(ln)
            total += len(ln) + 1
        compact = b"\n".join(reversed(kept)) + (b"\n" if kept else b"")
        return compact, len(compact)
    return None, size


def build(source: Path, output: Path, max_file_bytes: int = MAX_FILE_BYTES) -> dict:
    source = source.resolve()
    output = output.resolve()
    if not (source / "index.html").is_file():
        raise FileNotFoundError(f"missing dashboard index: {source / 'index.html'}")
    restore_managed_input(source, "data/holdings/directory_index.json", include_missing=True)
    private_manifest = overlay_manifest(source)
    # Validate private snapshots before removing any previous deploy artifact.
    restored = {name: private_source(source, name, private_manifest) for name in private_manifest.get("assets", {})}
    _clean_output(output)

    included: list[str] = []
    excluded: list[dict] = []
    for path in sorted(source.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(source)
        rel_posix = rel.as_posix()
        if rel_posix in BUILD_INTERMEDIATES:
            excluded.append({"path": rel_posix, "reason": "dashboard build intermediate"})
            continue
        if any(part in SKIP_DIRS for part in rel.parts):
            excluded.append({"path": rel_posix, "reason": "deployment-control directory"})
            continue
        if _private_static_path(rel_posix):
            excluded.append({"path": rel_posix, "reason": "private account artifact"})
            continue
        if path.name.startswith(".") or path.suffix.lower() not in ALLOWED_SUFFIXES:
            excluded.append({"path": rel_posix, "reason": "outside deliberate static asset allowlist"})
            continue
        if path.suffix.lower() in SKIP_SUFFIXES:
            excluded.append({"path": rel.as_posix(), "reason": "unsupported large-data format"})
            continue
        copy_source = restored.get(rel_posix, path)
        size = copy_source.stat().st_size
        compact = None
        if size > TICKER_SHARD_MAX_BYTES and rel.parts[:-1] == ("data", "tickers") and rel.suffix == ".json":
            compact = compact_ticker_shard(copy_source)
            size = len(compact)
            if size > TICKER_SHARD_MAX_BYTES:
                raise RuntimeError(f"Ticker shard exceeds {TICKER_SHARD_MAX_BYTES / 1e6:.1f} MB after compaction: {rel_posix}")
        if compact is None:
            compact, size = _compact_data_asset(rel_posix, copy_source, size, max_file_bytes)
            if rel_posix == "data/kpi_trends.json" and size >= max_file_bytes:
                raise RuntimeError("KPI trends need sharding before publication")
        if size >= max_file_bytes:
            excluded.append({"path": rel.as_posix(), "reason": f"{size} bytes exceeds artifact limit"})
            continue
        target = output / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if compact is None:
            shutil.copy2(copy_source, target)
        else:
            target.write_bytes(compact)
        included.append(rel_posix)

    # Build status from the actual restored/shipped files, after every source
    # has been copied. A podcast-only publication must not ship an old clock.
    from build_feed_status import write_feed_status
    from build_valuation_review import add_review
    write_feed_status(ROOT, dashboard=output)
    add_review(ROOT, output, max_file_bytes)
    stamped = stamp_asset_versions(output)

    core_path = output / "data" / "core.json"
    manifest_path = output / "data" / "insights" / "manifest.json"
    if not core_path.is_file():
        raise RuntimeError("Cloudflare artifact is missing data/core.json")
    if not manifest_path.is_file():
        raise RuntimeError("Cloudflare artifact is missing data/insights/manifest.json")
    manifest_doc = json.loads(manifest_path.read_text(encoding="utf-8"))
    for shard_rel in (manifest_doc.get("shards") or {}).values():
        if isinstance(shard_rel, str) and ((source / shard_rel).is_file() or shard_rel in restored):
            if not (output / shard_rel).is_file():
                raise RuntimeError(f"Cloudflare artifact dropped required insights shard: {shard_rel}")
    core = json.loads(core_path.read_text(encoding="utf-8"))
    ticker_count = len(core.get("tickers") or [])
    shard_count = len(list((output / "data" / "tickers").glob("*.json")))
    if shard_count < ticker_count:
        raise RuntimeError(f"Cloudflare artifact has {shard_count} ticker shards for {ticker_count} rows")
    leaked = [path.relative_to(output).as_posix() for path in output.rglob("*") if path.is_file() and _private_static_path(path.relative_to(output).as_posix())]
    if leaked:
        raise RuntimeError(f"Cloudflare artifact contains private account files: {sorted(leaked)}")

    headers = (
        "/*\n"
        "  X-Content-Type-Options: nosniff\n"
        "  Referrer-Policy: strict-origin-when-cross-origin\n"
        "  Permissions-Policy: camera=(), microphone=(), geolocation=()\n"
        "\n"
        "/data/*\n"
        "  Cache-Control: private, no-store\n"
    )
    (output / "_headers").write_text(headers, encoding="utf-8")
    # Static data, JS bundles, guessed paths and preview hosts MUST all invoke middleware.
    (output / "_routes.json").write_text(json.dumps({"version": 1, "include": ["/*"], "exclude": []}) + "\n", encoding="utf-8")
    buyback = pack_published_buyback_details(output)
    coverage = pack_coverage_packets(output)

    report = {
        "source": source.as_posix(),
        "output": output.as_posix(),
        "ticker_count": ticker_count,
        "ticker_shard_count": shard_count,
        "included_file_count": len(included),
        "excluded_file_count": len(excluded),
        "asset_versions_stamped": stamped,
        "restored_private_assets": len(restored),
        "private_static_paths": sorted(PRIVATE_STATIC_PATHS),
        "coverage_packets": coverage,
        "packed_buyback_details": buyback["packed_details"],
        "buyback_detail_bundles": buyback["detail_bundles"],
        "omitted_buyback_snapshots": buyback["omitted_snapshots"],
        "excluded": excluded,
    }
    (output / "cloudflare-artifact-manifest.json").write_text(
        json.dumps(report, indent=2) + "\n",
        encoding="utf-8",
    )
    final_files = sum(1 for path in output.rglob("*") if path.is_file())
    print(
        f"Cloudflare Pages artifact: {final_files} files, "
        f"{ticker_count} tickers, {len(excluded)} oversized/control files omitted, "
        f"{buyback['packed_details']} buyback histories in {buyback['detail_bundles']} bundles, "
        f"{len(buyback['omitted_snapshots'])} unpublished buyback snapshots omitted, "
        f"{coverage['packets']} coverage packets in {coverage['bundles']} bundles, "
        f"{stamped} asset versions content-stamped"
    )
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--max-file-mb", type=float, default=20.0)
    args = parser.parse_args()
    build(args.source, args.output, int(args.max_file_mb * 1024 * 1024))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
