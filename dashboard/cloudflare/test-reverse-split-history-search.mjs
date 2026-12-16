import test from 'node:test';
import assert from 'node:assert/strict';
import {historySearchURL,historySearchPage,queueHistorySearch,recoverHistorySearch} from './reverse-split-live/history-search.mjs';
import {DatabaseSync} from 'node:sqlite';
import {readFileSync,readdirSync} from 'node:fs';
import {localAdapter} from './reverse-split-live/checkpoint.mjs';
import {retryTimedOutFiling} from './reverse-split-live/watch.mjs';
import {dispatch,enqueue,consume,sha} from './reverse-split-live/worker.mjs';
function setup(t){const db=new DatabaseSync(':memory:');for(const n of readdirSync(new URL('./reverse-split-live/migrations/',import.meta.url)).filter(n=>n.endsWith('.sql')).sort())db.exec(readFileSync(new URL('./reverse-split-live/migrations/'+n,import.meta.url),'utf8'));t.after(()=>db.close());return db;}
test('SEC prior-split searches use a ten-digit company ID and include foreign share-split terminology',()=>{
 const url=new URL(historySearchURL('2022416',{start:'2016-11-09',end:'2026-11-09'}));assert.equal(url.searchParams.get('ciks'),'0002022416');assert.match(url.searchParams.get('q'),/"reverse share split"/);assert.equal(url.searchParams.get('size'),'100');
 assert.ok(url.searchParams.get('forms').split(',').includes('10-K'));
 assert.ok(url.searchParams.get('forms').split(',').includes('20-F'));
});
test('an urgent CIK history job can run while higher priority ordinary rescores are pending',async t=>{
 const db=setup(t),sent=[],env={DB:localAdapter(db),JOBS:{send:async body=>sent.push(body)},MAX_DISPATCH:1};
 await enqueue(env,'rescore',{id:'older'},14,'routine-rescore');
 await enqueue(env,'history',{cik:'1509745',urgent:true},12,'cyph-history');
 await enqueue(env,'history_filing',{cik:'1509745'},2,'routine-history');
 await dispatch(env,{minimumPriority:11,historyOnly:true});
 assert.deepEqual(sent.map(job=>job.id),['cyph-history']);
 await dispatch(env,{minimumPriority:10,enrichment:false});
 assert.deepEqual(sent.map(job=>job.id),['cyph-history','routine-rescore']);
});
test('the actual padded Silexion response contains 37 distinct filing accessions',()=>{
 const raw=JSON.parse(readFileSync(new URL('./reverse-split-live/fixtures/sec-history-silexion-20261109.json',import.meta.url),'utf8')),page=historySearchPage(raw,'2022416',{end:'2026-11-09'});assert.equal(page.total,65);assert.equal(page.filings.length,37);assert.equal(page.complete,true);
});
test('new announcements promote pending history work without resetting completed jobs',async t=>{
 const db=setup(t),env={DB:localAdapter(db)},at='2026-11-09T15:00:00Z',put=(...args)=>enqueue(env,...args);
 await put('history',{cik:'2022416'},3,'history:v2:2022416:2026-11-09:0');await put('history_filing',{cik:'2022416'},2,'history-filing:pending');await put('history_filing',{cik:'2022416'},2,'history-filing:complete');db.prepare("UPDATE rs_jobs SET state='complete' WHERE id='history-filing:complete'").run();
 await queueHistorySearch(env,{cik:'2022416',first_seen_at:at},put,at);assert.equal(db.prepare("SELECT priority FROM rs_jobs WHERE id='history:v2:2022416:2026-11-09:0'").get().priority,12);assert.equal(db.prepare("SELECT priority FROM rs_jobs WHERE id='history-filing:pending'").get().priority,11);assert.equal(db.prepare("SELECT priority FROM rs_jobs WHERE id='history-filing:complete'").get().priority,2);
});
test('history job identity follows the Eastern trading day after UTC midnight',async t=>{const db=setup(t),env={DB:localAdapter(db)},at='2026-11-10T00:30:00Z';await queueHistorySearch(env,{cik:'2022416',first_seen_at:at},(...args)=>enqueue(env,...args),at);assert.ok(db.prepare("SELECT id FROM rs_jobs WHERE id='history:v2:2022416:2026-11-09:0'").get());});
test('history repair archives original false-complete searches before one versioned retry',async t=>{
 const db=setup(t),objects=new Map(),env={DB:localAdapter(db),EVIDENCE:{put:async(k,v)=>objects.set(k,v)}},at='2026-11-09T15:00:00Z',put=(...args)=>enqueue(env,...args);
 db.prepare("INSERT INTO rs_issuers(cik,history_status) VALUES('2022416','search_complete')").run();db.prepare("INSERT INTO rs_events(id,cik,first_seen_at,payload) VALUES('event','2022416',?,'{}')").run(at);await put('history',{cik:'2022416'},3,'history:2022416:2026-11-09');db.prepare("UPDATE rs_jobs SET state='complete' WHERE id='history:2022416:2026-11-09'").run();
 assert.equal((await recoverHistorySearch(env,{enqueue:put,hash:sha,now:at})).queued,1);const original=JSON.parse(new TextDecoder().decode([...objects.values()][0]));assert.equal(original.original_jobs[0].state,'complete');assert.equal(db.prepare("SELECT state FROM rs_jobs WHERE id='history:2022416:2026-11-09'").get().state,'complete');assert.equal((await recoverHistorySearch(env,{enqueue:put,hash:sha,now:at})).queued,0);assert.equal(objects.size,1);
});
test('history inventory deduplicates exhibits, paginates and refuses incomplete or foreign-issuer hits',()=>{
 const hit={_source:{ciks:['0002022416'],adsh:'0001178913-26-002988',file_date:'2026-05-29'}},page=historySearchPage({hits:{total:{value:101,relation:'eq'},hits:Array.from({length:100},()=>hit)}},'2022416',{offset:0,end:'2026-11-09'});assert.equal(page.filings.length,1);assert.equal(page.next,100);assert.equal(page.complete,false);
 assert.equal(historySearchPage({hits:{total:{value:101,relation:'eq'},hits:[hit]}},'2022416',{offset:100,end:'2026-11-09'}).complete,true);
 assert.throws(()=>historySearchPage({hits:{total:{value:1,relation:'eq'},hits:[]}},'2022416',{end:'2026-11-09'}),/Incomplete/);assert.throws(()=>historySearchPage({hits:{total:{value:1,relation:'eq'},hits:[hit]}},'999',{end:'2026-11-09'}),/issuer/);
});

