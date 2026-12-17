"""Private competitive-duration studies. No write path to shared forecasts.

Sales, earnings, cash, debt and shares use the same scale. Input rates are
fractions. Return fields ending in _pct are percentages per year.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date
from math import floor, isclose, prod

from valuation_driver_cases import amount, continuation, fraction, number
from valuation_forecast import _irr, _npv

HURDLE = .10
HOLD = 7
MULTIPLES = (18, 20, 22, 25, 30)


def anniversary(anchor, n):
    try:
        return anchor.replace(year=anchor.year + n)
    except ValueError:  # leap day
        return anchor.replace(year=anchor.year + n, day=28)


def _price(annual, case, price):
    """Price the completed ledger. The quote never drives operations or repurchases."""
    last = annual[-1]
    tail = continuation(last['steady_owner_cash'], HURDLE, number(case, 'terminal_growth'),
                        amount(case, 'terminal_roe')) / last['shares']
    flows = [{'year': r['year'], 'amount_per_share': r['dividend_ps']} for r in annual]
    flows[-1]['amount_per_share'] += tail
    before, after = flows[:HOLD], flows[HOLD:]
    hold = annual[HOLD - 1]
    factor = (1 + HURDLE) ** hold['year']
    sale = _npv(after, HURDLE) * factor
    pv = _npv(flows, HURDLE)

    def realization(proceeds):
        exit_flows = before[:-1] + [dict(before[-1], amount_per_share=hold['dividend_ps'] + proceeds)]
        return {'pv': _npv(exit_flows, HURDLE), 'irr_pct': _irr(price, exit_flows)}

    result = realization(sale)
    if not isclose(result['pv'], pv, abs_tol=1e-7):
        raise ValueError('Holding-date value does not reconcile with the full DCF')
    eps = hold['eps']
    required = max(0, price - _npv(before, HURDLE)) * factor
    first = annual[0]['eps']
    return dict(**result, full_irr_pct=_irr(price, flows), sale=sale,
                tail_ps=tail, tail_pct=100 * tail / (1 + HURDLE)**last['year'] / pv if pv else None,
                margin_of_safety_pct=100 * (1 - price / pv) if pv else None,
                eps_growth_pct=100 * ((eps / first)**(1 / (HOLD - 1)) - 1) if min(first, eps) > 0 else None,
                exit_pe=sale / eps if eps > 0 else None,
                required_pe=required / eps if eps > 0 else None,
                multiples=[dict(pe=m, required_eps=required / m, **realization(m * eps))
                           for m in MULTIPLES if eps > 0])


def infrastructure(spec, tax):
    """Start-of-year cohorts with staggered commissioning and separate renewal clocks.

    Standalone NPV holds utilization flat at each observed scenario level until
    the shell retires. The actual ledger below uses each year's utilization.
    """
    machine, shell = spec['machine_life'], spec['building_life']
    if (type(machine) is not int or type(shell) is not int or not 0 < machine < shell <= 100
            or len(spec['spending']) != len(spec['utilization'])):
        raise ValueError('Check equipment lives and utilization periods')
    lag = number(spec, 'lag_months', minimum=6, maximum=24) / 12
    equipment = fraction(spec, 'machine_fraction')
    margin, yield_full = fraction(spec, 'cash_margin'), amount(spec, 'full_sales_per_dollar')
    depreciation = equipment / machine + (1 - equipment) / shell
    series = []
    for i, spending in enumerate(spec['spending']):
        amount({'spending': spending}, 'spending')
        use = fraction({'utilization': spec['utilization'][i]}, 'utilization')
        per_dollar = use * yield_full * margin
        # No assumed tax benefit on losses or salvage at retirement.
        cash = per_dollar - max(0, per_dollar - depreciation) * tax
        npv = -1 + sum(cash / (1 + HURDLE)**(lag + n) for n in range(1, shell + 1))
        npv -= sum(equipment / (1 + HURDLE)**(lag + n) for n in range(machine, shell, machine))
        cohorts = []
        for v, cost in enumerate(spec['spending'][:i + 1]):
            if not cost:
                continue
            age = i - v - lag
            active = min(1, max(0, age + 1))
            def replace(life):
                return floor(max(0, age + 1) / life) > floor(max(0, age) / life)
            replacement = cost * (equipment * replace(machine) + (1 - equipment) * replace(shell))
            revenue = cost * active * use * yield_full
            da = cost * active * depreciation
            cohorts.append(dict(vintage=v + 1, installed=cost, online=active, revenue=revenue,
                                replacement=replacement, depreciation=da, operating_profit=revenue * margin - da,
                                npv_at_hurdle=cost * npv))
        totals = {k: sum(c[k] for c in cohorts) for k in ('revenue', 'depreciation', 'replacement', 'operating_profit')}
        series.append(dict(cohorts=cohorts, growth=spending, utilization=use,
                           steady_return_pct=100 * (cash - depreciation), **totals))
    return series


def _operations(sales, y, tax):
    if not sales or sales.keys() != y['streams'].keys():
        raise ValueError('Every opening revenue stream needs an annual driver path')
    segments = {}
    contribution = 0
    for name, stream in y['streams'].items():
        prior = amount(sales, name)
        if 'volume_factors' in stream:
            factors = stream['volume_factors']
            implied = prod(1 + number(factors, k, minimum=-1) for k in factors) - 1
            if not isclose(implied, number(stream, 'volume'), abs_tol=1e-9):
                raise ValueError('Unreconciled volume factors for ' + name)
        value = prior
        for key in ('volume', 'price', 'share'):
            value *= 1 + number(stream, key, minimum=-1)
        margin = number(stream, 'margin', maximum=1)
        sales[name] = value
        segments[name] = dict(**stream, revenue=value, profit=value * margin)
        # The investment floor applies to incremental sales at this year's
        # margin. Margin recovery on the installed base requires no new sales.
        contribution += max(0, value - prior) * max(0, margin) * (1 - tax)
    revenue = sum(sales.values())
    profit = sum(s['profit'] for s in segments.values())
    required = contribution / number(y, 'growth_return', minimum=1e-12)
    wc = number(y, 'working_capital')
    expansion = max(amount(y, 'expansion'), required - max(wc, 0))
    return dict(segments=segments, revenue=revenue, operating_profit=profit,
                depreciation=amount(y, 'depreciation'), maintenance=amount(y, 'maintenance'),
                expansion=expansion, working_capital=wc, growth_investment=expansion + wc,
                incremental_earnings=contribution,
                incremental_return_pct=100 * contribution / (expansion + wc) if expansion + wc > 0 else None)


def _allocation(y, shares, earnings, available):
    sbc = _optional(y, 'sbc_issued')
    awards = sbc / number(y, 'sbc_price', minimum=1e-12) if sbc else 0
    issued = _optional(y, 'issued_shares') + awards
    outstanding = shares + issued
    buyback = fraction(y, 'buyback_fraction') * available
    price = retired = 0
    if buyback:
        price = earnings / outstanding * number(y, 'buyback_pe', minimum=1e-12)
        if price <= 0 or buyback >= price * outstanding:
            raise ValueError('Repurchase needs positive earnings and surviving shares')
        retired = buyback / price
    closing = outstanding - retired
    return dict(opening_shares=shares, issued=issued, sbc_shares=awards, buyback=buyback, buyback_price=price,
                retired=retired, shares=closing, eps=earnings / closing,
                dividend_ps=(available - buyback) / closing, distributions=available - buyback)


def _optional(row, field):
    return amount(row, field) if field in row else 0


def _failure(annual, phase, gap, **details):
    return dict(status='funding_gap', period=len(annual) + 1, phase=phase, gap=gap,
                pv=None, irr_pct=None, multiples=[], annual=annual, **details)


def project(case, as_of, price):
    """Run one scenario, with a fixed holding period and a longer explicit forecast."""
    anchor = date.fromisoformat(as_of)
    if not 10 <= len(case['years']) <= 20:
        raise ValueError('Supply 10–20 annual operating assessments')
    sales = dict(case['sales'])
    debt, shares = amount(case, 'debt'), number(case, 'shares', minimum=1e-12)
    tax_rate = fraction(case, 'tax')
    cash = amount(case, 'cash') - amount(case, 'restricted')
    floor, facility = amount(case, 'floor'), amount(case, 'facility')
    capacity = (infrastructure(case['infrastructure'], tax_rate)
                if 'infrastructure' in case else [None] * len(case['years']))
    if len(capacity) != len(case['years']):
        raise ValueError('Incomplete infrastructure path')
    payable = _optional(case, 'opening_payable')
    loans = _optional(case, 'opening_loans')
    if cash < 0 or not price > 0:
        raise ValueError('Check accessible cash and the positive reference price')
    annual = []
    for i, y in enumerate(case['years'], 1):
        end = anniversary(anchor, i)
        year = (end - anchor).days / 365.25
        opening_cash, opening_debt = cash, debt
        released = _optional(y, 'released')
        purchase, draw = _optional(y, 'purchase'), _optional(y, 'draw')
        redeem = _optional(y, 'redeem')
        if redeem > debt:
            raise ValueError('Redemption exceeds opening debt')
        cash += released + draw - purchase - redeem
        debt += draw - redeem
        # Never borrow against cash from operations or an asset sale later this year.
        initial_need = max(0, floor - cash)
        bridge = min(facility, initial_need)
        facility -= bridge
        cash += bridge
        debt += bridge
        if cash < floor - 1e-7:
            return _failure(annual, 'settlement', floor - cash, need=initial_need,
                            funding=bridge, opening_cash=opening_cash)
        operations = _operations(sales, y, tax_rate)
        cohort = capacity[i - 1]
        if cohort:
            for target, source in [('revenue', 'revenue'), ('operating_profit', 'operating_profit'),
                                   ('depreciation', 'depreciation'), ('maintenance', 'replacement'),
                                   ('expansion', 'growth'), ('growth_investment', 'growth')]:
                operations[target] += cohort[source]
            # New capacity is funded directly. Its utilization return is separate
            # from the incremental return on the existing sales streams.
        additions = operations['maintenance'] + operations['expansion']
        leased, deferred, paid = (_optional(y, k) for k in ('finance_lease', 'new_payable', 'payable_paid'))
        if leased + deferred > additions or paid > payable + 1e-7:
            raise ValueError('Invalid capital payable or financed equipment')
        payable += deferred - paid
        cash_capex = additions - leased - deferred + paid
        profit = operations['operating_profit']
        interest = debt * amount(y, 'interest_rate')
        interest -= _optional(y, 'interest_saving')
        if interest < 0:
            raise ValueError('Interest adjustment exceeds interest expense')
        tax = max(0, profit - interest) * tax_rate
        outside = _optional(y, 'outside') + sum(max(0, s['profit']) * fraction(s, 'outside_fraction')
                                                for s in operations['segments'].values() if 'outside_fraction' in s)
        originations, collections, losses = (_optional(y, k) for k in ('originations', 'collections', 'chargeoffs'))
        loan_change = originations - collections - losses
        loans += loan_change
        if loans < -1e-7:
            raise ValueError('Negative loan balance')
        # Stress losses above amounts embedded in segment margins, no tax benefit.
        earnings = profit - interest - tax - outside - losses
        owner = earnings + operations['depreciation'] - operations['maintenance']
        sbc = _optional(y, 'sbc_issued')
        operating_cash = owner - operations['growth_investment'] - loan_change + deferred - paid + leased + sbc
        # A new lease is principal, not a second cash inflow. Interest begins next year.
        debt += leased
        realization = _optional(y, 'realization')
        maturity = _optional(y, 'maturity')
        rolled = maturity * (fraction(y, 'rollover') if maturity else 0)
        if maturity > debt + 1e-7:
            raise ValueError('Maturity exceeds outstanding debt')
        cash += operating_cash + realization - maturity + rolled
        debt -= maturity - rolled
        need = max(0, floor - cash)
        borrowing = min(facility, need)
        facility -= borrowing
        cash += borrowing
        debt += borrowing
        if cash < floor - 1e-7:
            return _failure(annual, 'year end', floor - cash, need=need, funding=borrowing,
                            operations=operations, owner_cash=operating_cash)
        reserve = _optional(y, 'reserve')
        excess = max(0, cash - floor - reserve)
        above_target = max(0, debt - _optional(y, 'debt_target'))
        repayment = min(above_target, excess * fraction(y, 'repay_fraction')) if 'repay_fraction' in y else 0
        debt -= repayment
        cash -= repayment
        available = excess - repayment
        allocation = _allocation(y, shares, earnings, available)
        cash -= available
        shares = allocation['shares']
        drawn = draw + bridge + borrowing
        change = drawn - redeem - maturity + rolled - repayment
        if (not isclose(opening_cash + released - purchase + change + operating_cash + realization
                        - allocation['distributions'] - allocation['buyback'], cash, abs_tol=1e-6)
                or not isclose(opening_debt + change + leased, debt, abs_tol=1e-6)):
            raise ValueError('Unreconciled cash or debt')
        steady = owner + (cohort['replacement'] - cohort['depreciation'] if cohort else 0)
        # Separate the sales-based funding assumption from the return implied
        # by changes in total operating earnings, including margin and capacity.
        nopat = profit - max(0, profit) * tax_rate - losses
        capital = operations['growth_investment'] + loan_change
        invested = incremental = None
        if len(annual) >= 3:
            invested = capital + sum(row['net_growth_capital'] for row in annual[-2:])
            if invested > 1e-7:
                incremental = 100 * (nopat - annual[-3]['nopat']) / invested
        annual.append(dict(date=end.isoformat(), year=year, **operations, **allocation,
                           nopat=nopat, net_growth_capital=capital, growth_capital_3y=invested,
                           incremental_roic_3y_pct=incremental, growth_return=y['growth_return'],
                           economic_additions=additions, cash_capex=cash_capex, payable=payable,
                           finance_lease=leased, sbc_issued=sbc, infrastructure=cohort,
                           originations=originations, collections=collections, chargeoffs=losses, loans=loans,
                           opening_cash=opening_cash, opening_debt=opening_debt, cash=cash, debt=debt,
                           purchase=purchase, released=released, redeemed=redeem, cash_floor=floor,
                           maturity=maturity, rolled=rolled, repayment=repayment, drawn=drawn,
                           facility_left=facility, realization=realization, outside=outside,
                           owner_cash=operating_cash, settlement_need=initial_need,
                           interest=interest, tax=tax, earnings=earnings, steady_owner_cash=steady))
    if payable > 1e-7:
        raise ValueError('Settle the equipment payable before continuation')
    return dict(status='draft', annual=annual, **_price(annual, case, price))


def _digest(obj):
    raw = json.dumps(obj, sort_keys=True, allow_nan=False, separators=(',', ':')).encode()
    return hashlib.sha256(raw).hexdigest()


def study(spec, quote, check_date):
    """Build a private research exhibit, never an approval or a shared quote."""
    anchor = date.fromisoformat(spec['as_of'])
    due = anniversary(anchor, 1)
    now = date.fromisoformat(check_date)
    if now < anchor:
        raise ValueError('Assessment is dated in the future')
    if any(quote[k] != spec[k] for k in ('ticker', 'as_of')) or quote.get('currency', 'USD') != spec['currency']:
        raise ValueError('Mismatched quote, currency or reference date')
    price = number(quote, 'price', minimum=1e-12)
    if not spec['sources'] or not spec['advantage'].strip() or not spec['monitor'].strip():
        raise ValueError('Document competitive advantage, sources and annual tests')
    result = {k: spec[k] for k in ('ticker', 'currency', 'as_of', 'advantage', 'monitor', 'sources')}
    result.update(schema='compounder-study/1', return_publishable=False, review_due=due.isoformat(),
                  hurdle_pct=100 * HURDLE, holding_years=HOLD, quote=quote, cases={},
                  status='review_due' if now >= due else 'draft', input_hash=_digest(spec),
                  review_gap=spec.get('review_gap'), notes=spec.get('notes', []))
    if now >= due:
        return result
    required = {'base', 'bear', 'bull', 'competition', 'funding', 'allocation'}
    missing = required - spec['cases'].keys()
    if missing:
        raise ValueError('Missing scenarios ' + ', '.join(sorted(missing)))
    seen = set()
    for key, case in spec['cases'].items():
        if not case['reason'].strip():
            raise ValueError('Explain each scenario')
        fingerprint = _digest({k: v for k, v in case.items() if k != 'reason'})
        if fingerprint in seen:
            raise ValueError('Supply distinct scenario inputs')
        seen.add(fingerprint)
        output = project(case, spec['as_of'], price)
        result['cases'][key] = dict(reason=case['reason'], years=len(case['years']),
                                    terminal_growth=case['terminal_growth'], terminal_roe=case['terminal_roe'],
                                    **output)
    return result


def main(argv=None):
    import argparse
    from pathlib import Path

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('assessments', type=Path)
    parser.add_argument('quotes', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--check-date', default=date.today().isoformat())
    args = parser.parse_args(argv)
    if Path(__file__).resolve().parents[2] in args.output.resolve().parents:
        raise ValueError('Keep private research output outside the checkout')
    specs, quotes = (json.loads(p.read_text(encoding='utf-8-sig')) for p in (args.assessments, args.quotes))
    index = {q['ticker']: q for q in quotes}
    if (not specs or len(specs) != len(index) or len(quotes) != len(index)
            or {s['ticker'] for s in specs} != set(index)):
        raise ValueError('Supply one quote and assessment per issuer')
    studies = [study(s, index[s['ticker']], args.check_date) for s in specs]
    payload = json.dumps(dict(schema='compounder-book/1', studies=studies), allow_nan=False)
    with args.output.open('x', encoding='utf-8') as stream:
        stream.write(payload + '\n')


if __name__ == '__main__':
    main()
