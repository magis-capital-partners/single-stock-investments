"""No live data, models or remote storage required."""
import copy
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from automatic_forecast_model import implied_growth
from test_shared_valuation_forecast import sourced_market, sourced_quote
from underwriting_evidence import registered_listing_ratio
from underwriting_foreign_financials import ReferenceBudget
from underwriting_research import display_diagnostics, predecessor_claim, realization
from underwriting_updates import change_context
from valuation_calibration import evaluate, report
from valuation_disclosures import matching_sequence, collect_sequence
from valuation_driver_cases import capital_bridge, continuation, operations, project, stream
from valuation_earnings import reporting_period
from valuation_forecast import build_forecast

ROOT = Path(__file__).resolve().parents[3]


def test_first_consolidation_excludes_historical_cash_from_future_uses():
    from test_completed_transaction_cash import case
    from underwriting_related_evidence import completed_transaction_cash_observations
    from valuation_acv import PARENT, closing_quarter
    parent, target = case()
    parent['latest_report'] = dict(period='2026-10-31', source_url=PARENT)
    assert not closing_quarter(parent)
    assert not completed_transaction_cash_observations(parent, target, reported_period=True)
    parent['ticker'] = 'CPRT'
    assert closing_quarter(parent)
    assert not completed_transaction_cash_observations(parent, target)
    assert completed_transaction_cash_observations(parent, target, reported_period=True)[0]['value'] == 123456
    parent['latest_report']['period'] = '2026-07-31'
    assert not completed_transaction_cash_observations(parent, target, reported_period=True)
    assert len(completed_transaction_cash_observations(parent, target)) == 1


def test_consolidated_merger_requires_matching_net_cash_and_fresh_target(monkeypatch):
    import valuation_acv as acv
    import underwriting_related_evidence as related
    packet = {'ticker':'CPRT','currency':'USD','as_of':'2026-12-13',
              'latest_report':{'period':'2026-10-31','source_url':acv.PARENT},
              'observations':[{'id':'net','field':'PaymentsToAcquireBusinessesNetOfCashAcquired',
                  'start':'2026-08-01','period':'2026-10-31','value':1717412000,'unit':'USD',
                  'source_kind':'primary','locator':'0001193125-26-492197',
                  'source_url':'https://data.sec.gov/api/xbrl/companyfacts/CIK0000900075.json'}]}
    target = {'ticker':'ACVA','cik':'1637873','status':'ready','as_of':packet['as_of'],
              'facts_provenance':{'companyfacts_used':False,'method':'filing_inline'}}
    monkeypatch.setattr(acv, 'verified_document', lambda *_: {'source_url':acv.CLOSING})
    monkeypatch.setattr(related, 'completed_transaction_cash_observations',
                        lambda *_, **kw: [{'source_url':acv.CLOSING,'value':1801021081,
                            'transaction_completion_date':'2026-10-16','period':'2026-10-19'}] if kw['reported_period'] else [])
    result = acv.reconciliation(packet, target)
    assert result['net_acquisition_outflow'] == 1717412000 and result['purchase_consideration'] == 1849683000
    with pytest.raises(ValueError):
        acv.reconciliation(packet, {**target, 'as_of':'2026-11-17'})
    with pytest.raises(ValueError):
        acv.reconciliation(packet, {**target, 'cik':'999'})
    packet['observations'][0]['value'] = result['purchase_consideration']
    with pytest.raises(ValueError):
        acv.reconciliation(packet, target)


def test_quarterly_baselines_and_outcome_dates():
    import valuation_quarterly_checks as q
    if not q.DATA.exists():
        pytest.skip('December vintage outside sparse checkout')
    cohort = json.loads(q.DATA.read_text())['companies']
    assert len(cohort) == 16
    for t, b in cohort.items():
        assert q.score(t, b, {}, q.AS_OF) == {'status': 'pending'}
        assert all(i['filed'] <= q.AS_OF < b['target'][1] for i in b['inputs'])
        if b['annual_less_nine_months']:
            assert b['seasonal'] == q.amounts(b['inputs'][2], b['inputs'][1])
        else:
            assert t in ('V', 'CPRT') and b['seasonal'] == q.amounts(b['inputs'][2])


