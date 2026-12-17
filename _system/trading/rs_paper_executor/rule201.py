"""Split-open SELL pricing. Only verified status can authorize the bid."""
from decimal import Decimal

from .safety import SafetyError, number

CENT = Decimal("0.01")
TRIGGER = Decimal("0.90")


def _price(value):
    return Decimal(str(number(value, "Rule 201 price", minimum=0.000001)))


def opening_reference(previous_close, prior_low, prior_close, ratio):
    """Two prior raw official closes and the intervening RTH low, in pre-split units."""
    previous_trigger = _price(previous_close) * TRIGGER
    adjusted_close = _price(prior_close) * _price(ratio)
    return {
        "prior_trigger": str(previous_trigger),
        "prior_possible_trigger": _price(prior_low) <= previous_trigger,
        "adjusted_close": str(adjusted_close),
        "opening_trigger": str(adjusted_close * TRIGGER),
    }


def entry_pricing(route, quote, reference=None):
    """Record price hints, never synthesize an exchange decision from IBKR ticks."""
    bid, ask = _price(quote["bid"]), _price(quote["ask"])
    if route not in ("at_bid", "above_bid") or quote.get("source") != "ibkr_stream":
        raise SafetyError("verified live bid required for Rule 201 pricing")
    # Tick 9 for US stocks is already adjusted, including on split day.
    close = quote.get("adjusted_close")
    adjusted = _price(close) if close is not None else None
    prior = (reference or {}).get("prior_possible_trigger")
    cached = _price(reference["adjusted_close"]) if reference else None
    conflict = cached is not None and adjusted is not None and cached != adjusted
    trigger = (adjusted or cached) * TRIGGER if adjusted or cached else None
    prints = [_price(quote[key]) for key in ("low", "last") if quote.get(key) is not None]
    possible = min(prints) <= trigger if prints and trigger else None
    # A price warning overrides at-bid pricing, never a confirmed restriction.
    above = route == "above_bid" or prior is True or possible is True or conflict
    limit = bid
    if above:
        tick = _price(quote.get("min_tick"))
        if (bid >= 1 and bid % CENT) or CENT % tick or bid % tick:
            raise SafetyError("one-cent short limit incompatible with the live price increment")
        limit = bid + CENT
        if limit > ask:
            raise SafetyError("above-bid limit exceeds the sizing ask")
    return {
        "status": "unknown" if route == "above_bid" else "clear",
        "pricing": "nbb_plus_cent" if above else "at_bid",
        "bid": float(bid), "limit": float(limit),
        "prior_possible_trigger": prior, "possible_trigger": possible,
        "reference_conflict": conflict, "trigger": str(trigger) if trigger else None,
    }
