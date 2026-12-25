"""Bounded acquisition-target evidence discovered from primary issuer disclosures.

Models choose search terms, never network destinations. SEC identities, parent
acquisition text and source hashes bind the additional evidence. Target shares
never inherit the parent's listing or split basis.
"""
from __future__ import annotations

import copy
import hashlib
import re
from urllib.parse import urlencode

from underwriting_contract import digest, require
from underwriting_foreign_financials import bounded_sources, source_budget


def name_tokens(name):
    stop = {'inc','incorporated','corp','corporation','company','companies','co','ltd','limited','plc','holdings','group','the'}
    return [x for x in re.findall(r'[a-z0-9]+', name.lower()) if x not in stop]


def _parent_documents(packet):
    """Related financials cannot establish their own link to the parent."""
    cik = packet.get('cik')
    discovery = (packet.get('source_discovery') or {}).get('source_url') or ''
    match = re.search(r'/CIK(\d+)\.json(?:$|\?)', discovery, re.I)
    if match:
        cik = match.group(1)
    for document in packet.get('documents') or []:
        if document.get('issuer_ticker') not in (None, '', packet.get('ticker')):
            continue
        source = document.get('source_url') or ''
        owner = re.search(r'/Archives/edgar/data/(\d+)/', source, re.I)
        if owner and str(cik).isdigit() and int(owner.group(1)) != int(cik):
            continue
        yield document


def _acquisition_name_pattern(name):
    tokens = name_tokens(name)
    if not tokens:
        return None
    # Generic issuer stems need their legal name, not a common financial noun.
    # Distinctive names still support the source's ordinary shortened spelling.
    generic = {'target','financial','institutions','liquidity','services','capital',
               'investment','investments','international','technology','technologies',
               'bank','banks','national','global','systems','resources'}
    if all(token in generic for token in tokens):
        tokens = re.findall(r'[a-z0-9]+', name.lower())
    return r'\b'+r'\W+'.join(re.escape(token) for token in tokens)+r'\b'


def acquisition_binding(packet, name):
    """Return the exact parent passage naming an acquired business as object.

    Nearby transaction words do not establish the target role: a seller,
    lender, share repurchase or hypothetical acquisition is not that link.
    """
    phrase = _acquisition_name_pattern(name)
    if not phrase:
        return None
    interest = (r'(?:(?:all|substantially\s+all)\s+)?(?:of\s+)?(?:the\s+)?'
                r'(?:(?:outstanding|issued|remaining|common)\s+){0,3}'
                r'(?:shares|stock|equity|assets|business)(?:\s+interests)?\s+(?:of|in)\s+')
    prefix = (r'\b(?:acquire[ds]?|acquiring|purchase[ds]?|purchasing)\s+(?:'+interest+r')?'
              r'|\b(?:acquisition|purchase)\s+of\s+(?:'+interest+r')?'
              r'|\bpending\s+acquisition\s+(?:of\s+)?')
    pattern = re.compile(r'(?:'+prefix+r')(?:the\s+)?'+phrase, re.I)
    for document in _parent_documents(packet):
        for index, context in enumerate(document.get('contexts') or []):
            for match in pattern.finditer(context):
                # Negation or a conditional proposal immediately before the
                # transaction cannot turn into a completed/committed purchase.
                before = context[max(0,match.start()-100):match.start()]
                clause = re.split(r'[;.!?\n]', before)[-1]
                if re.search(r'\b(?:not|never|no|may|might|could|would|if|without)\b', clause, re.I):
                    continue
                return {'document_id':document.get('id'),
                        'source_url':document.get('source_url'),
                        'content_hash':document.get('content_hash'),
                        'context_index':index,'start':match.start(),'end':match.end(),
                        'quote':context[match.start():match.end()]}
    return None


def acquisition_mentioned(packet, name):
    return acquisition_binding(packet, name) is not None


def validate_related_identity(packet):
    """Fail closed on wrongly linked frozen or recovered related evidence."""
    related = packet.get('related_issuers') or {}
    for ticker, metadata in related.items():
        binding = acquisition_binding(packet, metadata.get('company') or '')
        require(binding is not None, 'Primary parent evidence does not identify this acquisition: '+ticker)
        if metadata.get('parent_transaction_binding') is not None:
            require(metadata['parent_transaction_binding'] == binding,
                    'Parent acquisition source binding changed: '+ticker)
    for row in (packet.get('documents') or [])+(packet.get('observations') or []):
        issuer = row.get('issuer_ticker')
        require(not issuer or issuer == packet.get('ticker') or issuer in related,
                'Unknown related-issuer evidence scope')



_TRANSACTION_PAYMENT_FIELD = 'completed_acquisition_cash_consideration_paid'


def _transaction_party(text, company):
    """A named legal entity's own definition, never an inferred ticker alias."""
    phrase = _acquisition_name_pattern(company)
    if not phrase:
        return None
    found = []
    for start in re.finditer(phrase, text, re.I):
        match = re.match(r'(?P<entity>[^;()]{1,180}?),\s+a\s+[A-Za-z ]{1,60}?\s+corporation\s*'
                         r'\(\s*[“"]\s*(?P<alias>[A-Za-z][A-Za-z0-9 ]{0,30}?)\s*[”"]\s*\)',
                         text[start.start():start.start()+300])
        if match and name_tokens(match['entity']) == name_tokens(company):
            found.append((match['alias'].strip(), match[0]))
    return found[0] if len(found) == 1 else None