@pytest.mark.parametrize('ticker', ['V', 'MA', 'CPRT'])
def test_quarterly_scoring_requires_both_legs_and_refuses_restatements(ticker):
    import valuation_quarterly_checks as q
    if not q.DATA.exists():
        pytest.skip('December vintage outside sparse checkout')
    b = json.loads(q.DATA.read_text())['companies'][ticker]
    original = b['inputs'][0]
    start, end = b['target']
    annual = b['annual_less_nine_months']
    simulated = dict(original, start=original['start'] if annual else start, end=end, filed='2027-02-25',
                     form='10-K' if annual else '10-Q', accession='0000001234-27-000001',
                     sales=100 + (original['sales'] if annual else 0),
                     operating_profit=25 + (original['operating_profit'] if annual else 0))
    rows = []
    for v in ([simulated, original] if annual else [simulated]):
        for key, field in [('sales', b['sales_tag']), ('operating_profit', q.OPERATING)]:
            rows.append(dict(v, field=field, source_kind='primary', period=v['end'], source_url=v['source'],
                             value=v[key], locator=v['accession']))
    data = {'primary_observations': rows}
    assert q.score(ticker, b, data, '2027-02-26')['actual'] == {'sales': 100, 'operating_profit': 25}
    with pytest.raises(ValueError):
        q.score(ticker, b, data, '2027-02-23')
    if annual:
        rows[-1]['value'] += 1
        with pytest.raises(ValueError, match='restated'):
            q.score(ticker, b, data, '2027-02-26')
    rows.pop()
    with pytest.raises(ValueError):
        q.score(ticker, b, data, '2027-02-26')


def test_private_archive_rejects_altered_content_and_unsafe_names(tmp_path):
    from hashlib import sha256
    from zipfile import ZipFile
    from valuation_snapshot import verify
    archive = tmp_path/'test.zip'
    for name, data, error in [('../escape.json', b'{}', 'Invalid input'), ('state.json', b'[]', 'digest mismatch')]:
        manifest = {'schema': 'valuation-replay/1', 'files': {name: sha256(b'{}').hexdigest()}}
        with ZipFile(archive, 'w') as bundle:
            bundle.writestr('manifest.json', json.dumps(manifest))
            bundle.writestr(name, data)
        with pytest.raises(ValueError, match=error):
            verify(archive, restore=tmp_path/'copy')
    assert not (tmp_path/'escape.json').exists()


def test_only_individually_verified_extractions_are_accepted():
    from hashlib import sha256
    from valuation_issuer_facts import verified_extraction
    originals = ('Report 1,234', 'Report  1,234')
    spec = dict(zip(('extracted_text_sha256', 'pypdf_7_3_1_text_sha256'),
                    [sha256(value.encode()).hexdigest() for value in originals]))
    assert all(verified_extraction(value, spec) for value in originals)
    assert not verified_extraction('Report 1,23 4', spec)
    assert not verified_extraction('Report 1,235', spec)
    assert not verified_extraction(originals[1], {'extracted_text_sha256': spec['extracted_text_sha256']})


@pytest.mark.parametrize('ticker', ['8697.T', 'PSK.TO', 'TOI.V'])
def test_report_pair_checks_period_hash_currency_and_amount(ticker):
    from underwriting_evidence import evidence_readiness
    src = ROOT / '_system/reference/market-data/valuation_fundamentals' / (ticker + '.json')
    if not src.is_file():
        pytest.skip('Issuer documents outside sparse checkout')
    data = json.loads(src.read_text(encoding='utf-8'))
    specs = json.loads((ROOT/'_system/scripts/valuation_issuer_reports.json').read_text())[ticker]
    # Use the primary annual and interim data separately from provider comparatives.
    facts = [o for o in data['facts'] + data['primary_observations'] if o['source_kind'] == 'primary']
    # Exercise successful and failed discovery independently of the last
    # network attempt. Both cases use the real documents and measurements.
    checked_at = data['report_discovery']['checked_at']
    discovery = dict(status='verified', checked_at=checked_at, source_url=specs[-1]['url'])
    if data['report_discovery']['status'] == 'verified':
        discovery = data['report_discovery']
    packet = dict(ticker=ticker, as_of=checked_at,
                  financial_period=specs[0]['period'], source_discovery=discovery,
                  latest_report=data['latest_report'], documents=data['primary_documents'],
                  observations=[dict(o, unit=o['currency'] or 'shares') for o in facts])
    assert evidence_readiness(packet)['status'] == 'ready'
    if data['report_discovery']['status'] == 'failed':
        actual = dict(packet, source_discovery=data['report_discovery'])
        assert evidence_readiness(actual)['status'] == 'evidence_gap'
    for path, value in [(('source_discovery', 'status'), 'failed'),
                        (('documents', 0, 'extracted_text_sha256'), '0' * 64),
                        (('documents', 0, 'contexts', 0), 'truncated'),
                        (('documents', 1, 'issuer_ticker'), 'ABC'),
                        (('latest_report', 'period'), specs[0]['period']),
                        (('observations', 0, 'unit'), 'wrong currency'),
                        (('observations', -1, 'value'), 99)]:
        trial = copy.deepcopy(packet)
        node = trial
        for key in path[:-1]:
            node = node[key]
        node[path[-1]] = value
        assert 'issuer_statement_pair_unverified' in [g['code'] for g in evidence_readiness(trial)['gaps']]


