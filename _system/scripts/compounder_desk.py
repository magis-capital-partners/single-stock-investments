#!/usr/bin/env python3
"""Owner models for the compounder watchlist: ten years of cash, three cases, one return a year.

A model starts from the owner cash of the last twelve months and makes four visible assumptions:
how fast that cash grows, how much of it is paid out, how many shares are bought back, and what a
buyer pays for a dollar of it in year ten. Everything else here is arithmetic on those four.

``dashboard/compounder-desk.js`` holds the same arithmetic for the page. The two are kept equal by
``_system/scripts/tests/test_compounder_desk.py``, which runs both on the same models.

Models are private. This file holds the method, never a model.
"""
from __future__ import annotations

import math
import re
from datetime import date

YEARS = 10
CASES = ("bear", "base", "bull")
IDLE_RATE = 3.0        # percent a year earned on cash that is neither paid out nor put to work
END_GROWTH = 3.25      # percent a year that every business fades to
FADE_YEARS = 15        # how long the fade takes after year ten
BUYER_RETURN = 9.0     # percent a year the year-ten buyer wants, in the base case
LOWEST_MULTIPLE = 4.0  # below this, buybacks would retire the whole company
EIGHT_IN_TEN = 1.2816  # this many standard errors either side hold 80% of a normal curve


def number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def is_day(value):
    """A date the page can compare: 2026-12-23 and nothing else."""
    if not re.fullmatch(r"\d{4}-\d\d-\d\d", str(value)):
        return False
    try:
        return bool(date.fromisoformat(value))
    except ValueError:
        return False


def yearly(value):
    """One figure for ten years, two for years 1-5 and 6-10, or all ten."""
    if number(value):
        return [float(value)] * YEARS
    if not isinstance(value, (list, tuple)) or not all(number(v) for v in value):
        raise ValueError("Give one figure, two figures or ten")
    values = [float(v) for v in value]
    if len(values) == 2:
        return [values[0]] * 5 + [values[1]] * 5
    if len(values) != YEARS:
        raise ValueError("Give one figure, two figures or ten")
    return values


def fair_multiple(growth, return_on_new_capital=None, buyer_return=BUYER_RETURN):
    """What a buyer who wants ``buyer_return`` can pay for a dollar of owner cash.

    Growth starts at ``growth`` and fades in a straight line to END_GROWTH over FADE_YEARS. If owner
    cash is struck before growth spending, give the return on new capital: growth then has to be
    paid for. Leave it out when owner cash is already after all spending.
    """
    k, worth, cash = buyer_return / 100, 0.0, 1.0
    for year in range(1, FADE_YEARS + 1):
        g = (growth + (END_GROWTH - growth) * year / FADE_YEARS) / 100
        cash *= 1 + g
        kept = max(g, 0) / (return_on_new_capital / 100) if return_on_new_capital else 0.0
        worth += cash * (1 - kept) / (1 + k) ** year
    g = END_GROWTH / 100
    kept = g / (return_on_new_capital / 100) if return_on_new_capital else 0.0
    return worth + cash * (1 + g) * (1 - kept) / (k - g) / (1 + k) ** FADE_YEARS


def value_from_growth(growth, buyer_return=BUYER_RETURN):
    """Price as a multiple of owner cash if cash grows at ``growth`` for ten years, then fades."""
    k, g = buyer_return / 100, growth / 100
    paid = sum(((1 + g) / (1 + k)) ** t for t in range(1, YEARS + 1))
    return paid + ((1 + g) / (1 + k)) ** YEARS * fair_multiple(growth, buyer_return=buyer_return)


def growth_in_price(multiple, buyer_return=BUYER_RETURN):
    """Growth a year for ten years that today's multiple needs to return ``buyer_return``."""
    if not number(multiple) or multiple <= 0:
        return None
    low, high = -30.0, 60.0
    if value_from_growth(low, buyer_return) > multiple or value_from_growth(high, buyer_return) < multiple:
        return None
    for _ in range(60):
        middle = (low + high) / 2
        low, high = (middle, high) if value_from_growth(middle, buyer_return) < multiple else (low, middle)
    return (low + high) / 2


