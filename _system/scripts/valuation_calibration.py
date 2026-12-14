"""Walk-forward owner-cash tests on first-filed annual observations.

No prices or hindsight revisions enter a forecast. The comparison is in total
cash because per-share changes also require a verified split and class ledger.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import date
from itertools import pairwise
import json
import math
from pathlib import Path
from statistics import mean, median

TAGS = {
    'us-gaap': {
        'ocf': ['NetCashProvidedByUsedInOperatingActivities'],
        'capex': ['PaymentsToAcquirePropertyPlantAndEquipment'],
        'shares': ['WeightedAverageNumberOfDilutedSharesOutstanding'],
        'sbc': ['ShareBasedCompensation'],
        'sales': ['Revenues', 'RevenueFromContractWithCustomerExcludingAssessedTax', 'SalesRevenueNet']},
    'ifrs-full': {
        'ocf': ['CashFlowsFromUsedInOperatingActivities'],
        'capex': ['PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities'],
        'shares': ['AdjustedWeightedAverageShares'], 'sbc': ['SharebasedPaymentExpense'],
        'sales': ['Revenue']}}
# Same measures as the original test. No silently zeroing missing compensation.
AFTER_SBC = {'MCO', 'MSCI', 'WCN', 'COST'}
BEFORE_SBC = {'CP', 'HEI', 'RACE'}


def annual(payload, ticker, as_of):
    if ticker not in AFTER_SBC | BEFORE_SBC:
        raise ValueError('Define a comparable cash measure first')
    filings = defaultdict(dict)
    for ns, groups in TAGS.items():
        for field, tags in groups.items():
            for tag in tags:
                units = payload['facts'].get(ns, {}).get(tag, {}).get('units', {})
                for unit, rows in units.items():
                    for r in rows:
                        if r.get('form') not in ('10-K', '20-F', '40-F') or r['filed'] > as_of or not r.get('start'):
                            continue
                        end = date.fromisoformat(r['end'])
                        if not (330 <= (end - date.fromisoformat(r['start'])).days <= 385
                                and 0 < (date.fromisoformat(r['filed']) - end).days < 190):
                            continue
                        if (field == 'shares') != (unit == 'shares') or not math.isfinite(r['val']):
                            continue
                        key = r['end'], r['filed'], r['accn'], r['start'], ns
                        filings[key].setdefault(field, (unit, r['val'], tag))
    records = {}
    fields = ['ocf', 'capex', 'shares'] + (['sbc'] if ticker in AFTER_SBC else [])
    for (end, filed, acc, start, ns), items in sorted(filings.items()):
        if end in records or not set(fields) <= items.keys() or items['shares'][1] <= 0:
            continue
        currency = items['ocf'][0]
        if any(items[k][0] != currency for k in fields if k != 'shares'):
            continue
        names = fields + (['sales'] if 'sales' in items and items['sales'][0] == currency else [])
        records[end] = dict(end=end, filed=filed, accession=acc, start=start, currency=currency,
                            fields={k: items[k][1] for k in names},
                            tags={k: ns + ':' + items[k][2] for k in names})
    return list(records.values())


def cash(row):
    x = row['fields']
    return x['ocf'] - abs(x['capex']) - (abs(x['sbc']) if 'sbc' in x else 0)


def growth(rows, measure):
    return median((measure(b) / measure(a)) ** (365.25 / (date.fromisoformat(b['end']) -
                  date.fromisoformat(a['end'])).days) - 1 for a, b in pairwise(rows))


def forecast(rows):
    if (len(rows) != 4 or len({r['currency'] for r in rows}) != 1
            or len({'sbc' in r['fields'] for r in rows}) != 1 or min(map(cash, rows)) <= 0):
        raise ValueError('Four comparable positive annual cash observations required')
    previous = cash(rows[-1])
    generic = max(-.05, min(.0875, growth(rows, cash)))
    result = dict(origin=rows[-1]['filed'], inputs=[r['accession'] for r in rows],
                  currency=rows[-1]['currency'], after_sbc='sbc' in rows[-1]['fields'],
                  flat=previous, screen=previous * (1 + generic),
                  screen_low=previous * (1 + max(-.15, generic - .05)),
                  screen_high=previous * (1 + min(.1225, generic + .05)))
    if all(r['fields'].get('sales', 0) > 0 for r in rows):
        sales_growth = growth(rows, lambda r: r['fields']['sales'])
        sales = rows[-1]['fields']['sales'] * (1 + sales_growth)
        fields = ['ocf', 'capex'] + (['sbc'] if result['after_sbc'] else [])
        ratios = {f: median((r['fields'][f] if f == 'ocf' else abs(r['fields'][f])) /
                            r['fields']['sales'] for r in rows[-3:]) for f in fields}
        result.update(sales=sales, sales_growth=sales_growth, ratios=ratios,
                      driver=sales * (ratios['ocf'] - ratios['capex'] - ratios.get('sbc', 0)))
    return result


def comparable(rows):
    return len({r['currency'] for r in rows}) == 1 and all(
        330 <= (date.fromisoformat(b['end']) - date.fromisoformat(a['end'])).days <= 385
        and a['filed'] < b['end'] for a, b in pairwise(rows))


def evaluate(records):
    predictions, pending = [], {}
    for t, history in records.items():
        for i in range(4, len(history) + 1):
            sample = history[i-4:i]
            if not comparable(sample) or min(map(cash, sample)) <= 0:
                continue
            row = forecast(sample)
            if i == len(history):
                pending[t] = row
                continue
            outcome = history[i]
            if not comparable([sample[-1], outcome]) or row['after_sbc'] != ('sbc' in outcome['fields']):
                continue
            actual = cash(outcome)
            errors = {k: 100 * (row[k] - actual) / row['flat'] for k in ('flat', 'screen', 'driver') if k in row}
            predictions.append(dict(ticker=t, **row, actual=actual, actual_period=outcome['end'],
                                    outcome=outcome['accession'], errors_pct_prior=errors,
                                    inside=row['screen_low'] <= actual <= row['screen_high']))
    return predictions, pending


def score(rows):
    if not rows:
        return {'n': 0}
    stats = {'n': len(rows), 'inside': sum(r['inside'] for r in rows)}
    for name in ('flat', 'screen', 'driver'):
        errors = [r['errors_pct_prior'][name] for r in rows if name in r['errors_pct_prior']]
        if errors:
            stats[name] = dict(n=len(errors), mae=round(mean(map(abs, errors)), 3),
                               median_absolute=round(median(map(abs, errors)), 3), bias=round(mean(errors), 3))
    return stats


def report(dataset):
    rows, pending = evaluate(dataset['companies'])
    paired = [r for r in rows if 'driver' in r]
    return {'as_of': dataset['as_of'], 'screen_sample': score(rows), 'paired': score(paired),
            'paired_by_issuer': {t: score([r for r in paired if r['ticker'] == t]) for t in pending},
            'paired_by_measure': {k: score([r for r in paired if r['after_sbc'] == flag])
                                  for k, flag in [('after_sbc', True), ('before_sbc', False)]},
            'next_annual_observation': pending, 'historical': rows}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset', type=Path)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    data = report(json.loads(args.dataset.read_text(encoding='utf-8')))
    if args.output:
        args.output.write_text(json.dumps(data, indent=2, allow_nan=False) + '\n', encoding='utf-8')
    print(json.dumps({k: v for k, v in data.items() if k not in ('historical', 'next_annual_observation')}))
