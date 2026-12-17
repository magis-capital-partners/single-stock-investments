"""Complete financing documents from authenticated issuer SEC submissions."""
from __future__ import annotations

import hashlib
import re
from datetime import date


def financing_references(submissions, cik, as_of, keywords):
    years = {m[1] for term in keywords for m in re.finditer(
        r'\b((?:19|20)\d{2})\b[^\n]{0,60}\bnotes?\b', term, re.I)}
    if not years:
        return []
    recent = (submissions.get('filings') or {}).get('recent') or {}
    result, identities = [], {}
    def value(key, index):
        rows = recent.get(key) or []
        return rows[index] if index < len(rows) else ''
    for i, form in enumerate(recent.get('form') or []):
        filed, accession, name, items = (value(k, i) for k in ('filingDate', 'accessionNumber', 'primaryDocument', 'items'))
        if (form not in ('8-K', '8-K/A') or not isinstance(filed, str)
                or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', filed)
                or filed[:4] not in years or filed > as_of
                or not isinstance(accession, str) or not re.fullmatch(r'\d{10}-\d{2}-\d{6}', accession)
                or not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9_.-]+\.html?', name)
                or not isinstance(items, str)):
            continue
        try:
            date.fromisoformat(filed)
        except ValueError:
            continue
        item_set = {s.strip() for s in items.split(',')}
        if '2.03' not in item_set and not {'8.01', '9.01'} <= item_set:
            continue
        url = f'https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace("-", "")}/{accession}.txt'
        metadata = {'form': form, 'filed': filed, 'accession': accession, 'primary_document': name}
        if url in identities:
            if identities[url] != metadata:
                raise ValueError('Ambiguous primary financing discovery metadata')
            continue
        identities[url] = metadata
        result.append({'source_url': url, '_score': 40, '_submission': metadata})
    return result


