"""Literal author search lists must reach bounded primary collection."""
import copy
import sys
from pathlib import Path
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from underwriting_evidence import requested_keywords, document_record, text_of

REQUIRED = {'revolving credit facility', 'total commitment', 'termination date',
            'expiration', 'compliance', 'each advance', 'material adverse effect', 'event of default'}


def test_requested_senior_note_remedies_reach_primary_indentures_before_old_searches():
    from underwriting_primary_references import linked_references
    detail = ("Borrowing condition §4.3 is present but §§ 7.4, 7.6 and 8.1 are absent. "
              "Retrieve senior-note acceleration provisions from the exhibit index. "
              "Search terms: 'judgments', 'cross-default', 'event of default', 'acceleration'.")
    terms = requested_keywords([{'detail': detail}], history=[{'detail': 'Search: '
                               + ', '.join(f'prior term {n}' for n in range(22))}])
    assert {'section 4.3', 'section 7.4', 'section 7.6', 'section 8.1',
            'senior note', 'cross-default', 'event of default'} <= set(terms)
    assert len(terms) <= 18
    parent = 'https://www.sec.gov/Archives/edgar/data/123/000000012326000012/annual.htm'
    raw = (b'<a href="trust.htm">Indenture dated December 14, 2015 with the trustee</a>'
           b'<a href="other.htm">Form of annual award agreement</a>')
    assert [r['source_url'] for r in linked_references(raw, parent, '123', terms)] == [
        parent.replace('annual.htm', 'trust.htm')]


def test_note_labels_without_a_remedy_request_do_not_route_instruments():
    from underwriting_primary_references import request_kinds
    terms = requested_keywords([{'detail': 'Prior senior-note acceleration was reviewed. '
                                'Retrieve a fee schedule. Search: service revenue.'}])
    assert 'senior note' not in terms
    assert request_kinds(terms) == (False, False)


def test_default_article_keeps_qualifying_loan_definitions_and_their_exclusions():
    # Each definition is far from both the table of contents and the article.
    padding = '<p>Unrelated provisions for the other facilities.</p>' * 1200
    definitions = ('<p>“Covered Litigation” means the suits listed in Schedule A.</p>'
                   '<p>“Default” means an event awaiting notice or time.</p>'
                   '<p>“Indebtedness” of a Person means borrowed amounts excluding Covered Litigation.</p>'
                   '<p>“Material Subsidiary” means an entity meeting the size test.</p>'
                   '<p>“Required Lenders” means lenders holding the stated voting threshold.</p>'
                   '<p>“Unused” means a definition outside the clauses.</p>')
    article = ('<p>ARTICLE VII - EVENTS OF DEFAULT</p><p>A Default relating to Indebtedness '
               'of Material Subsidiaries allows the Required Lenders to act subject to the requirements below. '
               + 'A substantive provision follows. ' * 30 + '</p><p>ARTICLE VIII - GENERAL</p>')
    raw = ('<html><p>Cash, debt, credit and capital.</p>'+padding+definitions+padding+article+'</html>').encode()
    doc = document_record('https://issuer.test/loan', raw, ['event of default'])
    ctx = ' '.join(doc['contexts'])
    assert all(v in ctx for v in ('excluding Covered Litigation', 'suits listed in Schedule A',
                                  'awaiting notice or time', 'stated voting threshold', 'meeting the size test'))
    assert 'a definition outside the clauses' not in ctx
    assert sum(map(len, doc['contexts'])) <= 350000


@pytest.mark.parametrize('separator', [', ', '; '])
def test_unquoted_current_search_list_survives_generic_prose_and_clause_history(separator):
    current = {'code': 'missing_current_credit_capacity_expiry_access_terms', 'detail':
        'The expanded packet supplies prior principal facts, but remaining current terms determine access. '
        'Retrieve Note 10, Section 4.3 and Schedule 1 commitments. Search terms: '
        + separator.join(['revolving credit facility', 'total commitment', 'termination date',
                          'expiration', 'compliance', 'each advance', 'material adverse effect', 'event of default'])
        + '. Include any amendments identified by the primary report.'}
    history = [{'detail': "Search: '2015 Senior Notes', '2017 Senior Notes', 'maturity date'."}]
    before = copy.deepcopy([current, history])
    terms = requested_keywords([current], history=history)
    assert REQUIRED | {'note 10', 'section 4.3', 'schedule 1',
                       '2015 senior notes', '2017 senior notes'} <= set(terms)
    assert not any('include any' in term for term in terms)
    assert len(terms) <= 18 and len(terms) == len(set(terms))
    assert [current, history] == before