def _transaction_item(text, number, title):
    heading = list(re.finditer(r'\bItem\s+'+re.escape(number)+r'\.\s+'+re.escape(title)+r'\.', text, re.I))
    if len(heading) != 1:
        return ''
    start = heading[0].end()
    # References to the same item are not new sections. Any different item
    # boundary closes this one, including titles outside this adapter's grammar.
    following = next((m for m in re.finditer(r'\bItem\s+(\d+\.\d+)\.\s+[A-Z]', text[start:])
                      if m[1] != number), None)
    return text[start:start+following.start()] if following else text[start:]


def completed_transaction_cash_observations(parent, target, *, reported_period=False):
    """Bind only reported paid cash consideration in a complete executed 8-K.

    This is a cumulative transaction flow reported by the filing date, not a
    new balance sheet, exact settlement date, remaining funding cap, or an
    assumption about any acquired facility. No additional source is fetched.
    """
    from datetime import datetime, date
    from decimal import Decimal
    from urllib.parse import urlsplit
    if parent.get('currency') != 'USD' or target.get('currency') != 'USD':
        return []
    if not acquisition_binding(parent, target.get('company') or ''):
        return []
    cik = str(target.get('cik') or '')
    if not cik.isdigit():
        return []
    out = []
    for source in target.get('documents') or []:
        if (source.get('form') != '8-K' or source.get('document_kind') != 'material_transaction_disclosure'
                or source.get('coverage') != 'complete_requested_primary_document'
                or not re.fullmatch(r'[0-9a-f]{64}', str(source.get('content_hash') or ''))):
            continue
        url = urlsplit(source.get('source_url') or '')
        path = re.fullmatch(r'/Archives/edgar/data/(\d+)/(\d{18})/[A-Za-z0-9_.-]+\.html?', url.path)
        securities = source.get('registered_securities') or []
        if (url.scheme != 'https' or url.netloc != 'www.sec.gov' or url.query or url.fragment or not path
                or int(path[1]) != int(cik)
                or not re.fullmatch(r'\d{10}-\d{2}-\d{6}', str(source.get('accession') or ''))
                or path[2] != str(source.get('accession') or '').replace('-', '')
                or not securities or any(not str(s.get('issuer_cik') or '').isdigit()
                    or int(s['issuer_cik']) != int(cik) for s in securities)
                or not any(s.get('symbol') == target.get('ticker') for s in securities)):
            continue
        contexts = source.get('contexts') or []
        if len(contexts) != 1 or not isinstance(contexts[0], str):
            continue
        text = contexts[0]
        payer = _transaction_party(text, parent.get('company') or '')
        acquired = _transaction_party(text, target.get('company') or '')
        if not payer or not acquired or payer[0] == acquired[0]:
            continue
        p, t = re.escape(payer[0]), re.escape(acquired[0])
        subs = list(re.finditer(r'\band a wholly owned subsidiary of '+p+r'\s*'
                               r'\(\s*[“"]\s*([A-Za-z][A-Za-z0-9 ]{0,30}?)\s*[”"]\s*\)', text))
        if len(subs) != 1:
            continue
        sub = re.escape(subs[0][1].strip())
        completion = _transaction_item(text, '2.01', 'Completion of Acquisition or Disposition of Assets')
        control = _transaction_item(text, '5.01', 'Changes in Control of Registrant')
        closed = list(re.finditer(r'\bon\s+([A-Z][a-z]+ \d{1,2}, \d{4}),\s+'+sub+
                                 r'\s+merged with and into\s+'+t+r'\b(.{0,700}?)\.\s+'
                                 r'The Merger was completed\b', completion))
        paid = list(re.finditer(r'The aggregate consideration paid by '+p+r'(?: and '+sub+r')? '
                               r'in connection with the acquisition of control of '+t+r' was '
                               r'(approximately )?\$(\d{1,3}(?:,\d{3})+|\d+)(\.\d{2})?, which '+p+
                               r' funded from cash on hand and available cash resources\.', control))
        if len(closed) != 1 or len(paid) != 1:
            continue
        closed, paid = closed[0], paid[0]
        prefixes = (completion[max(0, closed.start()-100):closed.start()],
                    control[max(0, paid.start()-100):paid.start()])
        if (any(re.search(r'\b(?:if|not|never|would|could|might|expected|expects|hypothetical|illustration|illustrative)\b|\bpro\s+forma\b', prefix, re.I)
                for prefix in prefixes)
                or not re.search(r'\bwith '+t+r' continuing as the surviving corporation and a wholly owned subsidiary of '+p+r'\b', closed[2])):
            continue
        try:
            event = datetime.strptime(closed[1], '%B %d, %Y').date()
            filed = date.fromisoformat(source.get('filed') or '')
            baseline = date.fromisoformat((parent.get('latest_report') or {}).get('period') or parent['financial_period'])
            as_of = date.fromisoformat(parent['as_of'])
        except (ValueError, KeyError, TypeError):
            continue
        if not event <= filed <= as_of:
            continue
        if reported_period:
            from valuation_acv import closing_quarter
            if not closing_quarter(parent) or not event <= filed <= baseline:
                continue
        elif event <= baseline:
            continue
        token = paid[2]+(paid[3] or '')
        amount = Decimal(token.replace(',', ''))
        if not amount.is_finite() or amount <= 0:
            continue
        binding = {'payer_ticker':parent['ticker'], 'target_ticker':target['ticker'],
                   'transaction_completion_date':event.isoformat(), 'source_url':source['source_url'],
                   'document_hash':source['content_hash'], 'numeric_token':token}
        out.append({'id':'transaction_cash_'+digest(binding)[:24], 'value':float(amount), 'unit':'USD',
                    'period':filed.isoformat(), 'measurement_type':'flow', 'field':_TRANSACTION_PAYMENT_FIELD,
                    'source_kind':'primary', 'source_url':source['source_url'], 'document_hash':source['content_hash'],
                    'source_issuer_ticker':target['ticker'], 'payer_ticker':parent['ticker'], 'target_ticker':target['ticker'],
                    'transaction_completion_date':event.isoformat(), 'payment_date':None,
                    'reported_approximate':bool(paid[1]), 'numeric_token':token,
                    'scope':parent['company']+' and its wholly owned merger subsidiary: consideration reported paid for '+target['company'],
                    'locator':'Item 5.01 aggregate consideration paid; Item 2.01 completed merger; Introductory Note party definitions',
                    'source_quote':paid[0], 'completion_quote':closed[0], 'payer_identity_quote':payer[1],
                    'target_identity_quote':acquired[1],
                    'currency_basis':'Same verified parent and target USD reporting currency and source dollar symbol',
                    'flow_timing':'Cumulative consideration reported paid by filing date; exact payment date unspecified',
                    'claim_scope':'Reported consideration only; not total acquisition funding or a liability cap'})
    # Multiple disclosures cannot create duplicate payments or silently choose
    # between changed amounts. Unsupported ambiguity remains unstructured.
    groups = {}
    for row in out:
        key = (row['payer_ticker'], row['target_ticker'], row['transaction_completion_date'])
        groups.setdefault(key, []).append(row)
    return [rows[0] for rows in groups.values() if len(rows) == 1]


