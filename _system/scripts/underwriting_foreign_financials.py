"""Strict bounded foreign financial-attachment source collection.

This module does not select financial assumptions or listing/share units.
A budget is shared by callers; failed fetches retain their reservations.
"""
from __future__ import annotations

import calendar
import copy
import hashlib
import re
from contextvars import ContextVar
from datetime import date
from functools import wraps
from urllib.parse import urldefrag, urlparse

_COLLECTION_BUDGET = ContextVar('primary_reference_collection_budget', default=None)


def source_budget():
    budget = _COLLECTION_BUDGET.get()
    if budget is None:
        raise ValueError('Primary reference helpers require a bounded collection scope')
    return budget


def bounded_sources(function):
    """Nested fact/packet/target helpers share one context-local allowance."""
    @wraps(function)
    def bounded(*args, **kwargs):
        if _COLLECTION_BUDGET.get() is not None:
            return function(*args, **kwargs)
        token = _COLLECTION_BUDGET.set(ReferenceBudget())
        try:
            return function(*args, **kwargs)
        finally:
            _COLLECTION_BUDGET.reset(token)
    return bounded


class ReferenceBudget:
    """Share one response ledger across collectors, including failures and resumed packets."""
    def __init__(self):
        self._urls=[[],[]];self._responses={};self._profile=None;self._target_active=False
        self._citation_cik=None
    def configure_issuer_citations(self,cik):
        if (not re.fullmatch(r'[1-9]\d{0,9}',cik) or self._profile
                or self._citation_cik not in (None,cik)):
            raise ValueError('Cannot transfer requested issuer citations')
        self._citation_cik=cik
    def issuer_citations(self,cik):
        return bool(self._citation_cik and str(cik).isdigit() and str(int(cik))==self._citation_cik
                    and not self._target_active)
    def _validate_citation(self,url):
        if not (self._citation_cik and isinstance(url,str) and re.fullmatch(
                r'https://www\.sec\.gov/Archives/edgar/data/0*'+self._citation_cik+
                r'/\d{18}/(?:[a-zA-Z0-9_.-]+\.html?|\d{10}-\d{2}-\d{6}\.txt)',url)):
            raise ValueError('Requested citation outside the registered SEC issuer')
    def configure_owner_profile(self,profile):
        if self._citation_cik:raise ValueError('Cannot combine source profiles')
        if (profile.get('id')!='CPRT-owner-20261111-v3' or profile.get('parent_cik')!='900075'
                or profile.get('target_cik')!='1637873' or profile.get('document_context_characters')!=450000
                or profile.get('parent_references')!=4 or profile.get('target_references')!=13
                or profile.get('total_references')!=17 or profile.get('layers')!=2):
            raise ValueError('Unrecognized owner-authorized source profile')
        exceptions=profile.get('document_context_exceptions',{})
        expected={'https://www.sec.gov/Archives/edgar/data/900075/000119312526022730/d64083dex101.htm':750000}
        if exceptions not in ({},expected):
            raise ValueError('Unknown document-specific owner exception')
        urls=profile.get('target_reference_urls')
        if (not isinstance(urls,list) or len(urls)!=13 or len(set(urls))!=13
                or any(not re.fullmatch(r'https://www\.sec\.gov/Archives/edgar/data/1637873/[0-9]{18}/[A-Za-z0-9_.-]+\.(?:html?|txt)',u) for u in urls)):
            raise ValueError('Owner target references must be thirteen exact same-issuer primary URLs')
        if self._profile is not None:
            if self._profile!=profile:raise ValueError('Cannot replace a consumed source profile')
            return
        if sum(map(len,self._urls))>4 or self._urls[1]:
            raise ValueError('Consumed parent capacity cannot be reset or relabelled')
        self._profile=copy.deepcopy(profile)
    @staticmethod
    def _layer(layer):
        if type(layer) is not int or layer not in (0,1):raise ValueError('Primary reference layer must be zero or one')
    def mapped_layer(self,layer):
        self._layer(layer);return 1 if self._target_active else layer
    def layer_limit(self,layer):
        self._layer(layer);return 13 if self._profile and self._target_active else 4
    def remaining(self,layer):
        actual=self.mapped_layer(layer)
        remaining=self.layer_limit(layer)-len(self._urls[actual])
        if self._profile:
            phase=13-len(self._urls[1]) if self._target_active else 4-sum(map(len,self._urls))
            remaining=min(remaining,phase,17-sum(map(len,self._urls)))
        return max(0,remaining)
    def target_scope(self,parent,target_cik):
        from contextlib import contextmanager
        @contextmanager
        def scope():
            previous=self._target_active
            if self._profile:
                if parent!='CPRT' or str(target_cik)!=self._profile['target_cik']:
                    raise ValueError('Owner source exception cannot transfer to another company or target')
                if self._urls[1] and not previous and any(u not in self._profile['target_reference_urls'] for u in self._urls[1]):
                    raise ValueError('Unknown consumed target capacity')
                self._target_active=True
            try:yield self
            finally:self._target_active=previous
        return scope()
    def owner_profile(self,cik):
        if not self._profile:return None
        expected=self._profile['target_cik'] if self._target_active else self._profile['parent_cik']
        return copy.deepcopy(self._profile) if str(cik)==expected else None
    def context_limit(self,url):
        if self._profile and not self._target_active and url in self._profile.get('document_context_exceptions',{}):
            return self._profile['document_context_exceptions'][url]
        cik=self._profile['target_cik'] if self._profile and self._target_active else '900075'
        if (self._profile and re.fullmatch(r'https://www\.sec\.gov/Archives/edgar/data/'+cik+r'/[0-9]{18}/[A-Za-z0-9_.-]+\.(?:html?|txt)',url)):
            return 450000
        return 350000
    def fetch(self,url,layer,fetch,*,issuer_citation=False):
        actual=self.mapped_layer(layer)
        if issuer_citation:self._validate_citation(url)
        if url in self._responses:
            result=self._responses[url]
            if isinstance(result,Exception):raise result
            return result
        if not issuer_citation and not self.remaining(layer):raise ValueError('Primary reference capacity exhausted for this layer')
        self._urls[actual].append(url)
        try:
            if self._profile and self._target_active and url not in self._profile['target_reference_urls']:
                raise ValueError('Reference is outside the explicitly authorized target source graph')
            raw=fetch(url)
            if not isinstance(raw,bytes):raise ValueError('Primary reference response must be complete bytes')
            self._responses[url]=raw;return raw
        except Exception as exc:self._responses[url]=exc;raise
    def snapshot(self):
        result={'counts':[len(u) for u in self._urls],'urls_by_layer':[list(u) for u in self._urls],
            'maximum_references_per_layer':4,'maximum_layers':2}
        if self._citation_cik and any(len(u)>4 for u in self._urls):
            result.update(maximum_references_per_layer=None,requested_citation_cik=self._citation_cik,
                          discovery_limit_per_layer=4)
        if self._profile:
            result.update(maximum_references_per_layer=13,maximum_references_by_layer=[4,13],maximum_total_references=17,
                owner_authorized_scope={'id':self._profile['id'],'parent':'CPRT','target_cik':self._profile['target_cik'],
                    'parent_limit':4,'target_limit':13,'document_context_characters':450000,
                    **({'document_context_exceptions':copy.deepcopy(self._profile['document_context_exceptions'])} if self._profile.get('document_context_exceptions') else {})})
        return result
    def resume(self,snapshot):
        urls=snapshot.get('urls_by_layer');limits=[4,13] if self._profile else [4,4]
        if 'requested_citation_cik' in snapshot:
            if (not self._citation_cik or snapshot['requested_citation_cik']!=self._citation_cik or
                    not isinstance(urls,list) or len(urls)!=2 or any(not isinstance(u,list) for u in urls)):
                raise ValueError('Consumed citations lack their original issuer scope')
            for group in urls:
                for url in group[4:]:self._validate_citation(url)
            limits=[max(4,len(group)) for group in urls]
        if (not isinstance(urls,list) or len(urls)!=2
                or any(not isinstance(u,list) or len(u)>limits[i] for i,u in enumerate(urls))
                or snapshot.get('counts')!=[len(u) for u in urls]
                or any(not isinstance(url,str) for u in urls for url in u)
                or len({url for u in urls for url in u})!=sum(map(len,urls))):
            raise ValueError('Invalid consumed primary reference allowance')
        if self._profile and urls[1] and (
                (snapshot.get('owner_authorized_scope') or {}).get('id')!=self._profile['id']
                or any(u not in self._profile['target_reference_urls'] for u in urls[1])):
            raise ValueError('Consumed target allowance lacks its checked owner source profile')
        for layer,prior in enumerate(urls):
            for url in prior:
                if url in self._responses:continue
                if len(self._urls[layer])>=limits[layer]:raise ValueError('Consumed primary reference capacity cannot be reset')
                self._urls[layer].append(url)
                self._responses[url]=ValueError('Earlier reference bytes require their original collection scope')


