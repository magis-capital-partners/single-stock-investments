"""Discover the historical SPAC population independently of today's listings."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime

from .common import ET, iso_time, write_json
from .edgar import ipo_prospectus, read_timeline, submissions, with_xbrl
from .sources import PublicDataError, full_index
from .timeline import issuer_state, outcome_seed

INDEX_FORMS = {"424B4"}
PILOT_FILTER = re.compile(r"\b(?:acquisition|blank check|merger|spac)\b", re.IGNORECASE)


def master_rows(cache, start, cutoff):
    today = datetime.now(ET).date()
    by_cik = defaultdict(list)
    errors = []
    quarters = []
    for year in range(start, cutoff.year + 1):
        for quarter in range(1, 5):
            if date(year, (quarter - 1) * 3 + 1, 1) > cutoff:
                break
            try:
                rows = full_index(cache, year, quarter, today)
                quarters.append(f"{year}-Q{quarter}")
            except PublicDataError as exc:
                errors.append({"year": year, "quarter": quarter, "error": str(exc)})
                continue
            for row in rows:
                if row["form"] in INDEX_FORMS and row["date"] <= cutoff.isoformat():
                    by_cik[row["cik"]].append(row)
    return by_cik, quarters, errors


def collect_census(cache, output, start, cutoff, workers, limit=None):
    through = cutoff.astimezone(ET).date()
    all_groups, quarters, errors = master_rows(cache, start, through)
    candidates = sorted(
        all_groups.values(), key=lambda group: (group[0]["date"], group[0]["cik"])
    )
    if not candidates:
        raise PublicDataError("Historical EDGAR indexes yielded no IPO candidates")
    if limit is not None:
        # The pilot samples across vintage years. Full mode checks all issuers.
        years = defaultdict(list)
        for group in candidates:
            if any(PILOT_FILTER.search(row["name"]) for row in group):
                years[group[0]["date"][:4]].append(group)
        candidates = [
            groups[i]
            for i in range(max(map(len, years.values()), default=0))
            for groups in years.values()
            if len(groups) > i
        ][:limit]

    def resolve(group):
        cik = group[0]["cik"]
        try:
            profile = submissions(cache, cik)
            first = None
            origin = None
            for item in group:
                record = ipo_prospectus(cache, cik, item, profile)
                if record:
                    first, origin = record, item
                    break
            if first is None:
                return None, [], "non_spac_or_unverified"
            year = int(origin["date"][:4])
            records, _, gaps = read_timeline(
                cache, cik, cutoff, profile=profile, historical=True, first_year=year
            )
            try:
                with_xbrl(cache, cik, records)
            except PublicDataError as exc:
                if "HTTP 404" not in str(exc):
                    gaps.append(
                        {
                            "accession": None,
                            "form": "companyfacts",
                            "accepted_at": None,
                            "error": str(exc),
                        }
                    )
            candidate = {
                "cik": cik,
                "name": origin["name"],
                "venue": None,
                "base": first["terms"].get("tickers", {}).get("common") or cik,
            }
            state = issuer_state(candidate, records, cutoff, gaps)
            result = {
                "candidate": candidate,
                "ipo_filing": first["source"],
                "vintage": year,
                "records": records,
                "gaps": gaps,
                "outcome_seed": outcome_seed(state),
                "outcome": state["status"],
                "has_right": state["has_right"],
                "has_warrant": state["has_warrant"],
                "ipo_date": state["ipo_date"],
                "delisted": bool(state["delisting_notice"]),
            }
            return result, [], "confirmed_spac"
        except PublicDataError as exc:
            return None, [{"cik": cik, "error": str(exc)}], "data_unavailable"

    counts = Counter()
    issuers = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for i, (result, failures, category) in enumerate(
            pool.map(resolve, candidates), 1
        ):
            counts[category] += 1
            errors.extend(failures)
            if result:
                issuers.append(result)
            if i % 50 == 0 or i == len(candidates):
                print(
                    f"Historical IPO candidates checked: {i}/{len(candidates)} · {len(issuers)} SPACs",
                    flush=True,
                )
    if not issuers:
        raise PublicDataError(
            "No historical SPACs were verified in the selected SEC indexes"
        )
    census = {
        "schema_version": "spac_census.v1",
        "start": start,
        "cutoff": iso_time(cutoff),
        "quarters": quarters,
        "index_ipo_ciks": len(all_groups),
        "examined_ciks": len(candidates),
        "counts": dict(counts),
        "errors": errors,
        "pilot": limit is not None,
        "issuers": issuers,
        "outcome_seed": [row["outcome_seed"] for row in issuers if row["outcome_seed"]],
    }
    write_json(output, census)
    return census