def test_queue_preserves_last_objection_and_orders_quality_first(tmp_path, monkeypatch):
    import coverage_inputs
    import refresh_shared_forecasts as shared
    import underwriting_pipeline as pipe
    monkeypatch.setattr(coverage_inputs, 'ensure_registered_coverage', lambda root: None)
    monkeypatch.setattr(shared, 'universe', lambda root: {'US': {'valuation_tier': {'tier': 1}}, 'V': {}, 'CPRT': {}})
    pipe.write(tmp_path/'_system/config/compounder_research.json', {'priority': ['V', 'CPRT'], 'as_of': '2026-12-13'})
    pipe.write(tmp_path/'_system/reference/core_compounders.json', {'tickers': ['V', 'CPRT']})
    gap = {'code': 'funding'}
    finding = {'severity': 'major', 'detail': 'Funding sources needed'}
    prior = {'ticker': 'V', 'last_attempt': '2026-12-08', 'underwriting_gaps': [gap], 'unresolved_findings': [finding]}
    pipe.write(tmp_path/pipe.QUEUE, {'companies': [prior]})
    rows = pipe.build_queue(tmp_path, '2026-12-13', {'V': {'last_attempt': '2026-12-06'}})['companies']
    assert [r['ticker'] for r in rows] == ['V', 'CPRT', 'US']
    assert rows[0]['underwriting_gaps'] == [gap] and rows[0]['unresolved_findings'] == [finding]
    assert pipe.build_queue(tmp_path, '2026-12-13')['companies'] == rows


def test_discovery_date_blocks_older_receipt_when_filing_date_unavailable(tmp_path, monkeypatch):
    import underwriting_pipeline as pipe
    model = {'underwriting': {'review_due': '2027-02-10'}, 'economic_analysis': {'version': 1}}
    monkeypatch.setattr(pipe, 'input_fingerprint', lambda *_: 'same')
    pipe.write(tmp_path/'AB/research/valuation.json', model)
    receipt = {'status': 'validated', 'as_of': '2026-12-12', 'input_fingerprint': 'same',
               'model_hash': pipe.economic_hash(model)}
    pipe.write(tmp_path/'AB/research/underwriting_receipt.json', receipt)
    audit = {'market_sync': {'latest_report': {'filed': '', 'available_as_of': '2026-12-13'}}}
    assert pipe.receipt_status(tmp_path, 'AB', audit, '2026-12-13') == 'new_primary_report'


def test_screen_reverse_uses_compounding_and_discount_clocks_separately():
    pv = 110 / 1.1**.5
    forecast = {'status': 'available', 'model_basis': 'automatic_operating_first_pass', 'quote': {'value': pv},
                'present_value_today_per_share': {'base': pv},
                'model_assumptions': [{'id': 'growth', 'values': {'base': .06}, 'allowed_range': {'min': -.15, 'max': .1225}},
                                      {'id': 'terminal_multiple', 'values': {'base': 18}}],
                'forward_cashflow_schedule': {'base': [{'model_year': 1, 'year': .5, 'amount_per_share': 110,
                                                          'discount_rate': .1, 'proof_node': 'terminal_pv'}]}}
    assert implied_growth(forecast)['implied_pct'] == 6
    assert implied_growth(forecast)['three_turns_lower_pv_change_pct'] == pytest.approx(-16.6667)
    for price, status in ((30, 'below_range'), (500, 'above_range')):
        forecast['quote']['value'] = price
        answer = implied_growth(forecast)
        assert answer['status'] == status and 'implied_pct' not in answer
    forecast['status'] = 'underwriting_revision_required'
    assert implied_growth(forecast) is None


def test_retail_quarter_requires_completed_period():
    assert reporting_period('first quarter of fiscal 2027 (twelve weeks), ended November 22, 2026', '2026-12-10') == '2026-11-22'
    assert reporting_period('13 weeks ended March 30, 2027', '2026-12-10') is None
    assert reporting_period('52 weeks ending January 1, 2027', '2027-01-02') is None
    assert reporting_period('buyback announced on November 22, 2026', '2026-12-10') is None


