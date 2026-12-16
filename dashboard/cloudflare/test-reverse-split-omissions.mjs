import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync,readdirSync} from 'node:fs';
import {gunzipSync} from 'node:zlib';
import {DatabaseSync} from 'node:sqlite';
import {initializeExecution,executionTick} from './reverse-split-live/execution-service.mjs';
import {localAdapter} from './reverse-split-live/checkpoint.mjs';
import {consume,dispatch,enqueue,recordEvent,replayAnnouncement,sha,poll,SOURCES,sourceURL,limitedFetch,reconcile} from './reverse-split-live/worker.mjs';
import {queueHistorySearch} from './reverse-split-live/history-search.mjs';
import {displayTiming} from './reverse-split-live/decision-timing.mjs';
import {scanPublisherReceipts,scanPublisherPage,recordMarketLead} from './reverse-split-live/publisher-leads.mjs';
import {recordDiscovery,reconcileDiscovery} from './reverse-split-live/discovery-clock.mjs';
import {completedSplitEvidence} from './reverse-split-live/split-history.mjs';

const root=new URL('./reverse-split-live/',import.meta.url);
const fixtures=new URL('fixtures/dec14/',root);
const {BGL,CENN,ZCMD}=JSON.parse(readFileSync(new URL('issuer-receipts.json',fixtures)));
const now='2026-12-14T14:20:00.000Z';
function setup(t,at=now){
  t.mock.timers.enable({apis:['Date'],now:Date.parse(at)});
  const db=new DatabaseSync(':memory:'),objects=new Map(),sent=[];
  t.after(()=>db.close());
  const dir=new URL('migrations/',root);
  for(const f of readdirSync(dir).filter(f=>f.endsWith('.sql')).sort())db.exec(readFileSync(new URL(f,dir),'utf8'));
  const env={DB:localAdapter(db),MAX_DISPATCH:1,JOBS:{send:async b=>sent.push(b)},
    EVIDENCE:{put:async(k,v)=>objects.set(k,v),get:async k=>{
      if(!objects.has(k))return null;
      const b=objects.get(k);
      return {json:async()=>JSON.parse(b),arrayBuffer:async()=>b};
    }}};
  t.mock.method(globalThis,'fetch',async()=>{throw new Error('No external network in replay');});
  function state(key,value){db.prepare('INSERT OR REPLACE INTO rs_state VALUES(?,?,?)').run(key,value,at);}
  function seed(row){
    const {submissions,...event}=row,cik=String(Number(submissions.cik));
    objects.set('sub:'+cik,Buffer.from(JSON.stringify(submissions)));
    db.prepare('INSERT INTO rs_issuers(cik,ticker,submissions_key,refreshed_at) VALUES(?,?,?,?)')
      .run(cik,submissions.tickers.length===1?row.ticker:null,'sub:'+cik,at);
    db.prepare('INSERT INTO rs_events(id,cik,ticker,first_seen_at,published_at,effective_date,payload) VALUES(?,?,?,?,?,?,?)')
      .run(row.id,row.cik,row.ticker,row.first_seen_at,row.published_at,row.effective_date,JSON.stringify(event));
    return event;
  }
  const read=id=>JSON.parse(db.prepare('SELECT payload FROM rs_events WHERE id=?').get(id).payload);
  return {env,objects,db,sent,state,seed,read};
}

test('MEGL remains urgent throughout pre-open even when first inventoried behind a later watermark',async t=>{
  const {env,db,sent}=setup(t);
  await enqueue(env,'rescore',{},14,'old-rescore');
  const source=SOURCES.find(s=>s.id==='sec-6-K');
  db.prepare('INSERT INTO rs_sources(id,kind,url,watermark) VALUES(?,?,?,?)').run(source.id,source.kind,source.url,now);
  const stamp='2026-12-14T12:00:00.000Z';
  await poll(env,source,{fetchDocument:async()=>({bytes:Buffer.from('<feed><entry><title>6-K - Magic Empire</title><link href="https://www.sec.gov/Archives/edgar/data/1881472/0001493152-26-056578"/><updated>'+stamp+'</updated></entry></feed>')})});
  await dispatch(env,{announcementOnly:true});
  assert.equal(sent[0].id,'filing:0001493152-26-056578');
  const row=db.prepare('SELECT * FROM rs_filings').get();
  assert.equal(row.published_at,stamp);
  assert.equal(row.first_seen_at,now);
  assert.equal(displayTiming({...row,status:'scheduled',publication_clock:'timestamp'}).opening_research_due_before,'2026-12-14T14:30:00.000Z');
});

