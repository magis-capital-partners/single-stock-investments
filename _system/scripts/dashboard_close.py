"""Decide which public feeds need work using observation dates, including delayed jobs."""
from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from market_sessions import completed_session, valuation_close_current
from criticality_universe import us_close

DATA = Path(__file__).resolve().parents[2] / 'dashboard/data'


def read(data, name):
    path = data / (name + '.json')
    return json.loads(path.read_text(encoding='utf-8')) if path.is_file() else {}


def observations(data=DATA):
    tech = read(data, 'technical_summary')
    prices = read(data, 'spac_tracker').get('health', {}).get('prices') or {}
    warrants = read(data, 'warrants')
    dates = [((row.get('market') or {}).get(role) or {}).get('quote_date')
             for row in warrants.get('rows', []) if row.get('lifecycle') == 'active'
             for role in ('common', 'warrant')]
    return {
        'spx': read(data, 'spx_surface_latest').get('session_date'),
        'volatility': read(data, 'vol_metrics_latest').get('session_date'),
        'capitulation': read(data, 'capitulation_daily').get('as_of'),
        'criticality': us_close(read(data, 'criticality_summary')),
        'breadth': ((tech.get('market_context') or {}).get('internal') or {}).get('as_of'),
        'spac': prices.get('session') if prices.get('responses') else None,
        'warrants': min(dates) if dates and all(dates) else None,
    }


def plan(data=DATA, now=None):
    expected = completed_session(now, delay_minutes=20)
    stamps = observations(data)
    missing = [key for key, day in stamps.items() if day != expected]
    health = read(data, 'spac_tracker').get('health') or {}
    prices = health.get('prices') or {}
    retry_spac = (
        prices.get('session') == expected and not prices.get('recovery_attempted')
        and any((prices.get('errors'), prices.get('options_errors'), health.get('edgar_errors')))
    )
    return {'session': expected, 'observed': stamps, 'missing': missing,
            'due': any(k not in ('warrants', 'spac') for k in missing),
            'warrants': 'warrants' in missing, 'spac': 'spac' in missing or retry_spac}


def lapsed(valid_until, now):
    try:
        return datetime.fromisoformat(valid_until.replace('Z', '+00:00')) <= now
    except (AttributeError, TypeError, ValueError):
        return False


def valuation_current(audit, session, now=None):
    # Use observed dates, never the commit time. Require broad coverage before
    # skipping a recovery. A partial outage must still receive the next attempt.
    rows = list((audit.get('companies') or {}).values())
    now = now or datetime.now(timezone.utc)
    markets = [r.get('market_sync') or {} for r in rows]
    # An expired price has a newer close to collect. Do not wait until enough
    # have expired to fail the deployment check, which uses the same 95%.
    if any(lapsed(m.get('valid_until'), now) for m in markets):
        return False
    covered = sum(valuation_close_current(m.get('price_as_of'), m.get('valid_until'), session, now)
                  for m in markets)
    return bool(rows and len(rows) == (audit.get('summary') or {}).get('companies')
                and covered / len(rows) >= 0.95)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--verify', metavar='SESSION')
    parser.add_argument('--valuation', action='store_true')
    args = parser.parse_args()
    if args.valuation:
        audit = read(DATA.parents[1] / '_system/data', 'shared_valuation_forecasts')
        current = valuation_current(audit, completed_session(delay_minutes=20))
        output = 'current=' + str(current).lower()
        print(output)
        if os.environ.get('GITHUB_OUTPUT'):
            with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as fh:
                print(output, file=fh)
        return
    state = plan()
    print(json.dumps(state))
    if args.verify:
        # Verify the session requested at job start even if another close has passed.
        gaps = {k: day for k, day in state['observed'].items() if not day or day < args.verify}
        if gaps:
            raise SystemExit(f'Incomplete observations for {args.verify} {json.dumps(gaps)}')
    elif os.environ.get('GITHUB_OUTPUT'):
        with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as fh:
            for key in ['session', 'due', 'warrants', 'spac']:
                print(f'{key}={str(state[key]).lower()}', file=fh)


if __name__ == '__main__':
    main()