def _reconcile_index(url, raw, metadata, cik, blocks, parts, primary, fetch_index, *, alternate=False):
    """Corroborate an off-by-one SEC header against a second, issuer-bound SEC record.

    A machine-produced attachment may be counted separately. Never infer which
    one. Verify every public row, the exact submission byte count, and all of
    the report's financing exhibits. Preserve the discrepancy in the evidence.
    """
    from underwriting_contract import require
    index_url = url[:-4] + ('-index.html' if alternate else '-index.htm')
    data = fetch_index(index_url)
    require(isinstance(data, bytes) and 0 < len(data) <= 2_000_000, 'Missing SEC filing index')
    index = data.decode('utf8')
    info = re.findall(r'<div class="infoHead">([^<]+)</div>\s*<div class="info">([^<]+)</div>', index)
    require([v for k,v in info if k == 'Filing Date'] == [metadata['filed']]
            and [v for k,v in info if k == 'Documents'] == [str(len(blocks)+1)]
            and set(re.findall(r'browse-edgar\?CIK=0*(\d+)&', index)) == {str(int(cik))}
            and '<strong>Form '+metadata['form']+'</strong>' in index, 'SEC index filing identity mismatch')
    tables = re.findall(r'<table class="tableFile" summary="([^"]+)">(.*?)</table>', index, re.S)
    require([name for name,_ in tables] == ['Document Format Files','Data Files'], 'Incomplete SEC index tables')
    path = url.removeprefix('https://www.sec.gov')
    directory = path.rsplit('/',1)[0]+'/'
    indexed = {}
    package = []
    archives = 0
    for _,table in tables:
        for row in re.findall(r'<tr\b[^>]*>(.*?)</tr>', table, re.S):
            if '<td' not in row:
                continue
            cells = re.findall(r'<td\b[^>]*>(.*?)</td>', row, re.S)
            require(len(cells)==5 and cells[4].strip().isdigit(), 'Malformed SEC index row')
            links = re.findall(r'<a href="([^"]+)">([^<]+)</a>', cells[2])
            require(len(links)==1, 'Missing SEC member link')
            link, name = links[0]
            if link == path:
                package.append((name,int(cells[4])))
                continue
            if (link == directory+metadata['accession']+'.zip'
                    and name == metadata['accession']+'.zip' and cells[0].strip() in ('','&nbsp;')
                    and cells[1].strip() == 'Complete submission files archive'):
                archives += 1
                continue  # Additional download of the whole submission, with no member sequence.
            seq = cells[0].strip()
            require(link.removeprefix('/ix?doc=') == directory+name and seq.isdigit() and seq not in indexed,
                    'SEC index member identity mismatch')
            indexed[seq] = (cells[3].strip().upper(),name,int(cells[4]))
    require((archives == 1 or (not alternate and archives == 0))
            and package == [(metadata['accession']+'.txt',len(raw))],
            'SEC filing archive or submission byte count mismatch')
    derived = {('XML','Show.js'), ('XML','report.css'), ('XML','FilingSummary.xml'),
               ('JSON','MetaLinks.json'), ('ZIP',metadata['accession']+'-xbrl.zip')}
    report_links = set(re.findall(br'href="([^"]+)"', primary[3], re.I))
    notes = 0
    for (kind,name,sequence,content),block in zip(parts,blocks,strict=True):
        if sequence not in indexed:
            require((kind,name) in derived or (kind=='XML' and re.fullmatch(r'R\d+\.htm',name)),
                    'SEC index omits a submitted member')
            continue
        expected_kind, expected_name, size = indexed.pop(sequence)
        require((kind,name)==(expected_kind,expected_name), 'SEC index member differs from submission')
        if name == metadata['primary_document']:
            body = re.fullmatch(br'<XBRL>\n(.*?)</XBRL>\s*',content,re.S)
            require(body and len(body[1]) == size, 'SEC indexed primary report length mismatch')
        if re.fullmatch(r'EX-4(?:\.\d+)?',kind):
            require(name.encode() in report_links and len(b'<DOCUMENT>\n'+block+b'</DOCUMENT>\n') == size,
                    'SEC indexed financing exhibit mismatch')
            notes += 1
    require(not indexed and notes, 'Unreconciled SEC index members')
    if not archives:
        # Some SEC .htm pages omit only the full-submission ZIP link. After
        # validating every row on this page, require the archive and a complete
        # independent reconciliation on the same accession's .html page.
        proof = _reconcile_index(url, raw, metadata, cik, blocks, parts, primary,
                                 fetch_index, alternate=True)
        proof['additional_index'] = {'source_url': index_url, 'sha256': hashlib.sha256(data).hexdigest()}
        return proof
    return {'source_url':index_url, 'sha256':hashlib.sha256(data).hexdigest(),
            'declared_count':len(blocks)+1, 'embedded_count':len(blocks), 'verified_exhibits':notes}


