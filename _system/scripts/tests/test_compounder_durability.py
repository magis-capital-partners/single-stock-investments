"""Synthetic issuer scenarios only. No provider, network or production writes."""
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / '_system/scripts'))


def test_assessment_is_scoped_to_research_briefs(tmp_path):
    from underwriting_pipeline import stage_instructions, write
    prompt = tmp_path / '_system/prompts/valuation_underwriting.md'
    prompt.parent.mkdir(parents=True)
    prompt.write_text('Generic packet instructions', encoding='utf-8')
    write(tmp_path / '_system/config/compounder_research.json',
          {'companies': {'SYN': dict(question='Renewals?', method='Cohorts',
                                     joint_stress='Churn and price', check='Retention')}})
    generic = stage_instructions(tmp_path, 'NO_BRIEF')
    focused = stage_instructions(tmp_path, 'SYN')
    assert focused.startswith(generic)
    assert '10–20 years' in focused and '10–20 years' not in generic
    assert 'maintenance' in focused and 'normalized P/E' in focused
    assert 'Renewals?' in focused


def flat():
    year = dict(streams={'licenses': dict(volume=0, price=0, share=0, margin=.2)},
                depreciation=2, maintenance=2, expansion=0, working_capital=0,
                interest_rate=.05, growth_return=.25, buyback_fraction=0)
    from copy import deepcopy
    return dict(cash=4, restricted=0, floor=4, shares=10, debt=20, facility=0,
                sales={'licenses': 100}, tax=0, terminal_growth=0, terminal_roe=.15,
                years=[deepcopy(year) for _ in range(17)])


def project(case):
    from compounder_durability import project
    return project(case, '2026-12-14', 19)


def test_constant_equity_dcf_and_exit_are_the_same_cash_stream():
    r = project(flat())
    assert r['status'] == 'draft'
    assert r['annual'][0]['eps'] == pytest.approx(1.9)
    assert r['pv'] == pytest.approx(19, abs=.01)
    assert r['irr_pct'] == pytest.approx(10, abs=.01)
    assert r['required_pe'] == pytest.approx(10, abs=.01)
    assert r['exit_pe'] == pytest.approx(10, abs=.01)
    assert r['multiples'][0]['pv'] < r['multiples'][-1]['pv']
    assert r['multiples'][0]['irr_pct'] < r['multiples'][-1]['irr_pct']


def test_growth_consumes_capital_and_cash_buys_actual_shares():
    case = flat()
    y = case['years'][0]
    y['streams']['licenses'].update(volume=.1, price=.05, share=-.02)
    y.update(working_capital=1, expansion=2, buyback_fraction=.5, buyback_pe=20, issued_shares=.1)
    a, b = project(case)['annual'][:2]
    assert a['revenue'] == pytest.approx(113.19)
    assert a['growth_investment'] == pytest.approx(10.552)
    assert a['buyback'] == pytest.approx(5.543)
    assert a['retired'] == pytest.approx(5.543 / a['buyback_price'])
    assert b['opening_shares'] == pytest.approx(10.1 - a['retired'])
    assert a['dividend_ps'] * a['shares'] == pytest.approx(5.543)
    assert a['incremental_return_pct'] == pytest.approx(25)
    y['buyback_pe'] = 0
    with pytest.raises(ValueError):
        project(case)


def test_settlement_and_maturity_cannot_borrow_next_years_income():
    case = flat()
    case['facility'] = 2
    case['years'][0].update(purchase=9, released=3, draw=1, realization=100)
    failed = project(case)
    assert failed['status'] == 'funding_gap'
    assert failed['gap'] == pytest.approx(3)
    assert failed['phase'] == 'settlement' and failed['period'] == 1
    assert failed['pv'] is failed['irr_pct'] is None and not failed['multiples']
    case['years'][0].update(purchase=6, realization=0)
    case['years'][1].update(maturity=21, rollover=0)
    case['years'][0]['repay_fraction'] = 0
    r = project(case)
    assert r['annual'][0]['debt'] == 23 and r['annual'][0]['drawn'] == 3
    assert (r['period'], r['phase']) == (2, 'year end')
    assert r['gap'] == pytest.approx(2.15)


def test_delayed_infrastructure_replaces_only_the_expired_equipment():
    from compounder_durability import infrastructure
    spec = dict(machine_life=3, building_life=15, lag_months=6, machine_fraction=.75,
                utilization=[.8] * 6, full_sales_per_dollar=.6, cash_margin=.7,
                spending=[100, 0, 0, 0, 0, 0])
    series = infrastructure(spec, .25)
    a, b = series[:2]
    assert a['revenue'] == pytest.approx(24)
    assert b['revenue'] == pytest.approx(48)
    assert b['depreciation'] == pytest.approx(26 + 2/3)
    assert series[2]['replacement'] == 0
    assert series[3]['replacement'] == 75
    assert b['growth'] == 0
    assert b['operating_profit'] == pytest.approx(6 + 14/15)
    spec['lag_months'] = 24
    delayed = infrastructure(spec, .25)
    assert [row['revenue'] for row in delayed[:3]] == [0, 0, 48]
    assert delayed[2]['cohorts'][0]['npv_at_hurdle'] < b['cohorts'][0]['npv_at_hurdle']


