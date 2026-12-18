"""Reuse only verified approved economic assumptions; never import old price targets."""
from __future__ import annotations

from underwriting_contract import digest


def change_context(previous_packet, previous_contract, packet):
    previous = {o['id']: o for o in previous_packet.get('observations') or []}
    current = {o['id']: o for o in packet.get('observations') or []}
    # Some issuer adapters retain a stable observation ID on correction.
    # Include revised values, periods and locators even when that ID survives.
    revised = {key for key in previous.keys() & current.keys()
               if any(previous[key].get(k) != current[key].get(k)
                      for k in ('value', 'unit', 'field', 'start', 'period', 'filed', 'source_url', 'locator'))}
    changed = (set(previous)-set(current)) | revised
    added = set(current)-set(previous)
    previous_docs = {d['id']: d['content_hash'] for d in previous_packet.get('documents') or []}
    current_docs = {d['id']: d['content_hash'] for d in packet.get('documents') or []}
    changed |= {key for key, value in previous_docs.items() if current_docs.get(key) != value}
    old_report = previous_packet.get('latest_report') or {}
    new_report = packet.get('latest_report') or {}
    new_report_arrived = (new_report.get('period') or '', new_report.get('filed') or '') > (old_report.get('period') or '', old_report.get('filed') or '')
    affected = [a['id'] for a in previous_contract['assumptions'] if new_report_arrived or set(a['evidence_ids']) & changed]
    return {'previous_contract': previous_contract, 'previous_contract_hash': digest(previous_contract),
            'changed_or_removed_evidence_ids': sorted(changed), 'new_evidence_ids': sorted(added),
            'changed_fields': sorted({current[key].get('field') or '' for key in added | revised}
                                     | {previous[key].get('field') or '' for key in changed & previous.keys()}),
            'assumptions_requiring_reconsideration': affected,
            'mode': 'reconsider_framework_and_all_assumptions' if new_report_arrived else 'review_changed_evidence_and_expiring_judgments',
            'instruction': 'Only this previously independently approved contract may be reused. Rebind facts to the current packet. '
                           'Explain every retained or changed assumption; the independent challenger reviews the full resulting contract.'}


def approved_baseline(root, ticker, vault, packet):
    from underwriting_pipeline import read, validate_saved
    try:
        receipt = validate_saved(root, ticker, vault)
        if not receipt:
            return None
        previous_packet = read(vault/'valuation-underwriting/packets'/(receipt['packet_hash']+'.json'))
        previous_contract = read(root/ticker/'research/underwriting_contract.json')
        context = change_context(previous_packet, previous_contract, packet)
        previous_model = read(root/ticker/'research/valuation.json')
        if previous_model.get('economic_analysis'):
            from underwriting_economics import grade_commitments
            context['operating_forecast_feedback'] = grade_commitments(previous_model, packet['observations'], packet['as_of'])
        return context
    except (ValueError, OSError, KeyError, TypeError):
        return None  # An unverified legacy valuation is never an assumption baseline.