def merge_related_packet(parent, target):
    binding = acquisition_binding(parent,target.get('company') or '')
    require(binding is not None, 'Primary parent evidence does not identify this acquisition')
    require(target.get('currency') == parent.get('currency'), 'Related issuer requires an explicit reporting-currency bridge')
    require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,30}',target.get('ticker') or ''), 'Unsafe related issuer')
    result = copy.deepcopy(parent)
    ticker = target['ticker']
    result.setdefault('related_issuers', {})[ticker] = {k:target.get(k) for k in ('company','cik','latest_report','evidence_hash','source_hash')}
    result['related_issuers'][ticker]['parent_transaction_binding'] = binding
    if target.get('facts_provenance'):
        result['related_issuers'][ticker]['facts_provenance'] = copy.deepcopy(target['facts_provenance'])
    known = {o['id'] for o in result['observations']}
    for point in target['observations']:
        if point.get('unit') == 'shares':
            continue
        point = copy.deepcopy(point)
        point.update(id='related_'+ticker+'_'+point['id'], issuer_ticker=ticker)
        require(point['id'] not in known, 'Related observation collision')
        known.add(point['id'])
        result['observations'].append(point)
    existing = {d['id']:d for d in result['documents']}
    for document in target['documents']:
        if document['id'] in existing:
            require(existing[document['id']]['content_hash'] == document['content_hash'], 'A primary document changed')
            continue
        result['documents'].append({**copy.deepcopy(document),'issuer_ticker':ticker})
    if target.get('collection_errors'):
        result.setdefault('collection_errors', []).extend(
            {**copy.deepcopy(error), 'issuer_ticker':ticker} for error in target['collection_errors'])
    if target.get('primary_reference_usage'):
        result['primary_reference_usage'] = copy.deepcopy(target['primary_reference_usage'])
    transaction_flows = completed_transaction_cash_observations(parent, target)
    for point in transaction_flows:
        existing_point = next((o for o in result['observations'] if o['id'] == point['id']), None)
        require(existing_point is None or existing_point == point, 'Transaction cash observation collision')
        if existing_point is None:
            result['observations'].append(point)
    binding = {'parent_evidence_hash':parent['evidence_hash'], 'related_issuers':result['related_issuers']}
    if transaction_flows:
        binding['completed_transaction_cash_observations'] = transaction_flows
    result['evidence_hash'] = digest(binding)
    from underwriting_evidence import evidence_readiness
    result['readiness'] = evidence_readiness(result,require_documents=True)
    result['packet_hash'] = digest({k:v for k,v in result.items() if k != 'packet_hash'})
    return result



def _require_requested_transaction_cash(packet, gaps, *, reconciled=None):
    """An explicit missing-payment request must improve before another call."""
    if not any(g.get('code') == 'unbound_post_baseline_acquisition_cash_payment' for g in gaps):
        return packet
    documents = {d.get('source_url'):d for d in packet.get('documents') or []}
    bound = [o for o in packet.get('observations') or [] if o.get('field') == _TRANSACTION_PAYMENT_FIELD
             and o.get('payer_ticker') == packet.get('ticker') and o.get('source_kind') == 'primary'
             and documents.get(o.get('source_url'),{}).get('content_hash') == o.get('document_hash')]
    if reconciled:
        from valuation_acv import closing_quarter
        historical = reconciled['reported_payment']
        require(closing_quarter(packet) and not bound and historical['payer_ticker'] == packet['ticker']
                and historical['document_hash'] == documents[historical['source_url']]['content_hash']
                and packet['related_issuers']['ACVA']['reported_transaction'] == reconciled,
                'Historical merger payment must be reconciled once in the first consolidated period')
        return packet
    if not bound:
        packet.setdefault('collection_errors', []).append({
            'source':'requested_primary_disclosure', 'source_url':'',
            'error':'Requested completed acquisition cash payment is not uniquely bound to a current frozen primary disclosure'})
        from underwriting_evidence import evidence_readiness
        packet['readiness'] = evidence_readiness(packet,require_documents=True)
        packet['packet_hash'] = digest({k:v for k,v in packet.items() if k != 'packet_hash'})
    return packet


