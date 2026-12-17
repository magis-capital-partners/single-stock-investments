"""Publish replayed owner studies one at a time, independently of Pages releases.

The private catalog is authoritative. The Pages binding can only serve a copy
of the verified index and content-addressed exhibits. No upload API is needed.
"""
from __future__ import annotations

import argparse
import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path

from private_dashboard_assets import ROOT, decode_object_bytes, overlay_manifest
from publish_compounder_studies import (INDEX, SCHEMA, encode, keyed, part_name,
                                       prepare, read, replay, sha)
from valuation_market_sync import quote_gaps

CHANNEL = 'dashboard/compounder-studies/v1/'
ARCHIVE = 'dashboard-private/compounder-studies/v1/'
HEAD = ARCHIVE + 'index.json'
LIMIT = 20_000_000


def delivery(storage, name, data=None):
    if not re.fullmatch(r'(index|[a-f0-9]{64})\.json', name):
        raise ValueError('Invalid delivery key')
    objects = storage.objects
    url = objects.base + CHANNEL + name
    if data is not None:
        if len(data) >= LIMIT:
            raise ValueError('Study too large')
        objects.http.request('PUT', url, data, limit=1024 * 1024)
    raw = objects.http.request('GET', url, limit=LIMIT)
    if data is not None and raw != data:
        raise RuntimeError('Study delivery verification failed')
    return raw


def ensure_part(storage, digest, raw):
    if sha(raw) != digest:
        raise ValueError('Exhibit digest changed')
    name = digest + '.json'
    prior = delivery(storage, name)
    if prior is None:
        delivery(storage, name, raw)
    elif prior != raw:
        raise RuntimeError('Corrupt exhibit')


def seed(storage, records, dashboard):
    assets = overlay_manifest(dashboard)['assets']

    def restore(path):
        identity = assets[path]['private_sha256']
        obj = storage.restore('dashboard-private/objects/' + identity, records=records)
        return decode_object_bytes(obj, identity)

    index = json.loads(restore(INDEX))
    for row in index['studies']:
        ensure_part(storage, row['sha256'], restore(part_name(row['part'])))
    return index


def quote_identity(row, packet, today):
    q, actions = packet['quote'], packet['splits']
    url = row['quote']['source']
    if (not re.fullmatch(r'https://query1\.finance\.yahoo\.com/v8/finance/chart/[A-Za-z0-9.-]+\?range=1mo&interval=1d', url)
            or q['source_url'] != url or q['symbol'] != url.split('/')[-1].split('?')[0]
            or q['currency'] != row['currency'] or q['as_of'] < row['as_of']
            or not math.isfinite(q['value']) or q['value'] <= 0
            or quote_gaps(q, today.date().isoformat(), today.isoformat())
            or actions['status'] != 'verified' or actions['symbol'] != q['symbol']
            or actions['currency'] != q['currency'] or actions['coverage_start'] > row['as_of']
            or actions['coverage_end'] != q['as_of'] or actions['checked_at'] != q['checked_at']):
        raise ValueError('Unverified market observation')
    return q


def mark(row, packet, today):
    q = quote_identity(row, packet, today)
    day = q['as_of']
    if day < row.get('close', {}).get('as_of', row['as_of']):
        raise ValueError('Cannot move the quote backwards')
    if any(e['date'] > row['as_of'] and e['ratio'] != 1 for e in packet['splits']['events']):
        row.pop('close', None)
        row['status'] = 'review_due'
    elif row['status'] == 'draft' and day > row['as_of']:
        row['close'] = dict(as_of=day, price=q['value'])


def verify_revision(study, observation, today):
    q = quote_identity(study, observation, today)
    if q['as_of'] != study['as_of'] or q['value'] != study['quote']['price']:
        raise ValueError('Mismatch with completed close')


