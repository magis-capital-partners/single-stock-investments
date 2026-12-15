"""Replay research, then publish only owner dashboard exhibits to private storage.

Run without --publish to validate inputs offline. A publication updates public
placeholders and checksums only after the private files pass a remote round trip.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from compounder_durability import study
from migrate_dashboard_sources import public_snapshot, write_public_attributes
from private_dashboard_assets import (MANIFEST_NAME, ROOT, decode_object_bytes,
                                      overlay_manifest, preserve_object, stored_object)

INDEX = 'data/compounder-studies/index.json'
SCHEMA = 'compounder-index/1'


def read(path):
    return json.loads(path.read_bytes())


def encode(value):
    return (json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':')) + '\n').encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def keyed(rows):
    result = {r['ticker']: r for r in rows}
    if not result or len(result) != len(rows):
        raise ValueError('Expected one record per company')
    return result


def replay(assessments, quotes, now, exhibit=None):
    """Never trust imported calculations or pass through arbitrary attachments."""
    specs, prices = keyed(assessments), keyed(quotes)
    if exhibit is not None and exhibit.get('schema') != 'compounder-book/1':
        raise ValueError('Invalid exhibit')
    extra = keyed(exhibit['studies']) if exhibit is not None else None
    if specs.keys() != prices.keys() or (extra and extra.keys() != specs.keys()):
        raise ValueError('Issuer sets differ')
    results = []
    for ticker, spec in specs.items():
        if set(prices[ticker]) - {'ticker', 'price', 'currency', 'source', 'as_of', 'basis'}:
            raise ValueError('Use a dated quote without attachments')
        if any(not isinstance(source, dict) or set(source) - {'Name', 'Source', 'SHA256', 'Bytes'}
               or not source.get('Source', '').startswith('https://') for source in spec['sources']):
            raise ValueError('Use source references only')
        s = study(spec, prices[ticker], now)
        if s['status'] != 'draft':
            raise ValueError('Refresh overdue assumptions before publishing')
        if extra:
            supplied = extra[ticker]
            if any(supplied.get(k) != v for k, v in s.items() if k != 'notes'):
                raise ValueError('Exhibit differs from replay')
            s['notes'] = supplied['notes']
            review = supplied.get('exit_review')
            if review:
                ref = review['metrics']
                if ref['ticker'] != ticker or ref['case'] not in s['cases']:
                    raise ValueError('Exit review mismatch')
                fields = ('ticker', 'investor', 'vintage', 'original_pe', 'basis', 'context')
                comparisons = [{k: c[k] for k in fields} for c in review['comparisons']]
                if any(c['ticker'] != ticker for c in comparisons):
                    raise ValueError('Wrong issuer for comparison')
                s['exit_review'] = dict(metrics=dict(ticker=ticker, case=ref['case']),
                                        comparisons=comparisons, watch=review.get('watch'))
        if not all(isinstance(note, str) for note in s['notes']):
            raise ValueError('Expected text notes')
        results.append(s)
    return results


def summary(s, part):
    """Small cross-company comparison. Retain the dated cash flows for buyer tests."""
    row = {k: s[k] for k in ('schema', 'ticker', 'currency', 'quote', 'as_of', 'review_due',
                              'hurdle_pct', 'holding_years', 'status', 'return_publishable', 'input_hash')}
    row.update(part=part, sha256=sha(encode(s)), cases={})
    keys = {'base', 'durable'}
    if s.get('exit_review'):
        metrics = s['exit_review']['metrics']
        row['exit_review'] = dict(metrics=metrics)
        keys.add(metrics['case'])
    for k, case in s['cases'].items():
        if k in keys:
            small = {key: v for key, v in case.items() if key not in ('annual', 'reason')}
            small['annual'] = [{key: y[key] for key in ('year', 'dividend_ps', 'eps')}
                               for y in case['annual']] if case['status'] == 'draft' else []
            row['cases'][k] = small
    return row


def part_name(number):
    if type(number) is not int or not 1 <= number <= 9999:
        raise ValueError('Invalid part number')
    return f'data/compounder-studies/{number}.json'


def prepare(studies, existing, roster, assets):
    if existing.get('schema') != SCHEMA:
        raise ValueError('Invalid prior index')
    rows = existing['studies']
    by_name = keyed(rows) if rows else {}
    if {r['part'] for r in rows} != set(range(1, len(rows) + 1)):
        raise ValueError('Invalid prior parts')
    for row in rows:
        if assets[part_name(row['part'])]['private_sha256'] != row['sha256']:
            raise ValueError('Inconsistent private receipts')
    files = {}
    for ticker, s in keyed(studies).items():
        if ticker not in roster:
            raise ValueError('Unknown company')
        units = roster[ticker].get('units', {})
        if units.get('currency') != s['currency'] or units.get('minor_unit_factor') != 1:
            raise ValueError('Reconcile the model and listing units before publishing')
        prior = by_name.get(ticker)
        if prior and prior['as_of'] > s['as_of']:
            raise ValueError('Refusing an older revision')
        number = prior['part'] if prior else len(by_name) + 1
        by_name[ticker] = summary(s, number)
        files[part_name(number)] = s
    files[INDEX] = dict(schema=SCHEMA, studies=list(by_name.values()))
    for value in files.values():
        data = encode(value)
        if len(data) >= 20_000_000 or re.search(rb'(?i)file://|[a-z]:\\\\|/Users/|/home/|[?&](?:token|key|signature)=', data):
            raise ValueError('Check exhibit size, local paths or credentials')
    return files


def publish(root, storage, studies):
    dashboard = root / 'dashboard'
    manifest_path = dashboard / MANIFEST_NAME
    before = manifest_path.read_bytes()
    manifest = overlay_manifest(dashboard)
    assets = manifest['assets']
    _, records = storage.snapshot()

    def restore(digest, catalog):
        raw = storage.restore('dashboard-private/objects/' + digest, records=catalog)
        return decode_object_bytes(raw, digest)

    prior = (json.loads(restore(assets[INDEX]['private_sha256'], records)) if INDEX in assets
             else dict(schema=SCHEMA, studies=[]))
    roster = keyed(read(dashboard / 'data/compounders.json')['companies'])
    files = prepare(studies, prior, roster, assets)
    placeholders, objects = {}, {}
    with TemporaryDirectory() as tmp:
        vault = Path(tmp)
        for name, value in files.items():
            path = dashboard / name
            if path.exists() and sha(path.read_bytes()) != assets.get(name, {}).get('public_sha256'):
                raise ValueError('Use a clean public checkout for publishing')
            source = vault / 'snapshot.json'
            source.write_bytes(encode(value))
            digest = preserve_object(vault, source)
            obj = stored_object(vault, digest)
            objects[obj.relative_to(vault).as_posix()] = obj.read_bytes()
            placeholders[name] = encode(public_snapshot(value))
            assets[name] = dict(private_sha256=digest, public_sha256=sha(placeholders[name]))
    storage.publish(objects, expected=records)
    _, current = storage.snapshot()
    for name, value in files.items():
        if restore(assets[name]['private_sha256'], current) != encode(value):
            raise RuntimeError('Private round trip failed')
    if manifest_path.read_bytes() != before:
        raise RuntimeError('Manifest changed during publication. Retry on the latest checkout.')
    for name, data in placeholders.items():
        path = dashboard / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    write_public_attributes(root, manifest)
    tmp = manifest_path.with_suffix('.json.tmp')
    tmp.write_bytes((json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(',', ':')) + '\n').encode())
    tmp.replace(manifest_path)
    return len(files[INDEX]['studies'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('assessments', type=Path)
    parser.add_argument('quotes', type=Path)
    parser.add_argument('--exhibit', type=Path, help='Optional annotated book matching this exact replay')
    parser.add_argument('--publish', action='store_true')
    args = parser.parse_args()
    studies = replay(read(args.assessments), read(args.quotes), date.today().isoformat(),
                     read(args.exhibit) if args.exhibit else None)
    prepare(studies, dict(schema=SCHEMA, studies=[]), keyed(read(ROOT / 'dashboard/data/compounders.json')['companies']), {})
    print(f'Replayed {len(studies)} research drafts', flush=True)
    if args.publish:
        from private_storage import PrivateStorage
        count = publish(ROOT, PrivateStorage(ROOT), studies)
        print(f'Private snapshots verified. {count} studies in the dashboard index.')


if __name__ == '__main__':
    main()