test('CYPH pre-open history and its rescore take precedence over stale histories, preserving retry gates',async t=>{
  const {env,sent,db}=setup(t,'2026-12-09T12:51:20.151Z');
  const put=(...args)=>enqueue(env,...args);
  const cyph={id:'sec:0001104659-26-135755',cik:'1509745',status:'scheduled',published_at:'2026-12-09T12:05:35.000Z',first_seen_at:'2026-12-09T12:06:15.520Z'};
  await put('history_filing',{cik:'456',published_at:'2026-12-01'},11,'unrelated');
  await put('history_filing',{cik:'1509745',published_at:'2025-03-27'},2,'prior');
  await put('history_filing',{cik:'1509745',published_at:'2026-11-27'},2,'in-backoff');
  db.prepare("UPDATE rs_jobs SET available_at=? WHERE id='in-backoff'").run(Date.now()+60000);
  await queueHistorySearch(env,cyph,put);
  const claim=()=>dispatch(env,{historyOnly:true,minimumPriority:11});
  await claim();await claim();
  await put('rescore',cyph,12,'history-rescore:'+cyph.id);
  await claim();
  assert.deepEqual(sent.map(x=>x.id),['history:v2:1509745:2026-12-09:0','prior','history-rescore:'+cyph.id]);
  assert.equal(db.prepare("SELECT attempts FROM rs_jobs WHERE id='in-backoff'").get().attempts,0);
  const clause='On June 21, 2023, the Company effected a one -for-ten reverse stock split of its issued and outstanding shares of common stock';
  assert.equal(completedSplitEvidence(clause,{published_at:'2025-03-27T04:00:00Z'})[0].date,'2023-06-21');
});

test('A first after-close disclosure enters the next session with its original publication clock',()=>{
  const event={status:'scheduled',published_at:'2026-12-08T21:05:39Z',first_seen_at:'2026-12-08T21:06:52Z',
    publication_clock:'timestamp',first_pass_at:'2026-12-08T23:02:37.710Z',effective_date:'2026-12-11'};
  const timing=displayTiming(event);
  assert.equal(timing.entry_session_day,'2026-12-09');
  assert.equal(Date.parse(timing.next_session_open),Date.parse('2026-12-09T14:30:00Z'));
  assert.equal(timing.entry_deadline,'2026-12-09T20:30:00.000Z');
  assert.equal(displayTiming({...event,effective_date:'2026-12-09'}).entry_deadline,null);
});

