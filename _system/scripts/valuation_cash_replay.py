"""Paired annual cash experiments. Offline research only, never an underwriting input.

Replay the original screen and driver benchmark against a joint operating case.
No price, terminal value, return or future share change enters any forecast.
"""
from __future__ import annotations

import argparse
from datetime import date, timedelta
from itertools import pairwise
import json
import math
from pathlib import Path
from statistics import mean, median

from valuation_calibration import AFTER_SBC, BEFORE_SBC, TAGS, cash, evaluate, growth
from valuation_share_basis import BasisGap, declaration, digest, factor, validate_market


def cases(sample, prediction):
    """Keep sales growth and cash conversion from the same historical year."""
    last_sales = sample[-1]['fields']['sales']
    paths = []
    for a, b in pairwise(sample):
        change = growth([a, b], lambda r: r['fields']['sales'])
        conversion = cash(b) / b['fields']['sales']
        paths.append({'accession': b['accession'], 'sales_growth': change,
                      'cash_margin': conversion, 'cash': last_sales * (1 + change) * conversion})
    values = sorted(p['cash'] for p in paths)
    return {'origin': prediction['origin'], 'currency': prediction['currency'],
            'inputs': prediction['inputs'], 'after_sbc': prediction['after_sbc'],
            'flat': prediction['flat'], 'driver': prediction['driver'],
            'screen': prediction['screen'], 'screen_low': prediction['screen_low'],
            'screen_high': prediction['screen_high'], 'joint': values[1],
            'joint_low': values[0], 'joint_high': values[2], 'paths': paths}


def share_count(ticker, row, cache, target=None):
    """One reported diluted unit. Never infer the split epoch from a period end."""
    market = cache.get('corporate_actions') or {}
    quote = cache.get('quote') or {}
    if quote.get('symbol') != ticker or not quote.get('currency'):
        raise BasisGap('listing_identity_unverified')
    validate_market(market, quote, row['end'])
    if market['coverage_end'] < row['filed']:
        raise BasisGap('incomplete_action_window')
    tag = (row.get('tags') or {}).get('shares')
    if tag not in {ns + ':' + t for ns, groups in TAGS.items() for t in groups['shares']}:
        raise BasisGap('unknown_share_measure')
    count = row['fields'].get('shares')
    if type(count) not in (int, float) or not math.isfinite(count) or count <= 0:
        raise BasisGap('invalid_share_count')
    evidence = cache.get('share_evidence') or {}
    if evidence.get('requires_human_review'):
        raise BasisGap('unresolved_share_evidence')
    if market.get('listing_ratio') and any(e['date'] >= row['end'] for e in market['events']):
        raise BasisGap('ordinary_and_listing_share_actions_unreconciled')
    anchor = (evidence.get('accessions') or {}).get(row['accession'])
    if anchor and evidence.get('action_hash') != digest([{k: e[k] for k in ('date', 'ratio')}
                                                        for e in market['events']]):
        raise BasisGap('changed_split_history')
    basis = declaration({'share_basis': anchor}, market, observation_day=row['end'])
    epoch = basis['as_of']
    shares = count * factor(market, epoch, target or epoch)
    return {'shares': shares, 'basis': basis, 'tag': tag}


def amounts(row, per_share):
    opening = row['origin_units']['shares'] if per_share else 1
    closing = row['outcome_units']['shares'] if per_share else 1
    return {k: row[k] / opening for k in (
        'flat', 'driver', 'screen', 'screen_low', 'screen_high', 'joint', 'joint_low', 'joint_high'
    )} | {'actual': row['actual'] / closing}


def metrics(rows):
    """All point errors and interval widths are percentages of prior positive cash."""
    if not rows:
        return {'n': 0}
    result = {'n': len(rows)}
    for name in ('flat', 'screen', 'driver', 'joint'):
        errors = [100 * (r[name] - r['actual']) / r['flat'] for r in rows]
        stats = {'mae': mean(map(abs, errors)), 'median_absolute': median(map(abs, errors)),
                 'bias': mean(errors)}
        if name in ('screen', 'joint'):
            low, high = name + '_low', name + '_high'
            stats.update(inside=sum(r[low] <= r['actual'] <= r[high] for r in rows),
                         below=sum(r['actual'] < r[low] for r in rows),
                         above=sum(r['actual'] > r[high] for r in rows),
                         width=mean(100 * (r[high] - r[low]) / r['flat'] for r in rows))
            # Translate the old band without changing either side's width.
            # Separate a better center from simply offering a wider range.
            stats['inside_at_screen_width'] = sum(
                r['screen_low'] - r['screen'] <= r['actual'] - r[name] <= r['screen_high'] - r['screen']
                for r in rows)
        result[name] = stats
    return result