def context_limit_for(url):
    budget=_COLLECTION_BUDGET.get()
    return budget.context_limit(url) if budget is not None else 350000


def _issuer_text(value):
    return ' '.join(re.findall(r'[a-z0-9]+', value.lower()))


def _current_covers(submissions, cik, as_of):
    submitted_cik = str(submissions.get('cik', ''))
    if not str(cik).isdigit() or not submitted_cik.isdigit() or int(submitted_cik) != int(cik):
        raise ValueError('Foreign official submissions issuer CIK mismatch')
    if not isinstance(submissions.get('name'), str) or not _issuer_text(submissions['name']):
        raise ValueError('Foreign official submissions issuer name is missing')
    date.fromisoformat(as_of)
    recent = (submissions.get('filings') or {}).get('recent') or {}
    foreign, annual = [], []
    for i, form in enumerate(recent.get('form') or []):
        if form not in ('6-K', '6-K/A', '20-F', '40-F', '20-F/A', '40-F/A'):
            continue
        def value(key):
            rows = recent.get(key) or []
            return rows[i] if i < len(rows) else ''
        filed = value('filingDate')
        date.fromisoformat(filed)
        if filed > as_of:
            continue
        accession, name = value('accessionNumber'), value('primaryDocument')
        if (not re.fullmatch(r'\d{10}-\d{2}-\d{6}', accession)
                or not re.fullmatch(r'[A-Za-z0-9_.-]+\.(?:html?|txt)', name)):
            raise ValueError('Foreign official accession or primary document path is unsafe')
        parent = {'form': form, 'filed': filed, 'accession': accession,
            'reported_event_date': value('reportDate'),
            'source_url': f'https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace("-", "")}/{name}'}
        (foreign if form.startswith('6-K') else annual).append(parent)
    latest = max((r['filed'] for r in foreign), default=None)
    current = sorted((r for r in foreign if r['filed'] == latest),
                     key=lambda r: r['accession'], reverse=True)
    formal = max(annual, key=lambda r: (r['filed'], r['accession'])) if annual else None
    if formal and formal['form'].endswith('/A'):
        raise ValueError('Foreign annual amendment requires complete governing report reconciliation')
    if len(current) + bool(formal) > 4:
        raise ValueError('The current foreign covers exceed the shared parent reference capacity')
    if formal:
        period = formal['reported_event_date']
        date.fromisoformat(period)
        if not period <= formal['filed']:
            raise ValueError('Foreign annual reporting period is after its filing date')
    return current + ([formal] if formal else [])