def project(model, case, price):
    """Ten years for one case, a share, in the currency of the accounts. ``price`` in that currency too."""
    c, cash0 = model["cases"][case], float(model["cash_ps"])
    extra = float(model.get("net_cash_ps") or 0)
    growth, payout, buyback = yearly(c["growth"]), yearly(c["payout"]), yearly(c["buyback"])
    spent = yearly(c["reinvest"]) if c.get("reinvest") is not None else None
    exit_multiple = float(c["exit_multiple"])
    today = (price - extra) / cash0
    cash, shares, dividends, rows = cash0, 1.0, [], []
    for t in range(1, YEARS + 1):
        cash *= 1 + growth[t - 1] / 100
        multiple = max(today + (exit_multiple - today) * (t - .5) / YEARS, LOWEST_MULTIPLE)
        shares *= 1 - buyback[t - 1] / 100 / multiple
        idle = 0.0 if spent is None else cash * (100 - payout[t - 1] - buyback[t - 1] - spent[t - 1]) / 100
        extra = extra * (1 + IDLE_RATE / 100) + idle
        dividends.append(cash * payout[t - 1] / 100 / shares)
        rows.append({"year": t, "cash": cash / shares, "dividend": dividends[-1], "shares": shares, "extra": extra / shares})
    return {"dividends": dividends, "value": exit_multiple * cash / shares + extra / shares, "rows": rows, "shares": shares,
            "cash": cash, "multiple_today": today, "multiple_exit": exit_multiple}


def irr(price, dividends, value):
    """Percent a year from paying ``price`` for these dividends and the final value."""
    if price <= 0:
        return None

    def worth(rate):
        return sum(d / (1 + rate) ** t for t, d in enumerate(dividends, 1)) + value / (1 + rate) ** len(dividends)
    low, high = -.95, 3.0
    if worth(low) < price or worth(high) > price:
        return None
    for _ in range(80):
        middle = (low + high) / 2
        low, high = (middle, high) if worth(middle) > price else (low, middle)
    return (low + high) / 2 * 100


def outcome(model, case, price):
    p = project(model, case, price)
    return irr(price, p["dividends"], p["value"])


def price_for(model, case, wanted):
    """The price that returns ``wanted`` percent a year. Buybacks retire more shares at a lower price."""
    low, high = 1e-6, 1000 * float(model["cash_ps"]) + max(float(model.get("net_cash_ps") or 0), 0)

    def enough(price):
        result = outcome(model, case, price)
        return result is None and price < high / 2 or result is not None and result >= wanted
    if not enough(low * 1e3):
        return None
    for _ in range(90):
        middle = (low + high) / 2
        low, high = (middle, high) if enough(middle) else (low, middle)
    return (low + high) / 2


def growth_needed(model, price, wanted):
    """Steady growth a year in the base case that would return ``wanted``, everything else unchanged."""
    def result(growth):
        case = {**model["cases"]["base"], "growth": growth}
        return outcome({**model, "cases": {**model["cases"], "base": case}}, "base", price)
    low, high = -20.0, 50.0
    if (result(high) or 0) < wanted or (result(low) or -100) > wanted:
        return None
    for _ in range(60):
        middle = (low + high) / 2
        found = result(middle)
        low, high = (middle, high) if found is None or found < wanted else (low, middle)
    return (low + high) / 2


def low_exit(model, price):
    """The base case, sold at the bear case's multiple: what is left if only the exit price is wrong."""
    case = {**model["cases"]["base"], "exit_multiple": model["cases"]["bear"]["exit_multiple"]}
    return outcome({**model, "cases": {**model["cases"], "base": case}}, "base", price)


