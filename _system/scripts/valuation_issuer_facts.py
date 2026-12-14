"""Narrow primary evidence adapters. Never treat class equivalents as additive."""
import hashlib
import json
from decimal import Decimal
from io import BytesIO
from pathlib import Path
import re
import urllib.request

DRR_INDEX = 'https://www.deterraroyalties.com/investors/reports/'
DRR_URL = 'https://www.deterraroyalties.com/wp-content/uploads/2026/08/Annual-Report-2026-and-Appendix-4E.pdf'
DRR_HASH = 'e615a53cf69dd8c4335953d5afd1aaf5e40cc4cddfdfc413a14a0e3085b78eec'


ISSUER_HOSTS = {'8697.T': 'www.jpx.co.jp', 'PSK.TO': 'www.prairiesky.com', 'TOI.V': 'cdn.topicusplatform.nl'}
ISSUER_PAGES = {
    '8697.T': ('https://www.jpx.co.jp/english/corporate/investor-relations/ir-library/financial-info/',
               r'E_ER_JPX_Q\dFY20\d\d\.pdf'),
    'PSK.TO': ('https://www.prairiesky.com/investors/', r'[^/"\x27\s]+Financial-Statements[^/"\x27\s]*\.pdf'),
    'TOI.V': ('https://topicus.com/investor-relations/statutory-filings', r'topicuscom-fs-[^/"\x27\s]+\.pdf')}


def check_issuer_index(ticker, latest):
    index, pattern = ISSUER_PAGES[ticker]
    with urllib.request.urlopen(index, timeout=30) as response:
        if response.geturl().rstrip('/') != index.rstrip('/'):
            raise ValueError('Issuer index changed')
        text = response.read(2_000_001)
    matches = re.findall(pattern, text.decode('utf-8'), re.I)
    if ticker == 'PSK.TO':
        if any(re.search(r'(?:202[6-9]|20[3-9]\d).*YE', m, re.I) for m in matches):
            raise ValueError('Reconcile the newer year-end financial statements')
        matches = [m for m in matches if re.search(r'Q[1-4]', m, re.I)]
    if len(text) > 2_000_000 or not matches or matches[0] != latest.rsplit('/', 1)[1]:
        raise ValueError('New or changed issuer results need reconciliation')


def verified_extraction(body, spec):
    """Accept only a reviewed full-text digest for this exact source PDF.

    The 6.14.2 and 7.3.1 extractors place some spaces differently. The four
    additional digests were checked page by page against the same PDF bytes.
    Never strip whitespace from numbers or replace the actual evidence hash.
    """
    return (isinstance(body, str) and 0 < len(body) <= 350000 and
            hashlib.sha256(body.encode()).hexdigest() in
            (spec['extracted_text_sha256'], spec.get('pypdf_7_3_1_text_sha256')))


