"""Dashboard rows and research calculations."""

from __future__ import annotations

from datetime import date, timedelta

from .common import sessions_elapsed
from .timeline import SIGNED, TICKER_ROLES, add_months, sponsor_record


def hedge_math(ratio, right, common, trust, borrow=0.0):
    if any(value is None for value in (ratio, right, common, trust, borrow)) or not (
        0 < ratio <= 1 and right >= 0 and common > 0 and trust > 0
    ):
        return None
    n = 1 / ratio
    cost = n * right
    closes = common - cost - borrow
    fails = common - trust - cost - borrow
    raw = -fails / trust
    implied = right / (ratio * trust)
    return {
        "rights_per_share": n,
        "N": n,
        "cost": cost,
        "lock_in_if_closes": closes,
        "close_pnl": closes,
        "pnl_if_fails": fails,
        "fail_pnl": fails,
        "breakeven_close_prob": min(1, max(0, raw)),
        "breakeven_raw": raw,
        "p_star": raw,
        "payoff_ratio": closes / -fails if closes > 0 > fails else None,
        "right_implied_prob_if_stock_at_trust": implied,
        "formula": "N=1/ratio; N*R; S-N*R-B; S-T-N*R-B",
        "inputs": {
            "short_px": common,
            "right_px": right,
            "trust_cover": trust,
            "ratio": ratio,
            "borrow": borrow,
        },
        "classification": "INFERENCE",
    }


def unhedged_math(ratio, right, assumptions):
    if ratio is None or right is None or right <= 0:
        return None
    values = []
    for v in assumptions:
        value = v * ratio
        if value > 0:
            values.append(
                {
                    "V": v,
                    "value_per_right": value,
                    "multiple_at_V": value / right,
                    "breakeven_p": right / value,
                    "close_pnl": value - right,
                    "fail_pnl": -right,
                }
            )
    return {"scenarios": values, "classification": "INFERENCE"}


def quote_age(quote, as_of):
    try:
        traded_on = quote.get("last_trade_date") if quote else None
        return sessions_elapsed(traded_on, as_of) if traded_on else None
    except ValueError:
        return None


def relevant_price(quote):
    if quote and quote.get("currency") in (None, "USD"):
        return quote.get("price")
    return None


def listed_tickers(state):
    terminal = state["status"] in {"closed", "liquidated"}
    listed = state.get("listings_known", False)
    values = {
        role: state.get(role) if listed and not terminal else state["tickers"].get(role)
        for role in TICKER_ROLES
    }
    if state["status"] == "closed":
        deal = state["deal"]
        values["common"] = deal.get("post_close_ticker")
        values["warrant"] = deal.get("post_close_warrant_ticker")
        if listed:
            if state.get("common"):
                values["common"] = state["common"]
            if state.get("warrant"):
                values["warrant"] = state["warrant"]
        values["right"] = values["unit"] = None
    if state["status"] == "liquidated":
        values = dict.fromkeys(TICKER_ROLES)
    return values