def parts(model, case, price):
    """Where the return comes from, in points a year. The four add up to the return."""
    p = project(model, case, price)
    total = irr(price, p["dividends"], p["value"])
    if total is None:
        return None

    def a_year(ratio):
        return (max(ratio, 1e-9) ** (1 / YEARS) - 1) * 100
    growth = a_year(p["cash"] / float(model["cash_ps"]))
    shares = a_year(1 / p["shares"])
    rerate = a_year(p["multiple_exit"] / p["multiple_today"]) if p["multiple_today"] > 0 else 0.0
    return {"growth": growth, "fewer_shares": shares, "price_to_cash": rerate, "dividends_and_other": total - growth - shares - rerate}


def confidence(pct, policy):
    """What a base case of ``pct`` a year says about the price, or None when the settings do not say how to read it.

    A fair price returns BUYER_RETURN. A higher return is partly real and partly our own error: ``counted`` is
    the part of the gap taken as real and ``error_pts`` the error left in it, both from a replay that
    docs/COMPOUNDER_DESK.md describes. ``sure`` is the chance in percent that the stock is cheap.
    """
    c = policy.get("confidence")
    if not c or not number(pct):
        return None
    gap, side = c["counted"] * (pct - BUYER_RETURN), EIGHT_IN_TEN * c["error_pts"]
    return {"sure": 50 * (1 + math.erf(gap / c["error_pts"] / math.sqrt(2))), "likely": BUYER_RETURN + gap,
            "low": BUYER_RETURN + gap - side, "high": BUYER_RETURN + gap + side}


def return_for(sure, policy):
    """The base case that makes us so sure."""
    low, high = BUYER_RETURN - 60, BUYER_RETURN + 60
    for _ in range(60):
        middle = (low + high) / 2
        low, high = (middle, high) if confidence(middle, policy)["sure"] < sure else (low, middle)
    return high


def targets(policy):
    """What the base case has to return for a first purchase, and for the full size."""
    c = policy.get("confidence")
    return (return_for(c["start_sure"], policy), return_for(c["full_sure"], policy)) if c else (policy["hurdles"]["start_pct"], policy["hurdles"]["full_pct"])


def summary(model, price, policy):
    """Everything the page shows for one model at one price, both in the currency of the price."""
    if model.get("price_currency") != model.get("currency") and not (number(model.get("fx")) and model["fx"] > 0):
        raise ValueError("No exchange rate")
    fx = float(model.get("fx") or 1)      # price currency per unit of the accounts' currency
    own = price / fx
    (buy, full), value = targets(policy), policy["sell_review"]["value_return_pct"]
    base = float(model["cash_ps"])
    at = {name: price_for(model, "base", want) for name, want in (("buy", buy), ("full", full), ("value", value))}
    return {
        "return_pct": {case: outcome(model, case, own) for case in CASES},
        "buy_price": at["buy"] and at["buy"] * fx, "full_price": at["full"] and at["full"] * fx,
        "value": at["value"] and at["value"] * fx,
        "price_to_cash": (own - float(model.get("net_cash_ps") or 0)) / base,
        "growth_in_price_pct": growth_needed(model, own, BUYER_RETURN), "growth_for_buy_pct": growth_needed(model, own, buy),
        "low_exit_pct": low_exit(model, own),
        "parts": parts(model, "base", own),
    }


def egregious(result, price, treasury_pct, policy):
    """Mohnish Pabrai's test: no version of the future, even a heroic one, makes the price work.

    Both halves have to hold: the bull case earns less than a ten-year Treasury, and the price is at
    least ``price_to_value`` times what the base case is worth.
    """
    bull, value = result["return_pct"]["bull"], result["value"]
    if bull is None or not value or not number(treasury_pct):
        return False
    return bull < treasury_pct and price >= policy["sell_review"]["price_to_value"] * value