@bounded_sources
def collect_target(root, ticker, cik, as_of, currency, keywords=(), client=None, *, fact_source="companyfacts", current_submissions=None):
    from sec_client import SecClient
    from underwriting_evidence import EXTRA_TAGS, _observation, document_record, filing_bytes
    client = client or SecClient(max_attempts=2)
    require(str(cik).isdigit(), 'SEC issuer identity must be numeric')
    base = f'https://data.sec.gov/api/xbrl/companyfacts/CIK{int(cik):010d}.json'
    require(fact_source in ('companyfacts','filing_inline'), 'Unknown related primary fact source')
    if current_submissions is not None:
        profile = source_budget().owner_profile(str(cik))
        require(fact_source == 'filing_inline' and isinstance(current_submissions, dict) and
                profile and profile.get('id') == 'CPRT-owner-20261111-v3' and
                profile.get('target_cik') == str(cik) and current_submissions.get('tickers') == [] and
                isinstance(current_submissions.get('tickers'), list),
                'Current retained target submissions require their exact owner scope')
        raw = {}
        submission = copy.deepcopy(current_submissions)
    else:
        raw = client.get_json(base,timeout=30) if fact_source == 'companyfacts' else {}
        submission = client.get_json(f'https://data.sec.gov/submissions/CIK{int(cik):010d}.json',timeout=30)
    if keywords or fact_source == 'filing_inline':
        submitted = str(submission.get('cik') or '')
        require(submitted.isdigit() and int(submitted)==int(cik),
                'Requested related submissions issuer CIK mismatch')
        require(name_tokens(submission.get('name') or ''),
                'Requested related submissions issuer name is missing')
        if fact_source == 'companyfacts':
            reported = str(raw.get('cik') or '')
            require(reported.isdigit() and int(reported)==int(cik),
                    'Requested related companyfacts issuer CIK mismatch or missing')
            require(isinstance(raw.get('entityName'),str) and name_tokens(raw['entityName'])
                    and name_tokens(raw['entityName'])==name_tokens(submission['name']),
                    'Requested related primary issuer names disagree or are missing')
    recent = submission['filings']['recent']
    selected = {}
    for i,form in enumerate(recent['form']):
        if form in ('10-K','10-Q','20-F','40-F','6-K') and form not in selected and recent['filingDate'][i] <= as_of:
            selected[form] = i
    documents, formal_sources, filed_observations, filing_proofs = [], [], [], []
    foreign = next((form for form in selected if form in ('10-K','20-F','40-F')), None) in ('20-F','40-F')
    require(not foreign or fact_source == 'companyfacts','Filing-native related facts require domestic SEC forms')
    for form,i in list(selected.items())[:3]:
        filename = recent['primaryDocument'][i]
        require(re.fullmatch(r'[A-Za-z0-9_.-]+',filename), 'Unsafe SEC document path')
        accession = recent['accessionNumber'][i]
        url = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-','')}/{filename}"
        try:
            filing_raw = (source_budget().fetch(url,0,
                lambda value:client.get_bytes(value,timeout=40))
                if foreign else filing_bytes(root,ticker,accession,client,url))
            doc = document_record(url,filing_raw,keywords,form=form,prefer_complete=fact_source == 'filing_inline')
            period = recent['reportDate'][i]
            if form == '6-K':
                from valuation_earnings import foreign_reporting_period
                period = foreign_reporting_period(filing_raw,as_of)
                doc['reported_event_date'] = recent['reportDate'][i]
            doc.update(form=form,filed=recent['filingDate'][i],period=period)
            if fact_source == 'filing_inline':
                from underwriting_filing_facts import filing_monetary_observations
                points, proof = filing_monetary_observations(filing_raw,url,cik=cik,name=submission['name'],
                    form=form,period=doc['period'],filed=doc['filed'],as_of=as_of,currency=currency)
                filed_observations.extend(points);filing_proofs.append(proof)
            documents.append(doc)
            formal_sources.append({'source_url':url,'raw':filing_raw,'filed':doc['filed'],'form':form})
        except (OSError,ValueError):
            if not foreign:
                raise
            from underwriting_foreign_financials import collect_foreign_financials
            documents, proof = collect_foreign_financials(submission,cik,as_of,
                lambda value:client.get_bytes(value,timeout=40))
            require(proof['status']=='complete_current_financial_sources', 'Related foreign financial attachments remain unresolved')
            break
    require(documents, 'Related issuer primary reports are unavailable')
    # Transaction dates never become the target's financial reporting period.
    latest = max(documents,key=lambda d:(d['period'],d['filed']))
    reference_errors = []
    if keywords:
        from underwriting_primary_references import collect_requested_documents
        # Foreign attachment bytes already fetched in this collection scope are
        # reused; another helper cannot obtain a fresh reference allowance.
        known_sources = {source['source_url'] for source in formal_sources}
        if foreign:
            for document in documents:
                if document['source_url'] in known_sources:
                    continue
                raw_source = source_budget().fetch(document['source_url'],1,
                    lambda value:client.get_bytes(value,timeout=40))
                require(hashlib.sha256(raw_source).hexdigest()==document['content_hash'],
                        'Related primary source hash changed')
                formal_sources.append({'source_url':document['source_url'],'raw':raw_source,
                                       'filed':document.get('filed')})
        additional, reference_errors = collect_requested_documents(submission,cik,as_of,formal_sources,
            keywords,lambda value:client.get_bytes(value,timeout=40),require_all_citations=True)
        existing = {document['id']:document for document in documents}
        for document in additional:
            previous = existing.get(document['id'])
            if previous is not None:
                require(previous['content_hash']==document['content_hash'],
                        'A related primary disclosure changed')
                if document.get('coverage')=='complete_requested_primary_document':
                    previous.update(contexts=document['contexts'],coverage=document['coverage'])
            else:
                documents.append(document)
                existing[document['id']] = document
            if document.get('coverage') not in ('complete_requested_primary_document','complete_quarterly_filing'):
                reference_errors.append({'source':'requested_primary_reference',
                    'source_url':document['source_url'],
                    'error':'Complete requested related document exceeds bounded context capacity or lacks complete source coverage'})
    observations = {point['id']:point for point in filed_observations}
    for tag,concept in raw.get('facts',{}).get('us-gaap',{}).items():
        if tag not in EXTRA_TAGS:
            continue
        for point in concept.get('units',{}).get(currency,[]):
            if (point.get('form') not in ('10-K','10-Q','20-F','40-F','6-K') or point.get('filed','') > as_of
                    or point.get('end','9999') > as_of
                    or point.get('end','') < str(int(as_of[:4])-2)+'-01-01'):
                continue
            row = _observation({'field':tag,'value':point['val'],'period':point['end'],'start':point.get('start'),
                  'currency':currency,'filed':point['filed'],'form':point['form'],'tag':tag,'source_kind':'primary',
                  'source_url':base,'locator':tag+'; '+point.get('accn',''),'scope':ticker+' acquisition target'})
            observations[row['id']] = row
    require(observations, 'Related issuer monetary observations are unavailable in the parent reporting currency')
    target = {'ticker':ticker,'cik':str(cik),'company':submission.get('name') or raw.get('entityName'), 'currency':currency, 'status':'ready',
              'as_of':as_of,'latest_report':{k:latest[k] for k in ('period','filed','source_url')},
              'observations':list(observations.values()),'documents':documents}
    if fact_source == 'filing_inline':
        target['facts_provenance'] = {'method':'filing_inline','companyfacts_used':False,'filings':filing_proofs}
    if reference_errors:
        from underwriting_named_sources import NOTE_SOURCES
        target['collection_errors'] = reference_errors
        if any(error['source'] not in NOTE_SOURCES for error in reference_errors):
            target['status'] = 'evidence_gap'
    if any(source_budget().snapshot()['counts']):
        target['primary_reference_usage'] = source_budget().snapshot()
    target['source_hash'] = digest({'observations':target['observations'],'latest_report':target['latest_report'],
                                    'documents':[(d['source_url'],d['content_hash']) for d in documents],
                                    **({'collection_errors':reference_errors} if reference_errors else {}),
                                    **({'facts_provenance':target['facts_provenance']} if 'facts_provenance' in target else {})})
    target['evidence_hash'] = digest({'source_hash':target['source_hash'],'contexts':[d['contexts'] for d in documents]})
    target['packet_hash'] = digest(target)
    return target