def warrant_values(state, common_price, common_quote, quote, ticker):
    terms = state["terms"]
    strike = terms.get("warrant_strike")
    per_unit = terms.get("warrants_per_unit")
    shares = terms.get("shares_per_warrant")
    close = state["deal"].get("closed_date")
    expiry = (
        add_months(close, int(terms["warrant_term"] * 12))
        if close and terms.get("warrant_term")
        else None
    )
    triggers = []
    for t in terms.get("triggers", []):
        record = dict(t, n=t["n_days"], of=t["of_days"])
        bars = (common_quote or {}).get("bars", [])
        needed = [bar for bar in bars[-t["of_days"] :] if bar.get("price") is not None]
        continuous = (
            len(needed) == t["of_days"]
            and needed[-1]["date"] == state["day"]
            and sessions_elapsed(needed[0]["date"], needed[-1]["date"])
            == t["of_days"] - 1
        )
        met = sum(bar["price"] >= t["price"] for bar in needed) if continuous else None
        distance = t["price"] - common_price if common_price else None
        record.update(
            trigger_distance_pct=distance / common_price if common_price else None,
            trigger_distance_dollars=distance,
            trigger_days_met=met,
            trigger_threshold_met=met >= t["n_days"] if met is not None else None,
        )
        triggers.append(record)
    source = state["facts"].get("warrant_agreement") or state["facts"].get("warrants")
    redemption = next(
        (e for e in reversed(state["events"]) if e["kind"] == "warrant_redemption"),
        None,
    )
    exercise_day = None
    days_after_close = terms.get("warrant_exercise_days_after_close")
    months_after_ipo = terms.get("warrant_exercise_months_after_ipo")
    if (
        days_after_close is not None
        and close
        and (not months_after_ipo or state["ipo_date"])
    ):
        exercise_day = (
            date.fromisoformat(close) + timedelta(days=days_after_close)
        ).isoformat()
        if months_after_ipo:
            exercise_day = max(
                exercise_day, add_months(state["ipo_date"], months_after_ipo)
            )
    return {
        "spac_id": state["spac_id"],
        "warrant_ticker": ticker,
        "terms": {
            "per_unit": per_unit,
            "strike": strike,
            "redemption_trigger": triggers[0] if triggers else None,
            "redemption_triggers": triggers,
            "term_years_after_close": terms.get("warrant_term"),
            "source": source,
        },
        "warrants_per_unit": per_unit,
        "strike": strike,
        "term_years": terms.get("warrant_term"),
        "redemption_triggers": triggers,
        "expiry_date": expiry,
        "expiry_basis": "close plus filed term" if expiry else None,
        "years_to_expiry": (
            date.fromisoformat(expiry) - date.fromisoformat(state["day"])
        ).days
        / 365.25
        if expiry
        else None,
        "redemption_price_per_warrant": (redemption or {}).get("redemption_price")
        or terms.get("warrant_redemption_price"),
        "exercisable_from": exercise_day,
        "shares_per_warrant": shares,
        "redemption_notice": redemption,
        "price": relevant_price(quote),
        "quote": quote,
        "common_price": common_price,
        "price_date": (quote or {}).get("last_trade_date"),
        "price_source": (quote or {}).get("source"),
        "avg_vol_20d": (quote or {}).get("avg_vol_20d"),
        "intrinsic": max(0, common_price - strike) * shares
        if common_price is not None and strike is not None and shares
        else None,
        "trigger_distance_pct": triggers[0]["trigger_distance_pct"]
        if triggers
        else None,
        "classification": "INFERENCE",
    }


