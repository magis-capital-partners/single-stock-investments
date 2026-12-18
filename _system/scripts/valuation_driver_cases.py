"""Economic cross-checks for proposed annual cash paths. No implicit company forecasts.

Each input row describes one forward year in consistent reporting units. Costs are
positive uses of cash. Scenario inputs must be supplied explicitly. These checks
do not write an approved model or create a published price.
"""
from __future__ import annotations

from math import isfinite


def number(row, name, *, minimum=None, maximum=None):
    n = row[name]
    if isinstance(n, bool) or not isinstance(n, (float, int)) or not isfinite(n):
        raise ValueError('Expected finite input ' + name)
    if (minimum is not None and n < minimum) or (maximum is not None and n > maximum):
        raise ValueError('Outside economic range ' + name)
    return n


def amount(row, name):
    return number(row, name, minimum=0)


def fraction(row, name):
    return number(row, name, minimum=0, maximum=1)


def uses(row, *keys):
    return sum(amount(row, k) for k in keys)


def capital_bridge(cet1, rwa, target, earnings, changes, requested_buyback):
    """Capital only, before liquidity and other regulatory constraints."""
    if min(cet1, rwa, target, requested_buyback) < 0 or not 0 < target <= 1:
        raise ValueError('Invalid capital or repurchase inputs')
    excess = cet1 + earnings + changes - target * rwa
    return {'headroom': excess, 'buyback_capacity': min(requested_buyback, max(excess, 0)),
            'capital_shortfall': max(0, -excess)}


def stream(contained, delivered_before, price, average_price, terms):
    """Allocate payable metal on both sides of a delivered-ounce threshold."""
    payable = contained * fraction(terms, 'payability')
    early = fraction(terms, 'first_share')
    late = fraction(terms, 'later_share')
    if min(contained, delivered_before, price, average_price) < 0 or not early:
        raise ValueError('Invalid delivery inputs')
    initial = min(payable, max(0, amount(terms, 'step_down') - delivered_before) / early)
    ounces = initial * early + (payable - initial) * late
    return {'delivered': ounces, 'cumulative': delivered_before + ounces,
            'cash': ounces * (price - fraction(terms, 'payment') * average_price)}


def split_acquisition(reported, acquired, prior):
    if prior <= 0:
        raise ValueError('Positive prior comparison required')
    return {'excluding_acquired': reported - acquired,
            'reported_change_pct': 100 * (reported / prior - 1),
            'excluding_acquired_change_pct': 100 * ((reported - acquired) / prior - 1)}


def rolling_cash(annual, prior_ytd, current_ytd):
    result = {k: annual[k] - prior_ytd[k] + current_ytd[k] for k in ('ocf', 'capex')}
    result['cash_after_capex'] = result['ocf'] - result['capex']
    return result


def operations(family, row):
    """Cash generated before common funding obligations, in reporting currency."""
    if family == 'lender':
        spread = (amount(row, 'average_receivables') * fraction(row, 'loan_yield')
                  - amount(row, 'average_funding') * fraction(row, 'funding_cost'))
        # Charge-offs draw down the allowance. They are not a second P&L cost.
        provision = amount(row, 'net_chargeoffs') + number(row, 'change_in_allowance')
        profit = (amount(row, 'billed') * fraction(row, 'merchant_fee') + amount(row, 'card_fees')
                  + spread - provision - uses(row, 'rewards', 'operating_costs', 'taxes', 'preferred'))
        return profit - number(row, 'required_capital_increase')
    if family == 'holding':
        # Use upstream distributions once. Exclude subsidiary cash and EBITDA.
        return (amount(row, 'upstream') + amount(row, 'parent_investment_income')
                - uses(row, 'overhead', 'taxes', 'subsidiary_support'))
    if family == 'network':
        sales = (amount(row, 'billable_volume') * fraction(row, 'service_yield')
                 + amount(row, 'transactions') * amount(row, 'fee_per_transaction')
                 + amount(row, 'cross_border') * fraction(row, 'cross_border_yield')
                 + amount(row, 'other_services') - amount(row, 'cash_incentives'))
    elif family in ('subscriptions', 'exchange'):
        sales = (amount(row, 'recurring_open') * fraction(row, 'revenue_retention')
                 * (1 + number(row, 'price_change', minimum=-1)) + amount(row, 'new_recurring')
                 + amount(row, 'volume') * amount(row, 'net_fee') + number(row, 'net_investment_income'))
    elif family == 'royalty':
        sales = (amount(row, 'production') * amount(row, 'realized_price') * fraction(row, 'royalty_interest')
                 + number(row, 'net_stream_receipts'))
    elif family == 'concession':
        sales = (amount(row, 'traffic') * amount(row, 'tariff') + amount(row, 'commercial_sales')
                 - amount(row, 'handback_reserve'))
    elif family in ('operator', 'platform', 'acquirer'):
        if not row['segments']:
            raise ValueError('Supply segment volume, mix, price and currency')
        sales = sum(amount(s, 'units') * amount(s, 'net_price') * number(s, 'fx', minimum=1e-12)
                    for s in row['segments'])
        if family == 'acquirer':
            # Acquired sales are outside the legacy segments and post-close only.
            sales += amount(row, 'post_close_sales')
    else:
        raise ValueError('Unsupported business family')
    return sales - number(row, 'working_capital_increase') - uses(
        row, 'cash_operating_costs', 'taxes', 'maintenance', 'growth_capex')


