import {canonicalCik,completedSplitEvidence,issuerHistoryQuery,queueReviewedHistoryRepair,queueWatchlistHistoryBackfill,WATCHLIST} from './split-history.mjs';
import {POLICY,DAY,etDay,easternTime,iso,dateOnlyAvailable,plain,parseFeed,classifyAnnouncement,screen} from './core.mjs';
import {shadowAPI} from './shadow-api.mjs';
import {financialAPI} from './financials-api.mjs';
import {readSnapshotAPI} from './read-snapshot.mjs';
import {preparedAPI} from './prepared-universe.mjs';
import {loadFilingDocuments} from './filing-documents.mjs';
import {parseDailyIndex,recoverReaderFailures} from './source-recovery.mjs';
import {recoverPublisherGaps,schedulePublisherRecovery} from './publisher-recovery.mjs';
import {historySearchURL,historySearchPage,recoverHistorySearch,queueHistorySearch,HISTORY_SEARCH_VERSION} from './history-search.mjs';
import {archiveIndexedDocument} from './document-archive.mjs';
import {NYSE_ACTION_URL, permittedExchangeURL, observeExchangeAlerts} from './split-discovery.mjs';
import {issuerSplitDisclosure,listedSplitSymbol,verifiedOrdinarySplitSecurity} from './split-review.mjs';
import {ISSUER_NEWSROOMS, observeIssuerNewsrooms} from './issuer-newsrooms.mjs';
import {recordDiscovery} from './discovery-clock.mjs';
import {buildFinancialProfile} from './financials-core.mjs';
import {changesFinancialStatements,exactFilingClock,transactionContext} from './financial-context.mjs';