def publish(storage, inputs, *, today, dashboard=ROOT / 'dashboard', marks=False):
    _, records = storage.snapshot()
    previous = delivery(storage, 'index.json')
    if HEAD in records:
        head = storage.restore(HEAD, records=records)
        if previous != head:
            # Recover a stopped publisher only from the authoritative catalog.
            for row in json.loads(head)['studies']:
                obj = storage.restore(ARCHIVE + 'exhibits/' + row['sha256'], records=records)
                ensure_part(storage, row['sha256'], obj)
            if delivery(storage, 'index.json') != previous:
                raise RuntimeError('Concurrent study recovery')
            previous = delivery(storage, 'index.json', head)
        index = json.loads(head)
    elif previous is None:
        index = seed(storage, records, dashboard)
    else:
        raise RuntimeError('Unrecognized study index')
    if index.get('schema') != SCHEMA:
        raise ValueError('Unknown schema')
    roster = keyed(read(dashboard / 'data/compounders.json')['companies'])
    rows = keyed(index['studies'])
    audit = {}
    if marks:
        for ticker, observation in inputs.items():
            mark(rows[ticker], observation, today)
    else:
        studies = replay(inputs['assessments'], inputs['quotes'], today.date().isoformat(), inputs['exhibit'])
        if len(studies) != 1:
            raise ValueError('Publish exactly one issuer per revision')
        study = studies[0]
        ticker = study['ticker']
        verify_revision(study, inputs['observation'], today)
        issuer = roster[ticker]
        units = issuer['units']
        symbol = inputs['observation']['quote']['symbol']
        listing = 'LIFCO-B.ST' if ticker == 'LIFCO.ST' else ticker
        if symbol not in (listing, *issuer.get('aliases', [])):
            raise ValueError('Unrecognized listing')
        if (ticker == 'LSEG' and units['currency'] == 'GBP' and units['minor_unit_factor'] == 100
                and symbol == 'LSEG.L'):
            # collect_market has already converted quoted pence to pounds.
            units['minor_unit_factor'] = 1
        if study['as_of'] < rows.get(ticker, {}).get('close', {}).get('as_of', ''):
            raise ValueError('Study predates an observed close')
        assets = {part_name(r['part']): dict(private_sha256=r['sha256']) for r in rows.values()}
        index = prepare(studies, index, roster, assets)[INDEX]
        raw = encode(study)
        ensure_part(storage, sha(raw), raw)
        audit[ARCHIVE + 'exhibits/' + sha(raw)] = raw
    next_head = encode(index)
    if next_head == previous:
        return index
    if previous is None:
        for row in index['studies']:
            digest = row['sha256']
            raw = delivery(storage, digest + '.json')
            if not raw or sha(raw) != digest:
                raise RuntimeError('Invalid bootstrap exhibit')
            audit[ARCHIVE + 'exhibits/' + digest] = raw
    evidence = encode(inputs)
    audit[ARCHIVE + 'inputs/' + sha(evidence)] = evidence
    audit[ARCHIVE + 'revisions/' + sha(next_head)] = encode(dict(
        previous=sha(previous) if previous else None, inputs=sha(evidence), index=index))
    audit[HEAD] = next_head
    storage.publish(audit, expected=records)
    _, latest = storage.snapshot()
    for path, data in audit.items():
        if storage.restore(path, records=latest) != data:
            raise RuntimeError('Unverified catalog revision')
    if delivery(storage, 'index.json') != previous:
        raise RuntimeError('Concurrent publisher')
    delivery(storage, 'index.json', next_head)
    return index


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path, help='Private replay directory or verified market packets')
    parser.add_argument('--marks', action='store_true', help='Only refresh closing-price comparisons')
    parser.add_argument('--publish', action='store_true')
    args = parser.parse_args()
    now = datetime.now(timezone.utc)
    if args.marks:
        inputs = {p.stem: read(p) for p in args.directory.glob('*.json')}
        if not inputs:
            parser.error('Supply verified market packets')
    else:
        inputs = {name: read(args.directory / (name + '.json'))
                  for name in ('assessments', 'quotes', 'exhibit', 'observation')}
        study, = replay(inputs['assessments'], inputs['quotes'], now.date().isoformat(), inputs['exhibit'])
        verify_revision(study, inputs['observation'], now)
        print('Validated study', flush=True)
    if args.publish:
        from private_storage import PrivateStorage
        index = publish(PrivateStorage(), inputs, today=now, marks=args.marks)
        print(len(index['studies']), 'verified studies in the private channel')
    elif args.marks:
        from private_storage import PrivateStorage
        rows = keyed(json.loads(delivery(PrivateStorage(), 'index.json'))['studies'])
        for ticker, packet in inputs.items():
            mark(rows[ticker], packet, now)
        print(len(inputs), 'market packets verified')


if __name__ == '__main__':
    main()
