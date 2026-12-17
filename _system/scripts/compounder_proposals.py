"""Generate idempotent, review-only proposals from the December evidence set."""
from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path

from agent_proposals import list_proposals, normalize_proposal, submit, validate_proposal
from atomic_io import semantic_json_sha256
from calculation_proof import evaluate_calculation_proof
from legacy_forecast_model import build, timing_review
from underwriting_research import BRIEFS, component_checks, predecessor_claim, realization
from valuation_calibration import report
from valuation_driver_cases import capital_bridge, rolling_cash, split_acquisition, stream

ROOT = Path(__file__).resolve().parents[2]
VINTAGES = '_system/data/compounder_cash_vintages.json'


def read(path):
    return json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}


def alphabet(model):
    """Propose edits to locked input occurrences on a copy, including restated locators."""
    replacements = {
        'shares_m': (12447, 12230, 'Note 12, diluted weighted average shares'),
        'services_oi_m': (139400, 139404, 'Segment information, Google Services operating income'),
        'cloud_oi_m': (13900, 13910, 'Segment information, Google Cloud operating income'),
        'other_bets_loss_m': (7500, 7515, 'Segment information, Other Bets loss magnitude'),
        'cash_sti_m': (95657, 126843, 'Balance sheet, cash and marketable securities'),
        'lt_debt_m': (10883, 46547, 'Long-term debt, noncurrent'),
        'ocf_m': (125299, 164713, 'Cash flows, operating activities'),
        'capex_m': (52500, 91447, 'Cash flows, purchases of property and equipment')}
    corrections = []
    for c in copy.deepcopy(model['component_valuation_results']['additive_components']):
        proof = c['calculation_proof']
        for x in proof['inputs']:
            old, new, locator = replacements[x['id']]
            if x['value'] != old or x['source']['as_of'] != '2025-12-31':
                raise ValueError('Reconcile the revised Alphabet model before submitting')
            x['value'] = new
            x['source']['locator'] = 'FY2025 ' + locator
            corrections.append(dict(component=c['id'], field=x['id'], old=old, proposed=new,
                                    unit=x['unit'], source=x['source']))
        if evaluate_calculation_proof(proof)['status'] != 'valid':
            raise ValueError('Corrected component failed arithmetic replay')
    if len(corrections) != 11:
        raise ValueError('Unexpected Alphabet graph')
    return {'fy2025_corrections': corrections, 'currency_scale': 'USD millions',
            'consolidated_operating_income': 139404 + 13910 - 7515 - 16760,
            'corporate_costs_to_allocate_once': 16760, 'long_term_debt_2026_09_30': 125102,
            'fy2025': {'ocf': 164713, 'capex': 91447}, '9m2025': {'ocf': 112311, 'capex': 63596},
            '9m2026': {'ocf': 127149, 'capex': 131953},
            'ttm_2026_09_30': rolling_cash({'ocf': 164713, 'capex': 91447},
                                          {'ocf': 112311, 'capex': 63596}, {'ocf': 127149, 'capex': 131953}),
            'hold': 'Rebuild segment reinvestment and current debt maturities before valuation. Exclude the old reserve plug.'}


