"""Build filing timelines using acceptance timestamps and preserved SEC evidence."""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, datetime
from hashlib import sha256
from urllib.parse import quote, urljoin, urlsplit

from .common import ET, iso_time, parse_timestamp, read_json, write_json
from .extract import (
    FACT_GROUP_FORMS,
    IPO_FORMS,
    REGISTRATION_FORMS,
    document,
    parse_filing,
)
from .sources import SEC_ARCHIVES, SEC_DATA, SPAC_NAME, PublicDataError

PARSE_VERSION = "10"
CLOSING_PARSE_VERSION = "11"
CURRENT_REPORTS = {"8-K", "8-K/A", "6-K", "25-NSE", "15-12G"}
CAPTURE_FORMS = (
    IPO_FORMS
    | FACT_GROUP_FORMS
    | REGISTRATION_FORMS
    | CURRENT_REPORTS
    | {"EFFECT", "425"}
)
TRUST_TAGS = {
    "AssetsHeldInTrustNoncurrent",
    "AssetsHeldInTrust",
    "CashAndInvestmentsHeldInTrustAccount",
    "InvestmentsHeldInTrustAccount",
    "CashHeldInTrustAccount",
}
XBRL_SHARE_TAGS = {
    "ClassAOrdinarySharesSubjectToPossibleRedemption",
    "OrdinarySharesSubjectToPossibleRedemption",
    "PublicSharesSubjectToPossibleRedemption",
    "CommonStockSharesSubjectToPossibleRedemption",
}


def submissions(cache, cik, *, not_before=None):
    return cache.data(
        f"{SEC_DATA}/submissions/CIK{int(cik):010d}.json",
        ttl=3600,
        not_before=not_before,
    )[0]


def to_filings(cik: str, columns: dict):
    rows = []
    for i, accession in enumerate(columns.get("accessionNumber", [])):
        form = columns["form"][i]
        if form not in CAPTURE_FORMS:
            continue
        filed = columns["filingDate"][i]
        raw = columns.get("acceptanceDateTime", [])
        filename = columns.get("primaryDocument", [])
        if len(raw) <= i or not raw[i] or len(filename) <= i or not filename[i]:
            continue
        try:
            accepted = parse_timestamp(raw[i])
        except ValueError:
            # SEC older submission chunks can contain a naive EDGAR acceptance clock.
            try:
                accepted = datetime.fromisoformat(raw[i]).replace(tzinfo=ET)
            except ValueError:
                continue
        date_column = columns.get("reportDate", [])
        item_column = columns.get("items", [])
        path = f"{SEC_ARCHIVES}/data/{int(cik)}/{accession.replace('-', '')}/{quote(filename[i], safe='/')}"
        if not re.fullmatch(r"\d{10}-\d{2}-\d{6}", accession) or ".." in filename[
            i
        ].split("/"):
            continue
        rows.append(
            {
                "filed": filed,
                "period": date_column[i] or None if len(date_column) > i else None,
                "items": item_column[i] or "" if len(item_column) > i else "",
                "source": {
                    "form": form,
                    "accession": accession,
                    "source_url": path,
                    "accepted_at": iso_time(accepted),
                    "classification": "FACT",
                },
            }
        )
    return rows


def parse_cached(cache, filing, *, refresh=False):
    url = filing["source"]["source_url"]
    raw, _ = cache.get(url)
    form = filing["source"]["form"]
    items = filing.get("items", "")
    closing_candidate = form == "6-K" or (
        form in {"8-K", "8-K/A"} and (not items or "2.01" in items or "5.06" in items)
    )
    parser = CLOSING_PARSE_VERSION if closing_candidate else PARSE_VERSION
    version = sha256(f"{parser}:{url}:{sha256(raw).hexdigest()}".encode()).hexdigest()
    path = cache.directory / "parsed" / f"{version}.json"
    if not refresh and (record := read_json(path)) is not None:
        return record
    record = parse_filing(raw.decode("utf-8", errors="replace"), filing)
    write_json(path, record)
    return record


