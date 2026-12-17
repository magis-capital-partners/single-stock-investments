// Offline only. See README.md for the saved inputs and the scope of each clock.
import {mkdirSync, readFileSync, readdirSync, writeFileSync} from 'node:fs';
import {join} from 'node:path';
import {gunzipSync} from 'node:zlib';
import {createHash} from 'node:crypto';
import {classifyAnnouncement} from '../../core.mjs';
import {filingText} from '../../worker.mjs';
import {changesFinancialStatements} from '../../financial-context.mjs';
import {applyFinancialNeed} from '../../financials-harvest.mjs';

const [input,output]=process.argv.slice(2);
if (!input||!output) throw Error('Provide the snapshot directory and a separate report directory');
mkdirSync(output,{recursive:true});
const bytes=name=>readFileSync(join(input,name));
const read=name=>JSON.parse(bytes(name+'.json'));
const sha=b=>createHash('sha256').update(b).digest('hex');
const lines=name=>bytes(name).toString().split(/\r?\n/).filter(Boolean);
const files=readdirSync(input);
const jsonLines=name=>lines(name).map(line=>JSON.parse(line));
const start='2026-12-04T05:00:00.000Z', end='2026-12-14T16:54:01.999Z';
const scope=at=>at>=start&&at<=end;
const seconds=(a,b)=>a&&b?Number(((Date.parse(b)-Date.parse(a))/1000).toFixed(3)):null;
function csv(name,rows) {
  const fields=Object.keys(rows[0]);
  const cell=value=>{
    const x=String(value??'').replace(/[\r\n]/g,' ');
    return /[",]/.test(x)?'"'+x.replaceAll('"','""')+'"':x;
  };
  writeFileSync(join(output,name+'.csv'),[fields.join(','),...rows.map(r=>fields.map(f=>cell(r[f])).join(','))].join('\n')+'\n');
  console.log(name,rows.length);
}
const m=read('monitor'),health=new Map();
for(const r of m.health)if(/^(?:source_poll_evidence|publisher_recovery|split_discovery):/.test(r.key))health.set(r.key,JSON.parse(r.value));
const operations=read('operations').candidates,events=new Map(operations.map(r=>[r.id,r]));
const ledger=read('older').filings.filter(r=>scope(r.published_at));
const inventory=new Map(ledger.map(r=>[r.accession,r]));
const recovered=new Map(jsonLines('retrieval.jsonl').map(r=>[r.accession,r]));
const samples=files.filter(f=>/-(poll|bridge)-\d+\.json\.gz$/.test(f))
  .flatMap(f=>JSON.parse(gunzipSync(bytes(f))));
const polls=[...new Map(samples.map(p=>[p.key,p])).values()].sort((a,b)=>a.at.localeCompare(b.at));
const wire=new Map(),pollLog=[];
const previous=new Map();
for(const p of polls){
  const before=previous.get(p.source_id);
  const overlap=before?p.items.filter(item=>before.has(item.url)).length:null;
  const timestamps=p.items.map(r=>r.published_at).filter(Boolean).sort();
  pollLog.push({source:p.source_id,archived_at:p.at,sha256:p.key.split('/').at(-1).split('.')[0],items:p.items.length,
    oldest:timestamps[0],newest:timestamps.at(-1),urls_in_previous_sample:overlap,
    split_titles:p.items.filter(r=>/reverse.{0,20}split|share consolidation|share combination/i.test(r.title)).length});
  previous.set(p.source_id,new Set(p.items.map(r=>r.url)));
}
csv('polls',pollLog);
const newsrooms=[];
for(const r of m.health.filter(s=>s.key.startsWith('split_newsroom:'))){
  const state=JSON.parse(r.value);
  newsrooms.push({ticker:state.ticker,url:state.url,last_success:state.last_success,checked_at:state.checked_at,
    status:state.status,links:state.links,seen:state.seen.length});
}
csv('newsrooms',newsrooms);
for(const p of polls)for(const item of p.items){
  if(!p.source_id.startsWith('sec-')){
    if(!wire.has(item.url))wire.set(item.url,{source:p.source_id,published_at:item.published_at,
      first_sample:p.at,title:item.title,url:item.url});
    continue;
  }
  if(!scope(item.published_at))continue;
  const accession=item.url.match(/\d{10}-\d{2}-\d{6}/)?.[0],cik=item.url.match(/\/data\/(\d+)\//)?.[1];
  if(!accession||!cik)throw Error('Unbound feed entry');
  const row=inventory.get(accession)??{accession,cik,form:item.title.split(' ')[0],state:'absent',published_at:item.published_at};
  // Joint submissions may have additional filer CIKs. Never reassign a stored issuer.
  if(Number(cik)!==Number(row.cik))(row.other_ciks??=new Set()).add(cik);
  row.first_poll_sample??=p.at;
  inventory.set(accession,row);
}

const index=lines('04.idx').filter(s=>/\|[86]-K(?:\/A)?\|/.test(s));
const indexed=new Set(index.map(line=>line.trim().split('/').at(-1).slice(0,-4)));
const stored=new Set(read('older').filings.map(r=>r.accession));
const unknown=[...indexed].filter(a=>!inventory.has(a)&&!stored.has(a));
console.log('Dec 4 index',index.length,indexed.size,'unknown',unknown);
const decisions=read('timing').decisions;
const jobs=new Map(m.jobs.map(r=>[r.id,r]));
const filings=[];
for(const r of [...inventory.values()].sort((a,b)=>a.published_at.localeCompare(b.published_at))){
  const {accession,cik,form,published_at,first_seen_at,state,event_id}=r;
  const receipt=recovered.get(accession),candidate=events.get(event_id);
  let result,material;
  if(receipt){
    const raw=bytes('sec/'+accession+'.txt'),text=raw.toString();
    if(sha(raw)!==receipt.sha256||(r.source_sha256&&r.source_sha256!==receipt.sha256)||
        !text.startsWith('<SEC-DOCUMENT>'+accession+'.txt')||
        ![...text.slice(0,50000).matchAll(/CENTRAL INDEX KEY:\s*(\d+)/gi)].some(m=>Number(m[1])===Number(cik)))
      throw Error('Document mismatch '+accession);
    const body=filingText(text,{includeCertificates:true});
    result=classifyAnnouncement(body,r);
    material=changesFinancialStatements(form,body);
  }
  const job=jobs.get('filing:'+accession);
  filings.push({accession,cik,other_filers:[...r.other_ciks||[]].join('|'),form,published_at,first_poll_sample:r.first_poll_sample,first_seen_at,
    ledger:state,attempts:job?.attempts,source_sha256:r.source_sha256||receipt?.sha256,recovered_at:receipt?.recovered_at,
    replay:receipt?result?.status||'no_match':'',ratio:result?.ratio,effective_date:result?.effective_date,
    material,collector_event:event_id,pilot_event:candidate?.id});
}
csv('sec',filings);

// A receipt proves delivery of a generation. A retained body is needed to
// independently verify which candidates a particular generation contained.
const uploads=new Map();
for(const name of files.filter(f=>/^publications(-\d+)?\.jsonl$/.test(f)))
  for(const p of jsonLines(name))if(p.accepted)uploads.set(p.publication_id,p);
const receipts=files.filter(f=>/^events(-\d+)?\.jsonl$/.test(f)).flatMap(jsonLines)
  .filter(e=>{const pub=uploads.get(e.publication_id);
    return e.local_committed_at&&pub&&pub.report_sha256===e.report_sha256&&pub.state_at===e.source_state_at;})
  .sort((a,b)=>a.local_committed_at.localeCompare(b.local_committed_at));
const generation=at=>at&&receipts.find(r=>Date.parse(r.source_state_at)>=Date.parse(at));
const timing=[];
for(const row of read('traces').all_events){
  const e=JSON.parse(row.payload);
  if(!scope(e.published_at))continue;
  const pilot=events.get(e.id),history=decisions.filter(d=>d.event_id===e.id).sort((a,b)=>a.recorded_at.localeCompare(b.recorded_at));
  const analyzed=pilot?.first_analysis_at||history[0]?.recorded_at,pass=history.find(d=>d.result==='passes_screen')?.recorded_at;
  const first=generation(analyzed),received=e.first_seen_at,passed=generation(pass);
  timing.push({id:e.id,ticker:e.ticker,published_at:e.published_at,received,first_analysis:analyzed,first_score:pilot?.first_scored_at,
    first_pass:pass,first_possible_pass_delivery:passed?.local_committed_at,pilot_snapshot:!!pilot,first_possible_state:first?.source_state_at,committed:first?.local_committed_at,
    publication_id:first?.publication_id,publication_to_receipt_s:e.publication_clock==='timestamp'?seconds(e.published_at,received):null,
    receipt_to_analysis_s:seconds(received,analyzed),analysis_to_possible_delivery_s:seconds(analyzed,first?.local_committed_at),
    status:e.status,result:e.result,announcement:e.checks?.announcement?.state,repeat:e.checks?.repeat?.state,
    fundamentals:e.checks?.fundamentals?.state,timing:e.checks?.timing?.state});
}
csv('timing',timing);

const alerts=new Map();
const key=a=>a.source+'|'+(a.id||a.url);
for(const row of read('traces').alerts){
  if(row.kind!=='split_source_receipt')continue;
  const a=JSON.parse(row.payload);
  alerts.set(key(a),{...a,receipt:row.created_at});
}
for(const [k,s] of health)if(k.startsWith('split_discovery:'))
  for(const a of s.alerts)if(!alerts.has(key(a)))alerts.set(key(a),a);
const notices=[];
for(const a of alerts.values()){
  const day=a.terms?.trading_date||a.action_day;
  const exact=operations.find(c=>c.source_urls?.some(s=>s.url===a.url));
  const same=operations.filter(c=>a.ticker&&a.ticker===c.ticker&&day&&
    [c.effective_date,c.trading_date,c.legal_effective_date].includes(day)&&(!a.terms?.ratio||c.ratio===a.terms.ratio));
  const match=exact||(same.length===1?same[0]:null);
  const observed=a.receipt||a.observed_at,delta=seconds(a.published_at,observed);
  notices.push({source:a.source,ticker:a.ticker,source_id:a.id,action_day:day,ratio:a.terms?.ratio,
    published_at:a.published_at,source_updated_at:a.source_updated_at,first_receipt:a.receipt,inventory_observed_at:a.observed_at,
    publication_to_receipt_s:delta>=0&&a.receipt?delta:null,clock:delta<0?'conflict':!a.published_at?'unknown':'reported',
    match:exact?'url':match?'terms_only':'unresolved',pilot_id:match?.id,url:a.url,title:a.title||a.issuer});
}
csv('notices',notices);
const windows=[];
for(const source of ['prnewswire','businesswire','globenewswire']){
  const samples=polls.filter(p=>p.source_id===source&&p.at>='2026-12-11T20:59');
  const items=new Map(samples.flatMap(p=>p.items.map(r=>[r.url,r])));
  const articles=[...items.values()];
  windows.push({source,first_sample:samples[0]?.at,last_sample:samples.at(-1)?.at,polls:samples.length,urls:items.size,
    monday_urls:articles.filter(x=>x.published_at>='2026-12-14T05:00').length,
    split_titles:articles.filter(r=>/reverse.{0,20}split|share consolidation|share combination/i.test(r.title)).length});
}
csv('wires',windows);
const gaps=[];
for(const gap of m.gaps.filter(r=>!r.resolved_at)){
  const s=health.get('publisher_recovery:'+gap.id);
  const between=[...wire.values()].filter(w=>w.source===gap.source_id&&w.published_at>gap.start_at&&w.published_at<gap.end_at);
  gaps.push({source:gap.source_id,start_at:gap.start_at,end_at:gap.end_at,cause:'feed rollover',recovered_urls:between.length,
    attempts:s?.attempts,archive_page:s?.page,archive_error:s?.error,last_check:s?.observed_at,status:s?.status||'unresolved'});
}
csv('gaps',gaps);
const failures=[];
for(const line of lines('collector.log')){
  const at=line.split(' ')[0],offset=line.indexOf('{"event":');
  if(offset<0||!line.includes('source_failure')&&!line.includes('source_deferred'))continue;
  const r=JSON.parse(line.slice(offset));
  if(!['source_failure','source_deferred'].includes(r.event))continue;
  const last=health.get('source_poll_evidence:'+r.source)?.observed_at;
  const next=polls.find(p=>p.source_id===r.source&&Date.parse(p.at)>Date.parse(at));
  failures.push({source:r.source,failed_at:at,kind:r.event,reason:r.error,
    success_by:next?.at||(Date.parse(last)>Date.parse(at)?last:null),
    recovery:next?'subsequent archived sample':Date.parse(last)>Date.parse(at)?'subsequent successful poll':'unknown'});
}
csv('source-checks',failures);

const queue=read('queue'),changed=new Set();
const scores=new Map(),cards=new Map(read('manifest-latest').cards.map(c=>[c.cik,c]));
for(const row of m.profiles){
  const [kind,cik]=row.key.split(':');
  if(kind==='financial_need'&&applyFinancialNeed(queue,cik,row.value))changed.add(cik);
  if(kind==='financial_score_cache')scores.set(cik,JSON.parse(row.value).score);
}
const tracked=new Map(m.universe.map(r=>[r.cik,r]));
const rows=[];
for(const cik of [...new Set([...Object.keys(queue.jobs),...tracked.keys(),...scores.keys(),...cards.keys()])].sort()){
  const issuer=tracked.get(cik),cached=scores.get(cik),card=cards.get(cik),job=queue.jobs[cik];
  rows.push({cik,ticker:issuer?.ticker||card?.ticker||job?.ticker,monitored:!!issuer,cache_period:cached?.period,cache_status:cached?.status,
    profile_period:card?.period,profile_status:card?.status,conflicts:card?.conflicts,profile_observed_at:card?.observed_at,
    queue_updated:changed.has(cik),signal_at:job?.last_signal?JSON.parse(job.last_signal).first_seen_at:null,
    action:!job?'unmapped':changed.has(cik)?'refresh_requested':!job.complete?'outstanding':'processed'});
}
csv('financials',rows);
