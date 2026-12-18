"""Deterministic paper entries and exits. Persists research signal records only."""

from __future__ import annotations

import hashlib
import math
from datetime import date

from .common import (
    ET,
    parse_timestamp,
    session_offset,
    sessions_elapsed,
)
from .model import hedge_math, quote_age, relevant_price
from .timeline import SIGNED

BASE_RATE_SOURCE = (
    "https://www.intro-act.com/uploads/allnewsletter/20260811150417419223610.pdf"
)
WATCH_REASONS = {
    "borrow_unknown",
    "conversion_action_required",
    "min_cash_unknown",
    "conversion_unverified",
    "put_quote_unknown",
    "nonintegral_delivery",
    "squeeze_unknown",
    "terms_conflict",
    "edgar_incomplete",
}


def digest_id(*parts):
    return hashlib.sha256("|".join(str(part) for part in parts).encode()).hexdigest()[
        :24
    ]


def close_probability(row, config):
    sponsor = row["sponsor_record"]
    values = {
        "sponsor": sponsor["completion_rate"],
        "days_left": row["deadline"]["days_left"],
        "min_cash": row["deal"].get("min_cash"),
        "extensions": row["deadline"]["extensions_voted"],
    }
    adjustments = {}
    for key, rules in config["s1_close_adjustments"].items():
        value = values.get(key)
        if value is not None:
            rule = next(
                (
                    rule
                    for rule in rules
                    if rule.get("min", -math.inf) <= value <= rule.get("max", math.inf)
                ),
                None,
            )
            if rule:
                adjustments[key] = rule["adjustment"]
    prior = config["s1_close_prior"]
    return min(1, max(0, prior + sum(adjustments.values()))), {
        "classification": "INFERENCE",
        "prior": prior,
        "prior_source": BASE_RATE_SOURCE,
        "covariates": values,
        "adjustments": adjustments,
    }


def right_half_spread(inputs, config):
    bid, ask = inputs.get("right_bid"), inputs.get("right_ask")
    if bid is not None and ask is not None and 0 <= bid <= ask:
        return (ask - bid) / 2
    return config["costs"]["right_half_spread"]


def slippage(adv, config):
    return next(
        (
            tier["per_share"]
            for tier in config["costs"]["slippage"]
            if (adv or 0) >= tier["min_adv"]
        ),
        0,
    )


def borrowed(shares, short, annual_fee, days):
    return shares * short * annual_fee / 100 * days / 365


def close_mark(quote, cutoff):
    if (
        relevant_price(quote) is not None
        and (quote.get("last_trade_date") or "") >= cutoff
    ):
        return quote["price"], quote["last_trade_date"]
    return None, None


def choose_put(row, common, planned_exit):
    chain = row.get("options", {}).get("chain", [])
    candidates = [
        item
        for item in chain
        if item["side"] == "put"
        and item["expiry"] >= planned_exit
        and item.get("ask") is not None
        and item["ask"] > 0
    ]
    if not candidates:
        return None
    return min(
        candidates,
        key=lambda item: (item["expiry"], abs(item["strike"] - common), item["ask"]),
    )