def _paid_parent_binding_revalidation(root, packet, target, previous, current, as_of):
    """A changed raw response needs a new binding, never a stale raw hash."""
    from underwriting_pipeline import read,pending_review_author
    from underwriting_contract import compile_contract
    from datetime import date
    try:
        if (not isinstance(previous,dict) or not isinstance(current,dict) or
                set(previous)!=set(current) or any(previous[k]!=current[k] for k in previous if k!='content_hash') or
                previous.get('content_hash')==current.get('content_hash') or
                any(re.fullmatch(r'[0-9a-f]{64}',str(x.get('content_hash') or '')) is None for x in (previous,current))):
            return None
        home=root.parent;work=home/'work';owner=read(home/'runtime-owner.json')
        if root.name!='data' or owner.get('repository')!='magis-capital-partners/single-stock-investments' or owner.get('purpose')!='local-codex-underwriting':
            return None
        state=read(work/'states/CPRT.json');progress=read(work/'progress/CPRT.json');pending=progress.get('pending_review')
        if state.get('handoff_hash') or progress.get('approved') or not pending:
            return None
        prior=read(work/'packets'/(str(state.get('packet_hash'))+'.json'))
        if (prior.get('ticker')!='CPRT' or prior.get('packet_hash')!=digest({k:v for k,v in prior.items() if k!='packet_hash'}) or
                not 0<=(date.fromisoformat(as_of)-date.fromisoformat(prior['as_of'])).days<=7 or
                acquisition_binding(prior,target['company'])!=previous):
            return None
        author,receipt=pending_review_author(root,work,'CPRT',prior,pending)
        if (any(type((receipt.get('usage') or {}).get(k)) is not int for k in ('input_tokens','output_tokens')) or
                digest(compile_contract(prior,author))!=pending.get('canonical_hash')):
            return None
        old=[d for d in _parent_documents(prior) if d.get('id')==previous['document_id']]
        new=[d for d in _parent_documents(packet) if d.get('id')==current['document_id']]
        if (len(old)!=1 or len(new)!=1 or old[0].get('content_hash')!=previous['content_hash'] or
                new[0].get('content_hash')!=current['content_hash'] or
                old[0].get('coverage')!='complete_requested_primary_document' or
                new[0].get('coverage')!='complete_requested_primary_document' or
                len(old[0].get('contexts') or [])!=1 or old[0]['contexts']!=new[0].get('contexts') or
                old[0].get('source_url')!=new[0].get('source_url') or
                not re.fullmatch(r'https://www\.sec\.gov/Archives/edgar/data/900075/\d{18}/[A-Za-z0-9_.-]+\.html?',current['source_url'])):
            return None
        return {'previous_binding':copy.deepcopy(previous),'current_binding':copy.deepcopy(current),
                'previous_packet_hash':prior['packet_hash'],'previous_paid_contract_hash':digest(author),
                'complete_extracted_parent_contexts_identical':True,
                'current_target_collection_and_current_packet_reassessment_required':True}
    except (OSError,ValueError,KeyError,TypeError):
        return None


