"""Freeze and later score simple, prospective operating checks for the December review.

These are two mechanical comparators for reported quarterly results. The
issuer-specific analysts can challenge both. No per-share output or valuation.
"""
import argparse
from datetime import date
import json
from math import isfinite
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / '_system/data/compounder_quarterly_benchmarks.json'
AS_OF = '2026-12-13'
OPERATING = 'OperatingIncomeLoss'
NET = 'RevenueFromContractWithCustomerExcludingAssessedTax'
GROSS = 'RevenueFromContractWithCustomerIncludingAssessedTax'
REVENUE = {**dict.fromkeys(('MA', 'CME', 'CP', 'WCN', 'GOOGL'), 'Revenues'),
           **dict.fromkeys(('V', 'MCO', 'MSCI', 'ICE', 'MIAX', 'TPL', 'LB', 'AMZN', 'META'), NET),
           'CBOE': GROSS, 'CPRT': GROSS}


def source(ticker):
    if ticker not in REVENUE:
        raise ValueError('Unknown issuer for this observation date')
    path = ROOT / '_system/reference/market-data/valuation_fundamentals' / (ticker + '.json')
    return json.loads(path.read_text(encoding='utf-8'))


def pair(data, ticker, start, end, form, as_of):
    """Both measures must come from the same primary filing, currency and period."""
    selected = []
    for tag in (REVENUE[ticker], OPERATING):
        candidates = [o for o in data['primary_observations'] if o.get('field') == tag and
                      o.get('source_kind') == 'primary' and o.get('start') == start and o.get('period') == end
                      and o.get('form') == form and end < o.get('filed', '') <= as_of]
        if len(candidates) != 1:
            raise ValueError('Missing or ambiguous quarterly period for ' + tag)
        o = candidates[0]
        accession = re.search(r'\d{10}-\d{2}-\d{6}$', o['locator'])
        if (not accession or not re.fullmatch(r'https://data\.sec\.gov/api/xbrl/companyfacts/CIK\d{10}\.json', o['source_url'])
                or not isfinite(o['value']) or not o.get('currency')):
            raise ValueError('Primary accession, amount and currency required')
        selected.append((o['source_url'], accession.group(), o['filed'], o['currency'], o['value']))
    if selected[0][:-1] != selected[1][:-1]:
        raise ValueError('Reconcile the periods before forming a margin')
    url, acc, filed, unit, sales = selected[0]
    return dict(start=start, end=end, form=form, source=url, accession=acc, filed=filed, currency=unit,
                sales=sales, operating_profit=selected[1][-1])


def amounts(line, subtract=None):
    return {k: line[k] - (subtract[k] if subtract else 0) for k in ('sales', 'operating_profit')}


def benchmark(ticker, data):
    # US calendar fiscal Q4 is derived from FY less 9M. Visa and Copart publish
    # the corresponding quarter directly as fiscal Q1 and Q2 respectively.
    if ticker == 'V':
        start, end, form = '2025-10-01', '2026-09-30', '10-K'
    elif ticker == 'CPRT':
        start, end, form = '2026-08-01', '2026-10-31', '10-Q'
    else:
        start, end, form = '2026-01-01', '2026-09-30', '10-Q'
    if data['latest_report']['period'] != end:
        raise ValueError('Reconcile latest quarterly disclosure')
    current = pair(data, ticker, start, end, form, AS_OF)
    prior = pair(data, ticker, str(int(start[:4])-1)+start[4:], '2025'+end[4:], form, AS_OF)
    if current['accession'] != prior['accession']:
        raise ValueError('Use a matched prior comparison')
    if ticker == 'CPRT':
        last = pair(data, ticker, '2025-11-01', '2026-01-31', '10-Q', AS_OF)
        target = ['2026-11-01', '2027-01-31']
    elif ticker == 'V':
        last = pair(data, ticker, '2025-10-01', '2025-12-31', '10-Q', AS_OF)
        target = ['2026-10-01', '2026-12-31']
    else:
        last = pair(data, ticker, '2025-01-01', '2025-12-31', '10-K', AS_OF)
        target = ['2026-10-01', '2026-12-31']
    if len({(p['currency'], p['source']) for p in (current, prior, last)}) != 1:
        raise ValueError('Reporting basis mismatch')
    annual_bridge = last['form'] == '10-K'
    seasonal = amounts(last, prior if annual_bridge else None)
    if min(current['sales'], prior['sales'], seasonal['sales']) <= 0:
        raise ValueError('Positive comparable sales required')
    sales = seasonal['sales'] * current['sales'] / prior['sales']
    margin = current['operating_profit'] / current['sales']
    return dict(target=target, currency=current['currency'], sales_tag=REVENUE[ticker],
                annual_less_nine_months=annual_bridge, inputs=[current, prior, last], seasonal=seasonal,
                scaled=dict(sales=round(sales), operating_profit=round(sales * margin)))


def score(ticker, frozen, data, as_of):
    """Use both reported legs of Q4, with no substitution for a missing leg."""
    start, end = frozen['target']
    if as_of <= end:
        return {'status': 'pending'}
    if REVENUE[ticker] != frozen['sales_tag']:
        raise ValueError('Measurement changed')
    interim = None
    if frozen['annual_less_nine_months']:
        interim = pair(data, ticker, start[:4]+'-01-01', start[:4]+'-09-30', '10-Q', as_of)
        full = pair(data, ticker, start[:4]+'-01-01', end, '10-K', as_of)
        original = frozen['inputs'][0]
        if amounts(interim) != amounts(original):
            raise ValueError('Reconcile the restated nine-month baseline')
    else:
        full = pair(data, ticker, start, end, '10-Q', as_of)
    sources = [v for v in (full, interim) if v]
    if any(v['currency'] != frozen['currency'] or v['source'] != frozen['inputs'][0]['source'] for v in sources):
        raise ValueError('Reconcile the outcome currency or issuer')
    actual = amounts(full, interim)
    return {'status': 'observed', 'actual': actual, 'sources': sources,
            'forecast_minus_actual': {kind: {k: frozen[kind][k] - v for k, v in actual.items()}
                                      for kind in ('seasonal', 'scaled')}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--freeze', type=Path, help='New, dated output only')
    parser.add_argument('--score', type=date.fromisoformat)
    args = parser.parse_args()
    if args.freeze and args.score:
        parser.error('Keep vintage creation and scoring separate')
    if args.score:
        frozen = json.loads(DATA.read_text(encoding='utf-8'))
        if args.score.isoformat() < frozen['as_of']:
            parser.error('Do not score a forecast before it was made')
        results = {}
        for t, b in frozen['companies'].items():
            try:
                results[t] = score(t, b, source(t), args.score.isoformat())
            except (ValueError, KeyError, OSError) as exc:
                results[t] = {'status': 'awaiting_comparable_evidence', 'reason': str(exc)}
        print(json.dumps(results, indent=2))
        return
    records = {t: benchmark(t, source(t)) for t in sorted(REVENUE)}
    data = {'as_of': AS_OF, 'purpose': 'Quarterly research benchmarks only', 'companies': records}
    if args.freeze:
        with args.freeze.open('x', encoding='utf-8', newline='\n') as fp:
            fp.write(json.dumps(data, indent=2, allow_nan=False)+'\n')
    elif data != json.loads(DATA.read_text(encoding='utf-8')):
        raise ValueError('Source inputs changed. Keep the original frozen measurements.')
    print('Quarterly comparisons', len(records))


if __name__ == '__main__':
    main()