def agreements(cache, prospectus):
    """Find a filed rights or warrant agreement in its accession's exhibit table."""
    src = prospectus["source"]
    root = src["source_url"].rsplit("/", 1)[0]
    index_url = f"{root}/{src['accession']}-index.htm"
    index, _ = cache.get(index_url)
    index = index.decode("utf-8", "replace")
    for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", index, re.DOTALL | re.IGNORECASE):
        label, _ = document(row)
        match = re.search(r"\b(rights|warrant)\s+agreement\b", label, re.IGNORECASE)
        href = re.search(r"<a\b[^>]*\bhref=['\"]([^'\"]+)", row, re.IGNORECASE)
        if (
            not match
            or not href
            or not re.search(r"\bEX-4(?:\.\d+)?\b", label, re.IGNORECASE)
        ):
            continue
        url = urljoin(index_url, href[1])
        if not url.startswith(root + "/") or ".." in urlsplit(url).path.split("/"):
            continue
        yield {
            **prospectus,
            "agreement_type": match[1].lower(),
            "source": {**src, "form": "EX-4", "source_url": url},
        }


def read_timeline(
    cache,
    cik,
    cutoff,
    *,
    profile=None,
    historical=False,
    first_year=None,
    component_tickers=None,
):
    profile = profile or submissions(cache, cik)
    filing_map = profile["filings"]
    rows = to_filings(cik, filing_map["recent"])
    profiles = filing_map.get("files", [])
    if historical or not any(row["source"]["form"] == "424B4" for row in rows):
        for chunk in profiles:
            if not first_year or int(chunk["filingTo"][:4]) >= first_year:
                archived, _ = cache.data(
                    f"{SEC_DATA}/submissions/{quote(chunk['name'])}", ttl=None
                )
                rows += to_filings(cik, archived)
    rows = [
        row for row in rows if parse_timestamp(row["source"]["accepted_at"]) <= cutoff
    ]
    rows.sort(
        key=lambda row: (row["source"]["accepted_at"], row["source"]["accession"])
    )
    selected = []
    for row in rows:
        form = row["source"]["form"]
        if (
            form in {"8-K", "8-K/A"}
            and row["items"]
            and not re.search(
                r"\b(?:1\.01|1\.02|2\.01|3\.01|5\.06|5\.07|7\.01|8\.01)\b", row["items"]
            )
        ):
            continue
        selected.append(row)
    # All IPO terms are point-in-time. A live run needs at most the filings
    # describing the shell and its first few years, plus the closing evidence.
    ipo_filings = [row for row in selected if row["source"]["form"] == "424B4"]
    early_candidates = [row for row in selected if row["source"]["form"] in IPO_FORMS]
    if not historical:
        prelim = [row for row in early_candidates if row["source"]["form"] != "424B4"]
        skip = {row["source"]["accession"] for row in prelim[:-1]}
        last_communications = [
            row["source"]["accession"]
            for row in selected
            if row["source"]["form"] == "425"
        ][-3:]
        selected = [
            row
            for row in selected
            if row["source"]["accession"] not in skip
            and (
                row["source"]["form"] != "425"
                or row["source"]["accession"] in last_communications
            )
        ]
    records = []
    errors = []
    first_year = first_year or 2009
    closed_date = None
    liquidated = False

    for filing in selected:
        if int(filing["filed"][:4]) < first_year:
            continue
        form = filing["source"]["form"]
        items = filing["items"]
        delisting = form in {"25-NSE", "15-12G"} or "3.01" in items
        if liquidated and not delisting:
            continue
        if closed_date and not delisting:
            if (
                historical
                and (date.fromisoformat(filing["filed"]) - closed_date).days > 250
            ):
                continue
            if form in FACT_GROUP_FORMS | IPO_FORMS | REGISTRATION_FORMS | {
                "425",
                "EFFECT",
            }:
                continue
            if form in {"8-K", "8-K/A"} and items and "8.01" not in items:
                continue
        try:
            record = parse_cached(cache, filing)
            records.append(record)
            for event in record["events"]:
                if event["kind"] == "deal_closed" and closed_date is None:
                    closed_date = date.fromisoformat(event["date"])
                elif event["kind"] == "liquidated":
                    liquidated = True
        except PublicDataError as exc:
            errors.append(
                {
                    "accession": filing["source"]["accession"],
                    "form": filing["source"]["form"],
                    "accepted_at": filing["source"]["accepted_at"],
                    "error": str(exc),
                }
            )
    if ipo_filings and component_tickers and not historical:
        latest_prospectus = next(
            (row for row in reversed(records) if row["source"]["form"] == "424B4"), None
        )
        if latest_prospectus:
            terms = latest_prospectus["terms"]
            need_right = component_tickers.get("right") and not terms["right_fraction"]
            need_warrant = component_tickers.get("warrant") and (
                not terms["warrant_strike"] or not terms["triggers"]
            )
            if need_right or need_warrant:
                try:
                    for agreement in agreements(cache, latest_prospectus):
                        if (
                            agreement["agreement_type"] == "rights"
                            and need_right
                            or agreement["agreement_type"] == "warrant"
                            and need_warrant
                        ):
                            records.append(parse_cached(cache, agreement))
                except PublicDataError as exc:
                    errors.append(
                        {
                            "accession": latest_prospectus["source"]["accession"],
                            "form": "EX-4",
                            "accepted_at": latest_prospectus["source"]["accepted_at"],
                            "error": str(exc),
                        }
                    )
    return records, rows, errors


