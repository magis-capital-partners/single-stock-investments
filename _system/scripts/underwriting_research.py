"""Read-only investigation and challenge tools, separate from signed model diagnostics."""
from __future__ import annotations

import copy
import json
from pathlib import Path

from calculation_proof import evaluate_calculation_proof

BRIEFS = Path('_system/config/compounder_research.json')
CASES = ('low', 'base', 'high')


def predecessor_claim(ticker, as_of, facts, valuation):
    """The same NYSE symbol was reused for a different legal and economic claim."""
    if ticker != 'PBT' or str(as_of) < '2026-12-01':
        return None
    report = facts.get('latest_report') or {}
    if (str(report.get('source_url', '')).startswith('https://www.sec.gov/Archives/edgar/data/2142855/')
            and str(report.get('period') or '') >= '2026-12-01'
            and (facts.get('report_discovery') or {}).get('source_url') == 'https://data.sec.gov/submissions/CIK0002142855.json'
            and valuation.get('underwriting') and str(valuation.get('financial_period') or '') >= '2026-12-01'):
        return None
    return {'effective': '2026-12-01', 'predecessor_cik': '319654', 'successor_cik': '2142855',
            'security': 'PBT Land and Minerals Class A', 'legacy_units': 46608796,
            'rights_shares': 2534188, 'commitment_shares': 1739316,
            'class_a': 50882300, 'class_b': 31989511, 'common_total': 82871811,
            'required': 'Separate Class A and outside OpCo rights. Rebuild taxes, financing and asset cash flows.',
            'source_url': 'https://www.sec.gov/Archives/edgar/data/2142855/000121390026125234/ea0313797-8k12b_pbtland.htm'}


def brief(root, ticker):
    path = root / BRIEFS
    if path.is_file():
        return json.loads(path.read_text(encoding='utf-8'))['companies'].get(ticker)


def component_checks(model, *, stress=False):
    """Trace each scenario separately. An unconnected fact may be legitimate context."""
    result = []
    for c in (model.get('component_valuation_results') or {}).get('additive_components') or []:
        proof = c.get('calculation_proof') or {}
        if not proof:
            result.append({'component': c['id'], 'status': 'no_proof'})
            continue
        test = evaluate_calculation_proof(proof)
        row = {'component': c['id'], 'status': test['status']}
        result.append(row)
        if test['status'] != 'valid':
            continue
        graph = {node['id']: node['args'] for node in proof['calculations']}
        assumptions = {a['id'] for a in proof['assumptions']}
        row.update(cases={}, sensitivities=[])
        for case in CASES:
            output = proof['outputs'][case]
            seen, stack = set(), [output]
            while stack:
                node = stack.pop()
                if isinstance(node, str) and node not in seen:
                    seen.add(node)
                    stack.extend(graph.get(node, []))
            row['cases'][case] = {
                'output': output, 'direct_assumption': output in assumptions,
                'unconnected_inputs': [x['id'] for x in proof['inputs'] if x['id'] not in seen],
                'unconnected_assumptions': sorted(assumptions - seen)}
            if case != 'base' or not stress:
                continue
            for i, assumption in enumerate(proof['assumptions']):
                values = assumption.get('values') or {}
                if not values or assumption['id'] not in seen:
                    continue
                for bound in ('low', 'high'):
                    if values[bound] == values['base']:
                        continue
                    trial = copy.deepcopy(proof)
                    trial['assumptions'][i]['values']['base'] = values[bound]
                    new = evaluate_calculation_proof(trial)
                    delta = None
                    if new['status'] == 'valid':
                        delta = new['outputs']['base'] - test['outputs']['base']
                    row['sensitivities'].append({'id': assumption['id'], 'bound': bound,
                                                 'status': new['status'], 'delta_per_share': delta})
    return result


def realization(model):
    """Separate cash after sale from the perpetuity embedded in the sale price.

    The compiler has already discounted the optional post-projection growth years
    in mature_pv. Discount only through the explicit projection here.
    """
    from underwriting_economics import PREFIX, traces
    a = model['economic_analysis']
    holding = a['holding_horizon_years']
    projection = a.get('projection_horizon_years') or holding
    lookup = traces(model)
    rows = []
    for c in model['component_valuation_results']['additive_components']:
        cid = c['id']
        spec = a['terminal_specs'][cid]
        if spec['type'] != 'reinvestment_fade':
            continue
        sale = (a.get('holding_realization_refs') or {}).get(cid) or PREFIX + 'exit_ps'
        rate_ref = c['calculation_proof']['calculations'][-1]['args'][-1]
        cases = {}
        for case in CASES:
            values = lookup[cid][case]
            total, shares = values['compiled_value'], values[spec['share_count_ref']]
            if total <= 0 or shares <= 0:
                cases[case] = None
                continue
            discount = 1 + values[rate_ref]
            after = values[sale] / discount**holding
            mature = values[PREFIX + 'mature_pv'] / shares / discount**projection
            cases[case] = {'after_holding_pct': round(100 * after / total, 4),
                           'mature_pct': round(100 * mature / total, 4),
                           'intervening_pct': round(100 * (after - mature) / total, 4)}
        rows.append({'component': cid, 'holding': holding, 'projection': projection,
                     'maturity': projection + len(spec['growth_refs']), 'cases': cases})
    return rows


def display_diagnostics(model, signed):
    # Preserve the original reviewer hash including its legacy diagnostic labels.
    rows = realization(model)
    obsolete = {r['component'] + ':no_explicit_runway' for r in rows if r['maturity'] > r['holding']}
    flags = []
    for flag in signed.get('flags', []):
        if flag['id'] in obsolete:
            continue
        if flag['id'].endswith(':terminal_dependence'):
            flag = {**flag, 'detail': 'Over 75% of component value arrives after the holding period.'}
        flags.append(flag)
    return {**signed, 'flags': flags, 'realization': rows}