test('the isolated filing queue gives timed-out reports a bounded retry and honors denials',async t=>{
  t.mock.timers.enable({apis:['Date'],now:Date.parse('2026-12-16T18:00:00Z')});
  const db=setup(t),sent=[],objects=new Map(),requests=[];
  const env={DB:localAdapter(db),COLLECTOR_MODE:'external_collector',SEC_USER_AGENT:'offline test',
    JOBS:{send:async body=>sent.push(body)},EVIDENCE:{put:async (k,v)=>objects.set(k,v)},MAX_DISPATCH:1};
  const accession='0000000042-26-000010',root='https://www.sec.gov/Archives/edgar/data/42/000000004226000010/';
  const item={accession,cik:'42',published_at:'2026-09-05T04:00:00Z',form:'6-K',url:root+accession+'.txt'};
  const index=length=>Array.from({length},(_,i)=>'<tr><td>'+i+'</td><td>Report</td><td><a href="'+root+i+'.htm">doc</a></td><td>'+(i?'EX-99.'+i:'6-K')+'</td></tr>').join('');
  let cost=3000,denied=false,count=25;
  t.mock.method(globalThis,'fetch',async input=>{
    const url=String(input);
    t.mock.timers.tick(cost);
    requests.push(url);
    if(denied)return new Response(null,{status:403});
    if(url===item.url)return new Response(null,{headers:{'content-length':String(36*1024*1024)}});
    if(url.endsWith('-index.html'))return new Response(index(count));
    return new Response('Exhibit '+url.split('/').at(-1));
  });
  async function run(id,error,isolated=false,kind='history_filing'){
    requests.length=0;
    await enqueue(env,kind,item,12,id);
    db.prepare('UPDATE rs_jobs SET error=? WHERE id=?').run(error,id);
    if(isolated)await retryTimedOutFiling(env);
    else{
      await dispatch(env,{minimumPriority:11,historyOnly:true});
      const body=sent.shift();
      assert.equal(body.id,id);
      await consume({messages:[{body,ack(){}}]}, {...env,deadline:Date.now()+55_000});
    }
    const result=db.prepare('SELECT state,error FROM rs_jobs WHERE id=?').get(id);
    db.prepare('UPDATE rs_jobs SET available_at=? WHERE id=?').run(Date.now()+600_000,id);
    return result;
  }
  const first=await run('first',null);
  assert.match(first.error,/source deadline/);
  assert.ok(requests.length<27);
  assert.match((await run('shared',first.error,false)).error,/source deadline/);
  assert.match((await run('unrelated','Source returned HTTP 403')).error,/source deadline/);
  assert.equal(objects.size,0);
  assert.equal((await run('retry',first.error,true)).state,'complete');
  assert.equal(requests.length,27);
  assert.ok(objects.size>=25);
  assert.equal((await run('pdf','Announcement PDF text timeout',true)).state,'complete');
  count=47;
  cost=2000;
  assert.equal((await run('current',first.error,true,'filing')).state,'complete');
  assert.equal(requests.length,49);
  cost=6000;
  assert.match((await run('exhausted',first.error,true)).error,/source deadline/);
  assert.equal(requests.length,20);
  denied=true;
  assert.match((await run('denied',first.error,true)).error,/403/);
  assert.equal(requests.length,1);
  assert.ok(Number(db.prepare("SELECT value FROM rs_state WHERE key='sec_cooldown'").get().value)>Date.now());
});

