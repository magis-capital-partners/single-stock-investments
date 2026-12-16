import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync,readdirSync} from 'node:fs';
import {DatabaseSync} from 'node:sqlite';
import {createFeedReader} from './reverse-split-live/feed-reader.mjs';
import {Worker} from 'node:worker_threads';
import {localAdapter} from './reverse-split-live/checkpoint.mjs';
import {limitedFetch,SOURCES,poll} from './reverse-split-live/worker.mjs';
import {NASDAQ_ECA_URL} from './reverse-split-live/split-discovery.mjs';

function setup(t){
  const db=new DatabaseSync(':memory:');
  const migrations=new URL('./reverse-split-live/migrations/',import.meta.url);
  for(const name of readdirSync(migrations).filter(f=>f.endsWith('.sql')).sort())
    db.exec(readFileSync(new URL(name,migrations),'utf8'));
  t.after(()=>db.close());
  t.mock.method(globalThis,'fetch',async()=>{throw new Error('busy main thread');});
  const sent=[];
  const feedRequest=async request=>{
    sent.push(request);
    return {ok:true,status:200,bytes:new Uint8Array([1,2]),contentType:'application/xml'};
  };
  return {db,sent,env:{DB:localAdapter(db),SEC_USER_AGENT:'Test Research',feedRequest}};
}

test('priority feeds and paged SEC reads use the isolated reader after reserving the shared slot',async t=>{
  const {env,db,sent}=setup(t);
  for(const id of ['sec-8-K','sec-6-K','prnewswire','globenewswire','nasdaq']){
    const url=id==='nasdaq'?NASDAQ_ECA_URL:SOURCES.find(s=>s.id===id).url+(id==='sec-6-K'?'&start=100':'');
    const result=await limitedFetch(env,url,{maximum:1024});
    assert.equal(result.url,url);
    assert.deepEqual([...result.bytes],[1,2]);
    assert.equal(sent.at(-1).url,url);
    assert.equal(sent.at(-1).maximum,1024);
    if(id.startsWith('sec')){
      assert.ok(Number(db.prepare("SELECT value FROM rs_state WHERE key='sec_slot'").get().value)>Date.now());
      db.exec("UPDATE rs_state SET value='0' WHERE key='sec_slot'");
    }
  }
  await assert.rejects(limitedFetch(env,'https://www.prnewswire.com/news-releases/not-a-feed.html'),/busy main thread/);
  assert.equal(sent.length,5);
  await assert.rejects(limitedFetch({...env,deadline:1},NASDAQ_ECA_URL),/deadline/);
});

test('isolated SEC refusal still pauses all SEC traffic and a timeout remains a visible incident',async t=>{
  const {env,db}=setup(t);
  env.feedRequest=async()=>({ok:false,status:429,retryAfter:'3600'});
  await assert.rejects(limitedFetch(env,SOURCES[0].url),/HTTP 429/);
  assert.ok(Number(db.prepare("SELECT value FROM rs_state WHERE key='sec_cooldown'").get().value)>Date.now()+3500000);
  await assert.rejects(limitedFetch(env,'https://data.sec.gov/submissions/CIK0000000010.json'),/backoff/);
  env.feedRequest=async()=>{throw new DOMException('timeout','TimeoutError');};
  await poll(env,SOURCES.find(s=>s.id==='prnewswire'));
  assert.equal(db.prepare("SELECT error FROM rs_sources WHERE id='prnewswire'").get().error,'Source request timed out');
});

test('a slow collector cannot starve the feed body and the reader never follows redirects',async t=>{
  const moduleURL=new URL('./reverse-split-live/feed-reader.mjs',import.meta.url).href;
  const ready=new Int32Array(new SharedArrayBuffer(4));
  const code=`
    import {workerData} from 'node:worker_threads';
    globalThis.fetch=async(url,options)=>{
      if(options.redirect!=='manual')throw new Error('automatic redirect');
      if(url.href.includes('globenewswire'))return new Response(null,{status:302,headers:{location:'https://example.org/'}});
      if(url.href.includes('prnewswire'))throw new DOMException('source stalled','TimeoutError');
      return new Response(new ReadableStream({start(controller){
        setTimeout(()=>{
          controller.enqueue(new Uint8Array([4,5,6]));
          controller.close();
          Atomics.store(workerData.ready,0,1);
          Atomics.notify(workerData.ready,0);
        },20);
      }}));
    };
    await import(${JSON.stringify(moduleURL)});
  `;
  const reader=createFeedReader(()=>new Worker(new URL('data:text/javascript,'+encodeURIComponent(code)),
    {env:{},workerData:{feedReader:true,ready}}));
  t.after(()=>reader.close());
  const env={feedRequest:reader.request};
  const pending=limitedFetch(env,NASDAQ_ECA_URL,{maximum:3});
  // Force the main event loop to wait for proof the worker completed the body.
  assert.notEqual(Atomics.wait(ready,0,0,6000),'timed-out');
  assert.deepEqual([...(await pending).bytes],[4,5,6]);
  await assert.rejects(limitedFetch(env,NASDAQ_ECA_URL,{maximum:2}),/size limit/);
  await assert.rejects(limitedFetch(env,SOURCES.find(s=>s.id==='globenewswire').url),/Unsupported source URL/);
  await assert.rejects(limitedFetch(env,SOURCES.find(s=>s.id==='prnewswire').url),{name:'TimeoutError'});
  await reader.close();
  await assert.rejects(limitedFetch(env,NASDAQ_ECA_URL),/closed/);
});