def _role(title, *, allow_report=False):
    if re.search(r'\b(?:consolidated\s+)?financial\s+statements?\b', title, re.I):
        return 'financial_statements'
    if re.search(r"\bmanagement(?:['’]s)?\s+discussion\s+(?:and|&)\s+analysis\b", title, re.I):
        return 'management_discussion'
    if allow_report and re.search(r'\b(?:interim|quarterly|annual)\s+(?:financial\s+)?report\b', title, re.I):
        return 'financial_report'
    return None


def _reference_period(title):
    """Read a literal financial-title end date, never its filing/event date."""
    from valuation_earnings import reporting_period
    period = reporting_period(re.sub(r'\byears(?=\s+ended\b)', 'year', title, flags=re.I), '9999-12-31')
    if period or not _role(title, allow_report=True):
        return period
    months = {name.lower(): i for i, name in enumerate(calendar.month_name) if name}
    months.update({name.lower(): i for i, name in enumerate(calendar.month_abbr) if name})
    months['sept'] = 9
    names = '|'.join(sorted(months, key=len, reverse=True))
    dates = set()
    for month, day, year in re.findall(r'\bperiod\s+ended\s+('+names+r')\.?\s+(\d{1,2}),?\s+(20\d{2})\b', title, re.I):
        try:
            dates.add(date(int(year), months[month.lower()], int(day)).isoformat())
        except ValueError:
            return None
    return next(iter(dates)) if len(dates) == 1 else None