def report_pair(ticker, as_of, retrieved, fetch=None):
    """Frozen annual and interim issuer reports, with distinct period and share types."""
    from pypdf import PdfReader
    specs = json.loads(Path(__file__).with_name('valuation_issuer_reports.json').read_text())[ticker]
    if as_of < '2026-12-13':
        raise ValueError('Refresh the dated annual and interim source pair')
    if not fetch:
        check_issuer_index(ticker, specs[-1]['url'])
    facts, interim, docs = [], [], []
    for idx, spec in enumerate(specs):
        url = spec['url']
        if not url.startswith('https://' + ISSUER_HOSTS[ticker] + '/') or not url.endswith('.pdf'):
            raise ValueError('Unexpected financial report host or format')
        if fetch:
            raw = fetch(url)
        else:
            with urllib.request.urlopen(url, timeout=30) as response:
                if response.geturl() != url:
                    raise ValueError('Changed financial report URL')
                raw = response.read(20_000_001)
        if len(raw) > 20_000_000 or hashlib.sha256(raw).hexdigest() != spec['sha256']:
            raise ValueError('Reconcile new issuer document bytes')
        reader = PdfReader(BytesIO(raw))
        if len(reader.pages) != spec['pages'] or not 1 <= spec['pages'] <= 200:
            raise ValueError('Incomplete report')
        pages = [' '.join(p.extract_text().split()) for p in reader.pages]
        body = '\n'.join(f'PDF page {i}: {p}' for i, p in enumerate(pages, 1))
        if not verified_extraction(body, spec):
            raise ValueError('Reconcile the complete financial statement text before use')
        metadata = {'form': 'issuer_interim_report' if idx else 'issuer_full_year_results',
                    'period': spec['period'], 'source_url': url, 'available_as_of': '2026-12-13', 'filed': ''}
        docs.append({**metadata, 'issuer_ticker': ticker, 'id': 'doc_issuer_' + hashlib.sha256(url.encode()).hexdigest()[:16],
                     'content_hash': spec['sha256'], 'page_count': len(pages), 'contexts': [body],
                     'coverage': 'complete_issuer_statement', 'extracted_text_sha256': hashlib.sha256(body.encode()).hexdigest()})
        for r in spec['rows']:
            page = pages[r['page'] - 1]
            if r['number'] not in page or r['label'] not in page:
                raise ValueError('Reconcile changed issuer table extraction')
            shares = r['field'] in ('ordinary_shares', 'shares')
            value = Decimal(r['number'].replace(',', '')) * r['scale']
            if value != int(value):
                raise ValueError('Check annual source scaling')
            span = 'annual' if not idx else 'six months' if ticker == '8697.T' else 'nine months'
            observation = {**metadata, 'field': r['field'], 'value': int(value), 'content_sha256': spec['sha256'],
                'currency': None if shares else spec['currency'], 'source_kind': 'primary', 'retrieved_at': retrieved,
                'scope': 'Basic average only' if r['field'] == 'ordinary_shares' else
                         'Diluted, including conversion' if ticker == 'TOI.V' and shares else
                         'Reported consolidated, parent net income where separately stated',
                'locator': f"PDF page {r['page']}, {r['label']}, {span} ended {spec['period']}, scale {r['scale']}"}
            if shares:
                observation['measurement_type'] = 'interim_weighted_average' if idx else 'annual_weighted_average'
            (interim if idx else facts).append(observation)
    return {'facts': facts, 'primary_observations': interim, 'latest_report': metadata, 'primary_documents': docs,
            'report_discovery': {'status': 'verified', 'source_url': metadata['source_url'],
                                 'checked_at': as_of, 'scope': 'Pinned issuer reports through 2026-12-13'}}


def verified_pair(packet, specs):
    """Require the indexed documents and their original scaled amounts together."""
    latest = packet.get('latest_report') or {}
    discovery = packet.get('source_discovery') or {}
    docs = [d for d in packet.get('documents', []) if d.get('coverage') == 'complete_issuer_statement']
    if (discovery.get('status') != 'verified' or latest.get('period') != specs[-1]['period']
            or discovery.get('source_url') != specs[-1]['url'] or latest.get('source_url') != specs[-1]['url']
            or not '2026-12-13' <= discovery.get('checked_at', '') <= packet['as_of']
            or packet.get('financial_period') != specs[0]['period'] or len(docs) != len(specs)):
        return False
    for i, (d, s) in enumerate(zip(docs, specs)):
        contexts = d.get('contexts') or []
        if (d.get('content_hash') != s['sha256'] or d.get('source_url') != s['url']
                or d.get('issuer_ticker') != packet['ticker'] or d.get('page_count') != s['pages']
                or d.get('form') != ('issuer_interim_report' if i else 'issuer_full_year_results')
                or d.get('period') != s['period'] or len(contexts) != 1 or not isinstance(contexts[0], str)
                or not verified_extraction(contexts[0], s)
                or hashlib.sha256(contexts[0].encode()).hexdigest() != d.get('extracted_text_sha256')):
            return False
        for r in s['rows']:
            unit = 'shares' if r['field'] in ('shares', 'ordinary_shares') else s['currency']
            amount = Decimal(r['number'].replace(',', '')) * r['scale']
            matches = [o for o in packet.get('observations', []) if o.get('source_kind') == 'primary'
                       and o.get('source_url') == s['url'] and o.get('field') == r['field']
                       and o.get('period') == s['period']]
            if len(matches) != 1 or matches[0].get('unit') != unit or matches[0].get('value') != amount:
                return False
    return True


def direct(url):
    if url not in (DRR_URL, DRR_INDEX):
        raise ValueError('Unregistered issuer source')
    with urllib.request.urlopen(url, timeout=30) as response:
        if response.geturl() != url:
            raise ValueError('Issuer report redirected')
        raw = response.read(20_000_001)
    if len(raw) > 20_000_000:
        raise ValueError('Issuer report exceeds size bound')
    return raw