def _retained_target_labels(root, packet, as_of):
    """Reuse a current normal evidence label; never assert a quoted listing alias."""
    if packet.get('ticker') != 'CPRT':
        return {}
    from underwriting_pipeline import read
    profile = source_budget().owner_profile('900075')
    if not profile or profile.get('id') != 'CPRT-owner-20261111-v3':
        return {}
    cik = profile['target_cik']
    policy = read(root/'_system/config/underwriting_policy.json')
    if ((policy.get('related_fact_sources') or {}).get('CPRT') or {}).get(cik) != 'filing_inline':
        return {}
    data = read(root/'_system/reference/market-data/valuation_fundamentals/CPRT.json')
    rows = [(ticker, metadata) for ticker, metadata in (data.get('underwriting_related_issuers') or {}).items()
            if isinstance(metadata, dict) and str(metadata.get('cik')) == cik]
    require(len(rows) <= 1, 'Ambiguous retained acquired-issuer labels')
    if not rows:
        return {}
    ticker, metadata = rows[0]
    require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,30}', ticker) and ticker != packet['ticker'],
            'Unsafe retained acquired-issuer label')
    path = root/'_system/reference/market-data/valuation_related_evidence'/(ticker+'.json')
    target = read(path)
    if not target or target.get('as_of') != as_of or target.get('status') != 'ready':
        return {}
    require(target.get('ticker') == ticker and str(target.get('cik')) == cik and
            target.get('currency') == packet.get('currency') and
            isinstance(target.get('company'), str) and name_tokens(target['company']) and
            name_tokens(target['company']) == name_tokens(metadata.get('company') or '') and
            all(isinstance(target.get(key), str) and re.fullmatch(r'[0-9a-f]{64}', target[key]) and
                target[key] == metadata.get(key) for key in ('source_hash','evidence_hash')) and
            target.get('packet_hash') == digest({key:value for key,value in target.items() if key != 'packet_hash'}),
            'Retained acquired-issuer source identity changed')
    binding = acquisition_binding(packet, target['company'])
    previous_binding=metadata.get('parent_transaction_binding')
    revalidation=(_paid_parent_binding_revalidation(root,packet,target,previous_binding,binding,as_of)
                  if binding!=previous_binding else None)
    require(binding is not None and (binding == previous_binding or revalidation is not None) and
            (target.get('facts_provenance') or {}).get('method') == 'filing_inline' and
            (target.get('facts_provenance') or {}).get('companyfacts_used') is False,
            'Retained acquired issuer needs its current primary parent binding')
    return {cik:{'ticker':ticker,'company':target['company'],'source_hash':target['source_hash'],
                 'evidence_hash':target['evidence_hash'],'as_of':as_of,
                 **({'parent_source_revalidation':revalidation} if revalidation else {})}}


def _historical_target_label_candidates(root, packet, as_of):
    """Recover an internal identifier for fresh discovery, never cached financials.

    The historical date and hashes stay historical. Fresh SEC identity and the
    normal current target collector must both succeed before evidence is merged.
    """
    from datetime import date
    from underwriting_pipeline import read
    if packet.get('ticker') != 'CPRT':
        return {}
    profile = source_budget().owner_profile('900075')
    if not profile or profile.get('id') != 'CPRT-owner-20261111-v3' or profile.get('target_cik') != '1637873':
        return {}
    cik = profile['target_cik']
    policy = read(root/'_system/config/underwriting_policy.json')
    if ((policy.get('related_fact_sources') or {}).get('CPRT') or {}).get(cik) != 'filing_inline':
        return {}
    data = read(root/'_system/reference/market-data/valuation_fundamentals/CPRT.json')
    rows = [(ticker, metadata) for ticker, metadata in (data.get('underwriting_related_issuers') or {}).items()
            if isinstance(metadata, dict) and str(metadata.get('cik')) == cik]
    require(len(rows) <= 1, 'Ambiguous historical acquired-issuer labels')
    if not rows:
        return {}
    ticker, metadata = rows[0]
    require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,30}', ticker) and ticker != packet['ticker'],
            'Unsafe historical acquired-issuer label')
    target = read(root/'_system/reference/market-data/valuation_related_evidence'/(ticker+'.json'))
    if not target or target.get('status') != 'ready':
        return {}
    try:
        previous_day, current_day = date.fromisoformat(target.get('as_of', '')), date.fromisoformat(as_of)
    except (TypeError, ValueError):
        return {}
    if not 0 < (current_day-previous_day).days <= 7:
        return {}
    prior_identity = target.get('identity_discovery') or {}
    require(target.get('ticker') == ticker and str(target.get('cik')) == cik and
            target.get('currency') == packet.get('currency') and
            isinstance(target.get('company'), str) and name_tokens(target['company']) and
            name_tokens(target['company']) == name_tokens(metadata.get('company') or '') and
            all(isinstance(target.get(key), str) and re.fullmatch(r'[0-9a-f]{64}', target[key]) and
                target[key] == metadata.get(key) for key in ('source_hash', 'evidence_hash')) and
            target.get('packet_hash') == digest({key:value for key,value in target.items() if key != 'packet_hash'}) and
            prior_identity.get('method') == 'primary_identity_with_retained_internal_evidence_label' and
            prior_identity.get('current_sec_tickers') == [] and
            prior_identity.get('internal_label_is_not_current_listing') is True and
            (target.get('facts_provenance') or {}).get('method') == 'filing_inline' and
            (target.get('facts_provenance') or {}).get('companyfacts_used') is False and
            acquisition_binding(packet, target['company']) is not None,
            'Historical acquired-issuer label requires original identity and a current parent acquisition binding')
    return {cik:{'ticker':ticker, 'company':target['company'], 'source_hash':target['source_hash'],
                 'evidence_hash':target['evidence_hash'], 'as_of':target['as_of']}}