def with_xbrl(cache, cik, records):
    """Join trust-specific USD tags to the exact periodic accession and period."""
    facts, _ = cache.data(f"{SEC_DATA}/api/xbrl/companyfacts/CIK{cik}.json", ttl=3600)
    reported = defaultdict(dict)
    for namespace in facts.get("facts", {}).values():
        for tag, detail in namespace.items():
            if tag in TRUST_TAGS:
                role, unit = "assets", "USD"
            elif tag in XBRL_SHARE_TAGS:
                role, unit = "public_shares", "shares"
            else:
                continue
            for fact in detail.get("units", {}).get(unit, []):
                if "start" not in fact and fact.get("val") is not None:
                    reported[(fact.get("accn"), fact.get("end"))][role] = fact["val"]
    for record in records:
        if not record.get("period") or record["source"]["form"] not in FACT_GROUP_FORMS:
            continue
        values = reported.get((record["source"]["accession"], record["period"]))
        if not values:
            continue
        trust = record.get("trust") or {"assets_as_of": record["period"]}
        for name, value in values.items():
            trust[name] = value
        if trust.get("assets") and trust.get("public_shares"):
            value = trust["assets"] / trust["public_shares"]
            if 3 <= value <= 40:
                trust.update(
                    per_share=value,
                    basis="filed trust assets / filed redeemable public shares",
                )
        trust["xbrl"] = True
        record["trust"] = trust
    return records


def ipo_prospectus(cache, cik, index_row, profile):
    """Check a candidate from the historical master index by accession, not current listings."""
    rows = to_filings(cik, profile["filings"]["recent"])
    accession = index_row["accession"]
    prospectus = next(
        (row for row in rows if row["source"]["accession"] == accession), None
    )
    if not prospectus:
        for chunk in profile["filings"].get("files", []):
            if chunk["filingFrom"] <= index_row["date"] <= chunk["filingTo"]:
                data, _ = cache.data(f"{SEC_DATA}/submissions/{quote(chunk['name'])}")
                prospectus = next(
                    (
                        row
                        for row in to_filings(cik, data)
                        if row["source"]["accession"] == accession
                    ),
                    None,
                )
                if prospectus:
                    break
    if not prospectus:
        return None
    record = parse_cached(cache, prospectus)
    t = record["terms"]
    if not t["is_blank_check"] and not (
        str(profile.get("sic")) == "6770" and SPAC_NAME.search(index_row["name"])
    ):
        return None
    # Secondary or operating-company prospectuses need an IPO-security cover.
    if not (t.get("ipo_units") or t["has_right"] or t["has_warrant"]):
        return None
    return record