def deterra(as_of, retrieved, fetch=direct):
    from pypdf import PdfReader
    if as_of < '2026-12-13':
        raise ValueError('The primary report snapshot is not available at that date')
    index = fetch(DRR_INDEX)
    urls = re.findall(r'href=["\x27]([^"\x27]+\.pdf)["\x27]', index.decode('utf-8'), re.I)
    if DRR_URL not in urls or any(re.search(r'(?:20(?:2[7-9]|[3-9]\d)).*annual.report', u, re.I) for u in urls):
        raise ValueError('Reconcile the current Deterra annual report')
    raw = fetch(DRR_URL)
    if hashlib.sha256(raw).hexdigest() != DRR_HASH:
        raise ValueError('Deterra source changed. Reconcile the reported table layout.')
    pdf = PdfReader(BytesIO(raw))
    if len(pdf.pages) != 57:
        raise ValueError('Incomplete Deterra report')
    pages = [' '.join(p.extract_text().split()) for p in pdf.pages]
    body = '\n'.join(f'PDF page {i}: {text}' for i, text in enumerate(pages, 1))
    if len(body) > 350000 or "2026 2025 $'000 $'000" not in pages[31]:
        raise ValueError('Deterra report extraction or column scale changed')
    facts = []
    rows = [('net_income', 32, 'Net Profit After Tax', 164208, 155695),
            ('equity', 32, 'Total Equity', 142642, 124660),
            ('ocf', 33, 'Net cash inflow from operating activities 14', 169542, 134877),
            ('capex', 33, 'Payments for property, plant, and equipment', 14, 10),
            ('shares', 46, 'Diluted number of shares outstanding', 530194201, 529750107)]
    for field, page, label, current, prior in rows:
        def formatted(n):
            return f'({n:,})' if field == 'capex' else f'{n:,}'
        if f'{label} {formatted(current)} {formatted(prior)}' not in pages[page-1]:
            raise ValueError('Changed Deterra table ' + label)
        for year, value in [(2026, current), (2025, prior)]:
            facts.append({'field': field, 'value': value if field == 'shares' else value * 1000,
                          'currency': None if field == 'shares' else 'AUD', 'period': f'{year}-06-30',
                          'source_kind': 'primary', 'source_url': DRR_URL, 'filed': None,
                          'locator': f'PDF page {page}, {label}, {year}, ' + ('shares' if field == 'shares' else 'AUD thousands'),
                          'content_sha256': DRR_HASH, 'retrieved_at': retrieved})
    metadata = {'form': 'issuer_annual_report', 'filed': '', 'period': '2026-06-30',
                'available_as_of': '2026-12-13', 'source_url': DRR_URL}
    doc = {**metadata, 'issuer_ticker': 'DRR.AX', 'source_kind': 'issuer_annual_report',
           'id': 'doc_issuer_' + hashlib.sha256(DRR_URL.encode()).hexdigest()[:16], 'content_hash': DRR_HASH,
           'contexts': [body], 'page_count': len(pages), 'coverage': 'complete_issuer_annual_report',
           'extracted_text_sha256': hashlib.sha256(body.encode()).hexdigest(), 'retrieved_at': retrieved}
    return {'facts': facts, 'primary_documents': [doc], 'latest_report': metadata,
            'report_discovery': {'status': 'verified', 'source_url': DRR_INDEX, 'checked_at': as_of,
                                 'content_hash': hashlib.sha256(index).hexdigest()}}


def berkshire_equivalents(url, form, period, filed, text):
    if (form != '10-Q' or not re.fullmatch(r'https://www\.sec\.gov/Archives/edgar/data/1067983/\d{18}/brka-\d{8}\.htm', url)
            or period != '2026-09-30' or filed != '2026-11-09'):
        return None
    line = 'Average equivalent Class B shares outstanding 2,139,557,257 2,157,335,139 2,150,404,500 2,157,335,139'
    if line not in text or 'one-fifteen-hundredth' not in text.lower():
        return None
    return {'field': 'shares', 'value': 2139557257, 'start': '2026-07-01', 'period': period,
            'filed': filed, 'form': form, 'source_url': url, 'source_kind': 'primary',
            'scope': 'Class B equivalents including the Class A interest once',
            'measurement_type': 'quarterly_weighted_average', 'locator': 'Consolidated earnings, ' + line}
