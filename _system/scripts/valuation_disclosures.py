"""Accession-specific financial exhibits and later non-results events.

Only handle the exact sequence of SEC submissions inspected for each issuer.
A new filing, amendment, changed file or missing statement goes to the normal
discovery path. No decision about annual accounts, shares or capital is made.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import date
from pathlib import Path

from underwriting_foreign_financials import source_budget


def matching_sequence(submissions, cik, as_of):
    issuer = str(int(cik))
    rule = json.loads(Path(__file__).with_suffix('.json').read_text(encoding='utf-8')).get(issuer)
    if not rule or str(int(submissions.get('cik') or 0)) != issuer:
        return None
    recent = submissions['filings']['recent']
    actual = {}
    for i, form in enumerate(recent['form']):
        if form not in ('6-K', '6-K/A', '20-F', '20-F/A', '40-F', '40-F/A'):
            continue
        filed = date.fromisoformat(recent['filingDate'][i]).isoformat()
        if rule['from'] <= filed <= as_of:
            accession = recent['accessionNumber'][i]
            if form != '6-K' or accession in actual:
                return None
            actual[accession] = (filed, recent['primaryDocument'][i])
    expected = {k: (v['filed'], v['cover']) for k, v in rule['filings'].items()}
    if expected != actual or rule['period'] > rule['from']:
        return None
    return rule


_TRAILING_SCRIPT = re.compile(
    rb'<script type="text/javascript"  src="(/[a-zA-Z0-9][a-zA-Z0-9/]{0,511})"></script>'
    rb'(?=</body>\s*</html>\s*</text>\s*</document>\s*\Z)', re.I)


def reviewed_exhibit(fresh, original, expected_hash):
    """Reconcile a changed SEC delivery URL against a byte-pinned original.

    The original is mandatory on a mismatch. Never parse or hash a stripped
    document as primary evidence. The entire original must match its pin.
    """
    if (max(len(fresh), len(original)) > 20_000_000
            or hashlib.sha256(original).hexdigest() != expected_hash):
        raise ValueError('Unverified original financial exhibit')
    if original == fresh:
        return original
    a, b = _TRAILING_SCRIPT.search(original), _TRAILING_SCRIPT.search(fresh)
    if (not a or not b or original[:a.start(1)] != fresh[:b.start(1)]
            or original[a.end(1):] != fresh[b.end(1):]):
        raise ValueError('Recheck changed financial exhibit')
    return original


def collect_sequence(submissions, cik, as_of, fetch, *, budget=None, reviewed_files=None):
    from underwriting_evidence import document_record, primary_text, text_of
    from valuation_earnings import foreign_reporting_period
    rule = matching_sequence(submissions, cik, as_of)
    if not rule:
        return None
    budget = budget or source_budget()
    documents = []
    report = None
    for item in rule['exhibits']:
        accession, name, role = item['accession'], item['name'], item['role']
        if not re.fullmatch(r'\d{10}-\d{2}-\d{6}', accession) or not re.fullmatch(r'[\w.-]+\.htm', name):
            raise ValueError('Unsafe exhibit reference')
        url = f'https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace("-", "")}/{name}'
        raw = budget.fetch(url, 1, fetch)
        if len(raw) > 20_000_000:
            raise ValueError('Recheck changed financial exhibit ' + accession)
        if hashlib.sha256(raw).hexdigest() != item['sha256']:
            if not reviewed_files or url not in reviewed_files:
                raise ValueError('Recheck changed financial exhibit ' + accession)
            raw = reviewed_exhibit(raw, reviewed_files[url], item['sha256'])
        filing = rule['filings'][accession]
        if role in ('repurchase', 'issuer_bid', 'asset_update', 'broker_change', 'new_stream'):
            from underwriting_contract import digest
            from underwriting_foreign_financials import context_limit_for
            body = text_of(primary_text(raw))
            if not 500 <= len(body) <= context_limit_for(url):
                raise ValueError('Disclosure outside the complete evidence bound')
            doc = {'id': 'doc_' + digest(url)[:16], 'source_url': url, 'content_hash': item['sha256'],
                   'contexts': [body], 'coverage': 'complete_event_disclosure'}
        else:
            doc = document_record(url, raw, (), prefer_complete=True)
            if doc.get('coverage') != 'complete_requested_primary_document':
                raise ValueError('Complete interim evidence required')
        doc.update(form='6-K', filed=filing['filed'], as_of=as_of, accession=accession,
                   document_kind='verified_foreign_exhibit', disclosure_role=role, issuer_cik=str(int(cik)))
        if role == 'statements':
            if rule['ticker'] == 'ASML':
                # This exhibit renders tables as text. Pin both header rows
                # and the actual results row in addition to the byte digest.
                text = text_of(primary_text(raw))
                if not all(token in text for token in ('Consolidated Statements of Operations',
                        'Sep 28, Sep 27, Sep 28, Sep 27,', '2025 2026 2025 2026 Net system sales',
                        'Total net sales 7,516.0 11,662.0 22,949.2 29,755.4')):
                    raise ValueError('ASML statement columns changed')
                period = '2026-09-27'
            else:
                period = foreign_reporting_period(raw, filing['filed'])
            if period != rule['period'] or filing['role'] != 'financial_results':
                raise ValueError('Current statement period changed')
            doc['period'] = period
            report = {k: doc[k] for k in ('period', 'filed', 'accession', 'form', 'source_url')}
        elif role == 'operating_update':
            doc['operating_period'] = rule['period']
        documents.append(doc)
    return {'report': report, 'documents': documents, 'filings': rule['filings'],
            'status': 'verified_interim' if report else 'operating_update_only'}


def apply_sequence(result, sequence):
    if not sequence:
        return
    report = sequence['report']
    result['disclosure_classification'] = {k: sequence[k] for k in ('status', 'filings')}
    current = result['latest_disclosure']
    current['source_role'] = sequence['filings'][current['accession']]['role']
    keep = [d for d in result.get('primary_documents', []) if d.get('form') in ('20-F', '40-F')]
    result['primary_documents'] = keep + sequence['documents']
    if report:
        result['latest_report'] = max((report, result.get('latest_report') or report),
                                      key=lambda d: (d['period'], d['filed']))
        result['report_discovery']['status'] = 'verified'
        result['errors'] = [e for e in result.get('errors', []) if e.get('collector') != 'sec_foreign_disclosure']