def financing_documents(url, raw, cik, metadata, *, fetch_index=None):
    """Keep every primary/EX-4 text intact; distinguish package and member hashes."""
    from underwriting_contract import digest, require
    from underwriting_evidence import primary_text, text_of, registered_securities
    require(len(raw) <= 20_000_000, 'Primary submission exceeds the bounded evidence size')
    acc = metadata['accession']
    expected = f'https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace("-", "")}/{acc}.txt'
    require(url == expected, 'Primary submission URL identity mismatch')
    require(re.match(rb'\s*<SEC-DOCUMENT>'+re.escape(acc.encode())+rb'\.txt\b', raw)
            and raw.rstrip().endswith(b'</SEC-DOCUMENT>'), 'Incomplete primary submission envelope')
    headers = re.findall(br'<SEC-HEADER\b[^>]*>(.*?)</SEC-HEADER>', raw, re.I|re.S)
    require(len(headers) == 1, 'Ambiguous primary submission header')
    header = headers[0]
    def header_values(label):
        return re.findall(rb'^\s*'+label+rb':\s*([^\r\n]+)', header, re.I|re.M)
    require(header_values(b'ACCESSION NUMBER') == [acc.encode()], 'Primary submission accession mismatch')
    require(header_values(b'CONFORMED SUBMISSION TYPE') == [metadata['form'].encode()], 'Primary submission form mismatch')
    require(header_values(b'FILED AS OF DATE') == [metadata['filed'].replace('-', '').encode()], 'Primary submission date mismatch')
    ciks = header_values(b'CENTRAL INDEX KEY')
    require(ciks and all(value.isdigit() for value in ciks) and {int(v) for v in ciks} == {int(cik)},
            'Primary submission issuer mismatch')
    blocks = re.findall(br'<DOCUMENT>\s*(.*?)</DOCUMENT>', raw, re.I|re.S)
    counts = header_values(b'PUBLIC DOCUMENT COUNT')
    require(len(counts) == 1 and counts[0].isdigit() and
            (int(counts[0]) == len(blocks) or (fetch_index and int(counts[0]) == len(blocks)+1
             and raw.count(b'<DOCUMENT>') == raw.count(b'</DOCUMENT>') == len(blocks))),
            'Incomplete primary submission document count')
    parts, names, sequences = [], set(), set()
    for block in blocks:
        def field(label):
            values = re.findall(br'^<'+label+br'>([^\r\n<]+)', block, re.I|re.M)
            require(len(values) == 1, 'Ambiguous primary submission document metadata')
            return values[0].decode('ascii')
        kind, name, sequence = field(b'TYPE'), field(b'FILENAME'), field(b'SEQUENCE')
        require(re.fullmatch(r'[A-Za-z0-9_.-]{1,160}', name) and name not in names
                and sequence.isdigit() and sequence not in sequences, 'Invalid primary submission member identity')
        names.add(name); sequences.add(sequence)
        texts = re.findall(br'<TEXT>\s*(.*?)</TEXT>', block, re.I|re.S)
        require(len(texts) == 1, 'Incomplete primary submission member text')
        parts.append((kind.upper(), name, sequence, texts[0]))
    primary = [p for p in parts if p[0] == metadata['form'] and p[1] == metadata['primary_document']]
    require(len(primary) == 1, 'Primary submission report identity mismatch')
    proof = {}
    if int(counts[0]) != len(blocks):
        proof['index_reconciliation'] = _reconcile_index(url, raw, metadata, cik, blocks, parts, primary[0], fetch_index)
    body = text_of(primary_text(primary[0][3]))
    event = re.search(r'\bItem\s+(?:8\.01|2\.03)\b', body, re.I)
    if not event or not re.search(r'\bnotes?\s+offering\b|\b(?:issued|issuance)\b.{0,300}\bnotes?\b',
                                  body[event.end():], re.I):
        return []  # A security-cover mention does not identify a note issuance.
    docs = []
    package_hash = hashlib.sha256(raw).hexdigest()
    for kind, name, sequence, content in parts:
        if (kind, name) != primary[0][:2] and not re.fullmatch(r'EX-4(?:\.\d+)?', kind):
            continue
        require(re.fullmatch(r'[A-Za-z0-9_.-]+\.html?', name), 'Unsupported complete financing member format')
        source = primary_text(content); text = text_of(source)
        require(500 <= len(text) <= 350000, 'Complete financing member exceeds the bounded evidence size')
        securities = registered_securities(source)
        docs.append({'id': 'doc_'+digest(url+'#'+name)[:16], 'source_url': url,
                     'content_hash': package_hash, 'contexts': [text], **proof,
                     'coverage': 'complete_requested_primary_document', 'form': metadata['form'],
                     'filed': metadata['filed'], 'accession': acc, 'document_kind': 'material_financing_disclosure',
                     'submission_document': {'type': kind, 'filename': name, 'sequence': sequence,
                                             'embedded_text_sha256': hashlib.sha256(content).hexdigest()},
                     **({'registered_securities': securities} if securities else {})})
    return docs
