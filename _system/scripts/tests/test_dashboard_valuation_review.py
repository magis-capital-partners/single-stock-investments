"""Only public comparison metrics reach the staged watchlist."""
from pathlib import Path
import json
import shutil
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from build_valuation_review import add_review, operating_check

ROOT = Path(__file__).resolve().parents[3]


def test_comparison_stays_in_artifact_and_does_not_invent_issuer_history(tmp_path):
    name = 'data/compounders.json'
    source = ROOT / 'dashboard' / name
    if not (ROOT / '_system/data/compounder_cash_vintages.json').exists() or not source.exists():
        pytest.skip('No dashboard inputs in this sparse checkout')
    (tmp_path / 'data').mkdir()
    dest = tmp_path / name
    shutil.copyfile(source, dest)
    before = source.read_bytes()
    with pytest.raises(ValueError, match='static file limit'):
        add_review(ROOT, tmp_path, 100)
    assert dest.read_bytes() == before
    add_review(ROOT, tmp_path, 100_000)
    assert source.read_bytes() == before
    staged = json.loads(dest.read_bytes())
    rows = {c['ticker']: c['review'] for c in staged['companies']}
    original = json.loads((ROOT / '_system/data/compounder_cash_vintages.json').read_bytes())
    assert {t for t, r in rows.items() if r.get('cash')} == set(original['companies'])
    total = staged['cash_comparison']['total']
    assert total['n'] == sum(r['cash']['n'] for r in rows.values() if r.get('cash'))
    assert 0 < total['fixed_hits'] < total['joint_hits'] <= total['n']
    assert total['screen_width'] < total['joint_width']
    briefs = json.loads((ROOT / '_system/config/compounder_research.json').read_bytes())
    for ticker, row in rows.items():
        assert set(row) <= {'screen_status', 'screen_as_of', 'route', 'next_check', 'cash', 'quarter', 'plan'}
        if ticker in briefs['companies']:
            assert row['plan'] == {'as_of': briefs['as_of'], **{
                k: briefs['companies'][ticker][k] for k in ('family', 'question', 'method', 'joint_stress')}}
        if row.get('quarter'):
            assert set(row['quarter']) == {'status', 'as_of', 'period'}
    assert 'forward_irr_pct' not in dest.read_text(encoding='utf-8')


def test_pending_and_unmatched_are_not_scored(tmp_path):
    frozen = {'target': ['2026-10-01', '2026-12-31']}
    check = operating_check('TEST', frozen, tmp_path, '2026-12-31')
    assert check['status'] == 'pending'
    later = operating_check('TEST', frozen, tmp_path, '2027-02-01')
    assert later['status'] == 'awaiting_comparable_evidence'


def test_no_watchlist_for_unrelated_bundle(tmp_path):
    add_review(tmp_path, tmp_path, 100)
    assert not list(tmp_path.iterdir())
