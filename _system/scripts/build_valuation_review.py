"""Project public research checks into the staged quality watchlist.

The shared valuation decision remains the sole authority for current returns.
There are no prices, author packets or fallback estimates in this projection.
"""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from valuation_cash_replay import replay
from valuation_quarterly_checks import score


def read(path):
    return json.loads(path.read_bytes())


def comparison(stats):
    if not stats['n']:
        return None
    old, new = stats['screen'], stats['joint']
    return {
        'n': stats['n'],
        'mae': {key: round(stats[key]['mae'], 2) for key in ('flat', 'screen', 'driver', 'joint')},
        'screen_hits': old['inside'], 'joint_hits': new['inside'],
        'fixed_hits': new['inside_at_screen_width'],
        'screen_width': round(old['width'], 2), 'joint_width': round(new['width'], 2),
    }


def operating_check(ticker, frozen, facts, as_of):
    """Score only on a dated public refresh. Absence of evidence is not a miss."""
    result = {'period': frozen['target'][1], 'as_of': as_of}
    if as_of <= result['period']:
        return {**result, 'status': 'pending'}
    try:
        outcome = score(ticker, frozen, read(facts / (ticker + '.json')), as_of)
    except (KeyError, ValueError, OSError):
        return {**result, 'status': 'awaiting_comparable_evidence'}
    return {**result, 'status': outcome['status']}


def add_review(root: Path, output: Path, max_bytes: int):
    """Enrich the already copied roster only. Never change the source snapshot."""
    dest = output / 'data/compounders.json'
    if not dest.is_file():
        return
    data = root / '_system/data'
    roster = read(dest)
    universe = {c['ticker'] for c in roster['companies']}
    auto = read(data / 'autonomous_compounders.json')
    annual = read(data / 'compounder_cash_vintages.json')
    quarter = read(data / 'compounder_quarterly_benchmarks.json')
    briefs = read(root / '_system/config/compounder_research.json')
    questions = briefs['companies']
    as_of = date.fromisoformat(auto['as_of']).isoformat()
    if max(annual['as_of'], quarter['as_of']) > as_of:
        raise ValueError('Research checks postdate the screen snapshot')
    if not set(annual['companies']).issubset(universe):
        raise ValueError('Cash comparison includes an issuer outside the quality watchlist')
    # Total cash is the matched measure for this public vintage. Share-basis
    # evidence gathered separately for private analysis stays outside the site.
    stats = replay(annual, {})['total']
    facts = root / '_system/reference/market-data/valuation_fundamentals'
    roster['cash_comparison'] = {
        'as_of': annual['as_of'], 'issuers': sum(v['n'] > 0 for v in stats['by_issuer'].values()),
        'total': comparison(stats['all']),
    }
    for company in roster['companies']:
        t = company['ticker']
        screen = auto['companies'].get(t, {})
        row = {'screen_as_of': as_of, 'screen_status': screen.get('status'),
               'next_check': questions.get(t, {}).get('check')}
        # Publish only the public modeling questions. Source lists and any other
        # fields added to an author brief are outside this projection.
        fields = ('family', 'question', 'method', 'joint_stress')
        if briefs.get('as_of') and all(questions.get(t, {}).get(k) for k in fields):
            row['plan'] = {k: questions[t][k] for k in fields}
            row['plan']['as_of'] = briefs['as_of']
        if screen.get('status') == 'available':
            row['route'] = screen['model_route']
        if t in stats['by_issuer']:
            row['cash'] = comparison(stats['by_issuer'][t])
        if t in quarter['companies']:
            row['quarter'] = operating_check(t, quarter['companies'][t], facts, as_of)
        company['review'] = row
    raw = json.dumps(roster, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode()
    if len(raw) >= max_bytes:
        raise ValueError('Quality watchlist exceeds the static file limit')
    dest.write_bytes(raw)