def discover_historical_targets(packet, requested, as_of, client, parent_cik=None, *, retained_labels=None, historical_labels=None):
    """Resolve primary legal names when an acquired issuer left the ticker list.

    Search supplies candidate CIKs only. SEC submissions independently confirm
    exact legal name and CIK. Only CPRT may retain a verified internal evidence
    label when SEC explicitly reports no tickers. A recent historical label
    supplies discovery identity only; current financial sources are collected
    and validated normally, with the historical label date preserved.
    """
    names = []
    pattern = (r'\b([A-Z][A-Za-z0-9&.\'-]*(?:\s+[A-Z][A-Za-z0-9&.\'-]*){0,7}\s+'
               r'(?:Inc\.?|Corporation|Corp\.?|Limited|Ltd\.?|PLC|plc))(?=[\s,;(]|$)')
    for doc in packet.get('documents') or []:
        for context in doc.get('contexts') or []:
            for name in re.findall(pattern, context):
                tokens = name_tokens(name)
                if (tokens and tokens != name_tokens(packet.get('company') or '')
                        and re.search(r'\b'+re.escape(tokens[0])+r'\b', requested, re.I)
                        and acquisition_mentioned(packet, name) and tokens not in [name_tokens(n) for n in names]):
                    names.append(name)
    identities, seen = [], set()
    for name in names[:2]:
        query = 'https://efts.sec.gov/LATEST/search-index?' + urlencode({
            'q': '"'+name+'"', 'forms': '10-K,10-Q', 'dateRange': 'custom',
            'startdt': str(int(as_of[:4])-3)+'-01-01', 'enddt': as_of, 'from': 0, 'size': 20})
        result = client.get_json(query, timeout=30)
        ciks = []
        for hit in (result.get('hits') or {}).get('hits') or []:
            source = hit.get('_source') or {}
            if not source.get('file_date') or source['file_date'] > as_of:
                continue
            for cik in source.get('ciks') or []:
                if (str(cik).isdigit() and int(cik) not in ciks
                        and (not str(parent_cik).isdigit() or int(cik) != int(parent_cik))):
                    ciks.append(int(cik))
        for cik in ciks[:4]:
            url = f'https://data.sec.gov/submissions/CIK{cik:010d}.json'
            issuer = client.get_json(url, timeout=30)
            tickers = issuer.get('tickers') or []
            if not (str(issuer.get('cik') or '').isdigit() and int(issuer['cik']) == cik and cik not in seen
                    and name_tokens(issuer.get('name') or '') == name_tokens(name)
                    and acquisition_mentioned(packet, issuer['name'])):
                continue
            retained = (retained_labels or {}).get(str(cik))
            historical = (historical_labels or {}).get(str(cik))
            from datetime import date
            try:
                historical_age = (date.fromisoformat(as_of)-date.fromisoformat((historical or {}).get('as_of',''))).days
            except (ValueError,TypeError):
                historical_age = 0
            historical_label = (packet.get('ticker') == 'CPRT' and str(parent_cik) == '900075' and cik == 1637873 and
                                isinstance(issuer.get('tickers'), list) and issuer['tickers'] == [] and
                                isinstance(historical, dict) and 0 < historical_age <= 7 and
                                name_tokens(historical.get('company') or '') == name_tokens(issuer['name']))
            retained_label = (packet.get('ticker') == 'CPRT' and str(parent_cik) == '900075' and cik == 1637873 and
                              isinstance(issuer.get('tickers'), list) and issuer['tickers'] == [] and
                              isinstance(retained, dict) and retained.get('as_of') == as_of and
                              name_tokens(retained.get('company') or '') == name_tokens(issuer['name']))
            if len(tickers) == 1 and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,30}', tickers[0]):
                ticker = tickers[0]
            elif retained_label or historical_label:
                ticker = (retained if retained_label else historical)['ticker']
            else:
                continue
            if ticker == packet['ticker'] or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,30}', ticker):
                continue
            identity = {'ticker':ticker, 'cik_str':cik, 'title':issuer['name'],
                        'identity_discovery':{'method':'primary_legal_name_and_sec_submissions',
                                              'search_url':query,'source_url':url,'legal_name':name}}
            if retained_label or historical_label:
                retained = retained if retained_label else historical
                identity['identity_discovery'].update(method='primary_identity_with_retained_internal_evidence_label',
                    current_sec_tickers=[], internal_label_is_not_current_listing=True,
                    retained_source_hash=retained['source_hash'])
                if historical_label:
                    identity['identity_discovery'].update(
                        historical_label_as_of=historical['as_of'],
                        current_primary_identity_observed_as_of=as_of)
                if retained.get('parent_source_revalidation'):
                    identity['identity_discovery']['parent_source_revalidation']=copy.deepcopy(retained['parent_source_revalidation'])
                identity['_current_submissions'] = copy.deepcopy(issuer)
            identities.append(identity)
            seen.add(cik)
    return identities