test('An archived SEC filing retains its earlier release reference through an amendment',async t=>{
  const now='2026-12-09T14:35:00Z',{env,objects,seed,read}=setup(t,now);
  const body=Buffer.from('<DOCUMENT><TYPE>8-K The Company issued a press release announcing its reverse stock split. '+
    'The new CUSIP will be 674870 704.</DOCUMENT>');
  const source={url:'https://www.sec.gov/Archives/edgar/data/1378140/000149315226055850/0001493152-26-055850.txt',
    sha256:await sha(body),accession:'0001493152-26-055850',captured_at:'2026-12-08T23:01:43Z',complete:true,
    form:'8-K',representation:'complete_submission'};
  objects.set('documents/'+source.sha256,body);
  const cik='1378140',ticker='OPTT',published='2026-12-08T21:05:39Z',received='2026-12-08T21:06:52Z';
  const row=seed({id:'sec:'+source.accession,cik,ticker,status:'scheduled',ratio:6.6,ratio_candidates:[6.6],
    effective_date:'2026-12-11',legal_effective_date:'2026-12-11',trading_date:'2026-12-14',
    terms_version:'clause_bound_dates.2026-11-11.v1',published_at:published,first_seen_at:received,
    publication_clock:'timestamp',sources:[source],submissions:{cik,tickers:[ticker]},
    issuer_disclosure:{source,cik,ticker,published_at:published,received_at:received,publication_clock:'timestamp'}});
  env.scoreFinancialProfile=()=>({score:67.2,signal_count:4});
  assert.match(displayTiming(row).original_publication_blocker,/awaiting/);
  assert.equal((await replayAnnouncement(env,row.id)).changed,true);
  const reviewed=read(row.id);
  assert.deepEqual(reviewed.issuer_disclosure.press_release_reference,{day:null});
  assert.equal(reviewed.issuer_disclosure.new_cusip,'674870704');
  assert.equal(reviewed.first_seen_at,received);
  await recordEvent(env,{...reviewed,published_at:now,first_seen_at:now,
    issuer_disclosure:{...reviewed.issuer_disclosure,press_release_reference:null}},{preserveEventId:true});
  const corrected=read(row.id);
  assert.equal(corrected.published_at,published);
  assert.match(displayTiming(corrected).original_publication_blocker,/press release/);
});

test('BGL links the Class A trading symbol to the notice without approving the warrants',async t=>{
  const {env,objects,seed,read,db}=setup(t);
  seed(BGL);
  objects.set('documents/'+BGL.sources[0].sha256,gunzipSync(readFileSync(new URL('BGL-notice.txt.gz',fixtures))));
  env.scoreFinancialProfile=()=>({score:null,signal_count:1});
  assert.equal((await replayAnnouncement(env,BGL.id)).changed,true);
  const current=read(BGL.id);
  assert.equal(current.ticker,'BGL');
  assert.equal(current.published_at,BGL.published_at);
  assert.equal(current.multiple_securities,true);
  assert.equal(current.checks.security.state,'unknown');
  assert.equal(current.result,'needs_review');
  await recordDiscovery(env,{ticker:'BGL',source:'nasdaq_eca',notice_id:'ECA2026-934',ratio:20,action_day:'2026-12-15',
    received_at:'2026-12-11T18:05:38.748Z',title:'Reverse split',url:'https://www.nasdaqtrader.com/TraderNews.aspx?id=ECA2026-934'});
  assert.equal(reconcileDiscovery(db,[current],['2026-12-11'],now)[0].matched_candidates,1);
});

test('CENN retries missing SEC identity and binds the saved excerpt without approving its terms',async t=>{
  const {env,objects,seed,state,db,sent,read}=setup(t);
  const event=seed(CENN);
  env.scoreFinancialProfile=()=>({score:59.1,signal_count:4});
  await recordEvent(env,event);
  assert.equal(read(event.id).cik,null);
  const raw=Buffer.from(JSON.stringify({0:{ticker:'CENN',cik_str:1707919}}));
  const key='documents/'+await sha(raw);
  objects.set(key,raw);
  state('ticker_map_key',key);state('ticker_map_at',now);
  await dispatch(env,{enrichment:true});
  await consume({messages:[{body:sent[0],ack(){}}]},env);
  const row=read(event.id);
  assert.equal(row.issuer_mapping.ticker_map_key,key);
  assert.equal(row.cik,'1707919');
  assert.equal(db.prepare('SELECT cik FROM rs_events').get().cik,row.cik);
  assert.equal(row.first_seen_at,CENN.first_seen_at);
  assert.equal(row.published_at,CENN.published_at);
  assert.equal(row.checks.announcement.state,'unknown');
  assert.equal(row.result,'needs_review');
  assert.equal(db.prepare('SELECT count(*) n FROM rs_decisions').get().n,2);
});

