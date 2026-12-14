"""Strictly compare a fresh delivery with a reviewed, pinned source."""
from hashlib import sha256
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from valuation_disclosures import reviewed_exhibit


ORIGINAL = (b'<DOCUMENT>\n<TEXT><HTML><BODY><table>100</table>'
            b'<script type="text/javascript"  src="/Old/1"></script>'
            b'</BODY>\n</HTML>\n</TEXT>\n</DOCUMENT>\n')
PIN = sha256(ORIGINAL).hexdigest()
CHANGED_URL = ORIGINAL.replace(b'/Old/1', b'/New/other2')


def test_only_the_original_pinned_bytes_are_returned():
    assert reviewed_exhibit(ORIGINAL, ORIGINAL, PIN) == ORIGINAL
    assert reviewed_exhibit(CHANGED_URL, ORIGINAL, PIN) == ORIGINAL
    with pytest.raises(ValueError, match='Unverified original'):
        reviewed_exhibit(CHANGED_URL, ORIGINAL, '0' * 64)


@pytest.mark.parametrize('fresh', [
    CHANGED_URL.replace(b'100', b'101'),
    CHANGED_URL.replace(b'/New/other2', b'https://example.org'),
    CHANGED_URL.replace(b'/New/other2', b'//example/other2'),
    CHANGED_URL.replace(b'</script>', b'other</script>'),
    CHANGED_URL.replace(b'</BODY>', b'2</BODY>'),
    CHANGED_URL.replace(b'<script', b'<script></script><script'),
    CHANGED_URL.replace(b'</TEXT>', b''),
    CHANGED_URL.replace(b' type=', b'  type='),
    CHANGED_URL + b'new footnote',
])
def test_differences_outside_the_trailing_url_stay_blocked(fresh):
    with pytest.raises(ValueError, match='changed financial exhibit'):
        reviewed_exhibit(fresh, ORIGINAL, PIN)


def test_collection_requires_an_explicit_original_and_parses_only_pinned_content(monkeypatch):
    import underwriting_evidence
    import valuation_disclosures as disclosures
    from underwriting_foreign_financials import ReferenceBudget

    accession = '0000000001-25-000001'
    url = 'https://www.sec.gov/Archives/edgar/data/1/000000000125000001/update.htm'
    rule = {'period': '2025-09-30', 'filings': {accession: {'filed': '2025-10-15'}},
            'exhibits': [dict(accession=accession, name='update.htm', role='operating_update', sha256=PIN)]}
    monkeypatch.setattr(disclosures, 'matching_sequence', lambda *a: rule)
    parsed = []

    def parse(source, data, *args, **kwargs):
        parsed.append(data)
        return {'source_url': source, 'coverage': 'complete_requested_primary_document'}

    monkeypatch.setattr(underwriting_evidence, 'document_record', parse)
    args = ({}, 1, '2025-10-16', lambda u: CHANGED_URL)
    with pytest.raises(ValueError, match='changed financial exhibit'):
        disclosures.collect_sequence(*args, budget=ReferenceBudget())
    assert parsed == []
    result = disclosures.collect_sequence(*args, budget=ReferenceBudget(), reviewed_files={url: ORIGINAL})
    assert result['status'] == 'operating_update_only'
    assert parsed == [ORIGINAL]
