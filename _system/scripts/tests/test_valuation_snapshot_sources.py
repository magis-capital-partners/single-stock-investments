"""Offline provenance isolation for private forecast replays."""
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from zipfile import ZipFile

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import calculation_proof as proof
import valuation_snapshot as snapshot


def test_verified_archive_is_the_only_local_source_during_replay(tmp_path, monkeypatch):
    path = tmp_path / 'inputs.zip'
    name = 'TEST/research/valuation.json'
    data = b'{"ticker":"TEST"}'
    expected = sha256(data).hexdigest()
    with ZipFile(path, 'w') as z:
        z.writestr('manifest.json', json.dumps({
            'schema': 'valuation-replay/1', 'files': {name: expected}}))
        z.writestr(name, data)

    # The live checkout can have different files and a warm hash cache.
    monkeypatch.setattr(proof, '_local_content_hash', lambda ref: 'checkout')
    monkeypatch.setenv('RESEARCH_VAULT_ROOT', 'original')
    source = {'ref': name}
    assert proof._source_record(source)['content_sha256'] == 'checkout'

    def check(restored):
        assert (restored / name).read_bytes() == data
        assert proof._source_record(source)['content_sha256'] == expected
        assert 'content_sha256' not in proof._source_record({'ref': 'TEST/unsaved.pdf'})
        return {'available': 1}

    monkeypatch.setattr(snapshot.shared, 'check', check)
    assert snapshot.replay(path)['available'] == 1
    assert proof._source_record(source)['content_sha256'] == 'checkout'

    def failed(restored):
        check(restored)
        raise ValueError('replay failed')

    monkeypatch.setattr(snapshot.shared, 'check', failed)
    with pytest.raises(ValueError, match='replay failed'):
        snapshot.replay(path)
    assert proof._source_record(source)['content_sha256'] == 'checkout'
    assert os.environ['RESEARCH_VAULT_ROOT'] == 'original'
