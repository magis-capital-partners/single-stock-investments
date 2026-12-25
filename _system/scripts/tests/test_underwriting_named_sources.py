"""A source named by number is collected, from official records only."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from underwriting_evidence import document_record, evidence_readiness, requested_keywords
from underwriting_foreign_financials import bounded_sources
from underwriting_named_sources import NOTE_SOURCES, is_unsigned_indenture, named_source_labels
from underwriting_primary_references import collect_requested_documents, linked_references

BASE = 'https://www.sec.gov/Archives/edgar/data/123/'
REPORT = BASE+'000000012326000009/annual.htm'
TEXT = 'Cash, debt and capital. '+'Complete operative payment and default terms. '*30
SUBMISSIONS = {'cik': '123', 'filings': {'recent': {
    'form': ['8-K', '10-Q', '10-Q', '8-K', '10-Q'],
    'filingDate': ['2026-10-20', '2026-07-23', '2026-04-23', '2026-07-21', '2027-01-05'],
    'accessionNumber': ['0000000123-26-000054', '0000000123-26-000044', '0000000123-26-000032',
                        '0000000123-26-000040', '0000000123-27-000001'],
    'primaryDocument': ['results.htm', 'q2.htm', 'q1.htm', 'older.htm', 'future.htm'],
    'items': ['2.02,9.01', '', '', '2.02,9.01', ''],
    'reportDate': ['2026-10-20', '2026-06-30', '2026-03-31', '2026-07-21', '2026-12-31']}}}


@bounded_sources
def collect(keywords, pages=None, report='', submissions=SUBMISSIONS):
    calls = []

    def fetch(url):
        calls.append(url)
        page = (pages or {}).get(url, '<p>'+TEXT+'</p>')
        if isinstance(page, Exception):
            raise page
        return page.encode()
    sources = [{'source_url': REPORT, 'raw': report.encode(), 'filed': '2026-02-12'}]
    documents, errors = collect_requested_documents(submissions, '123', '2026-12-25', sources, keywords, fetch)
    return documents, errors, calls


def test_an_exhibit_named_earlier_survives_a_full_list_of_newer_search_terms():
    current = {'code': 'put_terms', 'detail': 'Note 13 lacks terms. Search terms: '
               + ', '.join(f"'settlement term {i}'" for i in range(20))}
    history = [{'code': 'a', 'detail': 'Freeze the Put Option Agreement identified in annual Exhibit 10.15.'},
               {'code': 'b', 'detail': 'Retrieve exhibits 10.29 and 10.30.'}, current]
    terms = requested_keywords([current], history=history)
    assert terms[-3:] == ['exhibit 10.29', 'exhibit 10.30', 'exhibit 10.15']
    assert len(terms) == 21 and not any(term.startswith('exhibit') for term in terms[:18])

    row = ('<table><tr><td>10.15</td><td><a href="/Archives/edgar/data/123/000000012322000001/put.htm">'
           'Put Option Agreement, dated July 26, 2022</a></td></tr></table>')
    documents, errors, _ = collect(terms, report=row)
    assert [d['source_url'] for d in documents] == [BASE+'000000012322000001/put.htm'] and not errors


def test_labels_are_bounded_and_the_current_request_comes_first():
    labels = named_source_labels(
        [{'detail': 'Retrieve accession 0000000123-26-000032 and Rule 1-02(w) of Regulation S-X.'}],
        [{'detail': ' '.join(f'Exhibit 10.{i}' for i in range(30))
          + ' '.join(f' 0000000123-25-{i:06d}' for i in range(9)) + ' 210.3-05 210.3-09 210.4-08'}])
    assert [label for label in labels if label.startswith('accession')][0] == 'accession 0000000123-26-000032'
    assert [sum(label.startswith(kind) for label in labels) for kind in ('exhibit', 'accession', 'regulation')] == [12, 4, 2]
    assert 'regulation 210.1-02' in labels
    # An amount, a web address or another commission's rule is not a named source.
    assert named_source_labels([{'detail': 'It paid $210.1-02, see https://x.test/0000000123-26-000032 and Rule 1-02.'}]) == []


def test_named_earlier_reports_come_from_the_issuers_own_list_and_never_replace_current_ones():
    documents, errors, calls = collect(['accession 0000000123-26-000032', 'accession 0000000123-26-000044'])
    assert calls == [BASE+'000000012326000032/q1.htm', BASE+'000000012326000044/q2.htm'] and not errors
    assert [(d['reporting_form'], d['reporting_period']) for d in documents] == [
        ('10-Q', '2026-03-31'), ('10-Q', '2026-06-30')]
    assert all('form' not in d and 'period' not in d for d in documents)
    assert all(d['coverage'] == 'complete_requested_primary_document' for d in documents)


@pytest.mark.parametrize('accession', ['0000000999-26-000001', '0000000123-27-000001'])
def test_an_unlisted_or_future_report_is_noted_without_a_download_or_a_block(accession):
    documents, errors, calls = collect(['accession '+accession])
    assert documents == calls == [] and [e['source'] for e in errors] == ['named_filing_not_listed']
    packet = {'ticker': 'X', 'as_of': '2026-12-25', 'financial_period': '2026-09-30', 'collection_errors': errors}
    assert 'requested_primary_document_unavailable' not in {g['code'] for g in evidence_readiness(packet)['gaps']}


def test_a_failed_download_of_a_listed_report_still_blocks():
    url = BASE+'000000012326000032/q1.htm'
    documents, errors, _ = collect(['accession 0000000123-26-000032'], {url: OSError('unavailable')})
    assert not documents and [(e['source'], e['source_url']) for e in errors] == [('requested_primary_reference', url)]


def test_only_the_latest_results_filing_supplies_its_own_exhibit():
    cover, exhibit = BASE+'000000012326000054/results.htm', BASE+'000000012326000054/release.htm'
    page = ('<table><tr><td>99.1</td><td><a href="https://attacker.test/x.htm">Press release</a>'
            '<a href="/Archives/edgar/data/123/000000012325000001/old.htm">Old</a>'
            '<a href="release.htm">Press release</a></td></tr></table>')
    keywords = named_source_labels([{'detail': 'Retrieve the 2025 primary earnings operating-metric tables.'}])
    documents, errors, calls = collect(keywords, {cover: page})
    assert calls == [cover, exhibit] and not errors
    assert documents[0]['source_url'] == exhibit and documents[0]['document_kind'] == 'requested_earnings_release'


def test_a_results_filing_without_a_linked_release_is_noted_rather_than_blocking_forever():
    documents, errors, calls = collect(['latest earnings release'])
    assert not documents and len(calls) == 1
    assert [e['source'] for e in errors] == ['named_source_unreadable']


def test_notes_never_share_a_source_name_with_a_blocking_error():
    packet = {'ticker': 'X', 'as_of': '2026-12-25', 'financial_period': '2026-09-30'}
    baseline = evidence_readiness(packet)['gaps']
    noted = {**packet, 'collection_errors': [{'source': name, 'source_url': '', 'error': 'x'} for name in NOTE_SOURCES]}
    assert evidence_readiness(noted)['gaps'] == baseline


def ecfr(rows, heading='§ 210.1-02 Definitions.'):
    root = 'https://www.ecfr.gov/api/versioner/v1/'
    return {root+'versions/title-17.json?part=210&section=210.1-02': json.dumps({'content_versions': [
                {'identifier': '210.1-02', 'type': 'section', 'date': day, 'removed': gone} for day, gone in rows]}),
            root+'full/2024-07-01/title-17.xml?part=210&section=210.1-02':
                '<?xml version="1.0" encoding="UTF-8"?><DIV8><HEAD>'+heading+'</HEAD><P>'
                '(w) <I>Significant subsidiary.</I> '+'The investment, asset and income tests apply. '*10+'</P></DIV8>'}


def test_a_named_rule_is_the_official_version_in_force_with_its_amendment_dates():
    documents, errors, calls = collect(['regulation 210.1-02'],
                                       ecfr([('2021-02-10', False), ('2024-07-01', False), ('2027-01-01', False)]))
    assert not errors and len(calls) == 2
    rule = documents[0]
    assert rule['version_effective'] == '2024-07-01' and rule['amendment_dates'] == ['2021-02-10', '2024-07-01']
    assert rule['contexts'][0].startswith('§ 210.1-02 Definitions. (w) Significant subsidiary.')
    assert rule['document_kind'] == 'official_regulation' and 'form' not in rule


@pytest.mark.parametrize('pages', [ecfr([('2024-07-01', True)]), ecfr([]),
                                   ecfr([('2024-07-01', False)], '§ 210.1-03 Another rule.')])
def test_a_removed_missing_or_mismatched_rule_is_never_supplied(pages):
    documents, errors, _ = collect(['regulation 210.1-02'], pages)
    assert not documents and [e['source'] for e in errors] == ['official_regulation_unavailable']


def index(*rows):
    return '<table>'+''.join(f'<tr><td>{number}</td><td><a href="{name}.htm">{label}</a></td></tr>'
                             for number, name, label in rows)+'</table>'


FORMS = [('4.1', 'senior', 'Form of Senior Indenture'), ('4.2', 'sub', 'Form of Subordinated Indenture')]
SIGNED = ('4.4', 'signed', 'Indenture, dated as of November 7, 2019, among the Company and the trustee')


def test_unsigned_templates_are_left_out_and_reported_when_the_signed_indenture_is_cited():
    documents, errors, _ = collect(['indenture', 'covenant'], report=index(*FORMS, SIGNED))
    assert [d['source_url'].rsplit('/', 1)[1] for d in documents] == ['signed.htm']
    assert [(e['source'], e['source_url'].rsplit('/', 1)[1]) for e in errors] == [
        ('unsigned_template_not_collected', 'senior.htm'), ('unsigned_template_not_collected', 'sub.htm')]


@pytest.mark.parametrize('keywords,rows,expected', [
    (['indenture', 'exhibit 4.1'], [*FORMS, SIGNED], {'senior.htm', 'signed.htm'}),
    (['indenture'], FORMS, {'senior.htm', 'sub.htm'})])
def test_a_requested_template_or_the_only_available_text_is_kept(keywords, rows, expected):
    found = linked_references(index(*rows).encode(), REPORT, '123', keywords)
    assert {row['source_url'].rsplit('/', 1)[1] for row in found} == expected


@pytest.mark.parametrize('label,expected', [
    ('4.1 Form of Senior Indenture S-3', True), ('Form of Indenture', True),
    ('4.4 Indenture, dated as of November 7, 2019', False),
    ('4.5 Form of 4.000% Senior Note due 2029 (included in the Indenture)', False)])
def test_only_an_indenture_template_is_unsigned(label, expected):
    assert is_unsigned_indenture(label) is expected


def test_a_section_named_by_title_is_kept_whole_despite_its_own_misnumbering():
    clause = '1.1 Other Interpretive Provisions . '+'Any law means that law as amended from time to time. '*60
    raw = ('<div>1.2 Other Interpretive Provisions 20</div><div>1.3 Accounting Terms 21</div>'
           '<p>Cash, debt, credit and capital disclosures.</p>'+'<p>Unrelated source material.</p>'*14000
           + f'<div>{clause}</div><div>1.2 Accounting Terms . Other text.</div>'
           + '<p>More unrelated material.</p>'*4000).encode()
    terms = requested_keywords([{'code': 'x', 'detail':
        "Retrieve Other Interpretive Provisions from the agreement; search 'as amended'."}])
    assert terms[0] == 'other interpretive provisions'
    contexts = document_record('https://issuer.test/credit', raw, terms)['contexts']
    assert any(clause.strip() in context for context in contexts)
