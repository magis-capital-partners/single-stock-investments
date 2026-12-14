"""Freeze private inputs and served files for exact, offline forecast replay.

Run only on an authorized restored dashboard. The archive must stay outside
the checkout. Do not commit, upload or expose its private files.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZIP_DEFLATED

import refresh_shared_forecasts as shared
from calculation_proof import archived_sources


def inputs(root, vault, tickers):
    for path in (shared.STATE, Path('_system/data/underwriting_queue.json'), Path('_system/portfolio/registry.json'),
                 Path('_system/reference/core_compounders.json'), Path('_system/data/valuation_universe_tiers.json'),
                 Path('_system/config/compounder_research.json'), Path('_system/data/compounder_cash_vintages.json'),
                 Path('_system/scripts/valuation_disclosures.json'), Path('_system/scripts/valuation_issuer_reports.json'),
                 Path('_system/config/underwriting_policy.json'),
                 Path('_system/reference/valuation_listing_ratios.json'), Path('dashboard/data/core.json')):
        if (root/path).is_file():
            yield path.as_posix(), root/path
    for ticker in sorted(tickers):
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,30}', ticker):
            raise ValueError('Invalid ticker in coverage')
        for folder in (shared.FUNDAMENTALS, shared.QUOTES, Path('_system/reference/market-data/compounders'),
                       Path('_system/reference/market-data/operating_kpis')):
            path = folder/(ticker + '.json')
            if (root/path).is_file():
                yield path.as_posix(), root/path
        folder = Path(ticker)/'research'
        for name in ('valuation', 'underwriting_contract', 'underwriting_receipt', 'underwriting_diagnostics',
                     'underwriting_review', 'underwriting_outcomes'):
            path = folder/(name + '.json')
            if (root/path).is_file():
                yield path.as_posix(), root/path
        path = Path('dashboard/data/tickers') / shared.shard_filename(ticker)
        yield path.as_posix(), root/path
        receipt = shared.read(root/folder/'underwriting_receipt.json')
        if receipt:
            identity = receipt['packet_hash']
            if not re.fullmatch('[0-9a-f]{64}', identity):
                raise ValueError('Invalid approved packet id')
            packet = Path('valuation-underwriting/packets')/(identity + '.json')
            yield 'vault/' + packet.as_posix(), vault/packet
    for path in sorted((root/'_system/reference/market-data/valuation_related_evidence').glob('*.json')):
        yield path.relative_to(root).as_posix(), path


def freeze(root, vault, destination):
    root, destination = root.resolve(), destination.resolve()
    if any(destination.is_relative_to(p) for p in (root, shared.ROOT, vault.resolve())):
        raise ValueError('Use a new private archive outside the repository and live vault')
    audit = shared.read(root/shared.STATE)
    rows = shared.universe(root)
    if not rows or set(rows) != set(audit['companies']):
        raise ValueError('Restored coverage and audit must agree')
    manifest = {'schema': 'valuation-replay/1', 'as_of': audit['as_of'],
                'evaluated_at': audit['evaluated_at'], 'companies': len(rows), 'files': {}}
    with ZipFile(destination, 'x', compression=ZIP_DEFLATED, compresslevel=2) as bundle:
        for name, path in inputs(root, vault, rows):
            if name in manifest['files']:
                continue
            if path.is_symlink() or not (path.resolve().is_relative_to(root) or path.resolve().is_relative_to(vault.resolve())):
                raise ValueError('External input path')
            data = path.read_bytes()
            manifest['files'][name] = hashlib.sha256(data).hexdigest()
            bundle.writestr(name, data)
        bundle.writestr('manifest.json', json.dumps(manifest, sort_keys=True))
    return verify(destination)


def verify(path, *, restore=None, verified_hashes=None):
    with ZipFile(path) as bundle:
        manifest = json.loads(bundle.read('manifest.json'))
        if manifest['schema'] != 'valuation-replay/1' or sorted(bundle.namelist()) != sorted([*manifest['files'], 'manifest.json']):
            raise ValueError('Archive inventory mismatch')
        for name, expected in manifest['files'].items():
            if (not re.fullmatch(r'[a-zA-Z0-9_./-]+\.json', name) or name.startswith('/')
                    or any(part in ('', '.', '..') for part in name.split('/'))):
                raise ValueError('Invalid input name')
            data = bundle.read(name)
            if hashlib.sha256(data).hexdigest() != expected:
                raise ValueError('Input digest mismatch for ' + name)
            if restore is not None:
                target = restore/name
                if not target.resolve().is_relative_to(restore.resolve()) or target.is_reserved():
                    raise ValueError('Invalid restoration path')
                target.parent.mkdir(exist_ok=True, parents=True)
                with target.open('xb') as out:
                    out.write(data)
        if verified_hashes is not None:
            verified_hashes.update(manifest['files'])
        return {k:v for k,v in manifest.items() if k != 'files'} | {'files': len(manifest['files'])}


def replay(path):
    """Check all served issuer calculations with an isolated copy of the original data."""
    with TemporaryDirectory() as directory:
        restored = Path(directory)
        hashes = {}
        metadata = verify(path, restore=restored, verified_hashes=hashes)
        previous = os.environ.get('RESEARCH_VAULT_ROOT')
        try:
            os.environ['RESEARCH_VAULT_ROOT'] = str(restored/'vault')
            with archived_sources(hashes):
                return {**metadata, 'available': shared.check(restored)['available']}
        finally:
            if previous is None:
                os.environ.pop('RESEARCH_VAULT_ROOT', None)
            else:
                os.environ['RESEARCH_VAULT_ROOT'] = previous


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    action = parser.add_mutually_exclusive_group()
    action.add_argument('--verify', action='store_true')
    action.add_argument('--replay', action='store_true')
    parser.add_argument('--root', type=Path, default=shared.ROOT)
    parser.add_argument('--vault', type=Path)
    args = parser.parse_args()
    if args.replay:
        print(replay(args.archive))
    elif args.verify:
        print(verify(args.archive))
    else:
        if not args.vault:
            parser.error('An authorized packet vault is required to freeze inputs')
        print(freeze(args.root, args.vault, args.archive))