def related_fact_source(root, parent_ticker, target_cik):
    """Only an explicit trusted source policy selects filing-owned facts."""
    from underwriting_pipeline import read
    policy=read(root/'_system/config/underwriting_policy.json')
    modes=policy.get('related_fact_sources') or {}
    require(isinstance(modes,dict),'Related fact-source policy must be a mapping')
    parent=modes.get(parent_ticker) or {}
    require(isinstance(parent,dict),'Parent fact-source policy must be a mapping')
    mode=parent.get(str(int(target_cik)),'companyfacts')
    require(mode in ('companyfacts','filing_inline'),'Unknown configured related primary fact source')
    return mode


@bounded_sources
def augment_requested_targets(root, packet, gaps, as_of, client=None):
    from sec_client import SecClient
    from underwriting_evidence import requested_keywords, source_fingerprint
    from underwriting_pipeline import read, write
    client = client or SecClient(max_attempts=2)
    from underwriting_source_profiles import configure_source_budget
    configure_source_budget(root,packet['ticker'])
    requested = ' '.join(str(g.get('detail') or '') for g in gaps).lower()
    if not re.search(r'acquisit|acquir|merger',requested):
        return _require_requested_transaction_cash(packet, gaps)
    if packet.get('primary_reference_usage'):
        source_budget().resume(packet['primary_reference_usage'])
    identities = client.get_json('https://www.sec.gov/files/company_tickers.json',timeout=30)
    parent_cik = (((read(root/'_system/portfolio/registry.json').get('holdings') or {})
                   .get(packet['ticker']) or {}).get('download') or {}).get('cik')
    candidates = []
    for identity in identities.values():
        tokens = name_tokens(identity.get('title') or '')
        if (tokens and str(identity.get('cik_str')).isdigit()
                and (not str(parent_cik).isdigit() or int(identity['cik_str']) != int(parent_cik))
                and re.search(r'\b'+re.escape(tokens[0])+r'\b',requested) and identity.get('ticker') != packet['ticker']
                and acquisition_mentioned(packet,identity['title'])):
            candidates.append(identity)
    from valuation_acv import closing_quarter, current_target, reconciliation
    consolidated_acv = closing_quarter(packet) and any(
        g.get('code') == 'unbound_post_baseline_acquisition_cash_payment' for g in gaps)
    if consolidated_acv:
        require(not candidates, 'Reconcile competing acquisition identities')
        candidates = [current_target(packet, client, source_budget().owner_profile('900075'), parent_cik, identities)]
    elif not candidates:
        retained = _retained_target_labels(root,packet,as_of)
        historical = _historical_target_label_candidates(root,packet,as_of) if not retained else {}
        candidates = discover_historical_targets(packet, requested, as_of, client, parent_cik,
            **({'retained_labels':retained} if retained else {}),
            **({'historical_labels':historical} if historical else {}))
    unique = {}
    for identity in candidates:
        unique.setdefault(str(int(identity['cik_str'])), identity)
    candidates = list(unique.values())
    reconciled = None
    for identity in candidates[:2]:
        mode = related_fact_source(root,packet['ticker'],identity['cik_str'])
        options = {'fact_source':mode} if mode != 'companyfacts' else {}
        if '_current_submissions' in identity:
            options['current_submissions'] = identity['_current_submissions']
        with source_budget().target_scope(packet['ticker'],str(identity['cik_str'])):
            target = collect_target(root,identity['ticker'],identity['cik_str'],as_of,packet['currency'],requested_keywords(gaps),client,**options)
        if identity.get('identity_discovery'):
            target['identity_discovery'] = identity['identity_discovery']
            target['packet_hash'] = digest({k:v for k,v in target.items() if k != 'packet_hash'})
        if consolidated_acv:
            reconciled = reconciliation(packet, target)
        packet = merge_related_packet(packet,target)
        if reconciled:
            packet['related_issuers']['ACVA']['reported_transaction'] = reconciled
            packet['evidence_hash'] = digest({'combined': packet['evidence_hash'], 'reported_transaction': reconciled})
        if any(source_budget().snapshot()['counts']):
            packet['primary_reference_usage'] = source_budget().snapshot()
        path = root/'_system/reference/market-data/valuation_related_evidence'/(target['ticker']+'.json')
        write(path,target)
    if candidates:
        path = root/'_system/reference/market-data/valuation_fundamentals'/(packet['ticker']+'.json')
        data = read(path)
        data['underwriting_related_issuers'] = packet['related_issuers']
        write(path,data)
        packet['input_fingerprint'] = source_fingerprint(root,packet['ticker'])
        packet['packet_hash'] = digest({k:v for k,v in packet.items() if k != 'packet_hash'})
    return _require_requested_transaction_cash(packet, gaps, reconciled=reconciled)


@bounded_sources
def refresh_related_sources(root, ticker, as_of):
    from underwriting_pipeline import read, write
    model = read(root/ticker/'research/valuation.json')
    related = (model.get('underwriting') or {}).get('related_issuers') or {}
    for symbol, metadata in list(related.items())[:2]:
        require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,30}',symbol), 'Unsafe linked issuer')
        path = root/'_system/reference/market-data/valuation_related_evidence'/(symbol+'.json')
        cached = read(path)
        # An acquired issuer can file after the morning refresh on the same day.
        # Recheck on each scheduled collection, just as for the parent issuer.
        try:
            target = collect_target(root,symbol,metadata['cik'],as_of,(model.get('economic_analysis') or {})['currency'])
        except (ValueError,OSError,KeyError,TypeError):
            write(path,{**cached,'source_hash':cached.get('source_hash') or metadata.get('source_hash'),
                        'status':'collection_failed','as_of':as_of})
            raise
        write(path,target)