test('a large filing retry does not occupy the announcement or first-pass history queue',async t=>{
  const db=setup(t),sent=[],env={DB:localAdapter(db),JOBS:{send:async body=>sent.push(body)},MAX_DISPATCH:1};
  const deadline='Collector source deadline reached; work will retry';
  async function add(id,kind,priority,error=null){
    await enqueue(env,kind,{id,published_at:new Date().toISOString()},priority,id);
    db.prepare('UPDATE rs_jobs SET error=? WHERE id=?').run(error,id);
  }
  await add('large','filing',16,deadline);
  await add('pdf','history_filing',15,'Announcement PDF text timeout');
  await add('fresh','filing',14);
  await add('prior','history_filing',11);
  await add('denied','filing',12,'Source returned HTTP 403');
  await add('news','news',11,deadline);
  await add('low','filing',5,'The operation was aborted due to timeout');
  const claim=async options=>{await dispatch(env,options);return sent.shift()?.id;};
  env.ISOLATED_FILING_RETRIES=true;
  assert.equal(await claim({announcementOnly:true,minimumPriority:14}),'fresh');
  assert.equal(await claim({historyOnly:true,minimumPriority:11,filingRetries:false}),'prior');
  assert.equal(await claim({minimumPriority:10,filingRetries:false}),'denied');
  assert.equal(await claim({maximumPriority:9,filingRetries:false}),undefined);
  assert.equal(await claim({filingRetries:true}),'large');
  assert.equal(await claim({filingRetries:true}),'pdf');
  assert.equal(await claim({filingRetries:true}),'low');
  assert.equal(await claim({filingRetries:true}),undefined);
  assert.equal(await claim({}),'news');
});

test('a slow SEC bundle makes progress only against the same index and primary report',async t=>{
  t.mock.timers.enable({apis:['Date'],now:Date.parse('2026-12-16T19:00:00Z')});
  const db=setup(t),objects=new Map(),requested=[];
  const env={DB:localAdapter(db),COLLECTOR_MODE:'external_collector',SEC_USER_AGENT:'offline test',
    EVIDENCE:{put:async(k,v)=>objects.set(k,v)}};
  const accession='0000000042-26-000011',root='https://www.sec.gov/Archives/edgar/data/42/000000004226000011/';
  const item={accession,cik:'42',published_at:'2026-12-16T18:00:00Z',form:'6-K',url:root+accession+'.txt'};
  const index=Array.from({length:47},(_,i)=>'<tr><td>'+i+'</td><td>Report</td><td><a href="'+root+i+'.htm">doc</a></td><td>'+(i?'EX-99.'+i:'6-K')+'</td></tr>').join('');
  let version='',primary='Report',denyPrimary=false;
  t.mock.method(globalThis,'fetch',async input=>{
    const url=String(input);
    t.mock.timers.tick(4000);
    requested.push(url.slice(root.length));
    if(url===item.url)return new Response(null,{headers:{'content-length':String(40*1024*1024)}});
    if(url.endsWith('-index.html'))return new Response(index+version);
    if(denyPrimary&&url===root+'0.htm')return new Response(null,{status:403});
    return new Response(url===root+'0.htm'?primary:'Exhibit '+url.split('/').at(-1));
  });
  await enqueue(env,'history_filing',item,12,'slow');
  db.prepare("UPDATE rs_jobs SET error='Collector source deadline reached; work will retry' WHERE id='slow'").run();
  async function retry(expected){
    requested.length=0;
    t.mock.timers.tick(121000);
    await retryTimedOutFiling(env);
    const r=db.prepare("SELECT state,error FROM rs_jobs WHERE id='slow'").get();
    assert.equal(r.state,expected,r.error);
    if(expected==='pending'){
      assert.match(r.error,/source deadline/);
      assert.equal(objects.size,0);
      assert.ok(requested.includes('1.htm'));
    }
  }
  await retry('pending');
  version='<!-- changed index -->';
  await retry('pending');
  primary='Amended report';
  await retry('pending');
  // Previously fetched exhibits can never substitute for current primary access.
  denyPrimary=true;
  requested.length=0;
  t.mock.timers.tick(121000);
  await retryTimedOutFiling(env);
  assert.match(db.prepare("SELECT error FROM rs_jobs WHERE id='slow'").get().error,/403/);
  assert.equal(requested.length,3);
  assert.equal(objects.size,0);
  denyPrimary=false;
  db.prepare("UPDATE rs_jobs SET error='Collector source deadline reached; work will retry' WHERE id='slow'").run();
  t.mock.timers.tick(30*60_000);
  await retry('pending');
  await retry('complete');
  assert.deepEqual(requested.slice(0,3),[accession+'.txt',accession+'-index.html','0.htm']);
  assert.ok(!requested.includes('1.htm'));
  assert.ok(requested.includes('46.htm'));
  assert.ok(objects.size>=47);
});
