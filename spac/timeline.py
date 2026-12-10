"""Point-in-time issuer state, deal history and sponsor grouping."""

from __future__ import annotations

import re
from calendar import monthrange
from collections import Counter
from datetime import date

from .common import ET, parse_timestamp
from .extract import FACT_GROUP_FORMS, IPO_FORMS

TERMINAL = {"closed", "terminated", "liquidated"}
SIGNED = {"announced", "vote_set", "approved"}
TICKER_ROLES = ("common", "unit", "right", "warrant")


def add_months(day, count):
    initial = date.fromisoformat(day)
    year, month = divmod(initial.month - 1 + count, 12)
    year += initial.year
    return date(
        year, month + 1, min(initial.day, monthrange(year, month + 1)[1])
    ).isoformat()


def issuer_state(candidate, records, cutoff, errors=()):
    """Rebuild from the filing vintage alone. Later outcomes are never input facts."""
    cik = candidate["cik"]
    known = sorted(
        (
            row
            for row in records
            if parse_timestamp(row["source"]["accepted_at"]) <= cutoff
        ),
        key=lambda row: (
            row["source"]["accepted_at"],
            row["source"]["accession"],
            row["source"]["source_url"],
        ),
    )
    day = cutoff.astimezone(ET).date().isoformat()
    facts, docs, tickers = {}, {}, dict.fromkeys(TICKER_ROLES)
    events, extensions, redemptions, deals = [], [], [], []
    t, trust, deal, registration = {}, {}, {}, {}
    status, legacy_status = "unknown", "no_deal_announced"
    ipo_date = deadline = deadline_basis = peak = last_notice = going_concern = None
    original_right = original_warrant = False
    ticker_history = []

    def observe_tickers(values, source):
        for role, symbol in values.items():
            if symbol and tickers.get(role) != symbol:
                tickers[role] = symbol
                ticker_history.append(
                    {"role": role, "ticker": symbol, "source": source}
                )

    for record in known:
        source = record["source"]
        form = source["form"]
        if form in IPO_FORMS:
            data = record.get("terms", {})
            if not data.get("is_blank_check") and t:
                continue
            if data:
                t = data.copy()
                facts["terms"] = source
                for group, condition in (
                    ("rights", t.get("right_fraction") is not None),
                    (
                        "warrants",
                        t.get("warrant_strike") is not None or t.get("triggers"),
                    ),
                    ("sponsor", t.get("sponsor")),
                ):
                    if condition:
                        facts[group] = source
                    else:
                        facts.pop(group, None)
                original_right |= data.get("has_right", False)
                original_warrant |= data.get("has_warrant", False)
                observe_tickers(data.get("tickers", {}), source)
                if data.get("is_blank_check") and status == "unknown":
                    status = "searching"
                    facts["status"] = source
            if form == "424B4" and data:
                docs["prospectus"] = source
        elif form == "EX-4" and record.get("terms"):
            exhibit = record["terms"]
            family = record.get("agreement_type")
            fields = (
                (
                    "right_fraction",
                    "conversion_automatic",
                    "conversion_requires_action",
                    "conversion_no_additional_cash",
                    "fractional_rounding",
                )
                if family == "rights"
                else ("warrant_strike", "warrant_term", "triggers", "warrants_per_unit")
            )
            filled = False
            for field in fields:
                value = exhibit.get(field)
                if value is not None and value != []:
                    if t.get(field) not in (None, [], value):
                        t["terms_conflict"] = True
                    elif t.get(field) in (None, []):
                        t[field] = value
                        filled = True
            if filled:
                facts[
                    "rights_agreement" if family == "rights" else "warrant_agreement"
                ] = source
        if status not in {"closed", "liquidated"}:
            observe_tickers(record.get("tickers", {}), source)

        if form in FACT_GROUP_FORMS:
            if form.startswith(("10-K", "10-Q")):
                docs["periodic"] = source
                going_concern = record.get("going_concern")
                facts["financial_condition"] = source
            if record.get("trust") and status not in {"closed", "liquidated"}:
                value = record["trust"].copy()
                assets, shares = value.get("assets"), value.get("public_shares")
                if assets is not None:
                    peak = max(peak or 0, assets)
                if assets is not None and shares:
                    per_share = assets / shares
                    if 1 <= per_share <= 100 and value.get("per_share") is None:
                        value.update(
                            per_share=per_share,
                            basis="filed trust assets / filed redeemable public shares",
                        )
                if value.get("per_share") is not None or (
                    not trust.get("per_share")
                    and (assets is not None or shares is not None)
                ):
                    trust = value
                    facts["trust"] = source
            explicit = record.get("deadline")
            if explicit and not any(
                event.get("new_deadline") and explicit < event["new_deadline"]
                for event in extensions
            ):
                deadline, deadline_basis = (
                    explicit,
                    "explicit periodic or proxy disclosure",
                )
                facts["deadline"] = source

        if form == "425":
            docs["latest_425"] = source
        for parsed_event in record.get("events", []):
            event = {
                **parsed_event,
                "known_date": parse_timestamp(source["accepted_at"])
                .astimezone(ET)
                .date()
                .isoformat(),
            }
            kind = event["kind"]
            if kind == "ipo_closed" and not ipo_date:
                ipo_date = event["date"]
                facts["ipo"] = source
                if event.get("units") and event.get("deposit"):
                    per_share = event["deposit"] / event["units"]
                    if 3 <= per_share <= 40:
                        trust = {
                            "per_share": per_share,
                            "basis": "filed IPO trust funding / public units",
                            "assets": event["deposit"],
                            "public_shares": event["units"],
                            "assets_as_of": ipo_date,
                        }
                        peak = max(peak or 0, event["deposit"])
                        facts["trust"] = source
                if status == "unknown":
                    status = "searching"
                    facts["status"] = source
            elif kind == "loi" and status in {"unknown", "searching", "terminated"}:
                legacy_status = "loi_mentioned_no_bca"
                deal = {**deal, "loi": event}
            elif kind == "bca_signed" and status not in {"closed", "liquidated"}:
                same_deal = deal.get("bca_date") == event["date"] or (
                    event.get("target") and deal.get("target") == event["target"]
                )
                if (
                    (event.get("amendment") or same_deal)
                    and deal.get("bca_accession")
                    and status in SIGNED
                ):
                    event["kind"] = "bca_amended"
                    deal["amendment"] = event
                    for field in ("min_cash", "outside_date"):
                        if event.get(field) is not None:
                            deal[field] = event[field]
                    if event.get("min_cash") is not None:
                        deal["min_cash_source"] = source
                else:
                    deal = {
                        "spac_id": cik,
                        "deal_id": source["accession"],
                        "target": event["target"],
                        "target_name": event["target"],
                        "target_source": source if event["target"] else None,
                        "bca_date": event["date"],
                        "bca_signed_date": event["date"],
                        "bca_accession": source["accession"],
                        "bca_source_url": source["source_url"],
                        "bca_source": source,
                        "min_cash": event["min_cash"],
                        "min_cash_source": source
                        if event["min_cash"] is not None
                        else None,
                        "outside_date": event["outside_date"],
                        "outcome": "pending",
                    }
                    deals.append(deal)
                    registration = {}
                    status, legacy_status = "announced", "signed_bca"
                    facts["status"] = source
            elif kind == "registration_filed" and status in SIGNED:
                registration.update(
                    form=form,
                    date=event["date"],
                    first=registration.get("first", event["date"]),
                    accession=source["accession"],
                    filing_source=source,
                )
                deal["registration"] = registration
                if status == "announced":
                    legacy_status = "signed_bca_registration_filed"
            elif kind == "s4_effective" and status in SIGNED and registration:
                registration.update(effective=event["date"], effective_source=source)
            elif kind == "vote_scheduled" and status in SIGNED:
                deal.update(
                    vote_date=event["date"],
                    redemption_deadline=event["redemption_deadline"],
                    vote_source=source,
                )
                status = "vote_set"
                legacy_status = (
                    "vote_scheduled_or_held"
                    if event["date"] >= day
                    else "vote_date_passed_check_close"
                )
                facts["status"] = source
            elif kind in {
                "extension_voted",
                "extension_funded",
                "extension_funded_month",
            }:
                if kind == "extension_funded_month":
                    program = next(
                        (
                            item
                            for item in reversed(extensions)
                            if item.get("authorized_until")
                            and item.get("extension_max_months")
                            and item["extension_max_months"] >= event["funded_month"]
                        ),
                        None,
                    )
                    if program:
                        new_deadline = add_months(
                            program["authorized_until"],
                            event["funded_month"] - program["extension_max_months"],
                        )
                        event.update(
                            new_deadline=new_deadline,
                            program_source=program["source"],
                            date_estimated=True,
                        )
                extensions.append(event)
                if event.get("new_deadline"):
                    deadline = event["new_deadline"]
                    deadline_basis = (
                        "funded month of approved extension program"
                        if event.get("date_estimated")
                        else "filed extension funding"
                        if kind == "extension_funded"
                        else "approved extension vote"
                    )
                    facts["deadline"] = source
                    if event.get("program_source"):
                        facts["deadline_terms"] = event["program_source"]
            elif kind == "deal_approved" and status in SIGNED:
                status, legacy_status = "approved", "vote_scheduled_or_held"
                deal.update(vote_date=event["date"], vote_source=source)
                facts["status"] = source
            elif kind == "bca_terminated" and status not in {"closed", "liquidated"}:
                status, legacy_status = "terminated", "bca_terminated"
                deal.update(
                    terminated_date=event["date"],
                    termination=event,
                    outcome="terminated",
                    outcome_source=source,
                )
                facts["status"] = source
            elif kind == "deal_closed" and status not in {"closed", "liquidated"}:
                if status == "terminated":
                    registration = {}
                    deal = {
                        "spac_id": cik,
                        "deal_id": source["accession"],
                        "outcome": "pending",
                    }
                    deals.append(deal)
                status = legacy_status = "closed"
                deal.update(
                    closed_date=event["date"],
                    close_source=source,
                    outcome="closed",
                    outcome_source=source,
                )
                for field in (
                    "post_close_ticker",
                    "post_close_warrant_ticker",
                    "float_shares",
                    "lockup_expiry",
                ):
                    if event.get(field) is not None:
                        deal[field] = event[field]
                facts["status"] = source
            elif kind == "liquidated":
                status, legacy_status = "liquidated", "liquidation_announced"
                deal.update(
                    liquidation_date=event["date"],
                    liquidation=event,
                    outcome="liquidated",
                    outcome_source=source,
                )
                facts["status"] = source
            elif kind == "delisting_notice":
                last_notice = event
                facts["listing"] = source
            if kind in {"extension_voted", "redemption_results", "deal_approved"}:
                shares, redeemed = (
                    trust.get("public_shares"),
                    event.get("redeemed_shares"),
                )
                if (
                    event.get("redeemed_pct") is None
                    and shares
                    and redeemed is not None
                    and redeemed <= shares
                    and (trust.get("assets_as_of") or "") < event["date"]
                ):
                    event["redeemed_pct"] = redeemed / shares
                    event["percent_basis"] = (
                        "INFERENCE: redeemed shares / last disclosed redeemable public shares"
                    )
                    event["denominator_source"] = facts.get("trust")
                if kind == "redemption_results":
                    redemptions.append(event)
                if (kind == "deal_approved" or event.get("is_deal_vote")) and event.get(
                    "redeemed_pct"
                ) is not None:
                    deal["redemption_pct_at_deal_vote"] = event["redeemed_pct"]
                    deal["redemption_source"] = source
            events.append(event)

    if not deadline and ipo_date and t.get("months_to_close"):
        deadline, deadline_basis = (
            add_months(ipo_date, t["months_to_close"]),
            "IPO closing date plus prospectus months",
        )
        facts["deadline"] = facts["ipo"]
        facts["deadline_terms"] = facts["terms"]
    if registration:
        docs["registration"] = registration["filing_source"]
    if deal:
        deal.update(
            registration=registration,
            s4_first_filed=registration.get("first"),
            s4_effective=registration.get("effective"),
        )
    if status == "closed":
        observe_tickers(
            {
                "despac": deal.get("post_close_ticker"),
                "despac_warrant": deal.get("post_close_warrant_ticker"),
            },
            deal["close_source"],
        )
    assets = trust.get("assets")
    distinct = {}
    if (
        trust.get("per_share") is not None
        and assets is not None
        and trust.get("assets_as_of")
    ):
        for event in redemptions + extensions:
            if (
                event.get("redeemed_shares") is not None
                and event["date"] > trust["assets_as_of"]
            ):
                distinct[event["date"]] = event["redeemed_shares"]
    after = (
        max(0.0, assets - sum(distinct.values()) * trust["per_share"])
        if distinct
        else None
    )
    trust.update(
        peak_assets=peak,
        est_assets_after_8k_redemptions=after,
        drained_pct_vs_peak=1 - (after if after is not None else assets) / peak
        if peak and assets is not None
        else None,
    )
    return {
        **candidate,
        "day": day,
        "spac_id": cik,
        "tickers": tickers,
        "ticker_history": ticker_history,
        "status": status,
        "legacy_status": legacy_status,
        "facts": facts,
        "docs": docs,
        "terms": t,
        "trust": trust,
        "deadline": deadline,
        "deadline_basis": deadline_basis,
        "ipo_date": ipo_date,
        "events": events,
        "extensions": extensions,
        "redemptions": redemptions,
        "registration": registration,
        "deal": deal,
        "deals": deals,
        "delisting_notice": last_notice,
        "going_concern": going_concern,
        "has_right": original_right or bool(candidate.get("right")),
        "has_warrant": original_warrant or bool(candidate.get("warrant")),
        "errors": [
            error
            for error in errors
            if not error.get("accepted_at")
            or parse_timestamp(error["accepted_at"]) <= cutoff
        ],
    }