def _paired_management_period(body, reference, statements, as_of):
    """An MD&A period needs its own heading and complete same-filing statements.

    The statement table/period guard is unchanged. Management commentary cannot
    supply that evidence or establish an epoch on its own.
    """
    from valuation_earnings import reporting_period
    title_period = _reference_period(reference['reference_text'])
    key = (reference['parent_metadata']['source_url'], title_period)
    binding = statements.get(key)
    if not binding:
        raise ValueError('Management discussion requires complete matching financial statements from the same filing')
    heading = re.search(r"\bmanagement(?:['’]s)?\s+discussion\s+(?:and|&)\s+analysis\b", body[:2000], re.I)
    if not heading:
        raise ValueError('Management discussion requires its own operative source heading')
    # Keep the source heading aligned with the title's completed-year grammar.
    own_heading = re.sub(r'\byears(?=\s+ended\b)', 'year',
                         body[heading.start():heading.start()+1200], flags=re.I)
    period = reporting_period(own_heading, as_of)
    if not period or period != title_period or period != binding['period']:
        raise ValueError('Management title, own source period and matching financial statements must agree')
    return period, binding


def _financial_links(raw, parent, cik):
    from underwriting_evidence import text_of
    from underwriting_primary_references import archive_url
    source = raw.decode('utf-8', errors='replace')
    lower = source.lower()
    result = {}
    for match in re.finditer(r'<a\b[^>]*\bhref\s*=\s*["\']([^"\']+)["\'][^>]*>.*?</a>', source, re.I | re.S):
        anchor = text_of(match[0])
        title = anchor
        if len(re.findall(r'[A-Za-z]{2,}', anchor)) < 4:
            start = lower.rfind('<tr', max(0, match.start()-15000), match.start())
            end = lower.find('</tr>', match.end(), match.end()+15000)
            if start < 0 or end < 0:
                continue
            row = source[start:end+5]
            targets = set(re.findall(r'\bhref\s*=\s*["\']([^"\']+)["\']', row, re.I))
            if targets != {match[1]} or len(text_of(row)) > 2000:
                continue  # An outer row cannot lend another exhibit its role.
            title = text_of(row)
        role = _role(title)
        if not role:
            continue
        url = archive_url(match[1], parent['source_url'], cik)
        if url == urldefrag(parent['source_url'])[0]:
            continue  # A report's own financial contents links are not attachments.
        if (not url or urlparse(url).path.rsplit('/', 1)[0] !=
                urlparse(parent['source_url']).path.rsplit('/', 1)[0]
                or urlparse(match[1]).fragment):
            raise ValueError('Financial attachment must keep the same issuer and accession')
        if url in result and len(result[url]['reference_text']) >= len(title):
            continue
        result[url] = {'source_url': url, 'reference_text': title, 'financial_role': role,
                       'parent_metadata': parent}
    return list(result.values())


def _declared_financial_exhibits(raw):
    """Explicit cover descriptions, not exhibit numbers or event metadata."""
    from underwriting_evidence import primary_text, text_of
    body = text_of(primary_text(raw))
    marks = list(re.finditer(r'\bExhibit\s+(\d{1,3}\.\d{1,3})\b', body, re.I))
    declared = {}
    for i, match in enumerate(marks):
        title = body[match.end():marks[i+1].start() if i+1 < len(marks) else len(body)]
        title = re.split(r'\bSIGNATURES?\b|\bINDEX OF EXHIBITS\b', title, maxsplit=1, flags=re.I)[0].strip()
        if len(title) > 1800 or re.search(r'\b(?:news|press)\s+release\b|\bdividend\b', title, re.I):
            continue
        role = _role(title, allow_report=True)
        if role is None or not _reference_period(title):
            continue
        number = match[1]
        value = {'reference_text': title, 'financial_role': role}
        if number in declared and declared[number] != value:
            raise ValueError('Conflicting explicit cover financial exhibit descriptions')
        declared[number] = value
    return declared