test('a fast SEC poll reserves a second slot after an isolated timeout and cannot spin or bypass a denial',async t=>{
  const {db,env}=setup(t);
  const filing=SOURCES.find(s=>s.id==='sec-6-K');
  const bytes=new TextEncoder().encode('<feed><entry><title>6-K</title><link href="https://www.sec.gov/Archives/edgar/data/10/000000001026000001/0000000010-26-000001-index.htm"/><updated>2026-12-16T13:00:00Z</updated><id>0000000010-26-000001</id></entry></feed>');
  env.EVIDENCE={put:async()=>{}};
  const state=()=>db.prepare('SELECT * FROM rs_sources WHERE id=?').get(filing.id);
  const options={...env,FAST_MONITOR:true,deadline:Date.now()+30000};
  const slots=[];
  options.feedRequest=async input=>{
    slots.push(Number(db.prepare("SELECT value FROM rs_state WHERE key='sec_slot'").get().value));
    if(slots.length===1)throw new DOMException('timeout','TimeoutError');
    assert.ok(input.timeoutMs<=8000);
    return {ok:true,status:200,bytes,contentType:'application/atom+xml'};
  };
  await poll(options,filing);
  assert.equal(slots.length,2);
  assert.ok(slots[1]>=slots[0]+650);
  assert.equal(state().failures,0,state().error);
  assert.equal(db.prepare('SELECT count(*) n FROM rs_filings').get().n,1);
  let attempts=0;
  options.feedRequest=async()=>{attempts++;throw new DOMException('timeout','TimeoutError');};
  await poll(options,filing);
  assert.equal(attempts,2);
  assert.equal(state().error,'Source request timed out');
  db.exec("UPDATE rs_sources SET next_attempt=0");
  options.feedRequest=async()=>{attempts++;return {ok:false,status:429,retryAfter:'3600'};};
  await poll(options,filing);
  assert.equal(attempts,3);
  assert.equal(state().error,'Source returned HTTP 429');
  assert.ok(Number(db.prepare("SELECT value FROM rs_state WHERE key='sec_cooldown'").get().value)>Date.now()+3500000);
});

test('an SEC timeout near the collector deadline gets recorded without a retry',async t=>{
  const {env,db}=setup(t);
  let calls=0;
  await poll({...env,FAST_MONITOR:true,deadline:Date.now()+2500},SOURCES.find(s=>s.id==='sec-8-K'),{fetchDocument:async()=>{
    calls++;throw new DOMException('timeout','TimeoutError');
  }});
  assert.equal(calls,1);
  assert.equal(db.prepare("SELECT error FROM rs_sources WHERE id='sec-8-K'").get().error,'Source request timed out');
});

test('periodic SEC first pages recover one timeout inside the same poll without elevating filing priority',async t=>{
  const {env,db}=setup(t);
  env.EVIDENCE={put:async()=>{}};
  let n=0;
  for(const form of ['20-F','40-F','10-Q','10-K']){
    const source=SOURCES.find(s=>s.id==='sec-'+form);
    const accession='0000000010-26-00000'+(++n);
    const xml='<feed><entry><title>'+form+'</title><link href="https://www.sec.gov/Archives/edgar/data/10/'+
      accession.replaceAll('-','')+'/'+accession+'-index.htm"/><updated>2026-12-16T13:00:00Z</updated><id>'+accession+'</id></entry></feed>';
    const calls=[];
    const options={...env,FAST_MONITOR:true,deadline:Date.now()+30000,feedRequest:async request=>{
      calls.push(request);
      if(calls.length===1)throw new DOMException('timeout','TimeoutError');
      return {ok:true,status:200,bytes:new TextEncoder().encode(xml),contentType:'application/atom+xml'};
    }};
    await poll(options,source);
    assert.deepEqual(calls.map(r=>r.url),[source.url,source.url],form);
    assert.ok(calls[1].timeoutMs>0&&calls[1].timeoutMs<=8000);
    assert.equal(db.prepare('SELECT status FROM rs_sources WHERE id=?').get(source.id).status,'healthy');
    assert.equal(db.prepare("SELECT priority FROM rs_jobs WHERE id=?").get('filing:'+accession).priority,form.startsWith('10-')?5:10);
    db.exec("UPDATE rs_state SET value='0' WHERE key='sec_slot'");
  }
});