def summary(rows, per_share=False):
    def calculate(group):
        return metrics([amounts(r, per_share) for r in group if not (per_share and 'basis_gap' in r)])

    return {'all': calculate(rows),
            'by_issuer': {t: calculate([r for r in rows if r['ticker'] == t])
                          for t in sorted({r['ticker'] for r in rows})},
            'by_measure': {key: calculate([r for r in rows if r['after_sbc'] == net])
                           for key, net in [('after_sbc', True), ('before_sbc', False)]}}


def replay(dataset, markets):
    """Condition on availability at each origin. Later disclosures only score outcomes."""
    cutoff = date.fromisoformat(dataset['as_of'])
    histories = {}
    for ticker, history in dataset['companies'].items():
        if ticker not in AFTER_SBC | BEFORE_SBC:
            raise ValueError(f'{ticker}: undefined cash measure')
        known = [r for r in history if date.fromisoformat(r['filed']) <= cutoff]
        for r in known:
            span = (date.fromisoformat(r['end']) - date.fromisoformat(r['start'])).days
            if (not 330 <= span <= 385 or not r['currency']
                    or ('sbc' in r['fields']) != (ticker in AFTER_SBC)
                    or any(not math.isfinite(v) or isinstance(v, bool) for v in r['fields'].values())):
                raise ValueError(f'{ticker}: invalid annual cash measure')
        if (len({r['accession'] for r in known}) != len(known)
                or any(not r['accession'] or not date.fromisoformat(r['start']) <
                       date.fromisoformat(r['end']) < date.fromisoformat(r['filed']) for r in known)
                or any(a['end'] >= b['end'] or a['filed'] >= b['filed'] for a, b in pairwise(known))):
            raise ValueError(f'{ticker}: ambiguous annual filing order or identity')
        histories[ticker] = known
    history, pending = evaluate(histories)
    index = {t: {r['accession']: r for r in h} for t, h in histories.items()}
    scored, forward, excluded = [], {}, []
    for p in history + [dict(ticker=t, **r) for t, r in pending.items()]:
        t = p['ticker']
        if 'driver' not in p:
            excluded.append({'ticker': t, 'origin': p['origin'], 'reason': 'missing_sales'})
            continue
        sample = [index[t][a] for a in p['inputs']]
        window = sample + ([index[t][p['outcome']]] if 'outcome' in p else [])
        if any(date.fromisoformat(b['start']) - date.fromisoformat(a['end']) != timedelta(days=1)
               for a, b in pairwise(window)):
            excluded.append({'ticker': t, 'origin': p['origin'], 'reason': 'nonadjacent_periods'})
            continue
        row = {'ticker': t, **cases(sample, p)}
        observed = 'outcome' in p
        if observed:
            outcome = index[t][p['outcome']]
            row.update(outcome=p['outcome'], actual_period=p['actual_period'],
                       actual=p['actual'], filed=outcome['filed'])
            scored.append(row)
        else:
            forward[t] = row
        try:
            cache = markets.get(t) or {}
            units = share_count(t, sample[-1], cache)
            row['origin_units'] = units
            if observed:
                end = share_count(t, outcome, cache, units['basis']['as_of'])
                if end['tag'] != units['tag']:
                    raise BasisGap('changed_share_measure')
                row['outcome_units'] = end
        except BasisGap as exc:
            row['basis_gap'] = str(exc)
    return {'as_of': dataset['as_of'], 'total': summary(scored),
            'per_reported_diluted_unit': summary(scored, per_share=True),
            'observations': scored, 'next_annual': forward, 'excluded': excluded}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset', type=Path)
    parser.add_argument('--quotes', type=Path, required=True, help='Verified corporate-action cache directory')
    parser.add_argument('--output', type=Path, required=True, help='New private file')
    args = parser.parse_args()
    data = json.loads(args.dataset.read_text(encoding='utf-8'))
    markets = {}
    for ticker in set(data['companies']) & (AFTER_SBC | BEFORE_SBC):
        path = args.quotes / (ticker + '.json')
        if path.is_file():
            markets[ticker] = json.loads(path.read_text(encoding='utf-8'))
    result = replay(data, markets)
    serialized = json.dumps(result, indent=2, allow_nan=False)
    with args.output.open('x', encoding='utf-8') as output:
        output.write(serialized + '\n')
    print(json.dumps({k: result[k]['all'] for k in ('total', 'per_reported_diluted_unit')}))


if __name__ == '__main__':
    main()