def decide(
    row, day, config, strategy, *, horizon=None, assumed_fee=None, baseline=None
):
    """Return the setup on an eligible session, using information known that day."""
    deal = row["deal"]
    right = row["right"] or {}
    cq, rq = row["common"]["quote"], right.get("quote")
    common, price = relevant_price(cq), right.get("price")
    if price is not None and (not rq or rq.get("currency") not in (None, "USD")):
        price = None
    borrow = row["borrow"]
    fraction = right.get("ratio")
    primary = common if strategy == "S5" else price
    entry_key = deal.get("deal_id")
    reasons = []
    for flag in ("delisting_notice", "edgar_incomplete"):
        if flag in row["flags"]:
            reasons.append(flag)
    source = deal.get("bca_source") or row.get("status_source")
    horizon_date = None
    if strategy in {"S1", "S2"}:
        if not row.get("has_right") or row["status"] in {"closed", "liquidated"}:
            return None
        signed = row["status"] in SIGNED and bool(deal.get("bca_accession"))
        if (
            not signed
            and baseline not in {"all_rights", "random_entry"}
            and "loi_only" not in row["flags"]
        ):
            return None
        min_date = None
        if signed:
            accepted = (
                parse_timestamp(deal["bca_source"]["accepted_at"])
                .astimezone(ET)
                .date()
                .isoformat()
            )
            min_date = session_offset(accepted, 1)
        if strategy == "S1" and signed:
            variant = config["s1_entry_variant"]
            if variant == "s4_effective":
                src = deal["registration"].get("effective_source")
                min_date = (
                    session_offset(
                        parse_timestamp(src["accepted_at"])
                        .astimezone(ET)
                        .date()
                        .isoformat(),
                        1,
                    )
                    if src
                    else None
                )
            elif variant == "post_redemption_deadline":
                redemption = deal.get("redemption_deadline")
                if redemption:
                    known_date = (
                        parse_timestamp(deal["vote_source"]["accepted_at"])
                        .astimezone(ET)
                        .date()
                        .isoformat()
                    )
                    min_date = session_offset(max(redemption, known_date), 1)
                else:
                    min_date = None
            if min_date != day:
                return None
        if (
            strategy == "S2"
            and signed
            and min_date
            and day < min_date
            and baseline not in {"all_rights", "random_entry"}
        ):
            return None
        if not signed and baseline not in {"all_rights", "random_entry"}:
            reasons.append(
                "loi_only" if "loi_only" in row["flags"] else "no_signed_bca"
            )
        if not row["tickers"].get("right"):
            reasons.append("right_not_listed")
        if fraction is None:
            reasons.append("right_ratio_unparsed")
        if "terms_conflict" in row["flags"]:
            reasons.append("terms_conflict")
        if "illiquid" in row["flags"]:
            reasons.append("illiquid")
    else:
        closed = deal.get("closed_date")
        if (
            row["status"] != "closed"
            or not closed
            or not row["tickers"].get("common")
            or not row.get("eligible_us_listing", True)
            or closed > day
        ):
            return None
        elapsed = sessions_elapsed(closed, day)
        if not config["s5_entry_days"][0] <= elapsed <= config["s5_entry_days"][1]:
            return None
        source = deal["close_source"]
        entry_key = f"{source['accession']}:{horizon}"
        horizon_date = session_offset(day, horizon)
        if (
            config["s5_use_lockup_expiry"]
            and deal.get("lockup_expiry")
            and deal["lockup_expiry"] > day
        ):
            horizon_date = min(horizon_date, deal["lockup_expiry"])
        redeemed = deal.get("redemption_pct_at_deal_vote")
        public_float, max_float = (
            deal.get("float_shares"),
            config["s5_max_float_shares"],
        )
        if not (
            (redeemed is not None and redeemed >= config["s5_min_redemption"])
            or (
                public_float is not None
                and max_float is not None
                and public_float <= max_float
            )
        ):
            reasons.append(
                "redemption_and_float_unknown"
                if redeemed is None and public_float is None
                else "low_redemption_or_float"
            )
        if "squeeze_risk" in row["flags"]:
            reasons.append("squeeze_risk")

    if (
        primary is None
        or primary <= 0
        or (strategy == "S1" and (common is None or common <= 0))
    ):
        reasons.append("price_missing")
    else:
        quote_set = (
            (cq,) if strategy == "S5" else (rq, cq) if strategy == "S1" else (rq,)
        )
        if any(
            age is None or not 0 <= age <= config["quote_max_age_sessions"]
            for quote in quote_set
            for age in [quote_age(quote, day)]
        ):
            reasons.append("price_stale")

    put = None
    if strategy == "S5" and row["options_listed"] and common is not None:
        put = choose_put(row, common, horizon_date)
        if not put:
            reasons.append("put_quote_unknown")
    fee = (
        assumed_fee
        if assumed_fee is not None and borrow is None
        else (borrow or {}).get("fee_rate_annual_pct")
    )
    effective_short = strategy == "S1" or (strategy == "S5" and put is None)
    short_qty = config["s1_hedge_shares"] if strategy == "S1" else 1
    if strategy in {"S1", "S5"}:
        if fee is None:
            reasons.append("borrow_unknown")
        if borrow is not None and (
            borrow["shortable_qty"] < short_qty or borrow.get("recalled")
        ):
            reasons.append("no_borrow")
        if (
            fee is not None
            and fee > config["s1_max_fee_pct" if strategy == "S1" else "s5_max_fee_pct"]
        ):
            reasons.append("borrow_expensive")
    inputs = {
        "R": price,
        "S": common,
        "T": row["trust_per_share"],
        "N": 1 / fraction if fraction else None,
        "B": None,
        "p_hat": None,
        "p_star": None,
        "sponsor_completion_rate": row["sponsor_record"]["completion_rate"],
        "sponsor_finished_count": row["sponsor_record"]["finished_count"],
        "right_fraction": fraction,
        "right_avg_vol_20d": right.get("avg_vol_20d"),
        "common_avg_vol_20d": (cq or {}).get("avg_vol_20d"),
        "right_bid": right.get("bid"),
        "right_ask": right.get("ask"),
        "borrow": borrow,
        "assumed_borrow_fee_pct": assumed_fee,
        "fee_pct": fee if effective_short else None,
        "deal_id": deal.get("deal_id"),
        "deadline": row["deadline"]["date"],
        "min_cash": deal.get("min_cash"),
        "right_price_date": (rq or {}).get("last_trade_date"),
        "common_price_date": (cq or {}).get("last_trade_date"),
        "right_price_source": (rq or {}).get("source"),
        "common_price_source": (cq or {}).get("source"),
        "redemption_pct_at_deal_vote": deal.get("redemption_pct_at_deal_vote"),
        "float_shares": deal.get("float_shares"),
        "release_window": config["s1_entry_variant"] if strategy == "S1" else None,
        "horizon_sessions": horizon,
        "put": put,
        "planned_exit": horizon_date,
    }
    sizing = None
    if strategy == "S1":
        if not row["tickers"].get("common"):
            reasons.append("common_not_listed")
        if right.get("conversion_requires_action"):
            reasons.append("conversion_action_required")
        elif not right.get("conversion_automatic") and (
            not right.get("conversion_no_additional_cash")
            or not right.get("ratio_source")
        ):
            reasons.append("conversion_unverified")
        if fraction and not math.isclose(
            short_qty / fraction, round(short_qty / fraction), abs_tol=1e-8
        ):
            reasons.append("nonintegral_delivery")
        days_left = row["deadline"]["days_left"]
        if days_left is None:
            reasons.append("deadline_unknown")
        elif days_left < config["s1_min_days_without_vote"] and not (
            deal.get("vote_date")
            and deal["vote_date"] >= day
            or row["status"] == "approved"
        ):
            reasons.append("deadline_without_vote")
        assets = row["trust"]["est_assets_after_8k_redemptions"]
        assets = row["trust"]["assets"] if assets is None else assets
        if deal.get("min_cash") is None or (assets is None and deal["min_cash"]):
            reasons.append("min_cash_unknown")
        elif assets is not None and deal["min_cash"] > assets:
            reasons.append("min_cash_above_estimated_trust")
        if inputs["T"] is None:
            reasons.append("trust_unknown")
        durations = [
            (date.fromisoformat(d) - date.fromisoformat(day)).days
            for d in (deal.get("vote_date"), inputs["deadline"])
            if d and d > day
        ]
        duration = min(durations, default=config["s1_default_holding_days"])
        inputs["holding_days_estimate"] = duration
        inputs["p_hat"], inputs["close_probability_model"] = close_probability(
            row, config
        )
        if fee is not None and common is not None:
            inputs["B"] = borrowed(1, common, fee, duration)
        hedge = hedge_math(fraction, price, common, inputs["T"], inputs["B"])
        if hedge:
            modeled_friction = (
                right_half_spread(inputs, config)
                + config["costs"]["commission_per_share"]
            ) * inputs["N"]
            modeled_friction += (
                slippage(inputs["common_avg_vol_20d"], config)
                + 2 * config["costs"]["commission_per_share"]
            )
            inputs["p_star"] = hedge["p_star"] + modeled_friction / inputs["T"]
            if inputs["p_star"] > inputs["p_hat"] - config["s1_margin"]:
                reasons.append("insufficient_break_even_margin")
        sizing = (config["s1_max_notional_per_name"], config["s1_max_total_notional"])
    if strategy == "S2":
        if (
            baseline not in {"all_rights", "random_entry"}
            and price is not None
            and price > config["s2_max_right_price"]
        ):
            reasons.append("right_above_price_cap")
        if baseline is None:
            sponsor = row["sponsor_record"]
            if sponsor["completion_rate"] is None:
                reasons.append("sponsor_unknown")
            elif (
                sponsor["completion_rate"] < config["s2_sponsor_min_rate"]
                or sponsor["finished_count"] < config["s2_sponsor_min_finished"]
            ):
                reasons.append("sponsor_record_below_filter")
        sizing = (config["s2_max_loss_per_name"], config["s2_max_total_premium"])
    default_qty = short_qty if strategy == "S1" else 1
    legs = []
    if strategy == "S1" and fraction and common is not None and price is not None:
        legs = [
            {
                "instrument": row["tickers"]["right"],
                "side": "long",
                "qty": round(default_qty / fraction),
                "role": "right",
            },
            {
                "instrument": row["tickers"]["common"],
                "side": "short",
                "qty": default_qty,
                "role": "common",
            },
        ]
    if strategy == "S2" and price is not None:
        legs = [
            {
                "instrument": row["tickers"]["right"],
                "side": "long",
                "qty": 1,
                "role": "right",
            }
        ]
    if strategy == "S5":
        legs = [
            {
                "instrument": row["tickers"]["common"],
                "side": "long" if put else "short",
                "qty": 1,
                "role": "put" if put else "common",
                **({"contract": put} if put else {}),
            }
        ]
    notional = (
        (common + price / fraction) * default_qty
        if strategy == "S1" and common is not None and price is not None and fraction
        else price
        if strategy == "S2"
        else None
    )
    if (
        sizing
        and sizing[0] is not None
        and notional is not None
        and notional > sizing[0]
    ):
        reasons.append("per_name_cap")
    inputs.update(
        notional=notional,
        total_cap=sizing[1] if sizing else None,
        sizing="sizing not configured" if sizing and None in sizing else "paper unit",
    )
    if not source:
        reasons.append("filing_evidence_missing")
    reasons = sorted(set(reasons))
    decision = (
        "paper_enter"
        if not reasons
        else "watch"
        if set(reasons) <= WATCH_REASONS
        else "pass"
    )
    signal_id = digest_id(strategy, baseline, row["spac_id"], entry_key, day)
    return {
        "signal_id": signal_id,
        "record_id": signal_id,
        "strategy": strategy,
        "spac_id": row["spac_id"],
        "position_key": entry_key or "unannounced",
        "as_of": day,
        "decision": decision,
        "pass_reasons": reasons,
        "inputs": inputs,
        "entry": {
            "date": day,
            "prices": {
                "right": price,
                "common": common,
                "put": put["ask"] if put else None,
            },
            "legs": legs,
        }
        if decision == "paper_enter"
        else None,
        "exit": None,
        "pnl": None,
        "status": "open" if decision == "paper_enter" else "closed",
        "sources": row["filing_evidence"],
        "classification": "INFERENCE",
        "baseline": baseline,
    }