def build_row(state, quotes, options, borrow, history, config, observed_at):
    d = state["deal"]
    terminal = state["status"] in {"closed", "liquidated"}
    tickers = listed_tickers(state)
    day, trust, terms, facts, docs = (
        state[key] for key in ("day", "trust", "terms", "facts", "docs")
    )
    evidence = facts.get("status") or facts.get("terms") or docs.get("periodic")
    rights_source = (
        facts.get("rights_agreement") or facts.get("rights") or facts.get("terms")
    )
    days = (
        (date.fromisoformat(state["deadline"]) - date.fromisoformat(day)).days
        if state["deadline"]
        else None
    )
    sponsor = sponsor_record(state, history, config)
    cq, uq, rq, wq = [quotes.get(role) for role in TICKER_ROLES]
    common, right = relevant_price(cq), relevant_price(rq)
    ratio, t = terms.get("right_fraction"), trust.get("per_share")
    hedge = hedge_math(ratio, right, common, t)
    flags, gaps = [], []
    for condition, flag in (
        (
            any(
                error.get("form") not in {"companyfacts", "EX-4", "425"}
                for error in state["errors"]
            ),
            "edgar_incomplete",
        ),
        (state["status"] in {"unknown", "searching", "terminated"}, "no_signed_bca"),
        (state["status"] == "searching", "no_deal"),
        (state["status"] == "terminated", "bca_terminated"),
        (state["status"] == "liquidated", "liquidation_announced"),
        (days is not None and days < 0 and not terminal, "deadline_passed_verify"),
        (days is not None and 0 <= days < 60 and not terminal, "deadline_lt_60d"),
        (
            days is not None
            and 0 <= days < config["s1_min_days_without_vote"]
            and not terminal,
            "deadline_lt_30d",
        ),
        (
            trust.get("drained_pct_vs_peak") is not None
            and trust["drained_pct_vs_peak"] > 0.90,
            "trust_drained_gt90",
        ),
        (
            trust.get("drained_pct_vs_peak") is not None
            and trust["drained_pct_vs_peak"] > 0.50,
            "trust_drained_gt50",
        ),
        (
            state["delisting_notice"]
            or state.get("fin_status") in {"D", "E", "G", "H", "J", "K"},
            "delisting_notice",
        ),
        (len(state["extensions"]) >= 2, "extended_2plus"),
        (not docs.get("periodic") and not terminal, "no_periodic_report_yet"),
        (
            bool(
                state.get("unit")
                and not state.get("right")
                and not state.get("warrant")
            ),
            "units_only_not_separated",
        ),
        (not state["has_right"], "no_right"),
        (state["has_right"] and not terminal and ratio is None, "right_ratio_unparsed"),
        (terms.get("terms_conflict"), "terms_conflict"),
        (terms.get("conversion_requires_action"), "conversion_action_required"),
        (
            state["has_right"] and not terms.get("sponsor") and not terminal,
            "sponsor_unparsed",
        ),
        (
            state["has_right"] and sponsor["finished_count"] == 0 and not terminal,
            "sponsor_unknown",
        ),
        (
            state["has_right"]
            and state["status"] in SIGNED
            and d.get("min_cash") is None,
            "min_cash_unknown",
        ),
        (state["legacy_status"] == "loi_mentioned_no_bca", "loi_only"),
        (borrow is None and state["status"] != "liquidated", "borrow_unknown"),
        (borrow is not None and not borrow["shortable_qty"], "no_borrow"),
        (
            borrow is not None
            and borrow["fee_rate_annual_pct"]
            > (config["s5_max_fee_pct"] if terminal else config["s1_max_fee_pct"]),
            "borrow_expensive",
        ),
        (hedge and hedge["lock_in_if_closes"] <= 0, "hedge_loses_even_if_closes"),
        (
            right is not None
            and ratio is not None
            and t is not None
            and right > ratio * t,
            "right_above_parity",
        ),
    ):
        if condition:
            flags.append(flag)
    for role, security_quote in (("common", cq), ("right", rq), ("warrant", wq)):
        if not tickers.get(role):
            continue
        age = quote_age(security_quote, day)
        if relevant_price(security_quote) is None:
            gaps.append(f"no {role} quote")
            flags.extend([f"no_{role}_quote", "price_missing"])
        elif age is None or not 0 <= age <= config["quote_max_age_sessions"]:
            flags.extend([f"{role}_quote_stale", "price_stale"])
    if t is None and not terminal:
        gaps.append("trust $/sh not parsed")
    if state["has_right"] and ratio is None and not terminal:
        gaps.append("right ratio not parsed")
    if not state["deadline"] and not terminal:
        gaps.append("deadline not parsed")
    if not evidence:
        gaps.append("filing evidence unavailable")
    if state["has_warrant"] and terms.get("warrant_strike") is None:
        gaps.append("warrant strike not parsed")
    bars = (rq or {}).get("bars", [])[-5:]
    if (
        len(bars) == 5
        and bars[-1]["date"] == day
        and sessions_elapsed(bars[0]["date"], day) == 4
        and (
            (rq or {}).get("bid") is None
            and (rq or {}).get("ask") is None
            and all(bar.get("volume") == 0 for bar in bars)
        )
    ):
        flags.append("illiquid")
    bars = (cq or {}).get("bars", [])[-6:]
    if (
        len(bars) == 6
        and bars[-1]["date"] == day
        and bars[0].get("price")
        and bars[-1].get("price")
        and sessions_elapsed(bars[0]["date"], day) == 5
        and bars[-1]["price"] / bars[0]["price"] - 1 >= config["s5_squeeze_5_sessions"]
    ):
        flags.append("squeeze_risk")
    warrant = (
        warrant_values(state, common, cq, wq, tickers["warrant"])
        if state["has_warrant"] or tickers["warrant"]
        else None
    )
    status = state["status"]
    lane = (
        ("despac_warrants" if tickers["warrant"] else "despac_common")
        if status == "closed"
        else (
            "spac_rights"
            if tickers["right"]
            else "spac_warrants"
            if tickers["warrant"]
            else "spac_units_only"
        )
    )
    borrow_state = (
        "borrow_unknown"
        if borrow is None
        else "no_borrow"
        if not borrow["shortable_qty"]
        else "manual_indication"
    )
    legacy_deal = {
        **d,
        "status": state["legacy_status"],
        "registration": state["registration"]
        or dict.fromkeys(("form", "date", "first", "effective", "accession")),
    }
    for name in (
        "target",
        "target_source",
        "bca_date",
        "bca_accession",
        "vote_date",
        "min_cash",
        "termination",
        "liquidation",
        "loi",
    ):
        legacy_deal.setdefault(name, None)
    flagged = sorted(set(flags))
    row = {
        "id": f"spac:{state['base']}",
        "base": state["base"],
        "spac_id": state["spac_id"],
        "cik": state["spac_id"],
        "ticker": tickers.get("common") or state["base"],
        "company": state["name"],
        "tickers": tickers,
        "ticker_history": state["ticker_history"],
        "venue": state["venue"],
        "lane": lane,
        "entity_type": "despac" if status == "closed" else "spac",
        "has_right": state["has_right"],
        "has_warrant": state["has_warrant"],
        "ipo_date": state["ipo_date"],
        "ipo_units": terms.get("ipo_units"),
        "unit_price": terms.get("unit_price"),
        "sponsor": terms.get("sponsor"),
        "sponsor_record": sponsor,
        "sponsor_group_id": sponsor["sponsor_group_id"],
        "status": status,
        "status_source": facts.get("status"),
        "deal": legacy_deal,
        "deals": state["deals"],
        "trust": {
            **dict.fromkeys(
                ("per_share", "basis", "public_shares", "assets", "assets_as_of")
            ),
            **trust,
            "assets_accession": (facts.get("trust") or {}).get("accession"),
            "ipo_trust_per_unit": terms.get("ipo_trust_per_unit"),
        },
        "trust_per_share": t,
        "trust_assets": trust.get("assets"),
        "trust_assets_asof": trust.get("assets_as_of"),
        "public_shares": trust.get("public_shares"),
        "trust_source": facts.get("trust"),
        "trust_per_share_basis": trust.get("basis"),
        "deadline": {
            "date": state["deadline"],
            "days_left": days,
            "basis": state["deadline_basis"],
            "source": facts.get("deadline"),
            "ipo_date": state["ipo_date"],
            "extensions_voted": len(state["extensions"]),
            "extension_dates": [event["new_deadline"] for event in state["extensions"]],
            "extension_note": state["extensions"][-1] if state["extensions"] else None,
            "max_months_text": str(terms["months_to_close"])
            if terms.get("months_to_close")
            else None,
            "redemptions_reported": state["redemptions"],
        },
        "deadline_basis": state["deadline_basis"],
        "deadline_estimated": state["deadline_basis"]
        in {
            "IPO closing date plus prospectus months",
            "funded month of approved extension program",
        },
        "days_to_deadline": days,
        "extensions": state["extensions"],
        "delisting_notice": state["delisting_notice"],
        "going_concern": state["going_concern"],
        "premium_to_trust": (common - t) / t if common is not None and t else None,
        "common": {"quote": cq},
        "unit": {"quote": uq},
        "options": options or {"listed": None},
        "options_listed": (options or {}).get("listed"),
        "warrant": warrant,
        "borrow": borrow,
        "borrow_status": borrow_state,
        "hedge": hedge,
        "unhedged": unhedged_math(ratio, right, config["right_value_scenarios"]),
        "flags": flagged,
        "data_gaps": gaps,
        "errors": state["errors"],
        "fact_sources": facts,
        "sources": {
            "accessions": {
                "prospectus_424B4": (docs.get("prospectus") or {}).get("accession"),
                "latest_periodic": (docs.get("periodic") or {}).get("accession"),
                "trust_xbrl": (facts.get("trust") or {}).get("accession")
                if trust.get("xbrl")
                else None,
                "latest_425": (docs.get("latest_425") or {}).get("accession"),
                "registration": (docs.get("registration") or {}).get("accession"),
            },
            "prospectus_url": (docs.get("prospectus") or {}).get("source_url"),
            "periodic_url": (docs.get("periodic") or {}).get("source_url"),
            "registration_url": (docs.get("registration") or {}).get("source_url"),
        },
        "evidence_url": evidence.get("source_url") if evidence else None,
        "evidence_label": evidence.get("form") if evidence else None,
        "evidence_kind": "filing" if evidence else None,
        "as_of": day,
        "source_feed": "spac_tracker",
        "desk": "special_situations",
        "processed_at": observed_at,
        "watch_reasons": flagged,
        "next": {"date": d.get("vote_date") or state["deadline"]}
        if d.get("vote_date") or state["deadline"]
        else None,
        "filing_evidence": list(
            {source["source_url"]: source for source in facts.values()}.values()
        ),
    }
    row["right"] = None
    if state["has_right"]:
        row["right"] = {
            "spac_id": state["spac_id"],
            "right_ticker": tickers.get("right"),
            "ratio": ratio,
            "right_fraction": ratio,
            "ratio_source": rights_source if ratio is not None else None,
            "terms_source": rights_source,
            "rights_per_share": 1 / ratio if ratio else None,
            "rights_per_unit": terms.get("rights_per_unit"),
            "price": right,
            "quote": rq,
            "price_date": (rq or {}).get("last_trade_date"),
            "price_source": (rq or {}).get("source"),
            "avg_vol_20d": (rq or {}).get("avg_vol_20d"),
            "bid": (rq or {}).get("bid"),
            "ask": (rq or {}).get("ask"),
            "conversion_automatic": terms.get("conversion_automatic"),
            "conversion_requires_action": terms.get("conversion_requires_action"),
            "conversion_no_additional_cash": terms.get("conversion_no_additional_cash"),
            "fractional_rounding": terms.get("fractional_rounding"),
            "implied_close_prob_if_stock_at_trust": right / (ratio * t)
            if right is not None and ratio and t
            else None,
        }
    return row