def test_foreign_sequence_is_exact_and_changed_exhibit_cannot_be_accepted():
    rules = json.loads((ROOT/'_system/scripts/valuation_disclosures.json').read_text())
    for cik, rule in rules.items():
        f = rule['filings']
        recent = {'form': ['6-K'] * len(f), 'accessionNumber': list(f),
                  'filingDate': [x['filed'] for x in f.values()], 'primaryDocument': [x['cover'] for x in f.values()]}
        data = {'cik': cik, 'filings': {'recent': recent}}
        assert matching_sequence(data, cik, '2026-12-13') == rule
        assert not matching_sequence(data, '1234', '2026-12-13')
        assert not matching_sequence(data, cik, '2026-10-01')
        with pytest.raises(ValueError, match='changed financial exhibit'):
            collect_sequence(data, cik, '2026-12-13', lambda _: b'changed', budget=ReferenceBudget())
        for k, v in zip(('form','accessionNumber','filingDate','primaryDocument'),
                        ('6-K/A','1234567890-26-000010','2026-12-12','amendment.htm')):
            recent[k].append(v)
        assert not matching_sequence(data, cik, '2026-12-13')


def test_nasdaq_requires_same_registered_exchange_and_single_class():
    row = {'issuer_cik': '123', 'security_title': 'Ordinary Shares', 'symbol': 'TEST',
           'locator': 'DEI', 'exchange': 'The Nasdaq Stock Market LLC'}
    docs = [{'registered_securities': [row], 'filed': '2026-02-01', 'content_hash': 'a'*64,
             'source_url': 'https://www.sec.gov/Archives/edgar/data/123/000012345626000001/a.htm'}]
    def ratio(venue):
        return registered_listing_ratio(docs, 'TEST', 'XNYS', '2026-12-11', exchange=venue)
    assert ratio('NMS')['ordinary_shares_per_listing_share'] == 1
    assert ratio('NYQ') is None and ratio(None) is None
    docs[0]['registered_securities'].append({**row, 'symbol': 'TEST.B'})
    assert ratio('NMS') is None
    docs[0]['registered_securities'].pop()
    row['security_title'] = 'Class A limited voting shares'
    assert ratio('NMS') is None


def test_same_symbol_does_not_merge_different_claims():
    assert predecessor_claim('PBT', '2026-11-30', {}, {}) is None
    x = predecessor_claim('PBT', '2026-12-01', {}, {})
    assert x['class_a'] == x['legacy_units'] + x['rights_shares'] + x['commitment_shares']
    assert x['class_a'] + x['class_b'] == x['common_total']
    facts = {'latest_report': {'period': '2026-12-31', 'source_url': x['source_url']},
             'report_discovery': {'source_url': 'https://data.sec.gov/submissions/CIK0002142855.json'}}
    assert predecessor_claim('PBT', '2027-02-01', facts, {})
    assert not predecessor_claim('PBT', '2027-02-01', facts, {'financial_period':'2026-12-31','underwriting':{'contract_hash':'abc'}})


def test_stable_ids_changed_amounts_and_removed_fields_trigger_review():
    before = {'observations': [{'id':'a','field':'income','value':1}, {'id':'b','field':'shares','value':10}]}
    after = {'observations': [{'id':'a','field':'income','value':2}]}
    change = change_context(before, {'assumptions':[{'id':'conversion', 'evidence_ids':['a']}]}, after)
    assert change['changed_fields'] == ['income','shares']
    assert change['assumptions_requiring_reconsideration'] == ['conversion']


def test_missing_history_reclassified_and_commentary_does_not_reprice():
    quote = sourced_quote()
    market = sourced_market(first_trade_date='2015-01-01', coverage_start='2015-01-01')
    def run(**args):
        return build_forecast({'ticker':'TEST', **args}, quote=quote, market=market, as_of='2026-10-26')
    first = run()
    assert 'share_history_anchor_missing' in [x['code'] for x in first['gaps']]
    assert first['calculation_id'] == run(insider_signal={'status':'updated'}, context_overlay={'date':'today'})['calculation_id']
    assert first['calculation_id'] != run(inputs={'cash': 100})['calculation_id']
    assert 'pre_listing_share_basis_unverified' in [x['code'] for x in run(as_of='2010-01-01')['gaps']]


