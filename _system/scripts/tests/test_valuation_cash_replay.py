"""No network, production state, or private files."""
import copy
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from valuation_cash_replay import amounts, metrics, replay
from valuation_share_basis import digest


def filings():
    rows = []
    for year, cash, sales in zip(range(2017, 2022), [10, 18, 12, 30, 39], [100, 150, 120, 150, 240]):
        rows.append(dict(start=f'{year}-01-01', end=f'{year}-12-31', filed=f'{year+1}-02-15',
                         currency='USD', accession=str(year),
                         fields=dict(ocf=cash + 3, capex=2, sbc=1, shares=10, sales=sales),
                         tags={'shares': 'us-gaap:WeightedAverageNumberOfDilutedSharesOutstanding'}))
    return {'as_of': '2022-03-01', 'companies': {'MCO': rows}}


def markets(events=()):
    return {'MCO': dict(quote=dict(symbol='MCO', currency='USD', as_of='2022-03-01'),
                        corporate_actions=dict(status='verified', symbol='MCO', currency='USD',
                                               coverage_start='2001-01-01', first_trade_date='2001-01-01',
                                               coverage_end='2022-03-01', events=list(events), source_url='test'))}


def test_walk_forward_joint_pairs_preserve_the_same_year_and_ignore_outcome():
    data = filings()
    before = copy.deepcopy(data)
    full = replay(data, markets())
    assert data == before
    row = full['observations'][0]
    assert [p['accession'] for p in row['paths']] == ['2018', '2019', '2020']
    assert [p['cash_margin'] for p in row['paths']] == pytest.approx([.12, .10, .20])
    assert row['joint_low'] == pytest.approx(150 * .8 ** (365.25 / 365) * .10)
    assert row['joint'] == pytest.approx(150 * 1.5 ** (365.25 / 365) * .12)
    assert row['joint_high'] == pytest.approx(150 * 1.25 ** (365.25 / 366) * .20)
    data['as_of'] = '2022-02-14'
    frozen = replay(data, markets())
    assert not frozen['observations']
    assert frozen['next_annual']['MCO'] == {k: v for k, v in row.items() if k not in
                                           ('outcome', 'actual_period', 'filed', 'actual', 'outcome_units')}
    data['companies']['MCO'][-1]['fields'].update(ocf=9999, sales=1, shares=100)
    assert replay(data, markets()) == frozen


def test_width_and_center_are_distinguished_and_edges_are_inclusive():
    row = dict(flat=100, screen=105, screen_low=100, screen_high=110, driver=115,
               joint=115, joint_low=80, joint_high=150)
    scored = metrics([dict(row, actual=x) for x in (100, 110, 150)])
    assert scored['screen']['inside'] == 2
    assert scored['screen']['width'] == 10
    assert scored['joint']['width'] == 70
    assert scored['joint']['inside'] == 3
    assert scored['joint']['inside_at_screen_width'] == 1
    assert scored['flat']['bias'] == -20
    assert scored['joint']['median_absolute'] == 15


def test_split_only_converts_observed_cash_and_real_issuance_still_counts():
    split = dict(date='2021-05-14', ratio=5, source_url='filing')
    cache = markets([split])
    data = filings()
    data['companies']['MCO'][-1]['fields']['shares'] = 60
    missing = replay(data, cache)
    assert missing['total']['all']['n'] == 1
    assert missing['per_reported_diluted_unit']['all'] == {'n': 0}
    assert missing['observations'][0]['basis_gap'] == 'source_share_basis_unverified'
    cache['MCO']['share_evidence'] = {
        'action_hash': digest([dict(date='2021-05-14', ratio=5)]),
        'accessions': {'2020': dict(as_of='2021-05-13', source_url='filing', symbol='MCO')}}
    row = replay(data, cache)['observations'][0]
    assert amounts(row, True)['actual'] == 39 / 12
    assert amounts(row, True)['flat'] == 30 / 10
    assert row['outcome_units']['shares'] == 12
    split['ratio'] = 2
    assert replay(data, cache)['observations'][0]['basis_gap'] == 'changed_split_history'


def test_unreviewed_basis_or_mismatched_units_exclude_only_the_per_share_pair():
    cache = markets()
    cache['MCO']['share_evidence'] = {'requires_human_review': True}
    answer = replay(filings(), cache)
    assert answer['observations'][0]['basis_gap'] == 'unresolved_share_evidence'
    assert answer['total']['all']['n'] == 1
    assert answer['per_reported_diluted_unit']['all']['n'] == 0
    cache = markets([dict(date='2021-05-14', ratio=5, source_url='filing')])
    cache['MCO']['corporate_actions']['listing_ratio'] = 2
    assert replay(filings(), cache)['observations'][0]['basis_gap'] == 'ordinary_and_listing_share_actions_unreconciled'


def test_no_sales_or_discontinuous_periods_do_not_change_matched_sample():
    for key, value, reason in [('sales', None, 'missing_sales'), ('start', '2019-01-02', 'nonadjacent_periods')]:
        data = filings()
        row = data['companies']['MCO'][2]
        if key == 'sales':
            del row['fields'][key]
        else:
            row[key] = value
        result = replay(data, {})
        assert result['total']['all'] == {'n': 0}
        assert result['excluded'][0]['reason'] == reason


@pytest.mark.parametrize('problem', ['future', 'duplicate', 'sbc', 'infinite'])
def test_ambiguous_annual_data_fail_closed(problem):
    data = filings()
    first, second, *_ = data['companies']['MCO']
    if problem == 'future':
        first['filed'] = '2019-03-01'
    elif problem == 'duplicate':
        second['accession'] = first['accession']
    elif problem == 'sbc':
        del first['fields']['sbc']
    else:
        first['fields']['capex'] = float('inf')
    with pytest.raises(ValueError):
        replay(data, {})


def test_december_comparison_is_matched_and_issuer_totals_reconcile():
    path = Path(__file__).resolve().parents[2] / 'data/compounder_cash_vintages.json'
    if not path.is_file():
        pytest.skip('Annual filings outside sparse checkout')
    output = replay(json.loads(path.read_text(encoding='utf-8')), {})
    stats = output['total']
    assert stats['all']['n'] == sum(x['n'] for x in stats['by_issuer'].values()) == 52
    assert stats['all']['screen']['inside'] == 10
    assert stats['all']['screen']['width'] == pytest.approx(9.163, abs=.001)
    assert stats['all']['joint']['inside'] == 26
    assert stats['all']['joint']['mae'] == pytest.approx(19.93945, abs=.0001)
    assert len(output['next_annual']) == 7
    assert output['per_reported_diluted_unit']['all']['n'] == 0