const stamp=()=>new Date().toISOString(),sleep=ms=>new Promise(r=>setTimeout(r,ms));
const json=(value,status=200)=>Response.json(value,{status,headers:{'cache-control':'no-store, private','x-content-type-options':'nosniff'}});
const log=(event,fields={})=>console.log(JSON.stringify({event,...fields}));
export const SOURCES=[
  ...['8-K','6-K','10-Q','10-K','20-F','40-F'].map(form=>({id:'sec-'+form,kind:'sec',form,url:`https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=${form}&owner=exclude&count=100&output=atom`})),
  {id:'prnewswire',kind:'news',url:'https://www.prnewswire.com/rss/news-releases-list.rss'},
  {id:'globenewswire',kind:'news',url:'https://rss.globenewswire.com/RssFeed/subjectcode/13-Change%20in%20Share%20Capital/feedTitle/GlobeNewswire%20-%20Change%20in%20Share%20Capital'},
  {id:'businesswire',kind:'news',url:'https://feed.businesswire.com/rss/home/?rss=G1QFDERJXkJcFVJYWQ==',maximum_bytes:8*1024*1024},
];
const PRIORITY_RETRY_MS = 5 * 60_000;
const FETCH_TIMEOUT_MS = 18_000;
const NYSE_POLL_TIMEOUT_MS = 30_000;
// Leave room for SEC fair-access spacing before the full request timeout.
const FAST_SOURCE_POLL_BUDGET_MS = 30_000;
const SOURCE_DEADLINE = 'Collector source deadline reached; work will retry';
const transientSourceTimeout = message => /^(?:The operation (?:was aborted )?due to timeout|The operation timed out|Source request timed out|Isolated newsroom reader did not respond in time)\.?$/i.test(message || '');
const SEC_HOSTS=new Set(['www.sec.gov','data.sec.gov','efts.sec.gov']);
const NEWS_HOSTS=new Set(['www.prnewswire.com','www.globenewswire.com','rss.globenewswire.com','www.businesswire.com','businesswire.com','feed.businesswire.com']);
export function sourceURL(value){const u=new URL(value);if(u.protocol!=='https:'||u.username||u.password||u.port||(!SEC_HOSTS.has(u.hostname)&&!NEWS_HOSTS.has(u.hostname)&&!permittedExchangeURL(u)&&!ISSUER_NEWSROOMS.some(site=>site.url===u.href||site.article.test(u.href))))throw new Error('Unsupported source URL');return u;}
export async function sha(value){const bytes=typeof value==='string'?new TextEncoder().encode(value):value;return [...new Uint8Array(await crypto.subtle.digest('SHA-256',bytes))].map(x=>x.toString(16).padStart(2,'0')).join('');}
export async function boundedBody(response,maximum){
  if(Number(response.headers.get('content-length'))>maximum)throw new Error('Source exceeds document size limit');
  if(!response.body)return new Uint8Array();
  const reader=response.body.getReader(),chunks=[];let size=0;
  try{for(;;){const {done,value}=await reader.read();if(done)break;size+=value.length;if(size>maximum)throw new Error('Source exceeds document size limit');chunks.push(value);}}catch(e){await reader.cancel().catch(()=>{});throw e;}
  const bytes=new Uint8Array(size);let at=0;for(const c of chunks){bytes.set(c,at);at+=c.length;}return bytes;
}
async function state(env,key,value){if(value===undefined)return env.DB.prepare('SELECT value FROM rs_state WHERE key=?').bind(key).first().then(r=>r?.value);await env.DB.prepare('INSERT INTO rs_state(key,value,updated_at) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at').bind(key,String(value),stamp()).run();}
export async function limitedFetch(env,value,{maximum=24*1024*1024,redirects=0,timeoutMs=FETCH_TIMEOUT_MS}={}){
  const url=sourceURL(value),sec=SEC_HOSTS.has(url.hostname);
  if(env.deadline&&Date.now()>=env.deadline)throw new Error(SOURCE_DEADLINE);
  // An explicitly pinned local primary-source capture uses the same archival and
  // analysis path. It does not retry or route around an upstream access denial.
  if(env.recoveryDocument&&env.recoveryCapture&&env.recoveryCapture===env.recoveryBundle?.sha256){const captured=await env.recoveryDocument(url.href,{maximum});if(captured)return captured;}
  const slotStarted=Date.now();
  if(sec){
    if(Number(await state(env,'sec_cooldown'))>Date.now())throw new Error('SEC access is in backoff');
    await env.DB.prepare("INSERT OR IGNORE INTO rs_state(key,value,updated_at) VALUES('sec_slot','0',?)").bind(stamp()).run();
    let slot=false;
    for(let i=0;i<40&&!slot;i++){
      const now=Date.now();
      if(env.deadline&&now>=env.deadline)throw new Error(SOURCE_DEADLINE);
      slot=await env.DB.prepare("UPDATE rs_state SET value=?,updated_at=? WHERE key='sec_slot' AND CAST(value AS INTEGER)<=? RETURNING value").bind(String(now+650),stamp(),now).first();
      if(!slot)await sleep(250);
    }
    if(env.deadline&&Date.now()>=env.deadline)throw new Error(SOURCE_DEADLINE);
    if(!slot)throw new Error('SEC request budget occupied');
    if(Number(await state(env,'sec_cooldown'))>Date.now())throw new Error('SEC access is in backoff');
  }
  const remaining=env.deadline?env.deadline-Date.now():Infinity;
  if(remaining<=0)throw new Error(SOURCE_DEADLINE);
  const signal=AbortSignal.timeout(Math.min(timeoutMs,remaining));
  let response,bytes;
  const requestStarted=Date.now();
  try{
    response=await fetch(url,{redirect:'manual',headers:{'user-agent':env.SEC_USER_AGENT,'accept':'application/atom+xml, application/rss+xml, application/json, text/html, text/plain, */*'},signal});
    if(response.ok)bytes=await boundedBody(response,maximum);
  }catch(error){
    if(sec)log('sec_request_failed',{path:url.pathname,form:url.searchParams.get('type'),
      sec_slot_wait_ms:requestStarted-slotStarted,request_ms:Date.now()-requestStarted,
      timeout_ms:Math.min(timeoutMs,remaining),error_type:error.name});
    if(remaining<timeoutMs&&signal.aborted&&(error===signal.reason||['AbortError','TimeoutError'].includes(error.name))){
      throw new Error(SOURCE_DEADLINE,{cause:error});
    }
    throw error;
  }
  if(response.status>=300&&response.status<400){await response.body?.cancel();if(redirects>=3)throw new Error('Source redirect limit');const next=new URL(response.headers.get('location'),url);sourceURL(next);return limitedFetch(env,next.href,{maximum,redirects:redirects+1,timeoutMs});}
  if(!response.ok){await response.body?.cancel();if(response.status===403&&url.hostname==='www.globenewswire.com'&&redirects<3){const alternate=new URL(url);alternate.hostname='rss.globenewswire.com';return limitedFetch(env,alternate.href,{maximum,redirects:redirects+1,timeoutMs});}if(sec&&[403,429].includes(response.status))await state(env,'sec_cooldown',Date.now()+Math.min(3600000,Math.max(300000,Number(response.headers.get('retry-after')||0)*1000)));throw new Error(`Source returned HTTP ${response.status}`);}
  return {bytes,content_type:response.headers.get('content-type')||'',url:url.href};
}
async function archive(env,doc){
  const url=sourceURL(doc.url).href,hash=await sha(doc.bytes),capturedAt=stamp();
  const key=await archiveIndexedDocument(env,{
    hash,url,bytes:doc.bytes,capturedAt,contentType:doc.content_type||'application/octet-stream',
    customMetadata:{source_url:url,captured_at:capturedAt},
  });
  return {hash,key,text:new TextDecoder().decode(doc.bytes),url,captured_at:capturedAt};
}
export function pollSplitExchangeAlerts(env) {
  const nasdaq = {...env, deadline: Date.now() + 12_000};
  return observeExchangeAlerts(nasdaq, {
    // Start NYSE's deadline at its own request and apply it through the body read.
    fetchDocument: (url, options) => url === NYSE_ACTION_URL
      ? limitedFetch({...env, deadline: Date.now() + NYSE_POLL_TIMEOUT_MS}, url, {...options, timeoutMs: NYSE_POLL_TIMEOUT_MS})
      : limitedFetch(nasdaq, url, options),
    archiveDocument: doc => archive(nasdaq, doc),
  });
}
export function pollIssuerNewsroomAlerts(env,fetchDocument) {
  return observeIssuerNewsrooms(env, {
    fetchDocument,
    archiveDocument: doc => archive(env,doc),
  });
}
export async function enqueue(env,kind,payload,priority=0,id=null){const now=stamp();id ||= await sha(kind+':'+JSON.stringify(payload));await env.DB.prepare('INSERT OR IGNORE INTO rs_jobs(id,kind,payload,priority,created_at,updated_at) VALUES(?,?,?,?,?,?)').bind(id,kind,JSON.stringify(payload),priority,now,now).run();return id;}
async function addFiling(env,item,priority){
  if(!item.cik||!/^\d{10}-\d{2}-\d{6}$/.test(item.accession||''))return;
  const first=stamp(),url=`https://www.sec.gov/Archives/edgar/data/${Number(item.cik)}/${item.accession.replaceAll('-','')}/${item.accession}.txt`;
  await env.DB.prepare('INSERT OR IGNORE INTO rs_filings(accession,cik,form,published_at,first_seen_at,source_url) VALUES(?,?,?,?,?,?)').bind(item.accession,item.cik,item.form||null,item.published_at,first,url).run();
  await enqueue(env,'filing',{...item,url,first_seen_at:first},priority,'filing:'+item.accession);
}
async function addFilings(env,items,priority){
  const now=stamp(),statements=[];
  for(const item of items){if(!item.cik||!/^\d{10}-\d{2}-\d{6}$/.test(item.accession||''))continue;
    const url=`https://www.sec.gov/Archives/edgar/data/${Number(item.cik)}/${item.accession.replaceAll('-','')}/${item.accession}.txt`,payload={...item,url,first_seen_at:now};
    statements.push(env.DB.prepare('INSERT OR IGNORE INTO rs_filings(accession,cik,form,published_at,first_seen_at,source_url) VALUES(?,?,?,?,?,?)').bind(item.accession,item.cik,item.form||null,item.published_at,now,url),env.DB.prepare('INSERT OR IGNORE INTO rs_jobs(id,kind,payload,priority,created_at,updated_at) VALUES(?,?,?,?,?,?)').bind('filing:'+item.accession,'filing',JSON.stringify(payload),priority,now,now));
    if(env.onFinancialDisclosure&&priority<14&&/^(?:10-[QK]|20-F|40-F)(?:\/A)?$/.test(item.form||'')&&
        Date.parse(item.published_at)>=Date.now()-DAY){
      statements.push(env.DB.prepare(`UPDATE rs_jobs SET priority=max(priority,14) WHERE id=? AND state='pending'
        AND EXISTS (SELECT 1 FROM rs_events WHERE cik=? LIMIT 1)`).bind('filing:'+item.accession,item.cik));
    }
  }
  for(let i=0;i<statements.length;i+=80)await env.DB.batch(statements.slice(i,i+80));
}
export async function poll(env,source,{fetchDocument=(url,options)=>limitedFetch(env,url,options)}={}){
  await env.DB.prepare('INSERT OR IGNORE INTO rs_sources(id,kind,url) VALUES(?,?,?)').bind(source.id,source.kind,source.url).run();
  let saved=await env.DB.prepare('SELECT * FROM rs_sources WHERE id=?').bind(source.id).first();
  if(saved.url!==source.url){await env.DB.prepare("UPDATE rs_sources SET url=?,next_attempt=0,failures=0,status='new',error=NULL WHERE id=?").bind(source.url,source.id).run();saved={...saved,url:source.url,next_attempt:0,failures:0};}
  const prioritySource = source.kind === 'news' || ['sec-6-K','sec-8-K'].includes(source.id);
  const legacyTimeout = prioritySource && transientSourceTimeout(saved.error) && Date.parse(saved.last_attempt);
  const nextAttempt = legacyTimeout ? Math.min(saved.next_attempt, legacyTimeout + PRIORITY_RETRY_MS) : saved.next_attempt;
  if (nextAttempt > Date.now()) return;
  try{
    let count=0,complete=false,newest=null,oldest=null;const observed=[];
    const cutoff=saved.watermark||new Date(Date.now()-3*DAY).toISOString();
    for(let page=0;page<(source.kind==='sec'?4:1);page++){
      const url=source.url+(page?'&start='+page*100:''),doc=await fetchDocument(url,{maximum:source.maximum_bytes||3*1024*1024}),items=parseFeed(new TextDecoder().decode(doc.bytes),source.id);
      if(/RSS channel ID is not available|valid RSS link/i.test(new TextDecoder().decode(doc.bytes).slice(0,5000)))throw new Error('Publisher RSS configuration is invalid');
      observed.push(...items.map(({url,title,published_at})=>({url,title,published_at})));
      oldest=items.map(x=>x.published_at).filter(Boolean).sort()[0]||oldest;
      if(page===0)newest=items.map(x=>x.published_at).filter(Boolean).sort().at(-1)||null;
      const selected=[];
      for(const item of items){
        if(item.published_at&&item.published_at<cutoff){complete=true;continue;}
        count++;
        if(source.kind==='sec')selected.push({...item,form:item.form||source.form});
        else if(/reverse.{0,20}split|share consolidation/i.test(item.title+' '+item.excerpt)){
          const received=stamp();
          if (item.published_at && Date.parse(item.published_at)<=Date.parse(received)) {
            await recordDiscovery(env,{source:'wire:'+source.id,url:item.url,title:item.title,
              received_at:received,published_at:item.published_at,baseline:!saved.last_success});
          }
          await enqueue(env,'news',{...item,primary_feed_url:source.url,primary_publisher:source.id,first_seen_at:received},15,'news:'+await sha(item.url));
        }
      }
      if(selected.length){
        const recent = Date.now() - 15 * 60_000;
        const urgent = /^(8-K|6-K)$/.test(source.form) ? selected.filter(item => Date.parse(item.published_at) >= recent) : [];
        const urgentAccessions = new Set(urgent.map(item => item.accession));
        if (urgent.length) await addFilings(env, urgent, 14);
        await addFilings(env, selected.filter(item => !urgentAccessions.has(item.accession)), source.form.startsWith('10-')?5:10);
      }
      if(items.length<100||source.kind!=='sec')complete=true;
      if(complete)break;
    }
    if(oldest&&(!complete||(source.kind==='news'&&saved.watermark&&oldest>cutoff)))await env.DB.prepare('INSERT OR IGNORE INTO rs_source_gaps(id,source_id,start_at,end_at,created_at) VALUES(?,?,?,?,?)').bind(source.id+':'+cutoff,source.id,cutoff,oldest,stamp()).run();
    const feedRaw=JSON.stringify({source_id:source.id,items:observed}),feedHash=await sha(feedRaw),feedKey='source-polls/'+source.id+'/'+feedHash+'.json';if(await state(env,'source_poll_digest:'+source.id)!==feedHash){await env.EVIDENCE.put(feedKey,new TextEncoder().encode(feedRaw),{httpMetadata:{contentType:'application/json'}});await state(env,'source_poll_digest:'+source.id,feedHash);}await state(env,'source_poll_evidence:'+source.id,JSON.stringify({observed_at:stamp(),object_key:feedKey,sha256:feedHash,oldest,newest,complete_to_watermark:complete}));
    const gap=await env.DB.prepare('SELECT id FROM rs_source_gaps WHERE source_id=? AND resolved_at IS NULL LIMIT 1').bind(source.id).first();
    await env.DB.prepare("UPDATE rs_sources SET last_attempt=?,last_success=?,watermark=?,status=?,error=NULL,failures=0,next_attempt=0,coverage_gap=?,items=? WHERE id=?").bind(stamp(),stamp(),[newest,saved.watermark].filter(Boolean).sort().at(-1)||null,gap?'catching_up':'healthy',gap?1:0,count,source.id).run();
  }catch(e){
    if (e.message === SOURCE_DEADLINE) {
      log('source_deferred',{source:source.id,error:e.message});
      return;
    }
    const failures = saved.failures + 1;
    const timedOut = e.name === 'TimeoutError' || transientSourceTimeout(e.message);
    const cap = prioritySource && timedOut ? PRIORITY_RETRY_MS : 3600000;
    const message = timedOut ? 'Source request timed out' : e.message;
    const retryAt = Date.now() + Math.min(cap, 30000 * 2 ** Math.min(failures, 7));
    await env.DB.prepare("UPDATE rs_sources SET last_attempt=?,status='degraded',error=?,failures=?,next_attempt=? WHERE id=?")
      .bind(stamp(),message,failures,retryAt,source.id).run();
    log('source_failure',{source:source.id,error:message,retry_at:new Date(retryAt).toISOString()});
  }
}
export async function dispatch(env,{minimumPriority=0,maximumPriority=10000,enrichment=null,historyOnly=false,publisherOnly=false,urgentFilings=null}={}){
  const now=Date.now();
  if(enrichment===true){
    const marker='repair:recent_enrichment_retries.v1';
    const previous=await state(env,marker);
    if(!previous){
      const cutoff=new Date(now-DAY).toISOString();
      await env.DB.prepare(
        "UPDATE rs_jobs SET kind='enrich',payload=json_remove(json_set(payload,'$.published_at',"+
        "(SELECT published_at FROM rs_events WHERE id=json_extract(rs_jobs.payload,'$.id'))),'$.refresh') "+
        "WHERE kind='rescore' AND state='pending' AND id LIKE 'retry-score:%' AND created_at>=?"
      ).bind(cutoff).run();
      await state(env,marker,JSON.stringify({at:stamp()}));
    }else if(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$/.test(previous)){
      // Normalize checkpoints from the first rollout. The dashboard's repair
      // catalog reads JSON objects, and this marker must retain its first clock.
      await state(env,marker,JSON.stringify({at:previous}));
    }
  }else if(urgentFilings!==true){
    await repairNewsBindingFailures(env);
    if(!await state(env,'primary_document_fallback_retry.v1')){await env.DB.prepare("UPDATE rs_jobs SET state='pending',attempts=0,token=NULL,available_at=?,updated_at=? WHERE kind IN ('filing','history_filing') AND state='failed' AND error='Source exceeds document size limit'").bind(now,stamp()).run();await state(env,'primary_document_fallback_retry.v1',stamp());}
    await env.DB.prepare("UPDATE rs_jobs SET state='pending',token=NULL WHERE state IN ('queued','running') AND lease_until<? AND attempts<6").bind(now).run();
    await env.DB.prepare("UPDATE rs_jobs SET state='failed',error=COALESCE(error,'Lease expired after retry limit') WHERE state IN ('queued','running') AND lease_until<? AND attempts>=6").bind(now).run();
  }
  const selectedEnrichment=enrichment===null?null:Number(enrichment);
  const rows=(await env.DB.prepare(`SELECT id FROM rs_jobs WHERE state='pending' AND available_at<=?
    AND priority>=? AND priority<=? AND (? IS NULL OR (kind='enrich')=?)
    AND (?=0 OR kind IN ('history','history_filing') OR (kind='rescore' AND id LIKE 'history-rescore:%'))
    AND (?=0 OR kind='publisher_recovery')
    AND (? IS NULL OR (kind='filing' AND priority>=14)=?)
    ORDER BY priority DESC,json_extract(payload,'$.published_at') DESC,created_at LIMIT ?`)
    .bind(now,minimumPriority,maximumPriority,selectedEnrichment,selectedEnrichment,Number(historyOnly),Number(publisherOnly),
      urgentFilings===null?null:Number(urgentFilings),Number(urgentFilings),
      Math.min(40,Math.max(1,env.MAX_DISPATCH||40))).all()).results;
  for(const r of rows){const token=crypto.randomUUID(),claimed=await env.DB.prepare("UPDATE rs_jobs SET state='queued',token=?,lease_until=?,updated_at=? WHERE id=? AND state='pending' RETURNING id").bind(token,now+600000,stamp(),r.id).first();if(!claimed)continue;
    try{await env.JOBS.send({id:r.id,token});}catch(e){await env.DB.prepare("UPDATE rs_jobs SET state='pending',token=NULL,error=?,available_at=? WHERE id=? AND token=?").bind(e.message,now+60000,r.id,token).run();throw e;}
  }
}