def test_equipment_cash_timing_and_compensation_use_one_bridge():
    case = flat()
    case['cash'] = 110
    case['infrastructure'] = dict(machine_life=5, building_life=30, lag_months=12, machine_fraction=.75,
                                  utilization=[.8] * 17, full_sales_per_dollar=.6, cash_margin=.7,
                                  spending=[100] + [0] * 16)
    case['years'][0].update(new_payable=15, finance_lease=10, sbc_issued=2, sbc_price=20)
    case['years'][1].update(payable_paid=15, maturity=10, rollover=0)
    for n in (4, 9, 14):
        case['years'][n]['reserve'] = 25
    assert project(case)['status'] == 'draft'
    a, b = project(case)['annual'][:2]
    assert a['economic_additions'] == 102 and a['cash_capex'] == 77
    assert a['debt'] == 30 and b['debt'] == 20
    assert b['cash_capex'] == 17 and b['infrastructure']['revenue'] == 48
    assert a['shares'] == 10.1 and a['distributions'] == pytest.approx(52)
    assert a['earnings'] == 19
    case['years'][1]['payable_paid'] = 0
    with pytest.raises(ValueError, match='payable'):
        project(case)


def test_lending_rolls_gross_principal_and_charges_losses_once():
    case = flat()
    case['opening_loans'] = 40
    case['years'][0].update(originations=210, collections=200, chargeoffs=2)
    a = project(case)['annual'][0]
    assert a['loans'] == 48
    assert a['owner_cash'] == 9  # 19 less 8 retained and 2 written off
    assert a['earnings'] == 17
    case['years'][1].update(collections=49)
    with pytest.raises(ValueError, match='loan'):
        project(case)


def test_dated_study_requires_real_downsides_and_retires_on_anniversary():
    from compounder_durability import study
    spec = dict(ticker='SYN', as_of='2026-12-14', currency='USD', advantage='Sticky licensed data',
                monitor='Check retention and revenue per renewal', sources=['Annual report p. 17'],
                cases={k: dict(flat(), reason=k) for k in
                       ['base', 'bear', 'bull', 'competition', 'funding', 'allocation']})
    quote = dict(ticker='SYN', as_of=spec['as_of'], price=19)
    with pytest.raises(ValueError, match='distinct'):
        study(spec, quote, '2026-12-14')
    for n, c in enumerate(spec['cases'].values()):
        c['years'][0]['streams']['licenses']['volume'] = n / 100
    spec['cases']['funding']['years'][0]['purchase'] = 10
    d = study(spec, quote, '2027-12-13')
    assert d['review_due'] == '2027-12-14'
    assert not d['return_publishable']
    assert d['cases']['funding']['status'] == 'funding_gap'
    assert study(spec, quote, '2027-12-14')['cases'] == {}
    with pytest.raises(ValueError, match='quote'):
        study(spec, dict(quote, ticker='WRONG'), '2026-12-14')
    del spec['cases']['competition']
    with pytest.raises(ValueError, match='competition'):
        study(spec, quote, '2026-12-14')


def test_cli_creates_replayable_private_report_without_overwriting_earlier_work(tmp_path):
    import json
    from compounder_durability import main
    cases = {}
    for n, role in enumerate(('base', 'bear', 'bull', 'competition', 'funding', 'allocation')):
        cases[role] = dict(flat(), reason=role, facility=n)
    spec = dict(ticker='SYN', as_of='2026-12-14', currency='USD', advantage='Operating leverage',
                monitor='Check margins', sources=['Report p. 9'], cases=cases)
    p, q, out = [tmp_path / name for name in ('case.json', 'quote.json', 'study.json')]
    p.write_text(json.dumps([spec]))
    q.write_text(json.dumps([dict(ticker='SYN', as_of='2026-12-14', price=19)]))
    args = [str(p), str(q), str(out), '--check-date', '2026-12-14']
    main(args)
    assert json.loads(out.read_text(encoding='utf-8'))['studies'][0]['cases']['base']['pv'] == pytest.approx(19, abs=.01)
    with pytest.raises(FileExistsError):
        main(args)


def test_new_borrowing_is_paid_from_surplus_before_buybacks():
    c = flat()
    c['facility'] = 4
    c['years'][0].update(purchase=4, repay_fraction=1, debt_target=20, buyback_fraction=.5, buyback_pe=15)
    a = project(c)['annual'][0]
    assert a['drawn'] == a['repayment'] == 4
    assert a['cash'] == 4 and a['debt'] == 20
    assert a['buyback'] == pytest.approx(7.4)
    assert a['distributions'] == pytest.approx(7.4)


