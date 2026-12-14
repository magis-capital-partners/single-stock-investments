"""Reconcile the closing statement only for Copart's first consolidated ACV quarter."""
from underwriting_contract import require

PARENT = 'https://www.sec.gov/Archives/edgar/data/900075/000119312526492197/cprt-20261031.htm'
CLOSING = 'https://www.sec.gov/Archives/edgar/data/1637873/000119312526425225/d139534d8k.htm'
SUBMISSION = 'https://data.sec.gov/submissions/CIK0001637873.json'


def closing_quarter(packet):
    return (packet.get('ticker') == 'CPRT' and packet.get('currency') == 'USD'
            and (packet.get('latest_report') or {}).get('source_url') == PARENT
            and packet['latest_report'].get('period') == '2026-10-31')


def verified_document(packet, url, raw_hash, text_hash, coverage):
    from hashlib import sha256
    docs = [d for d in packet['documents'] if d.get('source_url') == url]
    require(len(docs) == 1 and docs[0].get('coverage') == coverage and docs[0].get('content_hash') == raw_hash,
            'Refresh the original ACV transaction disclosure')
    contexts = docs[0].get('contexts') or []
    require(len(contexts) == 1 and sha256(contexts[0].encode()).hexdigest() == text_hash,
            'Recheck the complete ACV transaction text')
    return docs[0]


def current_target(packet, client, profile, parent_cik, listing):
    """Derive the internal ACVA evidence label from new primary identity checks."""
    from underwriting_related_evidence import acquisition_binding, name_tokens
    require(closing_quarter(packet) and str(parent_cik) == '900075' and profile
            and profile.get('id') == 'CPRT-owner-20261111-v3' and profile.get('target_cik') == '1637873'
            and packet['as_of'] >= '2026-12-09', 'Current acquisition identity requires its original owner scope')
    doc = verified_document(packet, PARENT, '9ff838f1b7874fe878bedd67bdf08733396f5d46fa9ffcf24eba5f8a4b8bbd08',
                            'c82ff7d2a929a84386ff1835d954ac1afcec35a1d3aa58d7c55bdd791d57f97e',
                            'complete_quarterly_filing')
    submission = client.get_json(SUBMISSION, timeout=30)
    require(str(submission.get('cik')).lstrip('0') == '1637873' and submission.get('tickers') == []
            and name_tokens(submission.get('name') or '') == name_tokens('ACV Auctions Inc.')
            and not any(str(i.get('cik_str')).lstrip('0') == '1637873' or i.get('ticker') == 'ACVA'
                        for i in listing.values()), 'Reconcile current ACV issuer identity')
    binding = acquisition_binding(packet, submission['name'])
    require(binding and binding['document_id'] == doc['id'] and doc['period'] == '2026-10-31'
            and doc['form'] == '10-Q' and 'On October 16, 2026, the Company acquired ACV Auctions Inc.' in doc['contexts'][0],
            'Closing quarter does not verify the ACV acquisition')
    return {'ticker': 'ACVA', 'cik_str': '1637873', 'title': submission['name'], '_current_submissions': submission,
            'identity_discovery': {'method': 'current_consolidation_and_executed_merger',
                'parent_source': PARENT, 'source_url': SUBMISSION, 'completion_source': CLOSING,
                'current_sec_tickers': [], 'internal_label_is_not_current_listing': True}}


def reconciliation(packet, target):
    """Attach historical funding only after both filings reconcile. Never add it to future uses."""
    from underwriting_related_evidence import completed_transaction_cash_observations
    require(closing_quarter(packet) and target.get('ticker') == 'ACVA' and str(target.get('cik')) == '1637873'
            and target.get('status') == 'ready' and target.get('as_of') == packet['as_of']
            and (target.get('facts_provenance') or {}).get('method') == 'filing_inline'
            and target['facts_provenance'].get('companyfacts_used') is False,
            'Fresh filing-native ACV package required')
    close = verified_document(target, CLOSING, '3446eab5c8e8b54626d3395d7608dbc100e6acd9ae536b6fa8995103c4bc2149',
                              'cc84167f662ec80d63a14af7c999b1e330227514a451a76655c091914fca2a04',
                              'complete_requested_primary_document')
    historical = completed_transaction_cash_observations(packet, target, reported_period=True)
    require(len(historical) == 1 and historical[0]['source_url'] == close['source_url']
            and historical[0]['transaction_completion_date'] == '2026-10-16'
            and historical[0]['period'] == '2026-10-19', 'Reconcile reported merger consideration')
    net = [o for o in packet['observations'] if o.get('field') == 'PaymentsToAcquireBusinessesNetOfCashAcquired'
           and o.get('start') == '2026-08-01' and o['period'] == '2026-10-31'
           and o['source_kind'] == 'primary' and o['unit'] == 'USD'
           and o['source_url'] == 'https://data.sec.gov/api/xbrl/companyfacts/CIK0000900075.json'
           and '0001193125-26-492197' in o['locator']]
    require(len(net) == 1 and net[0]['value'] == 1717412000, 'Reconcile cash paid net of acquired cash')
    gross = 1788009000 + 13013000
    require(abs(historical[0]['value'] - gross) <= 1000, 'Cash components disagree beyond independent rounding')
    return {'source': PARENT, 'currency': 'USD', 'reported_payment': historical[0],
            'gross_cash_from_rounded_components': gross, 'replacement_awards': 48661000,
            'purchase_consideration': gross + 48661000, 'net_acquisition_outflow': net[0]['value'],
            'net_outflow_reference': net[0]['id'],
            'treatment': 'Included in the October financials. Do not deduct again. Verify surviving credit obligations separately.'}