def problems(model):
    """Reasons this model cannot be published. An empty list means it may be."""
    out = []

    def need(ok, text):
        if not ok:
            out.append(text)
    report = model.get("report") or {}
    need(number(model.get("cash_ps")) and model["cash_ps"] > 0, "owner cash a share is missing or not positive")
    need(report.get("period") and report.get("filed") and str(report.get("url") or "").startswith("https://"), "the report it was read from is not named")
    # The page compares these to decide whether the model is still current. A date it cannot read would never grow old.
    for name, day in (("the day it was made", model.get("made_on")), ("the end of its report's period", report.get("period")), ("the day its report was filed", report.get("filed"))):
        need(is_day(day), f"{name} is not a date written YYYY-MM-DD")
    # A year typed wrong would do the same: a report "filed" next year is newer than anything the company can file.
    days = [report.get("period"), report.get("filed"), model.get("made_on")]
    need(not all(map(is_day, days)) or days == sorted(days), "its dates are out of order: a period ends, then its report is filed, then the model is made")
    allowed = model.get("adjusted_for")
    need(allowed is None or is_day(allowed) and is_day(model.get("made_on")) and allowed <= model["made_on"],
         "adjusted_for, the last split or spin-off it allows for, is not a day up to the one it was made")
    money = [model.get("currency"), model.get("price_currency")]
    need(all(re.fullmatch(r"[A-Z]{3}", str(m)) for m in money), "the currency of its accounts or its price is missing")
    if money[0] == money[1]:
        need(model.get("fx") in (None, 1), "it has an exchange rate, but its price and accounts are in one currency")
    else:
        need(number(model.get("fx")) and model["fx"] > 0, "its price is in another currency and it has no exchange rate")
    need(model.get("net_cash_ps") is None or number(model["net_cash_ps"]), "net cash a share is not a number")
    then = model.get("price_when_made") or {}
    need(number(then.get("close")) and then["close"] > 0 and is_day(then.get("as_of")), "the price on the day it was made is missing")
    lines = model.get("cash_lines") or []
    need(len(lines) >= 2 and all(l.get("label") and number(l.get("m")) for l in lines), "the lines behind owner cash are missing")
    if lines and number(model.get("shares_m")) and model["shares_m"] > 0 and number(model.get("cash_ps")) and all(number(l.get("m")) for l in lines):
        total = sum(l["m"] for l in lines)
        need(abs(total / model["shares_m"] - model["cash_ps"]) <= .006 * abs(model["cash_ps"]), "owner cash a share does not follow from its lines")
    else:
        need(False, "the share count is missing")
    cases = model.get("cases") or {}
    if set(cases) != set(CASES):
        return [*out, "it needs a bear, a base and a bull case"]
    for name in CASES:
        c = cases[name]
        try:
            growth, payout, buyback = yearly(c["growth"]), yearly(c["payout"]), yearly(c["buyback"])
            if c.get("reinvest") is not None:
                yearly(c["reinvest"])
        except (KeyError, TypeError, ValueError):
            out.append(f"the {name} case is incomplete")
            continue
        need(number(c.get("exit_multiple")) and c["exit_multiple"] > 0, f"the {name} case has no exit multiple")
        need(all(p >= 0 and b >= 0 for p, b in zip(payout, buyback)), f"the {name} case pays out a negative amount")
        need(c.get("reinvest") is not None or all(p + b <= 100.01 for p, b in zip(payout, buyback)), f"the {name} case pays out more than it earns")
        need(max(growth) <= 40, f"the {name} case grows faster than 40% a year")
        need(bool(str(c.get("why") or "").strip()), f"the {name} case gives no reason")
    if out:
        return out
    exit_ = model.get("exit") or {}
    base, median, fair = cases["base"]["exit_multiple"], exit_.get("own_median"), exit_.get("fair_multiple")
    need(number(fair), "the exit multiple is not tied to growth")
    limit = min(v for v in (median, fair) if number(v)) if number(median) or number(fair) else None
    if limit is not None and base > limit * 1.02:
        need(bool(str(exit_.get("reason") or "").strip()), "the exit multiple is above its limit and gives no reason")
    need(cases["bear"]["exit_multiple"] <= base <= cases["bull"]["exit_multiple"], "the exit multiples are out of order")
    test = float(model["cash_ps"]) * base + float(model.get("net_cash_ps") or 0)
    found = [outcome(model, case, test) for case in CASES]
    need(None not in found and found[0] <= found[1] <= found[2], "the three cases are out of order")
    need(bool(model.get("breaks")), "nothing is named that would prove it wrong")
    return out
