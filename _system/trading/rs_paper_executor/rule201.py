"""Split-open SELL pricing. Only verified status can authorize the bid."""
from decimal import Decimal

from .safety import SafetyError, integer, number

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


def _smart_tick(rule, quote, bid):
    """Use the SMART order increment at this price, not the smallest quote tick."""
    if (not isinstance(rule, dict)
            or integer(rule.get("conid"), minimum=1) != quote.get("conid")
            or not isinstance(rule.get("bands"), list) or not rule["bands"]):
        raise SafetyError("SMART rule for the verified contract required")
    integer(rule.get("id"), minimum=1)
    bands = []
    for pair in rule["bands"]:
        if not isinstance(pair, list) or len(pair) != 2:
            raise SafetyError("invalid SMART price band")
        edge = Decimal(str(number(pair[0], "price band", minimum=0)))
        step = _price(pair[1])
        if (not bands and edge != 0) or (bands and edge <= bands[-1][0]):
            raise SafetyError("invalid SMART band sequence")
        bands.append((edge, step))
    index = max(i for i, (edge, _) in enumerate(bands) if edge <= bid)
    edge, tick = bands[index]
    minimum = Decimal("0.0001") if bid < 1 else Decimal("0.005")
    quote_tick = _price(quote.get("min_tick"))
    if (tick % minimum or tick % quote_tick or (bid - edge) % tick or bid % minimum
            or (index + 1 < len(bands) and bid + tick > bands[index + 1][0])):
        raise SafetyError("incompatible SMART order increment or off-grid bid")
    return tick


def entry_pricing(route, quote, reference=None, *, smart_rule=None):
    """Record price hints, never synthesize an exchange decision from IBKR ticks."""
    bid, ask = _price(quote["bid"]), _price(quote["ask"])
    states = {"at_bid": "clear", "above_bid": "unknown", "restricted_above_bid": "restricted"}
    if (route not in states or quote.get("source") != "ibkr_stream"
            or (route == "restricted_above_bid" and smart_rule is None)):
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
    above = route != "at_bid" or prior is True or possible is True or conflict
    limit = bid
    pricing = "at_bid"
    grid = {}
    if smart_rule is not None:
        step = _smart_tick(smart_rule, quote, bid)
        grid = {"smart_rule_id": smart_rule["id"], "order_tick": float(step)}
        if above:
            limit = bid + step
            pricing = "nbb_plus_tick"
    elif above:
        tick = _price(quote.get("min_tick"))
        if (bid >= 1 and bid % CENT) or CENT % tick or bid % tick:
            raise SafetyError("one-cent short limit incompatible with the live price increment")
        limit = bid + CENT
        pricing = "nbb_plus_cent"
    if limit > ask or (above and float(limit) <= float(bid)):
        raise SafetyError("above-bid limit exceeds the sizing ask or fails price test")
    return {
        "status": states[route], "pricing": pricing, **grid,
        "bid": float(bid), "limit": float(limit),
        "prior_possible_trigger": prior, "possible_trigger": possible,
        "reference_conflict": conflict, "trigger": str(trigger) if trigger else None,
    }