test('ZCMD is retained from an overlapping archive even when its article is blocked and a different gap was closed',async t=>{
  const {env,objects,db,state}=setup(t);
  const url='https://www.prnewswire.com/news-releases/zhongchao-inc-announces-1-for-83-share-consolidation-302961258.html';
  const html=Buffer.from('<a class="newsreleaseconsolidatelink" href="'+url+'"><small>Dec 9, 2026, 08:00 ET</small><h3>Zhongchao Inc. Announces 1-for-83 Share Consolidation</h3></a>');
  const hash=await sha(html);
  const page={...ZCMD,count:1,newest:ZCMD.oldest,sha256:hash,object_key:'documents/'+hash};
  objects.set(page.object_key,html);
  state('publisher_recovery:prnewswire:2026-12-09T09:54:00.000Z',JSON.stringify({coverage_complete:true,pages:[page]}));
  db.prepare("INSERT INTO rs_source_gaps(id,source_id,start_at,end_at,created_at) VALUES('gap','prnewswire','2026-12-09T12:55:00Z','2026-12-09T13:00:00Z',?)").run(now);
  const handlers={hash:sha,enqueue,recordEvent};
  assert.equal((await scanPublisherReceipts(env,handlers,now)).leads,1);
  assert.equal((await scanPublisherReceipts(env,handlers,now)).checked,0);
  const event=JSON.parse(db.prepare('SELECT payload FROM rs_events').get().payload);
  assert.equal(event.first_seen_at,now);
  assert.equal(event.published_at,ZCMD.oldest);
  assert.equal(event.sources[0].captured_at,ZCMD.observed_at);
  assert.equal(event.ticker,null);
  assert.equal(event.cik,null);
  assert.equal(event.status,'needs_review');
  assert.equal(displayTiming(event).entry_deadline,null);
  assert.equal(db.prepare('SELECT resolved_at FROM rs_source_gaps').get().resolved_at,null);
  assert.equal(db.prepare("SELECT count(*) n FROM rs_jobs WHERE kind='news'").get().n,1);
  const dated={...page,url:'https://www.prnewswire.com/news-releases/news-releases-list/?hour=14&month=12&day=09&year=2026&page='+page.page+'&pagesize=100'};
  await assert.rejects(scanPublisherPage(env,'prnewswire',dated,{...handlers,now}),/Invalid publisher/);
  dated.recovery_bundle_sha256='c'.repeat(64);
  await scanPublisherPage(env,'prnewswire',dated,{...handlers,now});
  await assert.rejects(scanPublisherPage(env,'prnewswire',{...dated,url:dated.url+'&extra=1'},{...handlers,now}),/Invalid publisher/);
  objects.set(page.object_key,Buffer.from('modified'));
  await assert.rejects(scanPublisherPage(env,'prnewswire',page,{...handlers,now}),/checksum/);
});
test('A provider link cannot consume the publisher RSS job or qualify on a summary',async t=>{
  const {env,db,read}=setup(t);
  const url='https://www.prnewswire.com/news-releases/zhongchao-inc-announces-1-for-83-share-consolidation-302961258.html';
  const title='Zhongchao Inc. Announces 1-for-83 Share Consolidation';
  const item={article_url:url,title,published_utc:ZCMD.oldest,tickers:['ZCMD']};
  const handlers={hash:sha,enqueue,recordEvent,sourceURL,now};
  await recordMarketLead(env,item,handlers);
  await recordMarketLead(env,item,handlers);
  const id='news:'+await sha(url);
  assert.equal(read(id).primary_content_complete,false);
  assert.equal(read(id).checks.announcement.state,'unknown');
  const source=SOURCES.find(s=>s.id==='prnewswire');
  await poll(env,source,{fetchDocument:async()=>({bytes:Buffer.from('<rss><item><link>'+url+'</link><title>'+title+'</title><pubDate>'+item.published_utc+'</pubDate></item></rss>')})});
  assert.equal(db.prepare('SELECT count(*) n FROM rs_jobs WHERE kind=?').get('news').n,2);
  assert.equal(JSON.parse(db.prepare('SELECT payload FROM rs_jobs WHERE id=?').get(id).payload).primary_publisher,'prnewswire');
  assert.equal(db.prepare('SELECT count(*) n FROM rs_decisions').get().n,1);
  assert.equal(read(id).published_at,ZCMD.oldest);
});