def sponsor_key(name, sponsor, config, *, spac_id):
    method = config["grouping_method"]
    if method == "manual":
        return config["groups"].get(spac_id)
    if method == "prospectus-sponsor":
        if not sponsor or re.match(
            r"^(?:the company|our sponsor)$", sponsor, re.IGNORECASE
        ):
            return None
        return re.sub(r"[^a-z0-9]", "", sponsor.lower()) or None
    if not name or not sponsor:
        return None
    key = re.split(
        r"\b(?:acquisition|blank check|spac|merger|capital growth)\b",
        name.lower(),
        maxsplit=1,
    )[0]
    key = re.sub(
        r"\b(?:inc(?:orporated)?|corp(?:oration)?|ltd|limited|ii|iii|iv|vi|vii|viii|ix|x|\d+)\b",
        "",
        key,
    )
    key = re.sub(r"[^a-z0-9]", "", key)
    return key if len(key) >= 3 else None


def sponsor_record(state, history, config):
    grouping = config["sponsor"]
    method = grouping["grouping_method"]
    sponsor = state["terms"].get("sponsor")
    group = sponsor_key(state["name"], sponsor, grouping, spac_id=state["spac_id"])
    prior = []
    if group:
        for item in history:
            if item.get("spac_id") == state["spac_id"] or not item.get(
                "outcome_source"
            ):
                continue
            source = item["outcome_source"]
            ended = item.get("end_date")
            if (
                item.get("outcome") not in {"closed", "liquidated"}
                or not ended
                or ended >= state["day"]
            ):
                continue
            if (
                not source.get("accepted_at")
                or parse_timestamp(source["accepted_at"])
                .astimezone(ET)
                .date()
                .isoformat()
                >= state["day"]
            ):
                continue
            if (
                sponsor_key(
                    item.get("name"),
                    item.get("sponsor"),
                    grouping,
                    spac_id=item["spac_id"],
                )
                == group
            ):
                prior.append(item)
    prior = sorted(
        {item["spac_id"]: item for item in prior}.values(),
        key=lambda item: (item["end_date"], item["spac_id"]),
    )
    counts = Counter(item["outcome"] for item in prior)
    return {
        "sponsor_group_id": group,
        "sponsor_name": sponsor,
        "prior_spacs": prior,
        "finished_count": len(prior),
        "closed_count": counts["closed"],
        "liquidated_count": counts["liquidated"],
        "completion_rate": counts["closed"] / len(prior) if prior else None,
        "grouping_method": method,
        "grouping_confidence": ("low" if method == "name-series" else "medium")
        if group
        else None,
        "classification": "INFERENCE",
    }


def outcome_seed(state):
    deal = state["deal"]
    if state["status"] not in TERMINAL or not deal.get("outcome_source"):
        return None
    src = deal["outcome_source"]
    return {
        "spac_id": state["spac_id"],
        "name": state["name"],
        "base": state["base"],
        "outcome": state["status"],
        "ipo_date": state["ipo_date"],
        "end_date": deal.get("closed_date")
        or deal.get("terminated_date")
        or deal.get("liquidation_date"),
        "sponsor": state["terms"].get("sponsor"),
        "accession": src["accession"],
        "source_url": src["source_url"],
        "outcome_source": src,
        "outcome_basis": "FACT",
    }
