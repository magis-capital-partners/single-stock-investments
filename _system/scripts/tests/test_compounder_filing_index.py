"""Reconcile a complete multi-exhibit package only against the matching SEC index."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from underwriting_contract import ContractError
from underwriting_sec_submissions import financing_documents

META = dict(accession='0000000123-26-000001', form='8-K', filed='2026-01-09', primary_document='report.htm')
BASE = '/Archives/edgar/data/123/000000012326000001/'
ACC = META['accession']
URL = 'https://www.sec.gov'+BASE+ACC+'.txt'


def fixture(archive=True):
    text = 'Item 8.01. Senior Notes Offering. '+('Detailed terms. '*50)+'<a href="note.htm">4.1</a>\n'
    raw = (f'<SEC-DOCUMENT>{ACC}.txt\n<SEC-HEADER>\nACCESSION NUMBER: {ACC}\n'
           'CONFORMED SUBMISSION TYPE: 8-K\nFILED AS OF DATE: 20260109\n'
           'PUBLIC DOCUMENT COUNT: 3\nCENTRAL INDEX KEY: 123\n</SEC-HEADER>\n')
    def member(typ, seq, name, body):
        return (f'<DOCUMENT>\n<TYPE>{typ}\n<SEQUENCE>{seq}\n<FILENAME>{name}\n'
                f'<TEXT>\n{body}</TEXT>\n</DOCUMENT>\n')
    note = member('EX-4.1',2,'note.htm','<p>'+'Note maturity. '*60+'</p>\n')
    raw += member('8-K',1,'report.htm','<XBRL>\n'+text+'</XBRL>\n')+note+'</SEC-DOCUMENT>\n'

    def row(seq, description, name, typ, size):
        return (f'<tr><td>{seq}</td><td>{description}</td><td><a href="{BASE}{name}">{name}</a></td>'
                f'<td>{typ}</td><td>{size}</td></tr>')
    index = ('<div class="infoHead">Filing Date</div><div class="info">2026-01-09</div>'
             '<div class="infoHead">Documents</div><div class="info">3</div>'
             '<strong>Form 8-K</strong><a href="/cgi-bin/browse-edgar?CIK=0000123&amp;action=getcompany">issuer</a>'
             '<table class="tableFile" summary="Document Format Files">'+
             row(1,'Report','report.htm','8-K',len(text))+
             row(2,'Notes','note.htm','EX-4.1',len(note))+
             row('&nbsp;','Complete submission text file',ACC+'.txt','',len(raw))+
             (row('&nbsp;','Complete submission files archive',ACC+'.zip','',103) if archive else '')+
             '</table><table class="tableFile" summary="Data Files"></table>')
    return raw.encode(), index.encode()


def test_two_source_reconciliation_preserves_count_discrepancy():
    raw,index = fixture()
    with pytest.raises(ContractError, match='document count'):
        financing_documents(URL,raw,'123',META)
    requests = []
    def fetch(url):
        requests.append(url)
        return index
    docs = financing_documents(URL,raw,'123',META,fetch_index=fetch)
    assert requests == [URL[:-4]+'-index.htm'] and len(docs) == 2
    proof = docs[1]['index_reconciliation']
    assert proof == docs[0]['index_reconciliation']
    assert (proof['declared_count'], proof['embedded_count'], proof['verified_exhibits']) == (3,2,1)


def test_alternate_index_must_supply_the_missing_archive_on_the_same_filing():
    import hashlib
    raw, shorter = fixture(archive=False)
    _, full = fixture()
    requests = []
    def fetch(url):
        requests.append(url)
        return full if url.endswith('.html') else shorter
    docs = financing_documents(URL, raw, '123', META, fetch_index=fetch)
    assert requests == [URL[:-4]+'-index.htm', URL[:-4]+'-index.html']
    proof = docs[0]['index_reconciliation']
    assert proof['source_url'] == requests[1] and proof['sha256'] == hashlib.sha256(full).hexdigest()
    assert proof['additional_index'] == {'source_url': requests[0], 'sha256': hashlib.sha256(shorter).hexdigest()}


def test_two_incomplete_indexes_cannot_validate_a_package():
    raw, shorter = fixture(archive=False)
    _, full = fixture()
    for other in (shorter, full.replace(b'note.htm',b'other.htm'), full.replace(b'EX-4.1',b'EX-4.9'),
                  full.replace(b'CIK=0000123',b'CIK=0000456')):
        with pytest.raises(ContractError):
            financing_documents(URL, raw, '123', META,
                                fetch_index=lambda url: other if url.endswith('.html') else shorter)


def test_do_not_fall_back_on_a_conflict_in_the_initial_index():
    raw, shorter = fixture(archive=False)
    def fetch(url):
        assert url.endswith('.htm')
        return shorter.replace(b'note.htm',b'other.htm')
    with pytest.raises(ContractError):
        financing_documents(URL, raw, '123', META, fetch_index=fetch)


@pytest.mark.parametrize('old,new',[
    (b'CIK=0000123',b'CIK=0000456'), (b'2026-01-09',b'2026-01-08'),
    (b'note.htm',b'other.htm'), (b'EX-4.1',b'EX-4.2'),
    (b'Complete submission files archive',b'Other document'),
    (b'/Archives/',b'/Elsewhere/'), (b'Data Files',b'Data'),
    (b'<td>2</td>',b'<td>7</td>'),(b'<td>1</td>',b'<td>7</td>')
])
def test_unmatched_index_never_clears_missing_document(old,new):
    raw,index = fixture()
    with pytest.raises(ContractError):
        financing_documents(URL,raw,'123',META,fetch_index=lambda u:index.replace(old,new))


def test_index_must_confirm_complete_package_length_and_exhibit_links():
    raw,index = fixture()
    for altered in (raw+b'\n', raw.replace(b'href="note.htm"',b'href="fake.htm"'),
                    raw.replace(b'<DOCUMENT>\n<TYPE>EX-4.1',b'<TYPE>EX-4.1'),
                    raw.replace(b'COUNT: 3',b'COUNT: 4')):
        with pytest.raises(ContractError):
            financing_documents(URL,altered,'123',META,fetch_index=lambda u:index)