test('A conflicting SEC map never supplies a CIK. Repair gets time behind a busy score queue',async t=>{
  const {env,db,sent,state,objects,seed,read}=setup(t);
  const row=seed(CENN);
  const raw=Buffer.from(JSON.stringify([{ticker:'CENN',cik_str:1707919},{ticker:'CENN',cik_str:123}]));
  const key='documents/'+await sha(raw);
  objects.set(key,raw);
  state('ticker_map_key',key);state('ticker_map_at',now);
  await recordEvent(env,row);
  assert.equal(read(row.id).cik,null);
  assert.equal(read(row.id).checks.security.state,'unknown');
  await enqueue(env,'rescore',{id:'other'},14,'score');
  await enqueue(env,'classification_replay',{id:'archived'},8,'repair');
  await dispatch(env,{repairOnly:true});
  assert.equal(sent[0].id,'repair');
  assert.equal(db.prepare("SELECT state FROM rs_jobs WHERE id='score'").get().state,'pending');
});

test('Denied daily index defers archive work across jobs and restart without perpetually blocking current filings',async t=>{
  const {env,db,sent,state}=setup(t);
  env.ISOLATED_PUBLISHER_RECOVERY=true;
  state('reconciliation_cursor','2026-12-04');
  const start=Date.now(),requests=[];
  globalThis.fetch.mock.mockImplementation(async url=>{
    requests.push(url.href);
    if(url.pathname.includes('daily-index'))return new Response(null,{status:403});
    assert.equal(url.pathname,'/cgi-bin/browse-edgar');
    return new Response('<feed><entry><title>6-K - Test</title><link href="https://www.sec.gov/Archives/edgar/data/1881472/0001493152-26-056578"/><updated>2026-12-14T12:00:00Z</updated></entry></feed>');
  });
  await enqueue(env,'reconcile',{},12,'daily');
  await dispatch(env,{reconcileOnly:true});
  await consume({messages:[{body:sent[0],ack(){}}]},env);
  const job=db.prepare("SELECT * FROM rs_jobs WHERE id='daily'").get();
  assert.equal(job.state,'pending');
  assert.equal(job.attempts,0);
  assert.equal(job.available_at,start+86400000);
  const value=k=>db.prepare('SELECT value FROM rs_state WHERE key=?').get(k)?.value;
  assert.equal(JSON.parse(value('sec_denial:index')).status,403);
  assert.equal(Number(value('sec_cooldown')),start+300000);
  assert.equal(value('reconciliation_cursor'),'2026-12-04');
  assert.equal(JSON.parse(value('reconciliation_status')).status,'incomplete');
  assert.equal(requests.length,1);
  const source=SOURCES.find(s=>s.id==='sec-6-K');
  await poll(env,source);
  assert.equal(requests.length,1);
  assert.equal(db.prepare("SELECT last_success FROM rs_sources WHERE id='sec-6-K'").get().last_success,null);
  t.mock.timers.tick(300001);
  await assert.rejects(reconcile({...env}),/Reconciliation incomplete/);
  assert.equal(requests.length,1);
  await poll(env,source);
  assert.equal(requests.length,2);
  assert.equal(db.prepare("SELECT status FROM rs_sources WHERE id='sec-6-K'").get().status,'healthy');
  assert.equal(value('reconcile:2026-12-11'),undefined);
});