def issuer_checks(ticker, model):
    if ticker == 'GOOGL':
        return alphabet(model)
    if ticker == 'PBT':
        return predecessor_claim(ticker, '2026-12-13', {}, {})
    if ticker == 'V':
        return {'source_comparison': 'fca59e57aed3 to 3420e2d4ed3e', 'fy2026_class_a_equivalents_m': 1907,
                'basis': 'FY2026 Note 16, diluted as converted. Do not add B or C again.',
                'unchanged_income_usd_m_2022_to_2026': [14957, 17273, 19743, 20058, 23504],
                'superseded_filing_dates': ['2024-11-13', '2025-11-06', '2026-11-05', '2026-11-05', '2026-11-05'],
                'new_filing_reference': '2026-12-09',
                'removed_provider_denominators_2023_to_2026': [2507000000, 2400271400, 2192450500, 2105560000]}
    if ticker == 'CPRT':
        return {'unit': 'USD thousands', 'period': '2026-10-31', 'acquired_from': '2026-10-16',
                'consideration': 1849683, 'acv_sales': 31849, 'acv_operating_profit': -881,
                'sales': split_acquisition(1210944, 31849, 1155030),
                'operating_profit': split_acquisition(364424, -881, 430694),
                'scope': 'Subtract disclosed post-close ACV only. Parent integration costs remain. No annualization.'}
    if ticker == 'AXP':
        return {'period': '2026-09-30', 'unit': 'USD millions', 'locator': 'Capital management, Table 16',
                'cet1': 29338, 'rwa': 270071, 'target_range_pct': [10, 11],
                'static_capital_headroom_by_target_pct': {
                    str(p): round(capital_bridge(29338, 270071, p/100, 0, 0, 0)['headroom'], 3)
                    for p in (10, 10.5, 11)},
                'scope': 'Static capital sensitivities before liquidity, future earnings, capital changes and supervisory constraints.'}
    if ticker == 'FNV':
        terms = {'payability': .90, 'first_share': .95, 'step_down': 95000000,
                 'later_share': .633, 'payment': .15}
        return {'conditional_on_close': True, 'upfront_usd': 2750000000, 'effective': '2027-01-01',
                'first_expected_delivery': '2027 Q2', 'reference_price': '30-day average spot per ounce',
                'kennecott_terms': terms, 'delivery_oz_per_contained_oz_before_step': stream(1, 0, 1, 1, terms)['delivered'],
                'delivery_oz_per_contained_oz_after_step': stream(1, 95000000, 1, 1, terms)['delivered']}
    return {
        'AMZN': {'ttm_2026_09_30_usd_m': {'ocf': 168300, 'gross_ppe': 215192, 'proceeds_incentives': 4535,
                  'cash_after_net_capex': 168300 - 215192 + 4535}, 'scope': 'Reconcile leases and compensation separately.'},
        'SPGI': {'9m2026_usd_m': {'continuing_income': 4150, 'outside_continuing_interest': 323,
                  'continuing_parent': 4150 - 323, 'excluded_discontinued_income': 25}},
        'ICE': {'2026_09_30_usd_m': {'cash_equivalents_before_operating_reserve': 936,
                 'exclude_short_term_restricted': 4226, 'exclude_margin_and_guaranty': 113274}},
        'COST': {'12_weeks_2026_11_22_usd_m': {'net_sales': 74355, 'membership_fees': 1412, 'ocf': 5426,
                 'capex': 2180, 'sbc': 490, 'cash_after_capex_and_sbc': 5426 - 2180 - 490}},
        'ASML': {'quarter_2026_09_27_eur_m': {'systems': 8373.2, 'service_options': 3288.8,
                 'sales': 11662, 'net_income': 4960.4}, 'quarter_diluted_shares_m': 383.5,
                 'scope': 'US GAAP Exhibit 99.3. Verify the separate US listing and annual source.'},
        'BRK.B': {'quarter_2026_09_30_average_b_equivalents': 2139557257,
                  'nine_month_average_b_equivalents': 2150404500,
                  'scope': 'Use the consolidated reported Class B equivalent line. Never sum A and B equivalents.'},
        '8697.T': {'six_month_average_shares_2026_09_30': 1022517021,
                   'scope': 'JPX page 3. Basic average only. No diluted number in the earnings table.'},
        'PSK.TO': {'quarter_average_basic_and_diluted_m': 232.4, 'nine_month_average_basic_and_diluted_m': 232.5,
                   'scope': 'Q3 2026 MD&A PDF page 3. Keep annual and interim denominators distinct.'},
        'DRR.AX': {'fy2026_diluted_shares': 530194201, 'basic': 529171843, 'performance_rights': 1022358,
                   'scope': 'Annual report PDF page 46. Reconcile performance rights before further dilution.'},
        'FRMO': {'fy2026_diluted_shares': 44027000, 'basis': 'Annual report PDF page 19, thousands.'}
    }.get(ticker, {})