def _indexed_financial_links(raw, parent, cik, issuer, declared):
    """Join a cover's named exhibit to its exact official filing-index member."""
    from underwriting_evidence import primary_text, text_of
    from underwriting_primary_references import archive_url
    if len(raw) > 20_000_000:
        raise ValueError('Foreign filing index exceeds the existing source size bound')
    source = primary_text(raw)
    body = text_of(source)
    ciks = {str(int(c)) for c in re.findall(r'\bCIK\s*:?\s*(\d+)\b', body, re.I)}
    accessions = set(re.findall(r'\bSEC Accession No\.\s*(\d{10}-\d{2}-\d{6})\b', body, re.I))
    forms = set(re.findall(r'\bForm\s+(6-K(?:/A)?)\b', body, re.I))
    filed = re.findall(r'\bFiling Date\s+(\d{4}-\d{2}-\d{2})\b', body, re.I)
    if (ciks != {str(int(cik))} or issuer not in _issuer_text(body)
            or accessions != {parent['accession']} or forms != {parent['form']}
            or filed != [parent['filed']]):
        raise ValueError('Official financial filing index must match cover issuer, accession, form and filing date')
    index_url = parent['source_url'].rsplit('/', 1)[0]+'/'+parent['accession']+'-index.html'
    def member_url(cell):
        links = re.findall(r'\bhref\s*=\s*["\']([^"\']+)["\']', cell, re.I)
        urls = {archive_url(link, index_url, cik) for link in links}
        if len(urls) != 1 or None in urls or any(urlparse(link).fragment for link in links):
            raise ValueError('Explicit financial index member has an unsafe or ambiguous source path')
        url = next(iter(urls))
        if (urlparse(url).path.rsplit('/', 1)[0] != urlparse(index_url).path.rsplit('/', 1)[0]
                or text_of(cell) != url.rsplit('/', 1)[1]):
            raise ValueError('Explicit financial index member must keep its exact same-filing filename')
        return url
    result, primary = {}, []
    for row in re.findall(r'<tr\b[^>]*>(.*?)</tr>', source, re.I | re.S):
        cells = re.findall(r'<td\b[^>]*>(.*?)</td>', row, re.I | re.S)
        if len(cells) != 5:
            continue
        kind = text_of(cells[3]).upper()
        if kind == parent['form']:
            primary.append(member_url(cells[2]))
            continue
        if not kind.startswith('EX-') or kind[3:] not in declared:
            continue
        number, url = kind[3:], member_url(cells[2])
        if number in result:
            raise ValueError('Explicit financial index exhibit type must be unique')
        result[number] = {'source_url': url, **declared[number], 'parent_metadata': parent,
            'referenced_by': {'source_url': index_url, 'content_hash': hashlib.sha256(raw).hexdigest(),
                              'filed': parent['filed']}}
    selected = [r['source_url'] for r in result.values()]
    if (primary != [parent['source_url']] or set(result) != set(declared)
            or parent['source_url'] in selected or len(set(selected)) != len(selected)):
        raise ValueError('Explicit financial index must bind its exact primary cover and unique exhibit members')
    return list(result.values())