test('An SEC Retry-After of two hours is honored for every host even when the index has a separate deferral',async t=>{
  const {env,db}=setup(t);
  let count=0;
  const until=Date.now()+7200000;
  globalThis.fetch.mock.mockImplementation(async()=>{
    count++;
    return new Response(null,{status:429,headers:{'retry-after':new Date(until).toUTCString()}});
  });
  await assert.rejects(limitedFetch(env,'https://www.sec.gov/Archives/edgar/full-index/2026/QTR4/master.idx'),/HTTP 429/);
  assert.equal(Number(db.prepare("SELECT value FROM rs_state WHERE key='sec_cooldown'").get().value),until);
  t.mock.timers.tick(7200000-1);
  await assert.rejects(limitedFetch(env,'https://data.sec.gov/submissions/CIK0001509745.json'),/backoff/);
  assert.equal(count,1);
});

test('Collector startup can replay persisted inventory leads with absent ticker and CIK, leaving the audit record intact',async t=>{
  const {db,env}=setup(t);
  env.SHADOW_ENABLED='true';
  env.ENABLE_DELAY_STUDY=true;
  await initializeExecution(env,'2026-12-01T13:00:00.000Z');
  const lead={id:'news:'+'0'.repeat(64),company:'Zhongchao Inc. Announces 1-for-83 Share Consolidation',
    discovery_path:'publisher_inventory',status:'needs_review',result:'needs_review',
    first_seen_at:'2026-12-14T13:59:00.000Z',published_at:ZCMD.oldest,
    primary_content_complete:false,checks:{announcement:{state:'unknown'}}};
  const saved=JSON.stringify(lead);
  db.prepare('INSERT INTO rs_events(id,first_seen_at,published_at,payload) VALUES(?,?,?,?)')
    .run(lead.id,lead.first_seen_at,lead.published_at,saved);
  await executionTick(env,{now});
  await executionTick(env,{now});
  const rows=db.prepare('SELECT ticker,state,payload FROM rs_execution_tracks WHERE event_id=?').all(lead.id);
  assert.equal(rows.length,env.executionPolicies.length);
  for(const row of rows){
    assert.equal(row.ticker,null);
    assert.equal(JSON.parse(row.payload).cik,null);
    assert.ok(['missed','waiting','rejected'].includes(row.state));
    assert.equal(JSON.parse(row.payload).entry_shares,0);
  }
  assert.equal(db.prepare('SELECT payload FROM rs_events WHERE id=?').get(lead.id).payload,saved);
});

test('archive articles receive a bounded claim through the repair lane and obey retry times',async t=>{
  const {env,db,sent}=setup(t);
  await enqueue(env,'rescore',{id:'other'},14,'score');
  const body={recovery_gap_id:'prnewswire:2026-12-03T14:58:00.000Z',discovery_path:'publisher_archive_catchup'};
  await enqueue(env,'news',body,4,'publisher-article:v2:held');
  await enqueue(env,'news',body,4,'publisher-article:v2:due');
  db.prepare("UPDATE rs_jobs SET available_at=? WHERE id='publisher-article:v2:held'").run(Date.now()+60000);
  await dispatch(env,{repairOnly:true,archiveArticle:true});
  assert.deepEqual(sent.map(row=>row.id),['publisher-article:v2:due']);
  assert.equal(db.prepare("SELECT attempts FROM rs_jobs WHERE id='publisher-article:v2:held'").get().attempts,0);
});

test('a terminal size-check failure gets a single retry without resetting unrelated failures',async t=>{
  const {env,db}=setup(t);
  await enqueue(env,'news',{url:'https://www.prnewswire.com/news-releases/test-302900002.html'},14,'wire-large');
  await enqueue(env,'news',{},14,'other');
  const fail=()=>db.exec("UPDATE rs_jobs SET state='failed',attempts=6,error=CASE WHEN id='wire-large' THEN 'Filed release checksum mismatch' ELSE 'unreadable' END");
  fail();
  await dispatch(env,{repairOnly:true});
  const read=id=>db.prepare('SELECT state FROM rs_jobs WHERE id=?').get(id).state;
  assert.equal(read('wire-large'),'pending');
  assert.equal(read('other'),'failed');
  fail();
  await dispatch(env,{repairOnly:true});
  assert.equal(read('wire-large'),'failed');
});
