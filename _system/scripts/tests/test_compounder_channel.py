"""Synthetic private channel. No network or production state."""
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import compounder_channel as c
from test_compounder_durability import private_draft

NOW = datetime(2026, 12, 15, 18, tzinfo=timezone.utc)


def fixture(ticker):
    spec, quote, _ = private_draft(ticker)
    url = 'https://query1.finance.yahoo.com/v8/finance/chart/' + ticker + '?range=1mo&interval=1d'
    quote.update(source=url, currency='USD', basis='completed_session_close')
    obs = dict(quote=dict(source_url=url, currency='USD', symbol=ticker, value=quote['price'],
                          price_type=quote['basis'], as_of=quote['as_of'], checked_at=NOW.isoformat()),
               splits=dict(status='verified', symbol=ticker, currency='USD', coverage_start='2025-01-01',
                           coverage_end=quote['as_of'], checked_at=NOW.isoformat(), events=[]))
    return dict(assessments=[spec], quotes=[quote], exhibit=None, observation=obs)


class Store:
    def __init__(self):
        self.records = {}
        self.files = {}
        self.objects = SimpleNamespace(http=self, base='/bucket/')

    def request(self, method, name, body=None, *, limit):
        if method == 'PUT':
            self.files[name] = body
        return self.files.get(name)

    def snapshot(self):
        return 'commit', self.records.copy()

    def restore(self, path, *, records):
        return records[path]

    def publish(self, files, *, expected):
        assert self.records == expected
        self.records.update(files)


def test_index_advances_only_after_verified_exhibit(tmp_path, monkeypatch):
    monkeypatch.setattr(c, 'quote_gaps', lambda *_: [])
    seed = fixture('SYN')
    s, = c.replay(seed['assessments'], seed['quotes'], '2026-12-15')
    roster = [dict(ticker=t, units=dict(currency='USD', minor_unit_factor=1)) for t in ('SYN', 'TWO')]
    (tmp_path / 'data').mkdir()
    (tmp_path / 'data/compounders.json').write_bytes(c.encode(dict(companies=roster)))
    store = Store()
    c.ensure_part(store, c.sha(c.encode(s)), c.encode(s))
    from publish_compounder_studies import summary
    monkeypatch.setattr(c, 'seed', lambda *_: dict(schema=c.SCHEMA, studies=[summary(s, 1)]))
    args = dict(today=NOW, dashboard=tmp_path)
    inputs = fixture('TWO')
    out = c.publish(store, inputs, **args)
    assert [r['part'] for r in out['studies']] == [1, 2]
    assert c.delivery(store, 'index.json') == c.encode(out)
    assert c.publish(store, inputs, **args) == out
    inputs['observation']['quote']['value'] *= 2
    with pytest.raises(ValueError, match='Mismatch'):
        c.publish(store, inputs, **args)
    assert c.delivery(store, 'index.json') == c.encode(out)
    key = '/bucket/' + c.CHANNEL + out['studies'][1]['sha256'] + '.json'
    store.files[key] = b'corrupt'
    with pytest.raises(RuntimeError, match='Corrupt'):
        c.publish(store, fixture('TWO'), **args)
    assert c.delivery(store, 'index.json') == c.encode(out)


def test_price_cannot_extend_review_or_cross_a_split(monkeypatch):
    monkeypatch.setattr(c, 'quote_gaps', lambda *_: [])
    data = fixture('SYN')
    row, = c.replay(data['assessments'], data['quotes'], '2026-12-15')
    before = row.copy()
    obs = data['observation']
    obs['quote'].update(as_of='2026-12-15', value=21)
    obs['splits'].update(coverage_end='2026-12-15')
    c.mark(row, obs, NOW)
    assert row == dict(before, close=dict(as_of='2026-12-15', price=21))
    obs['splits']['events'] = [dict(date='2026-12-15', ratio=2)]
    c.mark(row, obs, NOW)
    assert row == dict(before, status='review_due')
    obs['quote']['symbol'] = 'OTHER'
    with pytest.raises(ValueError, match='Unverified'):
        c.mark(row, obs, NOW)