export async function processUrgentFiling(env) {
  const pending = [];
  const lane = {...env, MAX_DISPATCH:1, JOBS:{send:async body => pending.push(body)}};
  await dispatch(lane, {minimumPriority:14, urgentFilings:true});
  if (!pending.length) return 0;
  // This budget covers multiple serial requests in a single filing. All SEC
  // requests still acquire the shared slot and honor the same 403/429 cooldown.
  await consume({messages:[{body:pending[0], ack(){}}]}, {...lane, deadline:Date.now()+45000});
  return 1;
}

export async function repairNewsBindingFailures(env){
  const marker='repair:news_sql_nulls.2026-11-11.v2';if(await state(env,marker))return;
  // Node 24 includes a terminal period; Node 25 does not. Match the same
  // narrowly identified failure without depending on that punctuation.
  const rows=(await env.DB.prepare("SELECT * FROM rs_jobs WHERE state='failed' AND ((kind='news' AND rtrim(error,'. ')='Provided value cannot be bound to SQLite parameter 2') OR (kind='classification_replay' AND error='Announcement replay source is not an original primary document'))").all()).results;
  if(!rows.length){await state(env,marker,JSON.stringify({at:stamp(),requeued:[]}));return;}
  const at=stamp(),raw=JSON.stringify({version:marker,at,original_jobs:rows,previous_retry:await state(env,'repair:news_sql_nulls.2026-11-11.v1'),reason:'Normalize Node error punctuation; preserve exact errors before retry. Incomplete primary replays finish with an explicit archived data gap and never infer terms.',not_original_clock_fills:true}),key='review/repairs/'+await sha(raw)+'.json';
  await env.EVIDENCE.put(key,new TextEncoder().encode(raw),{httpMetadata:{contentType:'application/json'}});
  for(const r of rows)await env.DB.prepare("UPDATE rs_jobs SET state='pending',attempts=0,token=NULL,available_at=?,updated_at=? WHERE id=? AND state='failed' AND error=?").bind(Date.now(),at,r.id,r.error).run();
  await state(env,marker,JSON.stringify({at,original_object_key:key,requeued:rows.map(r=>r.id),actual_completions_must_be_checked:true}));
}
async function issuer(env,cik,{refresh=false}={}){
  let row=await env.DB.prepare('SELECT * FROM rs_issuers WHERE cik=?').bind(cik).first();
  if(row?.submissions_key&&!refresh&&Date.now()-Date.parse(row.refreshed_at)<6*3600000){const obj=await env.EVIDENCE.get(row.submissions_key);if(obj)return {row,submissions:await obj.json()};}
  const doc=await archive(env,await limitedFetch(env,`https://data.sec.gov/submissions/CIK${cik.padStart(10,'0')}.json`)),submissions=JSON.parse(doc.text);
  if(String(Number(submissions.cik))!==cik)throw new Error('SEC issuer metadata identity mismatch');
  await env.DB.prepare('INSERT INTO rs_issuers(cik,ticker,company,submissions_key,refreshed_at) VALUES(?,?,?,?,?) ON CONFLICT(cik) DO UPDATE SET ticker=excluded.ticker,company=excluded.company,submissions_key=excluded.submissions_key,refreshed_at=excluded.refreshed_at').bind(cik,submissions.tickers?.length===1?submissions.tickers[0]:null,submissions.name,doc.key,stamp()).run();
  row=await env.DB.prepare('SELECT * FROM rs_issuers WHERE cik=?').bind(cik).first();return {row,submissions};
}
async function financials(env,cik,cutoff,refresh=false){
  let recovered=env.scoreFinancialProfile?.(cik,cutoff);
  if(recovered)return recovered;
  if(env.ensureFinancialProfile)try{
    await env.ensureFinancialProfile(cik);
    recovered=env.scoreFinancialProfile?.(cik,stamp());
    if(recovered)return recovered;
  }catch(e){log('urgent_financial_lookup_deferred',{cik,error:e.message});}
  const row=await env.DB.prepare('SELECT * FROM rs_issuers WHERE cik=?').bind(cik).first();
  const url='https://data.sec.gov/api/xbrl/companyfacts/CIK'+cik.padStart(10,'0')+'.json';
  let raw,hash,capturedAt;
  if(!refresh&&row?.cache_key&&Date.now()-Date.parse(row.facts_captured_at)<6*3600000){
    const object=await env.EVIDENCE.get(row.cache_key);
    if(object){raw=await object.json();hash=row.cache_key.split('/').at(-1);capturedAt=row.facts_captured_at;}
  }
  if(!raw){
    const doc=await archive(env,await limitedFetch(env,url));
    raw=JSON.parse(doc.text);
    if(String(Number(raw.cik))!==cik)throw new Error('Companyfacts issuer identity mismatch');
    hash=doc.hash;capturedAt=doc.captured_at;
    await env.DB.prepare('UPDATE rs_issuers SET cache_key=?,facts_captured_at=? WHERE cik=?').bind(doc.key,capturedAt,cik).run();
  }
  const at=stamp(),profile=buildFinancialProfile({cik,companyfacts:raw,as_of:at});
  const score={...profile.policy_financials,source_sha256:hash,source_url:url,issuer_financials:profile.issuer_financials};
  return env.cacheFinancialFallback ? env.cacheFinancialFallback(cik,score,at,capturedAt) : score;
}
export async function recordEvent(env,event,{refresh=false,preserveEventId=false,queueEnrichment=true}={}){
  env.eventSerial ||= new Map();const key=event.cik||event.id,previous=env.eventSerial.get(key)||Promise.resolve();let release;const completed=new Promise(resolve=>{release=resolve;});env.eventSerial.set(key,completed);
  await previous;
  try{
    if(!queueEnrichment){
      // A queued retry can wait behind a newer announcement for this issuer.
      // Read the current revision only after acquiring the issuer lock.
      const current=await env.DB.prepare('SELECT payload FROM rs_events WHERE id=?').bind(event.id).first();
      if(!current)return null;
      event=JSON.parse(current.payload);
    }
    return await recordEventSerial(env,event,{refresh,preserveEventId,queueEnrichment});
  }finally{release();if(env.eventSerial.get(key)===completed)env.eventSerial.delete(key);}
}
async function recordEventSerial(env,event,{refresh=false,preserveEventId=false,queueEnrichment=true}={}){
  // News may identify an issuer before it supplies a date. Node SQLite rejects
  // undefined bindings, so retain an explicit unknown instead of losing detection.
  event={...event,effective_date:event.effective_date??null,published_at:event.published_at??null,first_seen_at:event.first_seen_at||stamp()};
  let previous;
  if(preserveEventId)previous=await env.DB.prepare('SELECT * FROM rs_events WHERE id=?').bind(event.id).first();
  if(event.cik&&!preserveEventId){previous=await env.DB.prepare('SELECT * FROM rs_events WHERE cik=? AND effective_date=? ORDER BY first_seen_at LIMIT 1').bind(event.cik,event.effective_date).first();
    const changedSchedule=(event.sources||[]).some(s=>/\/A$/.test(s.form||''))||(event.evidence||[]).some(t=>/correction|corrects|incorrectly|postpon|reschedul|amend.{0,50}(?:effective|split)|changed.{0,50}(?:effective|split)/i.test(t));
    if(!previous&&(event.status==='cancelled'||changedSchedule)){const possible=(await env.DB.prepare("SELECT * FROM rs_events WHERE cik=? AND first_seen_at>=? AND effective_date>=? ORDER BY first_seen_at DESC LIMIT 3").bind(event.cik,new Date(Date.now()-30*DAY).toISOString(),etDay(Date.now())).all()).results;if(possible.length===1)previous=possible[0];else if(possible.length>1){event.related_event_ids=possible.map(r=>r.id);event.status='needs_review';event.reason='Multiple outstanding issuer actions; amendment linkage is unresolved';}}
  }
  previous ||= await env.DB.prepare('SELECT * FROM rs_events WHERE id=?').bind(event.id).first();
  if(previous){
    const old=JSON.parse(previous.payload),latest=old.latest_publication_at||old.published_at;
    const original=[old,event].filter(row=>row.published_at).sort((a,b)=>Date.parse(a.published_at)-Date.parse(b.published_at))[0];
    const older=event.published_at&&latest&&(event.published_at<latest||(old.status==='cancelled'&&event.published_at<=latest));
    event={
      ...old,...event,
      ...(older?{status:old.status,reason:old.reason,ratio:old.ratio,effective_date:old.effective_date,
        legal_effective_date:old.legal_effective_date??null,trading_date:old.trading_date??null,
        implementation_conditions:old.implementation_conditions||[],primary_content_complete:old.primary_content_complete??null,
        issuer_disclosure:old.issuer_disclosure??null}:{}),
      id:previous.id,first_seen_at:[old.first_seen_at,event.first_seen_at].filter(Boolean).sort()[0],
      published_at:original?.published_at??null,publication_clock:original?.publication_clock??'unknown',
      latest_publication_at:[latest,event.published_at].filter(Boolean).sort().at(-1)||null,
      sources:[...(old.sources||[]),...(event.sources||[])].filter((r,i,a)=>a.findIndex(x=>x.url===r.url&&x.sha256===r.sha256)===i),
    };
  }
  const now=stamp();
  if(event.status!=='historical'&&event.status!=='cancelled')env.market?.warm?.(event.ticker);
  // Persist detection before external enrichment: even an outage cannot hide a company.
  const {revision}=await env.DB.prepare("INSERT INTO rs_events(id,cik,ticker,company,effective_date,published_at,first_seen_at,payload) VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET effective_date=excluded.effective_date,published_at=excluded.published_at,first_seen_at=excluded.first_seen_at,payload=excluded.payload,revision=rs_events.revision+1 RETURNING revision").bind(event.id,event.cik||null,event.ticker||null,event.company||null,event.effective_date,event.published_at,event.first_seen_at,JSON.stringify(event)).first();
  if(env.onFinancialDisclosure&&event.cik){
    // A periodic report can be queued before the first split mention identifies its issuer.
    await env.DB.prepare(`UPDATE rs_jobs SET priority=max(priority,14) WHERE state='pending' AND id IN
      (SELECT 'filing:'||accession FROM rs_filings WHERE cik=? AND form IN ('10-Q','10-K','20-F','40-F')
       AND first_seen_at>=?)`).bind(event.cik,new Date(Date.parse(now)-DAY).toISOString()).run();
  }
  if(env.onAnnouncementDetection)await env.onAnnouncementDetection(event);
  let f={score:null,status:'issuer_identity_unresolved',signals:{},evidence:[]},prior=[],metadataError=null,identityUnavailable=false;
  let warrantListingReconciled=false;
  if(event.cik){
    try{
      const {row,submissions}=await issuer(env,event.cik);
      event.company ||= row.company;event.ticker ||= row.ticker;
      if(event.status!=='historical'&&event.status!=='cancelled')env.market?.warm?.(event.ticker);
      if(env.onAnnouncementDetection)await env.onAnnouncementDetection(event);
      const tickers=submissions.tickers||[];
      warrantListingReconciled=tickers.length>1&&verifiedOrdinarySplitSecurity(event,tickers);
      event.multiple_securities=tickers.length>1&&!warrantListingReconciled;
    }catch(e){metadataError=e.message;identityUnavailable=true;}
    try{
      f=await financials(env,event.cik,now,refresh);
    }catch(e){
      metadataError ||= e.message;
      const pending=env.pendingFinancialDisclosure?.(event.cik,stamp());
      f={...f,status:pending?'financial_disclosure_pending':'financial_source_unavailable',
        pending_financial_filing:pending||null,error:e.message};
    }
    const history=issuerHistoryQuery(event.cik,etDay(now));
    prior=(await env.DB.prepare(history.sql).bind(...history.args).all()).results.map(r=>JSON.parse(r.payload));
    await queueHistorySearch(env,event,(k,p,priority,id)=>enqueue(env,k,p,priority,id),now);
  }
  const completed=stamp(),decision=screen(event,f,prior,completed);
  if(event.multiple_securities||identityUnavailable){
    if(decision.checks.announcement.state!=='fail')decision.result='needs_review';
    decision.checks.security={state:'unknown',reason:identityUnavailable?'Issuer identity source unavailable':'Multiple issuer securities require instrument reconciliation'};
  }
  else if(warrantListingReconciled)decision.checks.security={state:'pass',reason:'The complete SEC filing identifies the split-adjusted ordinary shares and separately lists the continuing warrants'};
  if (event.issuer_disclosure && !event.issuer_disclosure.ticker && !metadataError && !event.multiple_securities) {
    event.issuer_disclosure = {...event.issuer_disclosure, ticker: event.ticker||null};
  }
  const payload={...event,financials:f,...decision,analyzed_at:completed,metadata_error:metadataError,latency_seconds:Math.max(0,(Date.parse(completed)-Date.parse(event.first_seen_at))/1000),source_delay_seconds:event.published_at?Math.max(0,(Date.parse(event.first_seen_at)-Date.parse(event.published_at))/1000):null};
  if(event.publication_clock==='date_only_next_day')payload.source_delay_seconds=null;
  const id=await sha(event.id+':'+revision+':'+completed+':'+JSON.stringify(payload));
  await env.DB.batch([
    env.DB.prepare('UPDATE rs_events SET ticker=?,company=?,analyzed_at=?,result=?,score=?,ordinal_min=?,payload=? WHERE id=?').bind(event.ticker||null,event.company||null,completed,decision.result,f.score,decision.ordinal_min,JSON.stringify(payload),event.id),
    env.DB.prepare('INSERT OR IGNORE INTO rs_decisions(id,event_id,recorded_at,policy,payload) VALUES(?,?,?,?,?)').bind(id,event.id,completed,POLICY.id,JSON.stringify(payload)),
  ]);
  if(decision.result==='passes_screen')await env.DB.prepare('INSERT OR IGNORE INTO rs_alerts(id,event_id,created_at,kind,payload) VALUES(?,?,?,?,?)').bind(POLICY.id+':'+event.id,event.id,now,'research_screen_pass',JSON.stringify({ticker:event.ticker,score:f.score,ordinal_min:decision.ordinal_min,execution_ready:false})).run();
  if(metadataError&&queueEnrichment)await enqueue(env,'enrich',{
    id:event.id,published_at:event.published_at,
  },8,'retry-score:'+event.id+':'+Math.floor(Date.now()/3600000));
  if(env.onShadowDecision)await env.onShadowDecision(payload);
  return payload;
}
export function filingText(raw,{includeCertificates=false}={}){const docs=[...raw.matchAll(/<DOCUMENT>([\s\S]*?)<\/DOCUMENT>/gi)];if(!docs.length)return raw;return docs.map(x=>x[1]).filter(t=>/<TYPE>\s*(?:8-K|6-K|10-[KQ]|20-F|40-F|EX-99)/i.test(t)||(includeCertificates&&/<TYPE>\s*EX-3/i.test(t))).join('\n');}
export const ANNOUNCEMENT_TERMS_VERSION='announcement_terms.2026-12-11.v1';
function meetingHeadline(text) {
  return /^.{1,140}\bschedules? (?:an? )?(?:extraordinary |special )?(?:general |shareholder[s']* )?meeting\b.{0,100}\bto authorize (?:a )?potential (?:share consolidation|reverse (?:stock |share )?split)\s*$/i.test(String(text).trim());
}
function meetingExcerpt(event) {
  return event.sources?.length===1&&event.sources[0].representation==='primary_publisher_rss_excerpt'&&
    event.evidence?.some(meetingHeadline);
}
async function verifyCompletedHistory(env, filing, source, raw, text, parsed, representation) {
  if(!parsed?.historical_date||representation!=='complete_submission')return false;
  const clock=exactFilingClock(raw,{...filing,url:source.url,source_sha256:source.hash},source.captured_at);
  if(!clock)return false;
  const completion=completedSplitEvidence(plain(text),{published_at:clock.published_at,now:source.captured_at});
  const dates=new Set(completion.map(row=>row.date));
  if(dates.size!==1||!dates.has(parsed.historical_date))return false;
  const completedText=plain(text).replace(/\s+/g,' ');
  // Some filings give a charter action and its later first adjusted trading day
  // in adjacent sentences. Bind both clocks to the same expressly named action.
  const paired=/\bOn ([A-Z][a-z]+ \d{1,2}, 20\d{2}), [\w\s.,“”"'()&’–-]{1,140}? effected a 1-for-([\d,]+) reverse (?:stock|share) split\b[^;]{1,260}?\. The Reverse (?:Stock|Share) Split became effective in the marketplace on ([A-Z][a-z]+ \d{1,2}, 20\d{2})\./i.exec(completedText);
  const aliases={};
  if(paired&&iso(paired[3])?.slice(0,10)===parsed.historical_date){
    const legal=iso(paired[1])?.slice(0,10),ratio=Number(paired[2].replaceAll(',',''));
    if(legal&&legal<=parsed.historical_date&&Number.isSafeInteger(ratio)&&ratio>1)
      Object.assign(aliases,{legal_effective_date:legal,first_adjusted_trading_date:parsed.historical_date,ratio});
  }
  return recordVerifiedHistory(env,{cik:filing.cik,effective_date:parsed.historical_date,...aliases,
    known_at:source.captured_at,observed_at:source.captured_at,verified:true,source_url:source.url,
    source_sha256:source.hash,verification:'explicit_completed_primary_clause',completion_evidence:completion});
}
export async function replayAnnouncement(env,id){
  const row=await env.DB.prepare('SELECT payload FROM rs_events WHERE id=?').bind(id).first();if(!row)return;
  const original=JSON.parse(row.payload);let sources=(original.sources||[]).filter(s=>s.sha256&&!/-index\.html(?:$|\?)/i.test(s.url)&&!s.url.startsWith('https://data.sec.gov/'));
  const existingDisclosure=original.issuer_disclosure;
  const securityReview=original.status==='scheduled'&&original.multiple_securities&&existingDisclosure?.source?.complete;
  if(securityReview){
    sources=sources.filter(s=>s.url===existingDisclosure.source.url&&s.sha256===existingDisclosure.source.sha256&&s.accession===existingDisclosure.source.accession);
    if(sources.length!==1)return {changed:false};
  }else{
    const amendments=sources.filter(s=>/\/A$/.test(s.form||''));if(amendments.length===1)sources=amendments;
    if(!['authorization','needs_review'].includes(original.status))return {changed:false};
  }
  if(!sources.length||sources.length>8)throw new Error('Announcement replay needs bounded archived primary sources');
  const excerpt=meetingExcerpt(original);
  if(!excerpt&&sources.some(s=>!['complete_submission','official_primary_report_and_exhibits','original_release'].includes(s.representation))){
    const at=stamp(),gap={version:ANNOUNCEMENT_TERMS_VERSION,at,event_id:id,status:'blocked_primary_body_missing',original_event:original,requires_original_body:true,not_original_clock_fill:true},raw=JSON.stringify(gap),key='review/repairs/'+await sha(raw)+'.json';
    await env.EVIDENCE.put(key,new TextEncoder().encode(raw),{httpMetadata:{contentType:'application/json'}});await state(env,'announcement_replay_gap:'+id,JSON.stringify({at,object_key:key,requires_original_body:true}));return {changed:false,source_gap:'incomplete_primary_representation',object_key:key};
  }
  const text=[],rawBodies=[];
  for(const source of sources){
    sourceURL(source.url);
    const object=await env.EVIDENCE.get('documents/'+source.sha256);
    if(!object)throw new Error('Archived primary announcement is missing');
    const bytes=new Uint8Array(await object.arrayBuffer());
    if(bytes.length>96*1024*1024||await sha(bytes)!==source.sha256)throw new Error('Archived announcement integrity check failed');
    const raw=new TextDecoder().decode(bytes);
    if(excerpt&&!meetingHeadline(raw.split('\n',1)[0]))return {changed:false};
    rawBodies.push(raw);
    text.push(raw.startsWith('%PDF-')?await env.extractAnnouncementText(bytes,{pdfProfile:env.COLLECTOR_MODE==='external_collector'?'external_primary_report':'standard'}):filingText(raw,{includeCertificates:true}));
  }
  let parsed;
  if(securityReview){
    const disclosure=issuerSplitDisclosure({
      terms:original,text:text[0],source:existingDisclosure.source,ticker:existingDisclosure.ticker,cik:existingDisclosure.cik,
      publishedAt:existingDisclosure.published_at,receivedAt:existingDisclosure.received_at,publicationClock:existingDisclosure.publication_clock,
    });
    if(disclosure.split_adjusted_ticker!==original.ticker||!disclosure.continuing_warrant_symbols.length)return {changed:false};
    parsed={issuer_disclosure:disclosure};
  }else{
    parsed=classifyAnnouncement(text.join('\n'),{published_at:original.published_at,form:sources[0].form});
  }
  if(excerpt){
    if(parsed?.status!=='authorization')return {changed:false};
    Object.assign(parsed,{primary_content_complete:false,ratio:null,effective_date:null,legal_effective_date:null,trading_date:null});
  }
  if(!securityReview&&original.cik&&sources.length===1){
    const source=sources[0],captured=await env.DB.prepare('SELECT captured_at FROM rs_documents WHERE sha256=?').bind(source.sha256).first();
    const filing={cik:original.cik,ticker:original.ticker,form:source.form,accession:source.accession,
      filed:source.filed||etDay(original.published_at),published_at:original.published_at,first_seen_at:original.first_seen_at,url:source.url};
    const archived={url:source.url,hash:source.sha256,captured_at:captured?.captured_at};
    await verifyCompletedHistory(env,filing,archived,rawBodies[0],text[0],parsed,source.representation);
    if(env.onFinancialDisclosure&&source.form)await handoffFiling(env,filing,archived,rawBodies[0],text[0],source.representation);
  }
  const decisionNeedsRepair=original.checks?.announcement?.state==='fail'&&original.result==='needs_review';
  if(!parsed||(!securityReview&&!decisionNeedsRepair&&['status','ratio','effective_date','legal_effective_date','trading_date','terms_version'].every(k=>parsed[k]===original[k])
    &&JSON.stringify(parsed.implementation_conditions||[])===JSON.stringify(original.implementation_conditions||[])))return {changed:false};
  const at=stamp(),raw=JSON.stringify({schema:'reverse_split_announcement_repair.v1',version:ANNOUNCEMENT_TERMS_VERSION,recorded_at:at,original_event:original,corrected_terms:parsed,not_original_clock_fill:true}),key='review/repairs/'+await sha(raw)+'.json';
  await env.EVIDENCE.put(key,new TextEncoder().encode(raw),{httpMetadata:{contentType:'application/json'}});
  const published_at=securityReview?original.published_at:original.latest_publication_at||original.published_at;
  await recordEvent(env,{...original,...parsed,published_at,classification_repair:{version:ANNOUNCEMENT_TERMS_VERSION,at,original_object_key:key}},{preserveEventId:true});
  return {changed:true,original_object_key:key};
}
async function queueAnnouncementRepairs(env){
  const marker='repair:'+ANNOUNCEMENT_TERMS_VERSION;if(await state(env,marker))return;
  const rows=(await env.DB.prepare(`SELECT id,payload FROM rs_events WHERE first_seen_at>=? AND
    (json_extract(payload,'$.status') IN ('authorization','needs_review') OR
     (json_extract(payload,'$.status')='scheduled' AND json_extract(payload,'$.multiple_securities')=1 AND
      json_extract(payload,'$.issuer_disclosure.source.complete')=1)) ORDER BY first_seen_at DESC`).bind(new Date(Date.now()-2*DAY).toISOString()).all()).results;let queued=0;const skipped=[];
  for(const row of rows){const event=JSON.parse(row.payload);if(!event.sources?.length||!meetingExcerpt(event)&&event.sources.some(s=>!['complete_submission','official_primary_report_and_exhibits','original_release'].includes(s.representation))){skipped.push({event_id:row.id,reason:'Original primary representation is incomplete; no automatic relabel.'});continue;}await enqueue(env,'classification_replay',{id:row.id},8,'classification-replay:'+ANNOUNCEMENT_TERMS_VERSION+':'+row.id);queued++;}
  await state(env,marker,JSON.stringify({at:stamp(),queued,skipped,originals:'review/repairs/',historical_decisions_unchanged:true,not_original_clock_fills:true}));
}

export async function handoffFiling(env, filing, source, raw, text, representation) {
  const archived=await env.DB.prepare('SELECT captured_at FROM rs_documents WHERE sha256=?').bind(source.hash).first();
  const disclosure={...filing,url:source.url,original_submission_url:filing.url,representation,
    filed:filing.filed||etDay(filing.published_at||stamp()),source_sha256:source.hash,
    captured_at:archived?.captured_at||source.captured_at,
    changes_financial_statements:changesFinancialStatements(filing.form,text)};
  const clock=exactFilingClock(raw,disclosure,disclosure.captured_at);
  await env.onFinancialDisclosure({...disclosure,publication_clock:clock?.publication_clock||'date_only_next_day',...clock});
}

async function filingJob(env,p){
  const row=await env.DB.prepare('SELECT * FROM rs_filings WHERE accession=?').bind(p.accession).first();
  if(row?.state==='complete'&&!p.reviewed_replay)return;
  if(p.reviewed_replay&&!env.recoveryCapture)throw new Error('Reviewed replay requires a pinned source capture');
  const downloaded=await loadFilingDocuments({...env,onDocumentReview:async(doc,review)=>{const proof=await archive(env,doc);const raw=JSON.stringify({...review,source_sha256:proof.hash,object_key:proof.key});await env.EVIDENCE.put('review/document-reviews/'+await sha(raw)+'.json',new TextEncoder().encode(raw),{httpMetadata:{contentType:'application/json'}});},onDocumentIssue:async(doc,error)=>{const proof=await archive(env,doc);await state(env,'document_issue:'+proof.hash,JSON.stringify({at:stamp(),url:doc.url,source_sha256:proof.hash,object_key:proof.key,error:error.message,diagnostic:error.extraction_diagnostic||null,admitted_to_signals:false}));}},p,(url,options)=>limitedFetch(env,url,options)),raw=downloaded.raw;
  const bound=/ACCESSION NUMBER:\s*([\d-]+)/i.exec(raw)?.[1];if(bound&&bound!==p.accession)throw new Error('Filing accession mismatch');
  const text=filingText(raw,{includeCertificates:true});
  const publishedAt=row?.published_at||p.published_at;
  const receivedAt=row?.first_seen_at||p.first_seen_at;
  const parsed=classifyAnnouncement(text,{published_at:publishedAt||receivedAt,form:p.form});
  const known=env.onFinancialDisclosure?await env.DB.prepare('SELECT id FROM rs_events WHERE cik=? LIMIT 1').bind(p.cik).first():null;
  const captured=[];for(const doc of [...downloaded.documents,...(downloaded.identity_documents||[])])captured.push(parsed||known?{...await archive(env,doc),url:doc.url,form:doc.form||p.form}:{hash:await sha(doc.bytes),url:doc.url,form:doc.form||p.form});const source=captured[0];
  const ticker=parsed ? /<ix:nonNumeric[^>]*name=["']dei:TradingSymbol["'][^>]*>([^<]+)/i.exec(raw)?.[1]?.trim()||
    listedSplitSymbol(text) : null;
  validateReviewedReplay(p,parsed,ticker);
  await verifyCompletedHistory(env,p,source,raw,text,parsed,downloaded.representation);
  let disclosure = null;
  if (parsed && /^(?:8-K|6-K)(?:\/A)?$/.test(p.form||'')) {
    disclosure = issuerSplitDisclosure({
      terms: parsed, text, ticker: ticker||null, cik: p.cik, publishedAt, receivedAt,
      publicationClock: p.publication_clock||'timestamp',
      source: {
        url: source.url, sha256: source.hash, captured_at: source.captured_at,
        complete: downloaded.representation === 'complete_submission' && bound === p.accession,
        accession: p.accession,
      },
    });
    // An accession has its own clock even after its event is linked to earlier filings.
    const at = stamp();
    if (disclosure.publication_clock === 'timestamp' && publishedAt &&
        Date.parse(publishedAt) <= Date.parse(at) && Date.parse(at) - Date.parse(publishedAt) <= 15 * 60_000) {
      const alert = {...disclosure, detected_at: at, research_only: true};
      await env.DB.prepare('INSERT OR IGNORE INTO rs_alerts(id,event_id,created_at,kind,payload) VALUES(?,?,?,?,?)')
        .bind('sec-split-discovery:'+p.accession+':'+source.hash,'sec:'+p.accession,at,'sec_split_discovery',JSON.stringify(alert)).run();
    }
  }
  if(env.onFinancialDisclosure&&(known||parsed)&&/^(?:10-[KQ]|20-F|40-F|6-K|8-K)/.test(p.form||''))
    await handoffFiling(env,{...p,published_at:publishedAt},source,raw,text,downloaded.representation);
  let event=null;
  if(parsed){
    const financial_transaction=downloaded.texts.map((body,i)=>transactionContext(filingText(body),{
      url:captured[i].url,sha256:captured[i].hash,published_at:publishedAt
    })).filter(Boolean).sort((a,b)=>
      Number(b.merger_linked)+Number(b.cash_distribution_disclosed)-
      Number(a.merger_linked)-Number(a.cash_distribution_disclosed)
    )[0];
    event=await recordEvent(env,{...parsed,...(financial_transaction?{financial_transaction}:{}),issuer_disclosure:disclosure,id:'sec:'+p.accession,cik:p.cik,ticker:ticker||null,company:/COMPANY CONFORMED NAME:\s*([^\r\n]+)/i.exec(raw)?.[1]?.trim()||null,published_at:publishedAt,first_seen_at:receivedAt,discovery_path:p.discovery_path||'sec_current_feed',publication_clock:p.publication_clock||'timestamp',sources:captured.map(d=>({url:d.url,sha256:d.hash,accession:p.accession,form:d.form,filed:p.filed||etDay(publishedAt||receivedAt),representation:downloaded.representation,index_url:downloaded.index_url})),clock_basis:p.publication_clock==='date_only_next_day'?'SEC daily index: conservative next-day availability; first public release time is unknown':'SEC feed publication; separately recorded first observation'});
  }
  if(/^10-[KQ]|20-F|40-F/.test(p.form||'')){
    const active=(await env.DB.prepare('SELECT id FROM rs_events WHERE cik=? AND effective_date>=?').bind(p.cik,etDay(Date.now())).all()).results;
    for(const e of active)await enqueue(env,'rescore',{id:e.id,refresh:true},7,'financial-update:'+p.accession+':'+e.id);
  }
  await env.DB.prepare("UPDATE rs_filings SET state='complete',source_sha256=?,event_id=? WHERE accession=?").bind(source.hash,event?.id||null,p.accession).run();
}
function validateReviewedReplay(job,terms,ticker,cik=job.cik){
 const expected=job.reviewed_replay;
 if(expected&&(terms?.status!=='scheduled'||terms.ratio!==expected.ratio||ticker!==expected.ticker||
    cik!==expected.cik||![terms.effective_date,terms.trading_date].includes(expected.action_day)))
   throw new Error('Reviewed replay terms or issuer do not match the primary source');
}
async function tickerCIK(env,ticker){
  let key=await state(env,'ticker_map_key'),at=await state(env,'ticker_map_at'),raw;
  if(key&&Date.now()-Date.parse(at)<DAY){const obj=await env.EVIDENCE.get(key);if(obj)raw=await obj.json();}
  if(!raw){const source=await archive(env,await limitedFetch(env,'https://www.sec.gov/files/company_tickers.json',{maximum:5*1024*1024}));raw=JSON.parse(source.text);await state(env,'ticker_map_key',source.key);await state(env,'ticker_map_at',stamp());}
  const matches=Object.values(raw).filter(x=>x.ticker===ticker);return matches.length===1?String(Number(matches[0].cik_str)):null;
}
async function reviewedNewsCIK(env,ticker,expected){
  if(!ticker||ticker!==expected.ticker)return null;
  const cik=canonicalCik(expected.cik);
  if(!cik)return null;
  const url=`https://data.sec.gov/submissions/CIK${cik.padStart(10,'0')}.json`;
  const doc=await limitedFetch(env,url,{maximum:5*1024*1024,timeoutMs:10_000});
  const identity=JSON.parse(new TextDecoder().decode(doc.bytes));
  if(canonicalCik(identity.cik)!==cik||!Array.isArray(identity.tickers)||!identity.tickers.includes(ticker))return null;
  await archive(env,doc);
  return cik;
}
async function newsJob(env,p){
  let source,representation='original_release';
  // An owner-reviewed, checksum-bound issuer original can supplement a publisher
  // challenge. This cannot change the original feed/receipt clocks.
  const request=await state({DB:env.controlDB||env.DB},'reviewed_news_source:'+await sha(p.url));let supplement;
  if(request){supplement=JSON.parse(request);const u=new URL(supplement.url);if(supplement.publisher_url!==p.url||!/^\d{1,10}$/.test(supplement.cik||'')||!/^[a-f0-9]{64}$/.test(supplement.sha256||'')||u.protocol!=='https:'||u.username||u.password||u.port||!Number.isFinite(Date.parse(supplement.reviewed_at)))throw new Error('Reviewed issuer source binding is invalid');const object=await env.EVIDENCE.get('documents/'+supplement.sha256);if(!object)throw new Error('Reviewed issuer original is missing');const bytes=new Uint8Array(await object.arrayBuffer());if(bytes.length>5*1024*1024||await sha(bytes)!==supplement.sha256)throw new Error('Reviewed issuer original checksum mismatch');source={text:new TextDecoder().decode(bytes),hash:supplement.sha256};representation='reviewed_primary_issuer_release';}
  try{if(!source)source=await archive(env,await limitedFetch(env,p.url,{maximum:5*1024*1024}));}
  catch(error){
    const publisher=SOURCES.find(s=>s.kind==='news'&&s.id===p.primary_publisher&&s.url===p.primary_feed_url),host=new URL(p.url).hostname,validHost=publisher&&(publisher.id==='businesswire'?['businesswire.com','www.businesswire.com'].includes(host):publisher.id==='prnewswire'?host==='www.prnewswire.com':['www.globenewswire.com','rss.globenewswire.com'].includes(host));
    if(!validHost||!p.excerpt||p.excerpt.length>64000)throw error;
    source=await archive(env,{url:new URL(p.primary_feed_url),bytes:new TextEncoder().encode(p.title+'\n'+p.excerpt)});representation='primary_publisher_rss_excerpt';
  }
  const capturedPublication=p.published_at||iso(/(?:datePublished[\"']?\s*[:=]\s*[\"']|(?:property|name)=[\"']article:published_time[\"'][^>]*content=[\"'])([^\"'<>]+)/i.exec(source.text)?.[1]);
  const article=new URL(p.url).hostname==='www.prnewswire.com'&&
    /<section\b[^>]*class=["'][^"']*\brelease-body\b[^>]*>[\s\S]*?<\/section>/i.exec(source.text)?.[0]||source.text;
  const parsed=classifyAnnouncement(article,{published_at:capturedPublication});
  if(!parsed){validateReviewedReplay(p,parsed,null);return;}
  if((p.discovery_path==='publisher_archive_catchup'&&!capturedPublication)||(capturedPublication&&Date.parse(capturedPublication)>Date.now()+2000)){parsed.status='needs_review';parsed.reason='Archive discovery has no valid original publication timestamp';}
  const text=plain(article),ticker=/\b(?:NASDAQ|NYSE(?:\s+AMERICAN)?|OTCQ[BX])\s*[:Ã¯Â¼Å¡]\s*([A-Z][A-Z0-9.-]{0,11})\b/i.exec(text)?.[1]?.toUpperCase();let cik=null;
  if(p.reviewed_replay)cik=await reviewedNewsCIK(env,ticker,p.reviewed_replay);
  else if(ticker)try{cik=await tickerCIK(env,ticker);}catch(e){log('news_identity_pending',{ticker,error:e.message});}
  if(supplement&&cik!==supplement.cik)throw new Error('Reviewed issuer original does not match the independently resolved ticker CIK');
  validateReviewedReplay(p,parsed,ticker,cik);
  parsed.primary_content_complete=representation!=='primary_publisher_rss_excerpt';
  if(representation==='primary_publisher_rss_excerpt'&&!(parsed.status==='authorization'&&meetingHeadline(p.title))){parsed.status='needs_review';parsed.legal_effective_date=null;parsed.trading_date=null;parsed.reason='Publisher RSS detection saved; complete primary body still required to verify selected terms or corrections';}
  if(!parsed.primary_content_complete)Object.assign(parsed,{ratio:null,effective_date:null,legal_effective_date:null,trading_date:null});
  const publicationClock = capturedPublication?'timestamp':'unknown';
  const receivedAt = p.first_seen_at||stamp();
  const disclosure = issuerSplitDisclosure({
    terms: parsed, text: article, ticker: ticker||null, cik, publishedAt: capturedPublication, receivedAt, publicationClock,
    source: {url: source.url||p.url, sha256: source.hash, captured_at: source.captured_at||null,
      complete: representation==='original_release' && NEWS_HOSTS.has(new URL(source.url||p.url).hostname)},
  });
  if (!p.primary_publisher && parsed.status==='scheduled' && disclosure.source.complete && capturedPublication &&
      Date.parse(receivedAt)>=Date.parse(capturedPublication) &&
      p.discovery_path!=='publisher_archive_catchup') {
    const host=new URL(source.url||p.url).hostname;
    const publisher=host.replace(/^(www|rss|feed)\./,'').split('.')[0];
    await recordDiscovery(env,{
      source:'market_news:'+publisher,ticker:ticker||null,cik,url:p.url,title:p.title,
      published_at:capturedPublication,received_at:receivedAt,ratio:parsed.ratio,
      action_day:parsed.trading_date||parsed.effective_date,source_sha256:source.hash,baseline:false,
    });
  }
  const financial_transaction=representation==='original_release'
    ? transactionContext(article,{url:source.url||p.url,sha256:source.hash,published_at:capturedPublication}) : null;
  await recordEvent(env,{...parsed,...(financial_transaction?{financial_transaction}:{}),issuer_disclosure:disclosure,id:'news:'+await sha(p.url),cik,ticker:ticker||null,company:p.title,published_at:capturedPublication,first_seen_at:receivedAt,discovery_path:p.discovery_path||p.primary_publisher||'publisher_article',publication_clock:publicationClock,sources:[{url:supplement?.url||p.url,sha256:source.hash,representation,reviewed_at:supplement?.reviewed_at,original_publisher_url:supplement?p.url:undefined,feed_url:representation==='primary_publisher_rss_excerpt'?p.primary_feed_url:undefined}],clock_basis:'Publisher feed timestamp; separately recorded first observation; earliest public release may be earlier'});
}
async function historyJob(env,p){
  const end=p.end||etDay(Date.now()),start=p.start||new Date(Date.now()-10*365*DAY).toISOString().slice(0,10),offset=p.offset||0;
  const doc=await limitedFetch(env,historySearchURL(p.cik,{offset,start,end}),{maximum:5*1024*1024}),source=await archive(env,doc),page=historySearchPage(JSON.parse(source.text),p.cik,{offset,end});
  await env.DB.prepare('UPDATE rs_issuers SET history_status=? WHERE cik=?').bind(page.complete?'search_complete':'partial',p.cik).run();
  await state(env,'history_search:'+p.cik,JSON.stringify({version:HISTORY_SEARCH_VERSION,observed_at:stamp(),offset,total:page.total,complete:page.complete,source_sha256:source.hash,object_key:source.key,verified_prior_actions_are_separate:true}));
  for(const row of page.filings){const payload={cik:p.cik,accession:row.accession,filed_on:row.filed,published_at:dateOnlyAvailable(row.filed),url:`https://www.sec.gov/Archives/edgar/data/${p.cik}/${row.accession.replaceAll('-','')}/${row.accession}.txt`};const id='history-filing:'+row.accession;await enqueue(env,'history_filing',payload,p.urgent?11:2,id);if(p.urgent)await env.DB.prepare("UPDATE rs_jobs SET priority=max(priority,11) WHERE id=? AND state='pending'").bind(id).run();}
  if(page.next!==null)await enqueue(env,'history',{cik:p.cik,start,end,offset:page.next,urgent:!!p.urgent},p.urgent?12:3,'history:v2:'+p.cik+':'+end+':'+page.next);
}
// Use both canonical representations. Older checkpoints used zero-padded CIKs.
export async function recordVerifiedHistory(env, record) {
  const cik=canonicalCik(record.cik), day=record.effective_date;
  if(!cik||record.verified!==true||!record.completion_evidence?.some(row=>row.date===day))return false;
  const result=await env.DB.prepare(`INSERT OR IGNORE INTO rs_history(id,cik,effective_date,known_at,verified,payload)
    SELECT ?,?,?,?,1,? WHERE NOT EXISTS (SELECT 1 FROM rs_history WHERE cik IN (?,?) AND verified=1
      AND (effective_date IN (?,?,?) OR json_extract(payload,'$.first_adjusted_trading_date')=?
           OR json_extract(payload,'$.legal_effective_date')=? OR json_extract(payload,'$.source_sha256')=?))`)
    .bind(cik+':'+day,cik,day,record.known_at,JSON.stringify(record),cik,cik.padStart(10,'0'),day,record.legal_effective_date||day,
      record.first_adjusted_trading_date||day,day,day,record.source_sha256).run();
  return Boolean(result.meta?.changes);
}

async function historyFiling(env,p){
  const cik=canonicalCik(p.cik);
  if(!cik)throw new Error('Invalid historical issuer identity');
  const downloaded=await loadFilingDocuments(env,p,(url,options)=>limitedFetch(env,url,options)),captured=[];for(const doc of downloaded.documents)captured.push({...await archive(env,doc),url:doc.url});const source=captured[0],text=plain(filingText(downloaded.raw));
  // Only an explicit completed action, with a single bound date, establishes a prior split.
  if(p.expected_sha256&&source.hash!==p.expected_sha256)throw new Error('Reviewed historical source hash mismatch');
  const header=downloaded.representation==='complete_submission'?downloaded.raw.slice(0,8192).split('<DOCUMENT>',1)[0]:'';
  const filedOn=p.filed_on||/^FILED AS OF DATE:[ \t]*(\d{4})(\d{2})(\d{2})[ \t]*\r?$/m.exec(header)?.slice(1).join('-');
  const issuer=/CENTRAL INDEX KEY:\s*(\d+)/.exec(header)?.[1];
  const accession=/ACCESSION NUMBER:\s*([\d-]+)/.exec(header)?.[1];
  if((issuer&&canonicalCik(issuer)!==cik)||(accession&&accession!==p.accession))throw new Error('Historical filing identity mismatch');
  if(env.onFinancialDisclosure&&issuer&&accession){
    const filing=await env.DB.prepare('SELECT * FROM rs_filings WHERE accession=? AND cik=?').bind(accession,cik).first();
    if(filing&&changesFinancialStatements(filing.form,text)){
      await handoffFiling(env,{...filing,url:filing.source_url,filed:filedOn},source,downloaded.raw,text,downloaded.representation);
    }
  }
  const completion=completedSplitEvidence(text,{published_at:p.published_at,filed_on:filedOn}),dates=completion.map(r=>r.date);
  const uniqueDates=new Set(dates);
  if(p.expected_effective_date&&(uniqueDates.size!==1||!uniqueDates.has(p.expected_effective_date)))throw new Error('Reviewed split date was not confirmed by the primary filing');
  if(uniqueDates.size===1){const d=dates[0],record={cik,effective_date:d,known_at:p.published_at,verified:true,source_url:source.url,source_sha256:source.hash,sources:captured.map(s=>({url:s.url,sha256:s.hash,representation:downloaded.representation})),verification:'explicit_completed_primary_clause',ratio:p.reviewed_ratio,repair_version:p.repair_version,observed_at:stamp(),completion_evidence:completion.filter(r=>r.date===d)};
    await recordVerifiedHistory(env,record);
    const active=(await env.DB.prepare('SELECT id,published_at,result FROM rs_events WHERE cik IN (?,?) AND effective_date>?')
      .bind(cik,cik.padStart(10,'0'),etDay(Date.now())).all()).results;
    for(const r of active)await enqueue(env,'rescore',{id:r.id,published_at:r.published_at},
      r.result==='needs_review'?12:7,'history-rescore:'+(p.repair_version?p.repair_version+':':'')+p.accession+':'+r.id);
  }
}
export async function reconcile(env){
  const gaps=(await env.DB.prepare("SELECT * FROM rs_source_gaps WHERE resolved_at IS NULL AND source_id LIKE 'sec-%'").all()).results;
  const unfinished=[];
  for(const day of reconciliationDays(new Date().toISOString(),gaps)){
    const d=new Date(day+'T12:00:00Z');
    const id='reconcile:'+day;if(await state(env,id))continue;
    const url=`https://www.sec.gov/Archives/edgar/daily-index/${d.getUTCFullYear()}/QTR${Math.floor(d.getUTCMonth()/3)+1}/master.${day.replaceAll('-','')}.idx`;
    try{let doc,rows,representation='daily_index';
      try{doc=await limitedFetch(env,url,{maximum:12*1024*1024});rows=parseDailyIndex(new TextDecoder().decode(doc.bytes),day);}catch(error){
        if(env.deadline&&Date.now()+3000>=env.deadline)throw error;
        if(doc){const rejected=await archive(env,doc);await state(env,'rejected_index:'+day,JSON.stringify({at:stamp(),error:error.message,source_sha256:rejected.hash,object_key:rejected.key}));}
        const quarterly=`https://www.sec.gov/Archives/edgar/full-index/${d.getUTCFullYear()}/QTR${Math.floor(d.getUTCMonth()/3)+1}/master.idx`;doc=await limitedFetch(env,quarterly,{maximum:48*1024*1024});rows=parseDailyIndex(new TextDecoder().decode(doc.bytes),day);representation='quarterly_index_day_filter';
      }
      const found=rows.map(r=>({...r,published_at:dateOnlyAvailable(r.filed),discovery_path:'sec_daily_index',publication_clock:'date_only_next_day'})),count=found.length;await addFilings(env,found,1);
      const proof=await archive(env,doc);await state(env,id,JSON.stringify({at:stamp(),filings:count,url:doc.url,representation,source_sha256:proof.hash,object_key:proof.key}));await state(env,'last_reconciliation',stamp());
    }catch(e){unfinished.push({day,error:e.message});await state(env,'reconciliation_error',JSON.stringify({day,error:e.message,at:stamp()}));log('reconciliation_failure',{day,error:e.message});}
  }
  if(!env.ISOLATED_PUBLISHER_RECOVERY)await recoverPublisherGaps(env,{fetchDocument:(u,o)=>limitedFetch(env,u,o),enqueue:(k,p,priority,id)=>enqueue(env,k,p,priority,id),hash:sha});
  for(const gap of (await env.DB.prepare("SELECT * FROM rs_source_gaps WHERE resolved_at IS NULL AND source_id LIKE 'sec-%'").all()).results){let covered=true;for(let t=Date.parse(gap.start_at.slice(0,10)+'T12:00:00Z');t<=Date.parse(gap.end_at.slice(0,10)+'T12:00:00Z');t+=DAY){const d=new Date(t);if([0,6].includes(d.getUTCDay()))continue;if(!await state(env,'reconcile:'+d.toISOString().slice(0,10)))covered=false;}if(covered)await env.DB.prepare('UPDATE rs_source_gaps SET resolved_at=? WHERE id=?').bind(stamp(),gap.id).run();}
  await state(env,'reconciliation_status',JSON.stringify({at:stamp(),status:unfinished.length?'incomplete':'complete',unfinished}));
  if(unfinished.length){const error=new Error('Reconciliation incomplete: '+unfinished.map(r=>r.day).join(', '));error.code='RECONCILIATION_INCOMPLETE';throw error;}
}
export function reconciliationDays(now,gaps=[]){
  const wanted=new Set(),today=String(now).slice(0,10),floor=Date.parse(today+'T12:00:00Z')-31*DAY;
  for(let ago=1;ago<=7;ago++)wanted.add(new Date(Date.parse(today+'T12:00:00Z')-ago*DAY).toISOString().slice(0,10));
  for(const g of gaps)if(g.source_id.startsWith('sec-'))for(let t=Math.max(floor,Date.parse(g.start_at.slice(0,10)+'T12:00:00Z'));t<=Date.parse(g.end_at.slice(0,10)+'T12:00:00Z')&&t<Date.parse(today+'T12:00:00Z');t+=DAY)wanted.add(new Date(t).toISOString().slice(0,10));
  return [...wanted].filter(day=>![0,6].includes(new Date(day+'T12:00:00Z').getUTCDay())).sort().reverse();
}
export async function consume(batch,env){
  for(const message of batch.messages){const {id,token}=message.body||{},now=Date.now();const row=await env.DB.prepare("UPDATE rs_jobs SET state='running',attempts=attempts+1,lease_until=?,updated_at=? WHERE id=? AND token=? AND state='queued' RETURNING *").bind(now+600000,stamp(),id,token).first();if(!row){message.ack();continue;}
    if(row.kind==='filing'&&row.priority>=14)log('urgent_filing_started',{id,priority:row.priority,
      queued_ms:now-Date.parse(row.created_at),ready_wait_ms:now-Math.max(Date.parse(row.created_at),row.available_at),
      deadline_ms:env.deadline?env.deadline-now:null});
    try{const p=JSON.parse(row.payload),recovery=(p.recovery_bundle_sha256&&p.recovery_bundle_sha256===env.recoveryBundle?.sha256)||row.id==='filing:0001193125-26-467904',work=recovery?{...env,recoveryCapture:env.recoveryBundle?.sha256}:env;if(row.kind==='filing')await filingJob(work,p);else if(row.kind==='news')await newsJob(work,p);else if(row.kind==='history')await historyJob(env,p);else if(row.kind==='history_filing')await historyFiling(env,p);else if(row.kind==='classification_replay')await replayAnnouncement(env,p.id);else if(row.kind==='rescore'||row.kind==='enrich'){const e=await env.DB.prepare('SELECT payload FROM rs_events WHERE id=?').bind(p.id).first();if(e){const result=await recordEvent(env,JSON.parse(e.payload),{...p,queueEnrichment:false,preserveEventId:true});if(result?.metadata_error)throw new Error(result.metadata_error);}}else if(row.kind==='reconcile')await reconcile(env);else if(row.kind==='publisher_recovery')await recoverPublisherGaps(env,{fetchDocument:(u,o)=>limitedFetch(env,u,o),enqueue:(k,p,priority,id)=>enqueue(env,k,p,priority,id),hash:sha});else throw new Error('Unsupported job kind');
      await env.DB.prepare("UPDATE rs_jobs SET state='complete',error=NULL,updated_at=? WHERE id=? AND token=?").bind(stamp(),id,token).run();message.ack();
    }catch(e){const deferred=e.code==='RECONCILIATION_INCOMPLETE'||/source deadline|SEC access is in backoff|SEC request budget occupied|Source returned HTTP (403|429)|abort|timeout/i.test(e.message),attempts=Math.max(0,row.attempts-(deferred?1:0)),delay=Math.min(3600000,30000*2**Math.min(deferred?2:attempts,7));await env.DB.prepare('UPDATE rs_jobs SET state=?,attempts=?,error=?,available_at=?,updated_at=? WHERE id=? AND token=?').bind(attempts>=6?'failed':'pending',attempts,e.message,Date.now()+delay,stamp(),id,token).run();log(deferred?'job_deferred':'job_failure',{id,kind:row.kind,error:e.message,attempt:attempts,backoff_ms:delay,elapsed_ms:Date.now()-now});message.ack();}
  }
}
export async function repairReviewedLargePdf(env){
  return recoverReaderFailures(env,{hash:sha,version:'reviewed_large_pdf.2026-11-15.v1',eligible:(error,row)=>row.id==='filing:0001213900-26-119240'&&error==='Announcement PDF requires verified readable text'});
}
export async function scheduled(event,env){
  if(env.ENABLED!=='true'){await state(env,'service_mode','paused');return;}
  await state(env,'last_tick',stamp());await state(env,'service_mode',env.COLLECTOR_MODE||'research_monitor');
  if(env.COLLECTOR_MODE==='external_collector')await recoverReaderFailures(env,{hash:sha});
  if(env.COLLECTOR_MODE==='external_collector'){
    await queueAnnouncementRepairs(env);
    await queueWatchlistHistoryBackfill(env,{hash:sha,enqueue:(k,p,priority,id)=>enqueue(env,k,p,priority,id),dateOnlyAvailable});
    const now=stamp(),day=etDay(now);
    if(await state(env,'watchlist_preparation_day')!==day){
      for(const {cik} of WATCHLIST){
        const history=JSON.parse(await state(env,'history_search:'+cik)||'null');
        if(!history?.complete||Date.parse(now)-Date.parse(history.observed_at)>7*DAY){
          await queueHistorySearch(env,{cik},(kind,p,priority,id)=>enqueue(env,kind,p,priority,id),now);
        }
      }
      await state(env,'watchlist_preparation_day',day);
    }
    if(Date.parse(now)>=Date.parse(easternTime(day,'04:00:00'))&&await state(env,'daily_source_reconcile')!==day){
      await enqueue(env,'reconcile',{day},2,'daily-reconcile:'+day);
      await state(env,'daily_source_reconcile',day);
    }
    await queueReviewedHistoryRepair(env,{hash:sha,enqueue:(k,p,priority,id)=>enqueue(env,k,p,priority,id)});
    await recoverReaderFailures(env,{hash:sha,version:'extended_primary_pdf.2026-11-10.v1',eligible:(error,row)=>['history-filing:0001015820-24-000069','history-filing:0001193125-22-108042'].includes(row.id)&&/Announcement PDF (?:exceeds byte limit|requires verified readable text)/.test(error||'')});
    await repairReviewedLargePdf(env);
    await recoverReaderFailures(env,{hash:sha,version:'reviewed_rezolve_pdf.2026-11-20.v1',eligible:(error,row)=>row.id==='filing:0001193125-26-467904'&&/^Announcement PDF requires verified readable text/.test(error||'')});
    await recoverHistorySearch(env,{hash:sha,enqueue:(k,p,priority,id)=>enqueue(env,k,p,priority,id)});
    await recoverReaderFailures(env,{hash:sha,version:'oversized_primary.2026-11-09.v1',eligible:error=>/Source exceeds document size limit/.test(error||'')});
    await recoverReaderFailures(env,{hash:sha,version:'reviewed_pdf.2026-11-09.v1',eligible:(error,row)=>row.id==='filing:0001193125-26-450710'&&/OCR candidates require review/.test(error||'')});
    if(await env.DB.prepare("SELECT id FROM rs_source_gaps WHERE resolved_at IS NULL AND source_id LIKE 'sec-%' LIMIT 1").first())await enqueue(env,'reconcile',{},2,'gap-reconcile:v2:'+etDay(Date.now()));
  }
  const financialDue=!env.FAST_MONITOR||Date.now()-Number(await state(env,'financial_poll_at')||0)>300000;
  const selected=SOURCES.filter(s=>(!env.ISOLATED_BUSINESSWIRE||s.id!=='businesswire')&&
    (financialDue||['sec-8-K','sec-6-K'].includes(s.id)||s.kind==='news'));
  const sourceEnv={...env,deadline:env.FAST_MONITOR?Date.now()+FAST_SOURCE_POLL_BUDGET_MS:env.deadline};
  const results=await Promise.allSettled(selected.map(source=>poll(sourceEnv,source)));for(const result of results)if(result.status==='rejected')throw result.reason;
  if(financialDue)await state(env,'financial_poll_at',Date.now());
  if(await state(env,'daily_rescore')!==etDay(Date.now())){for(const e of (await env.DB.prepare("SELECT id FROM rs_events WHERE first_seen_at>=? AND result IN ('passes_screen','needs_review') ORDER BY first_seen_at DESC LIMIT 300").bind(new Date(Date.now()-30*DAY).toISOString()).all()).results)await enqueue(env,'rescore',{id:e.id},6,'daily-rescore:'+etDay(Date.now())+':'+e.id);await state(env,'daily_rescore',etDay(Date.now()));}
  if(env.COLLECTOR_MODE==='external_collector')await schedulePublisherRecovery(env,(k,p,priority,id)=>enqueue(env,k,p,priority,id));
  if(event.cron==='17 8 * * *')await enqueue(env,'reconcile',{day:etDay(Date.now())},1,'daily-reconcile:'+etDay(Date.now()));
  if(!env.DEFER_DISPATCH)await dispatch(env);await state(env,'last_completed_tick',stamp());
}
export async function readAPI(request,env){
  const url=new URL(request.url);
  if(url.pathname==='/prepared'||url.pathname.startsWith('/prepared/'))return preparedAPI(request,env);
  if(url.pathname==='/fundamentals'||url.pathname.startsWith('/fundamentals/'))return financialAPI(request,env);
  if(request.method!=='GET')return json({error:'Read-only research service'},405);
  // A committed private snapshot must remain readable when the account-wide
  // database allowance is exhausted. Do not query D1 to decide whether to read it.
  if(env.EVIDENCE){const snapshot=await readSnapshotAPI(url,env);if(snapshot)return snapshot;}
  if(url.pathname==='/shadow'||url.pathname.startsWith('/shadow/'))return shadowAPI(url,env);
  if(url.pathname==='/events'){
    const limit=Math.max(1,Math.min(100,Number(url.searchParams.get('limit'))||50)),filter=url.searchParams.get('result'),query=(url.searchParams.get('q')||'').slice(0,80).toUpperCase();let cursor=['9999',''];
    if(url.searchParams.has('before')){try{cursor=JSON.parse(atob(url.searchParams.get('before')));if(!Array.isArray(cursor)||cursor.length!==2||cursor.some(x=>typeof x!=='string'))throw new Error();}catch{return json({error:'Invalid announcement cursor'},400);}}
    const sql='SELECT * FROM rs_events WHERE (first_seen_at<? OR (first_seen_at=? AND id>?))'+(filter?' AND result=?':'')+(query?" AND (UPPER(COALESCE(ticker,'')) LIKE ? OR UPPER(COALESCE(company,'')) LIKE ? OR cik=?)":'')+' ORDER BY first_seen_at DESC,id LIMIT ?';
    const binds=[cursor[0],cursor[0],cursor[1],...(filter?[filter]:[]),...(query?['%'+query+'%','%'+query+'%',query]:[]),limit+1];const rows=(await env.DB.prepare(sql).bind(...binds).all()).results,more=rows.length>limit;
    return json({policy:POLICY,generated_at:stamp(),events:rows.slice(0,limit).map(r=>JSON.parse(r.payload)),next_cursor:more?btoa(JSON.stringify([rows[limit-1].first_seen_at,rows[limit-1].id])):null});
  }
  if(url.pathname.startsWith('/events/')){const id=decodeURIComponent(url.pathname.slice(8)),row=await env.DB.prepare('SELECT payload FROM rs_events WHERE id=?').bind(id).first();if(!row)return json({error:'Announcement not found'},404);const decisions=(await env.DB.prepare('SELECT id,recorded_at,policy,payload FROM rs_decisions WHERE event_id=? ORDER BY recorded_at DESC LIMIT 30').bind(id).all()).results;return json({event:JSON.parse(row.payload),decisions:decisions.map(r=>({...r,payload:JSON.parse(r.payload)}))});}
  if(url.pathname==='/health'){
    const [sources,jobs,states,counts,alerts]=await Promise.all([env.DB.prepare('SELECT * FROM rs_sources').all(),env.DB.prepare("SELECT state,count(*) AS count,min(created_at) AS oldest FROM rs_jobs GROUP BY state").all(),env.DB.prepare("SELECT key,value,updated_at FROM rs_state WHERE key IN ('last_tick','last_completed_tick','service_mode','last_reconciliation','reconciliation_error','sec_cooldown')").all(),env.DB.prepare('SELECT result,count(*) AS count FROM rs_events GROUP BY result').all(),env.DB.prepare('SELECT * FROM rs_alerts ORDER BY created_at DESC LIMIT 20').all()]);
    const values=Object.fromEntries(states.results.map(r=>[r.key,r.value])),cadence=Number(env.EXPECTED_CADENCE_SECONDS)||60,fresh=values.last_completed_tick&&Date.now()-Date.parse(values.last_completed_tick)<Math.max(180000,cadence*2500),externalJobs=await state(env,'collector_job_counts');
    if(externalJobs)jobs.results=JSON.parse(externalJobs);
    return json({policy:POLICY,generated_at:stamp(),status:values.service_mode==='paused'?'paused':!fresh?'stale':sources.results.some(r=>r.status!=='healthy'||r.coverage_gap)||jobs.results.some(r=>r.state==='failed')?'degraded':'healthy',state:values,sources:sources.results,jobs:jobs.results,counts:counts.results,alerts:alerts.results.map(r=>({...r,payload:JSON.parse(r.payload)})),scope:'SEC issuer filings plus configured public press-release feeds. Public feed coverage is not a complete global announcement service.',expected_cadence_seconds:cadence,schedule_note:cadence>=300?'GitHub schedule: five minutes plus runner delays; not a guaranteed arrival time.':'Independent collector cadence; upstream publication delays still apply.',execution_ready:false});
  }
  return json({error:'Not found'},404);
}
export default {fetch:readAPI,scheduled,queue:consume};