def proposals(root=ROOT):
    research = read(root / BRIEFS)
    roster = read(root / '_system/reference/core_compounders.json')['tickers']
    if set(roster) != set(research['companies']):
        raise ValueError('Update issuer research questions for the current owner roster')
    cash = report(read(root / VINTAGES))
    result = []
    for t in roster:
        b = research['companies'][t]
        model_path = f'{t}/research/valuation.json'
        model = read(root / model_path)
        sources = [BRIEFS.as_posix(), *b['sources']]
        payload = {k: v for k, v in b.items() if k != 'sources'}
        payload['evidence_checks'] = issuer_checks(t, model)
        if model:
            sources.append(model_path)
            payload['source_model_hash'] = semantic_json_sha256(model)
        if model.get('economic_analysis'):
            payload['historical_realization'] = realization(model)
        if model.get('component_valuation_results'):
            checks = component_checks(model, stress=True)
            if any(x['status'] != 'valid' for x in checks):
                raise ValueError(t + ' needs a valid component replay')
            payload['component_review'] = [{'component': c['component'], **c['cases']['base'],
                'largest_isolated_change': max((s for s in c['sensitivities'] if s['status'] == 'valid'),
                                              key=lambda s: abs(s['delta_per_share']), default=None)}
                for c in checks]
        legacy = build(model, (read(root / '_system/reference/market-data/valuation_quotes' / (t+'.json')).get('quote') or {}).get('currency'))
        if legacy:
            payload['timing_review'] = timing_review(legacy)
        if t in cash['next_annual_observation']:
            sources.append(VINTAGES)
            payload['cash_comparison'] = cash['paired_by_issuer'][t]
            payload['next_cash_test'] = cash['next_annual_observation'][t]
        row = {'agent': 'Codex', 'ticker': t, 'kind': 'valuation_assumption', 'summary': b['question'],
               'payload': payload, 'provenance': {'source_paths': sources, 'as_of': research['as_of']}}
        errors = validate_proposal(row, root=root)
        if errors:
            raise ValueError((t, errors))
        result.append(row)
    return result


def submission_plan(batch, inbox):
    """Do not resubmit a pending idea solely because its model binding changed.

    A different hash still needs reconciliation. Never mark the previous
    proposal current, edit its binding or transfer an approval.
    """
    def idea(row):
        payload = {k: v for k, v in row['payload'].items() if k != 'source_model_hash'}
        return json.dumps({
            'agent': row['agent'], 'ticker': row['ticker'], 'kind': row['kind'],
            'summary': row['summary'], 'provenance': row['provenance'], 'payload': payload,
        }, sort_keys=True, allow_nan=False)

    ids = {r['proposal_id'] for r in inbox}
    pending = {idea(r) for r in inbox if r.get('kind') == 'valuation_assumption'
               and r.get('status') == 'pending_human_review'}
    new, changed, duplicates = [], [], []
    for row in batch:
        identity = normalize_proposal(row)['proposal_id']
        key = idea(row)
        if identity in ids:
            duplicates.append(row['ticker'])
        elif key in pending:
            changed.append(row['ticker'])
        else:
            new.append(row)
            ids.add(identity)
            pending.add(key)
    return new, changed, duplicates


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--submit', action='store_true', help='Append pending proposals locally after validating the entire batch')
    args = parser.parse_args()
    batch = proposals()
    print('Validated', len(batch))
    new, changed, duplicates = submission_plan(batch, list_proposals())
    print('Existing IDs', len(duplicates), 'New', len(new))
    if changed:
        print('Held for model hash reconciliation:', ', '.join(changed))
    if args.submit:
        print('New pending proposals', sum(not submit(p).get('duplicate') for p in new))
