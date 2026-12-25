"""Primary sources an evidence request names exactly.

Search terms compete for a bounded list, so a source named by number could be
crowded out by newer terms. These labels are kept beside that list instead.

A request never supplies a network address. An exhibit must be in the issuer's
own index, an accession number in SEC's list of the issuer's own filings, and a
rule in the official eCFR.
"""
from __future__ import annotations

import hashlib
import json
import re

EXHIBIT_LIMIT, FILING_LIMIT, RULE_LIMIT = 12, 4, 2
LATEST_RELEASE = 'latest earnings release'
FILING_FORMS = {'10-K', '10-Q', '20-F', '40-F', '6-K', '8-K'}
ECFR = 'https://www.ecfr.gov/api/versioner/v1/'
# Shown to the author, but retrying cannot resolve them, so they never stop a run.
NOTE_SOURCES = frozenset({'named_filing_not_listed', 'named_source_unreadable',
                          'official_regulation_unavailable', 'unsigned_template_not_collected'})

_NUMBER = r'\d{1,3}\.\d{1,3}'
_RULE = r'\d{1,2}[A-Z]?-\d{2}'


def named_exhibits(detail):
    """"Exhibits 10.29 and 10.30" names both numbers."""
    groups = re.findall(r'\bExhibits?\s+('+_NUMBER
        +r'(?:(?:\s*[/,]\s*(?:(?:and|or)\s+)?|\s+(?:and|or)\s+)'+_NUMBER+r')*)', detail, re.I)
    return ['exhibit '+value for group in groups for value in re.findall(_NUMBER, group)]


def _named_filings(detail):
    return ['accession '+value for value in re.findall(r'(?<![\w-])\d{10}-\d{2}-\d{6}(?![\w-])', detail)]


def _named_rules(detail):
    """Regulation S-X only: "210.1-02(w)", or "Rule 1-02(w)" beside the regulation's name."""
    sections = re.findall(r'(?<![\w.$])210\.('+_RULE+r')(?!\d)', detail)
    if re.search(r'\bRegulation\s+S-X\b', detail, re.I):
        sections += re.findall(r'\bRules?\s+('+_RULE+r')(?!\d)', detail)
    return ['regulation 210.'+section for section in sections]


def _release(detail):
    return [LATEST_RELEASE] if re.search(
        r'\bearnings\s+(?:(?:press\s+)?releases?|operating[- ]metrics?|supplements?|tables?)\b', detail, re.I) else []


def named_source_labels(gaps, history=()):
    """Bounded labels, with the current request ahead of earlier ones, newest first."""
    details = [re.sub(r'https?://\S+', ' ', str(gap.get('detail') or '')[:8000])
               for gap in [*gaps, *reversed(list(history))]]
    labels = []
    for find, limit in ((named_exhibits, EXHIBIT_LIMIT), (_named_filings, FILING_LIMIT),
                        (_named_rules, RULE_LIMIT), (_release, 1)):
        labels += list(dict.fromkeys(label for detail in details for label in find(detail)))[:limit]
    return labels


def _labels(keywords, prefix, pattern):
    return [match[1] for value in keywords if (match := re.fullmatch(prefix+' ('+pattern+')', str(value)))]


def has_named_source(keywords):
    return bool(LATEST_RELEASE in keywords or _labels(keywords, 'accession', r'\d{10}-\d{2}-\d{6}')
                or _labels(keywords, 'regulation', r'210\.'+_RULE))


def _filings(submissions, cik, as_of):
    from underwriting_primary_references import archive_url
    recent = (submissions.get('filings') or {}).get('recent') or {}
    keys = ('form', 'filingDate', 'accessionNumber', 'primaryDocument', 'items', 'reportDate')
    for i in range(len(recent.get('form') or [])):
        row = {key: (recent.get(key) or [])[i] if i < len(recent.get(key) or []) else '' for key in keys}
        if any(not isinstance(value, str) for value in row.values()):
            continue
        if (row['form'].removesuffix('/A') not in FILING_FORMS
                or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', row['filingDate']) or row['filingDate'] > as_of
                or not re.fullmatch(r'\d{10}-\d{2}-\d{6}', row['accessionNumber'])):
            continue
        url = ('https://www.sec.gov/Archives/edgar/data/'+str(int(cik))+'/'
               +row['accessionNumber'].replace('-', '')+'/'+row['primaryDocument'])
        if archive_url(url, url, cik) == url:
            yield {**row, 'source_url': url}


def _release_exhibit(raw, parent_url, cik):
    """The results 8-K's own Exhibit 99.1, linked inside the same filing."""
    from underwriting_evidence import text_of
    from underwriting_primary_references import archive_url
    source = raw.decode('utf-8', errors='replace')
    for row in re.findall(r'<tr\b.*?</tr>', source, re.I | re.S):
        if not re.match(r'(?:exhibit\s+)?99(?:\.0?1)?(?![\d.])', text_of(row), re.I):
            continue
        for href in re.findall(r'<a\b[^>]*\bhref\s*=\s*["\']([^"\']+)["\']', row, re.I):
            url = archive_url(href, parent_url, cik)
            if url and url != parent_url and url.rsplit('/', 1)[0] == parent_url.rsplit('/', 1)[0]:
                return url
    raise ValueError('The latest results filing does not link its Exhibit 99.1')