def private_draft(ticker='SYN', when='2026-12-14'):
    import publish_compounder_studies as p
    cases = {k: dict(flat(), reason=k, facility=i) for i, k in enumerate(
        ('base', 'bear', 'bull', 'competition', 'funding', 'allocation', 'durable'))}
    spec = dict(ticker=ticker, as_of=when, currency='USD', advantage='Operating leverage',
                monitor='Check margins', sources=[dict(Name='Private reference', Source='https://example.org/report')],
                cases=cases)
    quote = dict(ticker=ticker, as_of=when, price=19)
    return spec, quote, p.replay([spec], [quote], when)[0]


def test_published_exhibit_requires_exact_replay_and_fresh_inputs():
    import publish_compounder_studies as p
    spec, quote, s = private_draft()
    exhibit = dict(schema='compounder-book/1', studies=[s])
    s['notes'] = ['Annotated']
    s['attachment'] = 'not for publication'
    result = p.replay([spec], [quote], spec['as_of'], exhibit)[0]
    assert result['notes'] == s['notes'] and 'attachment' not in result
    s['cases']['base']['pv'] += 1
    with pytest.raises(ValueError, match='replay'):
        p.replay([spec], [quote], spec['as_of'], exhibit)
    with pytest.raises(ValueError, match='overdue'):
        p.replay([spec], [quote], '2027-12-14')
    with pytest.raises(ValueError, match='references'):
        p.replay([dict(spec, sources=[{'Source':'file:///tmp/example'}])], [quote], spec['as_of'])


def test_private_publication_is_incremental_and_requires_verified_objects(tmp_path):
    import publish_compounder_studies as p
    import json

    class Memory:
        objects = {}
        corrupt = False

        def snapshot(self):
            return 'version', dict(self.objects)

        def publish(self, files, expected):
            assert expected == self.objects
            self.objects.update(files)

        def restore(self, relative, records):
            return b'invalid' if self.corrupt else records[relative]

    store = Memory()
    dashboard = tmp_path / 'dashboard'
    (dashboard / 'data').mkdir(parents=True)
    manifest = dashboard / p.MANIFEST_NAME
    manifest.write_bytes(p.encode({'assets': {'unrelated': {'preserved': True}}}))
    roster = [dict(ticker=t, units=dict(currency='USD', minor_unit_factor=1)) for t in ['SYN','TWO']]
    (dashboard / 'data/compounders.json').write_bytes(p.encode(dict(companies=roster)))
    _, _, first = private_draft()
    before = manifest.read_bytes()
    store.corrupt = True
    with pytest.raises(RuntimeError, match='hash mismatch'):
        p.publish(tmp_path, store, [first])
    assert manifest.read_bytes() == before and not (dashboard / p.INDEX).exists()
    store.corrupt = False
    assert p.publish(tmp_path, store, [first]) == 1
    assert p.publish(tmp_path, store, [private_draft('TWO')[2]]) == 2
    assert p.publish(tmp_path, store, [private_draft(when='2026-12-15')[2]]) == 2
    with pytest.raises(ValueError, match='older'):
        p.publish(tmp_path, store, [first])
    entries = p.overlay_manifest(dashboard)['assets']
    assert entries.pop('unrelated') == {'preserved': True}
    assert len(entries) == 3
    for name, entry in entries.items():
        assert p.sha((dashboard / name).read_bytes()) == entry['public_sha256']
        assert p.read(dashboard / name)['private_snapshot'] is True
        assert b'Private reference' not in (dashboard / name).read_bytes()
    index = json.loads(store.objects['dashboard-private/objects/' + entries[p.INDEX]['private_sha256']])
    a, b = index['studies']
    assert (a['part'], a['as_of'], b['part']) == (1, '2026-12-15', 2)
    assert a['sha256'] == entries[p.part_name(1)]['private_sha256']
    assert set(a['cases']['durable']['annual'][0]) == {'year','dividend_ps','eps'}


def test_three_year_incremental_return_uses_projected_profit_and_actual_investment():
    c = flat()
    for i in (1, 2, 3):
        c['years'][i]['expansion'] = 5
    c['years'][3]['streams']['licenses']['margin'] = .23
    row = project(c)['annual'][3]
    assert row['incremental_return_pct'] == 0  # no sales growth
    assert row['growth_capital_3y'] == 15
    assert row['incremental_roic_3y_pct'] == pytest.approx(20)
    assert project(flat())['annual'][3]['incremental_roic_3y_pct'] is None


def test_driver_reconciliation_and_quote_independence():
    from compounder_durability import project
    c = flat()
    c['years'][0]['streams']['licenses'].update(volume=.08, volume_factors={'renewals':-.02, 'new':.10})
    with pytest.raises(ValueError, match='volume'):
        project(c, '2024-02-29', 20)
    c['years'][0]['streams']['licenses']['volume'] = .078
    a, b = [project(c, '2024-02-29', price) for price in (10, 30)]
    assert a['annual'] == b['annual']
    assert a['annual'][0]['date'] == '2025-02-28'
    assert a['pv'] == b['pv'] and a['irr_pct'] > b['irr_pct']
    c['terminal_growth'] = .1
    with pytest.raises(ValueError, match='Terminal'):
        project(c, '2024-02-29', 10)