@bounded_sources
def collect_foreign_financials(submissions, cik, as_of, fetch, *, budget=None):
    """Collect complete current-day and formal annual source pairs, or stay held.

    The caller must reuse this budget for any additional reference helpers.
    No provider or model call is made, and no cached report is stamped current.
    """
    from underwriting_evidence import document_record, primary_text, registered_securities, text_of
    from valuation_earnings import foreign_reporting_period
    budget = budget if budget is not None else source_budget()
    parents = _current_covers(submissions, cik, as_of)
    issuer = _issuer_text(submissions['name'])
    references, covers, indexes = {}, [], []
    for parent in parents:
        raw = budget.fetch(parent['source_url'], 0, fetch)
        if len(raw) > 20_000_000:
            raise ValueError('Foreign primary cover exceeds the existing source size bound')
        if issuer not in _issuer_text(text_of(primary_text(raw))):
            raise ValueError('Foreign primary cover issuer name mismatch')
        content_hash = hashlib.sha256(raw).hexdigest()
        securities = registered_securities(primary_text(raw))
        if any(row['issuer_cik'] != str(int(cik)) for row in securities):
            raise ValueError('Foreign primary registration issuer CIK mismatch')
        covers.append({**parent, 'content_hash': content_hash,
                       **({'registered_securities': securities} if securities else {})})
        linked = _financial_links(raw, parent, cik)
        if not linked and parent['form'].startswith('6-K'):
            declared = _declared_financial_exhibits(raw)
            if declared:
                index_url = parent['source_url'].rsplit('/', 1)[0]+'/'+parent['accession']+'-index.html'
                index_raw = budget.fetch(index_url, 0, fetch)
                linked = _indexed_financial_links(index_raw, parent, cik, issuer, declared)
                indexes.append({'source_url': index_url, 'content_hash': hashlib.sha256(index_raw).hexdigest(),
                                'accession': parent['accession'], 'filed': parent['filed']})
                for reference in linked:
                    reference['cover_referenced_by'] = {'source_url': parent['source_url'],
                        'content_hash': content_hash, 'filed': parent['filed']}
        for reference in linked:
            reference.setdefault('referenced_by', {'source_url': parent['source_url'],
                'content_hash': content_hash, 'filed': parent['filed']})
            references[reference['source_url']] = reference
    if len(references) > 4:
        raise ValueError('Complete financial attachments exceed the shared child reference capacity')
    documents = {}
    statements = {}
    roles = {'annual': set(), 'current': set()}
    ordered = sorted(references.values(), key=lambda row: row['financial_role'] != 'financial_statements')
    for reference in ordered:
        parent = reference['parent_metadata']
        raw = budget.fetch(reference['source_url'], 1, fetch)
        source = primary_text(raw)
        body = text_of(source)
        if issuer not in _issuer_text(body):
            raise ValueError('Foreign financial attachment issuer name mismatch')
        binding = None
        try:
            period = foreign_reporting_period(raw, as_of)
        except ValueError:
            if reference['financial_role'] != 'management_discussion':
                raise
            period, binding = _paired_management_period(body, reference, statements, as_of)
        title_period = _reference_period(reference['reference_text'])
        if not title_period or period != title_period or period > parent['filed']:
            raise ValueError('Financial attachment title and source reporting periods must agree before filing')
        if not parent['form'].startswith('6-K') and period != parent['reported_event_date']:
            raise ValueError('Annual financial attachment does not match its formal reporting period')
        document = document_record(reference['source_url'], raw, (), prefer_complete=True)
        if document.get('coverage') != 'complete_requested_primary_document' or document['contexts'] != [body]:
            raise ValueError('A complete bounded financial source is required; selected windows are insufficient')
        document.update(form=parent['form'], filed=parent['filed'], accession=parent['accession'],
            period=period, reported_event_date=parent['reported_event_date'],
            issuer_cik=str(int(cik)), document_kind='foreign_financial_attachment',
            financial_role=reference['financial_role'], referenced_by=reference['referenced_by'],
            reference_text=reference['reference_text'], extracted_text_sha256=hashlib.sha256(body.encode()).hexdigest())
        if reference.get('cover_referenced_by'):
            document['cover_referenced_by'] = reference['cover_referenced_by']
        if binding is not None:
            document['financial_statement_period_binding'] = dict(binding)
        if reference['financial_role'] == 'financial_statements':
            statements[(parent['source_url'],period)] = {
                'document_id':document['id'], 'source_url':document['source_url'],
                'content_hash':document['content_hash'], 'period':period}
        documents[reference['source_url']] = document
        roles['current' if parent['form'].startswith('6-K') else 'annual'].add(reference['financial_role'])
    required = {'financial_statements', 'management_discussion'}
    return [documents[url] for url in references], {'status': 'complete_current_financial_sources' if all(required <= r for r in roles.values())
                       else 'current_financial_sources_unresolved',
        'issuer_cik': str(int(cik)), 'covers': covers, 'roles': {k: sorted(v) for k, v in roles.items()},
        **({'financial_indexes': indexes} if indexes else {}),
        'reference_budget': budget.snapshot(), 'economic_approval': False,
        'native_admission_verified': False, 'financial_or_share_assumptions_selected': False}
