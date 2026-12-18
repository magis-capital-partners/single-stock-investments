#!/usr/bin/env python3
"""Refresh KPI ledger actuals from theme/valuation/derived sources.

  python _system/scripts/check_kpi_ledger.py
  python _system/scripts/check_kpi_ledger.py --write
  python _system/scripts/check_kpi_ledger.py --write --mark-auto

Does not edit valuation.json. --mark-auto sets pass/fail from numeric gates;
Automated checks age from source dates. Manual checks age from owner review.

With --queue-reviews, opens `_system/reviews/pending/world_model_review_{TICKER}_{date}.md`
for any fail status (soft gate; does not touch IRR).
"""
from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from atomic_io import semantic_text_sha256, write_text_if_changed  # noqa: E402
import world_model_common as wm  # noqa: E402

REVIEWS = wm.ROOT / "_system" / "reviews" / "pending"


def queue_fail_reviews(ticker: str, ledger: dict) -> Path | None:
    fails = [
        k for k in (ledger.get("kpis") or [])
        if k.get("status") in {"fail", "stale"}
    ]
    if not fails:
        return None
    REVIEWS.mkdir(parents=True, exist_ok=True)
    today = date.today().isoformat()
    path = REVIEWS / f"world_model_review_{ticker}_{today}.md"
    lines = [
        f"# World Model review — {ticker} ({today})",
        "",
        "Auto-opened by `check_kpi_ledger.py --queue-reviews` on KPI **fail**.",
        "Context only — do **not** edit `implied_return` here.",
        "",
        "## KPI fails",
        "",
    ]
    for k in fails:
        binds = k.get("binds_to") or {}
        lines.append(
            f"- [ ] `{k.get('kpi_id')}` → `{binds.get('valuation_path') or 'stance-only'}` "
            f"— annotate assumption under [HUMAN REVIEW]"
        )
    lines += [
        "",
        "## Promotion (optional)",
        "",
        f"Template: `_system/reviews/templates/world_model_promote.md` → "
        f"`world_model_promote_{ticker}_{today}.md`",
        "",
    ]
    body = "\n".join(lines) + "\n"
    new_sem = semantic_text_sha256(body)
    existing = sorted(REVIEWS.glob(f"world_model_review_{ticker}_*.md"))
    for prev in reversed(existing):
        try:
            if semantic_text_sha256(prev.read_text(encoding="utf-8", errors="ignore")) == new_sem:
                for extra in existing:
                    if extra != prev:
                        extra.unlink(missing_ok=True)
                return prev
        except OSError:
            continue
    write_text_if_changed(path, body)
    for prev in existing:
        if prev != path:
            prev.unlink(missing_ok=True)
    return path


def refresh_kpi(ticker: str, kpi: dict, *, mark_auto: bool) -> bool:
    today = date.today()
    source = str(kpi.get("source") or "")
    automatic = source.startswith(("theme:", "valuation:", "derived:", "operating:"))
    actual = kpi.get("actual") if isinstance(kpi.get("actual"), dict) else {}
    changed = False
    if automatic:
        max_age = wm.STALE_DAYS
        available = True
        if source.startswith("theme:"):
            series = wm.theme_series_lookup(source.split(":", 1)[1]) or {}
            value, as_of = series.get("latest"), series.get("as_of")
            available = series.get("stale") is False and not series.get("error")
            max_age = series.get("staleness_max_days", max_age)
        else:
            value, as_of = wm.resolve_source_actual(source, ticker)
            if source.startswith("operating:"):
                max_age = (kpi.get("tci_binding") or {}).get("maximum_age_days") or 160

        # Check the release we just read. An old review date must not delay a
        # valid recovery by one run, nor may a retry renew an expired period.
        observed = wm.parse_as_of(as_of)
        age_anchor = observed
        if source.startswith("theme:") and series.get("period_end"):
            from calendar import monthrange
            end = wm.parse_as_of(series["period_end"])
            if not observed or observed.day!=1 or end!=observed.replace(day=monthrange(observed.year,observed.month)[1]):
                available = False
            else:
                age_anchor = end
        valid = observed is not None and observed <= today and value is not None
        if valid and (actual.get("value") != value or actual.get("as_of") != as_of):
            actual = kpi["actual"] = {"value": value, "as_of": as_of}
            changed = True
        fresh = (valid and available and isinstance(max_age, (int, float))
                 and 0 <= (today - age_anchor).days <= max_age)
        if fresh and (changed or mark_auto) and kpi.get("last_checked") != today.isoformat():
            kpi["last_checked"] = today.isoformat()
            changed = True
    else:
        # Reclassifying manual evidence does not count as another review.
        last = wm.parse_as_of(kpi.get("last_checked"))
        fresh = (last is not None and 0 <= (today - last).days <= wm.STALE_DAYS
                 and kpi.get("status") != "stale")

    if mark_auto:
        status = wm.eval_expected(kpi.get("expected"), actual.get("value")) if fresh else "stale"
        if status != kpi.get("status"):
            kpi["status"] = status
            changed = True
    return changed


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("tickers", nargs="*", help="Limit to these tickers")
    ap.add_argument("--write", action="store_true", help="Write updated ledgers")
    ap.add_argument(
        "--mark-auto",
        action="store_true",
        help="Set status from numeric expected gates (and stale gates)",
    )
    ap.add_argument(
        "--queue-reviews",
        action="store_true",
        help="Open pending World Model review files for KPI fails",
    )
    ap.add_argument("--refresh-filings",action="store_true",help="Verify supported SEC disclosure metrics")
    args = ap.parse_args()
    if args.refresh_filings:
        from context_filings import APLD_KEYS, KEYS, refresh_apld, update_ledger
    wanted = set(args.tickers) if args.tickers else None

    updated = 0
    queued = 0
    for ticker, path, ledger in wm.iter_kpi_ledgers():
        if wanted and ticker not in wanted:
            continue
        is_apld = args.refresh_filings and ticker == "APLD"
        changed_any = refresh_apld(ledger.get("kpis") or [], date.today()) if is_apld else False
        for kpi in ledger.get("kpis") or []:
            if is_apld and kpi.get("kpi_id") in APLD_KEYS:
                continue
            if args.refresh_filings and KEYS.get(ticker)==kpi.get("kpi_id"):
                changed_any = update_ledger(ticker,kpi,date.today()) or changed_any
            elif refresh_kpi(ticker, kpi, mark_auto=args.mark_auto):
                changed_any = True
        if changed_any:
            ledger["as_of"] = date.today().isoformat()
            ledger["summary"] = wm.summarize_statuses(ledger.get("kpis") or [])
            print(f"{ticker}: refreshed ({ledger['summary']})")
            if args.write:
                wm.write_json(path, ledger)
                updated += 1
            else:
                print(f"  (dry-run; pass --write to save {path.relative_to(wm.ROOT)})")
        else:
            print(f"{ticker}: no changes")
        if args.queue_reviews:
            # Re-read statuses after mark_auto
            q = queue_fail_reviews(ticker, ledger)
            if q:
                print(f"{ticker}: queued {q.relative_to(wm.ROOT)}")
                queued += 1
    if args.write:
        print(f"check_kpi_ledger: wrote {updated} ledger(s)")
    if args.queue_reviews:
        print(f"check_kpi_ledger: queued {queued} review(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