def test_review_hash_is_preserved_when_displaying_mature_value(monkeypatch):
    import underwriting_economics as econ
    values = {'exit': 121, 'rate': .1, 'compiled_value': 100, 'shares': 10, econ.PREFIX+'mature_pv': 300}
    monkeypatch.setattr(econ, 'traces', lambda m: {'c': dict.fromkeys(('low','base','high'), values)})
    model = {'economic_analysis': {'holding_horizon_years': 2, 'projection_horizon_years': 4,
              'holding_realization_refs': {'c':'exit'}, 'terminal_specs': {'c': {'type':'reinvestment_fade',
              'share_count_ref':'shares','growth_refs':['g']*3}}},
             'component_valuation_results': {'additive_components': [{'id':'c','calculation_proof':
                 {'calculations':[{'args':['rate']}]}}]}}
    signed = {'flags':[{'id':'c:no_explicit_runway'}, {'id':'c:terminal_dependence'}]}
    original = copy.deepcopy(signed)
    d = display_diagnostics(model, signed)
    assert original == signed and len(d['flags']) == 1
    row = realization(model)[0]
    assert row['maturity'] == 7 and row['cases']['base']['after_holding_pct'] == 100
    assert row['cases']['base']['mature_pct'] == pytest.approx(30 / 1.1**4, abs=.0001)


def test_primary_cash_forecasts_are_time_ordered_and_outcomes_are_never_inputs():
    source = ROOT/'_system/data/compounder_cash_vintages.json'
    if not source.is_file():
        pytest.skip('Cash history outside this sparse checkout')
    data = json.loads(source.read_text())
    r = report(data)
    assert r['paired']['n'] == 52 and r['paired']['inside'] == 10
    assert r['paired']['driver']['mae'] == pytest.approx(20.612)
    assert r['paired_by_issuer']['WCN']['screen']['mae'] < r['paired_by_issuer']['WCN']['driver']['mae']
    assert len(r['next_annual_observation']) == 7
    for row in r['historical']:
        assert row['outcome'] not in row['inputs'] and row['origin'] < row['actual_period']
    r0 = data['companies']['MCO'][:5]
    a = evaluate({'MCO': r0})[0][0]
    r0[-1]['fields']['ocf'] *= 10
    b = evaluate({'MCO': r0})[0][0]
    assert a['driver'] == b['driver'] and a['actual'] != b['actual']


def test_capital_funding_and_delivery_threshold():
    x = capital_bridge(29338, 270071, .11, 0, 0, 100)
    assert x['buyback_capacity'] == 0 and x['capital_shortfall'] == pytest.approx(369.81)
    terms = {'payability': .9, 'first_share': .95, 'step_down': 95, 'later_share': .633, 'payment': .15}
    r = stream(200 / .9, 0, 10, 8, terms)
    assert r['delivered'] == pytest.approx(95 + 63.3)
    assert r['cash'] == pytest.approx(158.3 * 8.8)
    assert continuation(100, .1, .03, .15) == pytest.approx(103 * .8 / .07)
    for g in [.1, .12]:
        with pytest.raises(ValueError):
            continuation(100, .1, g, .08)


def test_lender_reserves_and_holdco_remittances_are_distinct():
    row = dict(average_receivables=100, loan_yield=.16, average_funding=80, funding_cost=.05,
               net_chargeoffs=4, change_in_allowance=1, billed=100, merchant_fee=.03, card_fees=5,
               rewards=2, operating_costs=3, taxes=2, preferred=1, required_capital_increase=4)
    assert operations('lender',row) == 3
    assert operations('holding',dict(upstream=10, parent_investment_income=2, overhead=1,
                                     taxes=2, subsidiary_support=2)) == 7


def test_buybacks_are_not_dividends_and_funding_failure_withholds_value():
    year = dict(year=1, evidence=['annual'], segments=[dict(units=10,net_price=10,fx=1)],
                cash_operating_costs=50,taxes=10,maintenance=5,growth_capex=10,working_capital_increase=5,
                new_borrowing=0,principal_due=5,interest=1,senior_claims=2,acquisition_spend=0,
                sbc_cash_cost=2,sbc_new_shares=0,minimum_cash=0,distribution=5,buyback=5,buyback_price=5)
    case = {'discount_rate':.1,'unrestricted_cash':0,'debt':5,'shares':10,'years':[year],
            'terminal':{'type':'finite','recovery':90,'closure_cost':0}}
    result = project('operator',case)
    assert result['pv_per_share'] == pytest.approx(10.5 / 1.1)
    year['sbc_new_shares'] = 1
    with pytest.raises(ValueError, match='compensation'):
        project('operator',case)
    year.update(sbc_new_shares=0, maintenance=40)
    assert project('operator',case)['status'] == 'funding_gap'
    year.update(maintenance=5, buyback=6)
    with pytest.raises(ValueError, match='Distributions'):
        project('operator',case)