def continuation(earnings, rate, growth, incremental_return):
    if not -1 < growth < rate or not 0 < rate < 1 or incremental_return <= 0 or growth > incremental_return:
        raise ValueError('Terminal growth must be funded and below the discount rate')
    if earnings < 0:
        raise ValueError('A loss-making perpetuity requires a separate recovery case')
    return earnings * (1 + growth) * (1 - max(0, growth) / incremental_return) / (rate - growth)


def project(family, case):
    """Per current share. Discount a finite schedule or a single funded perpetuity.

    Interest, principal and outside claims are paid in the year due. Buybacks
    reduce next year's participation count. A continuing holder receives only
    distributions, never the repurchase proceeds a second time.
    """
    rate = number(case, 'discount_rate', minimum=0.000001, maximum=.999999)
    cash = amount(case, 'unrestricted_cash')
    shares = number(case, 'shares', minimum=1e-12)
    debt = amount(case, 'debt')
    if not case['years']:
        raise ValueError('Explicit cash path required')
    schedule, value = [], 0
    for year, r in enumerate(case['years'], 1):
        if r['year'] != year or not r['evidence']:
            raise ValueError('Every year requires a dated, sourced bridge')
        cash_flow = operations(family, r)
        if amount(r, 'sbc_cash_cost') and amount(r, 'sbc_new_shares'):
            raise ValueError('Charge compensation in cash or through dilution once')
        shares += amount(r, 'sbc_new_shares')
        opening = cash
        debt += amount(r, 'new_borrowing') - amount(r, 'principal_due')
        if debt < -1e-8:
            raise ValueError('Principal paid exceeds funded debt')
        funding = (opening + cash_flow + r['new_borrowing'] - uses(
            r, 'interest', 'principal_due', 'senior_claims', 'acquisition_spend', 'sbc_cash_cost'))
        if family == 'lender' and r['interest']:
            raise ValueError('Bank funding cost is already in the lending spread')
        available = funding - amount(r, 'minimum_cash')
        if available < -1e-8:
            return {'status': 'funding_gap', 'year': year, 'shortfall': -available,
                    'schedule': schedule, 'pv_per_share': None}
        dividend = amount(r, 'distribution')
        buyback = amount(r, 'buyback')
        if dividend + buyback > available + 1e-8:
            raise ValueError('Distributions exceed funded capital')
        per_share = dividend / shares
        if buyback:
            shares -= buyback / number(r, 'buyback_price', minimum=1e-12)
            if shares <= 0:
                raise ValueError('Repurchase eliminates the entire share base')
        cash = funding - dividend - buyback
        if year == len(case['years']):
            terminal = case['terminal']
            if terminal['type'] == 'finite':
                # Final recovery is before remaining debt and reclamation.
                tail = amount(terminal, 'recovery') - uses(terminal, 'closure_cost') + cash - debt
                if tail < 0:
                    return {'status': 'funding_gap', 'year': year, 'shortfall': -tail,
                            'schedule': schedule, 'pv_per_share': None}
            elif terminal['type'] == 'funded' and family not in ('royalty', 'concession'):
                if debt > 1e-8:
                    raise ValueError('Extend the maturity ladder or explicitly settle remaining debt')
                tail = (continuation(number(terminal, 'normalized_earnings'), rate,
                                     number(terminal, 'growth'), amount(terminal, 'incremental_return'))
                        + cash - r['minimum_cash'])
            else:
                raise ValueError('Finite rights require explicit runoff and recovery')
            per_share += tail / shares
        value += per_share / (1 + rate)**year
        schedule.append(dict(year=year, opening=opening, operating_cash=cash_flow,
                             closing=cash, debt=debt, shares=shares, cash_per_share=per_share))
    return {'status': 'research_only', 'schedule': schedule, 'pv_per_share': value}