def test_unquoted_definition_and_advance_queries_retain_the_complete_primary_passages():
    definition = '<p>“Termination Date” means ' + 'the contractual date and its stated qualifications ' * 90 + '.</p>'
    advance = ('<div>4.3 Each Advance. ' + 'Every stated borrowing condition remains operative. ' * 90
               + 'Final required advance condition.</div>')
    raw = ('<html><p>Cash, debt, credit and capital disclosures.</p>'
           + '<p>Unrelated source material.</p>' * 1400 + definition
           + '<p>Unrelated intervening source material.</p>' * 1400 + advance
           + '<div>5.1 Representations and Warranties.</div></html>').encode()
    terms = requested_keywords([{'code': 'missing_current_credit_capacity_expiry_access_terms', 'detail':
        'The expanded primary packet needs remaining terms to establish contractual access. '
        'Search terms: termination date, each advance.'}])
    doc = document_record('https://issuer.test/executed-credit', raw, terms)
    assert any(text_of(definition) in context for context in doc['contexts'])
    assert any(text_of(advance) in context for context in doc['contexts'])


def test_explicit_schedule_identifiers_do_not_capture_years_or_percentages():
    terms = requested_keywords([{'detail':
        'Retrieve Schedule 1 and Schedule 5.7. A repayment schedule 2028 and a schedule 3.5% are not identifiers. '
        'Search terms: total commitment, termination date.'}])
    assert {'schedule 1', 'schedule 5.7'} <= set(terms)
    assert not {'schedule 2028', 'schedule 3.5'} & set(terms)


@pytest.mark.parametrize('block', ['p', 'div'])
def test_requested_schedule_retains_the_complete_operating_table_after_the_contents(block):
    schedule = (f'<{block}>SCHEDULE 1 COMMITMENT SCHEDULE</{block}><table>'
                + ''.join(f'<tr><td>Lender identifier {i}</td><td>Contractual amount entry {i}</td></tr>' for i in range(45))
                + '</table>')
    raw = ('<html><p>Credit cash debt capital termination date each advance total commitment.</p>'
           + f'<{block}>SCHEDULE 1 COMMITMENT SCHEDULE</{block}><{block}>SCHEDULE 2 PRICING SCHEDULE</{block}>'
           + '<p>Unrelated source material.</p>' * 1400 + schedule
           + f'<{block}>SCHEDULE 2 PRICING SCHEDULE</{block}><p>Following pricing disclosure.</p></html>').encode()
    terms = requested_keywords([{'detail': 'Retrieve Schedule 1. Search terms: termination date, each advance, total commitment.'}])
    doc = document_record('https://issuer.test/executed-credit', raw, terms)
    assert any(text_of(schedule) in c for c in doc['contexts'])
    assert sum(map(len, doc['contexts'])) <= 350000


@pytest.mark.parametrize('block', ['p', 'div'])
def test_default_requests_retain_complete_labeled_default_and_remedy_articles(block):
    defaults = f'<{block}>ARTICLE VII - EVENTS OF DEFAULT</{block}>' + f'<{block}>Contractual event and qualification. </{block}>' * 100
    remedies = f'<{block}>ARTICLE VIII - ACCELERATION AND REMEDIES</{block}>' + f'<{block}>Contractual remedy and payment timing. </{block}>' * 100
    raw = ('<html><p>Credit cash debt capital event of default termination date.</p>'
           + f'<{block}>ARTICLE VII - EVENTS OF DEFAULT</{block}><{block}>ARTICLE VIII - ACCELERATION AND REMEDIES</{block}>'
           + f'<{block}>ARTICLE IX - GENERAL</{block}>'
           + '<p>Unrelated source material.</p>' * 1400 + defaults + remedies
           + f'<{block}>ARTICLE IX - GENERAL</{block}><p>Following general provisions.</p></html>').encode()
    terms = requested_keywords([{'detail': 'Search terms: event of default, termination date.'}])
    doc = document_record('https://issuer.test/executed-credit', raw, terms)
    assert any(text_of(defaults) in c for c in doc['contexts'])
    assert any(text_of(remedies) in c for c in doc['contexts'])


def test_bare_lists_keep_dotted_currency_labels_and_reject_url_or_command_queries():
    terms = requested_keywords([{'detail':
        'Search terms: U.S. Dollar, termination date, https://outside.test/path, $(run). '
        'Include other issuer disclosures.'}])
    assert {'u.s. dollar', 'termination date'} <= set(terms)
    assert not any('://' in term or '$' in term or 'include other' in term for term in terms)


def test_complete_article_retrieval_keeps_the_existing_passage_and_document_bounds():
    article = '<div>ARTICLE VII - EVENTS OF DEFAULT</div>' + '<p>Contractual condition and qualification. </p>' * 1200
    raw = ('<html><p>Credit cash debt capital event of default.</p>' + article
           + '<div>ARTICLE VIII - REMEDIES</div><p>Following remedy disclosure.</p></html>').encode()
    doc = document_record('https://issuer.test/executed-credit', raw, ['event of default'])
    assert len(text_of(article)) > 30000
    assert not any(text_of(article) in c for c in doc['contexts'])
    assert sum(map(len, doc['contexts'])) <= 350000