def _regulation(section, as_of, fetch):
    """The complete official section in force, dated by its last amendment."""
    from underwriting_contract import digest
    from underwriting_evidence import primary_text, text_of
    rows = json.loads(fetch(ECFR+'versions/title-17.json?part=210&section='+section))['content_versions']
    rows = [row for row in rows if row.get('identifier') == section and row.get('type') == 'section'
            and re.fullmatch(r'\d{4}-\d{2}-\d{2}', str(row.get('date'))) and row['date'] <= as_of]
    dates = sorted({row['date'] for row in rows})
    if not dates or any(row.get('removed') for row in rows if row['date'] == dates[-1]):
        raise ValueError('The requested rule is not in force')
    url = ECFR+'full/'+dates[-1]+'/title-17.xml?part=210&section='+section
    raw = fetch(url)
    text = text_of(primary_text(raw).split('?>', 1)[-1])
    if not text.startswith('§ '+section+' ') or not 200 <= len(text) <= 350000:
        raise ValueError('The official rule text does not match the requested section')
    return {'id': 'doc_'+digest(url)[:16], 'source_url': url,
            'content_hash': hashlib.sha256(raw).hexdigest(), 'contexts': [text],
            'coverage': 'complete_requested_primary_document', 'document_kind': 'official_regulation',
            'reference_text': '17 CFR '+section, 'version_effective': dates[-1], 'amendment_dates': dates}


def collect_named_sources(submissions, cik, as_of, keywords, known, fetch, read_rule, focus):
    """Return documents, download errors that block a run, and notes that do not.

    An older report carries reporting_form and reporting_period, never form or
    period: it cannot stand in for the current annual or quarterly report.
    """
    from underwriting_evidence import document_record
    documents, errors, notes = [], [], []
    wanted = _labels(keywords, 'accession', r'\d{10}-\d{2}-\d{6}')[:FILING_LIMIT]
    listed = list(_filings(submissions, cik, as_of)) if wanted or LATEST_RELEASE in keywords else []

    def add(url, row, kind, resolve=None):
        try:
            source = url
            if resolve:
                source = resolve(fetch(url), url, cik)
            if source in known:
                return
            document = document_record(source, fetch(source), focus, prefer_complete=True)
            document.update(document_kind=kind, filed=row['filingDate'], accession=row['accessionNumber'],
                            reporting_form=row['form'], reporting_period=row['reportDate'])
            documents.append(document)
        except OSError as exc:  # A failed download is worth retrying before another judgment call.
            errors.append({'source': 'requested_primary_reference', 'source_url': url, 'error': str(exc)[:500]})
        except ValueError as exc:
            notes.append({'source': 'named_source_unreadable', 'source_url': url, 'error': str(exc)[:500]})

    for accession in wanted:
        row = next((row for row in listed if row['accessionNumber'] == accession), None)
        if row is None:
            # A mistyped or another company's number must not stop every later run.
            notes.append({'source': 'named_filing_not_listed', 'source_url': '',
                          'error': 'SEC does not list '+accession+' among this issuer\'s recent reports'})
        elif row['source_url'] not in known:
            add(row['source_url'], row, 'requested_issuer_filing')
    if LATEST_RELEASE in keywords:
        results = [row for row in listed if row['form'] == '8-K' and '2.02' in re.split(r'\s*,\s*', row['items'])]
        if results:
            row = max(results, key=lambda row: (row['filingDate'], row['accessionNumber']))
            add(row['source_url'], row, 'requested_earnings_release', _release_exhibit)
    for section in _labels(keywords, 'regulation', r'210\.'+_RULE)[:RULE_LIMIT]:
        try:
            documents.append(_regulation(section, as_of, read_rule))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            notes.append({'source': 'official_regulation_unavailable', 'source_url': ECFR,
                          'error': '17 CFR '+section+': '+(str(exc) or type(exc).__name__)[:300]})
    return documents, errors, notes


def is_unsigned_indenture(description):
    """"4.1 Form of Senior Indenture": a registration template that governs no issued note."""
    title = re.sub(r'^(?:exhibit\s+)?'+_NUMBER+r'[\s*\u2020\u2021+#\u2014\u2013-]*', '', description, flags=re.I)
    return bool(re.match(r'form\s+of\s+(?:[A-Za-z-]+\s+){0,4}indenture\b', title, re.I))


def unsigned_templates(rows, requested):
    """Templates to leave out, only where the same index also cites a signed indenture."""
    templates = [row for row in rows if is_unsigned_indenture(row['reference_text'])]
    signed = any(row not in templates and re.search(r'\bindenture\b.{0,300}?\bdated\b', row['reference_text'], re.I | re.S)
                 for row in rows)
    number = re.compile(r'(?:exhibit\s+)?('+_NUMBER+')', re.I)
    return [row for row in templates if signed
            and not ((match := number.match(row['reference_text'])) and match[1] in requested)]
