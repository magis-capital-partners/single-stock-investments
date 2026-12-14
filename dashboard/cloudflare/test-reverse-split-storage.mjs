import test from 'node:test';
import assert from 'node:assert/strict';
import {DatabaseSync} from 'node:sqlite';
import {readFileSync,readdirSync} from 'node:fs';
import {remoteEnvironment,isolatedWriteFailure,safeContentType,cloudflareErrorDetail} from './reverse-split-live/collector.mjs';
import {runFinancialHarvest,financialEventDelta} from './reverse-split-live/financials-harvest.mjs';
import {financialBudget,publishUsage,quotaError} from './reverse-split-live/d1-usage.mjs';
import {isSourceCooldown} from './reverse-split-live/financials-io.mjs';
import {recoverWatch} from './reverse-split-live/recovery.mjs';
import {archiveIndexedDocument,putDocument} from './reverse-split-live/document-archive.mjs';
import {localAdapter} from './reverse-split-live/checkpoint.mjs';

test('account snapshot contains daily aggregate rows only, never API credentials or database details',async()=>{
  const at=Date.parse('2026-12-14T00:03:00Z');
  const requests=[];
  const fetcher=async(url,options)=>{
    requests.push([url,JSON.parse(options.body)]);
    if(url.endsWith('/graphql')) return Response.json({data:{viewer:{accounts:[{d1AnalyticsAdaptiveGroups:[
      {sum:{rowsRead:70,rowsWritten:20}},{sum:{rowsRead:90,rowsWritten:10}}]}]}}});
    return new Response(null);
  };
  const args={now:at,token:'never-persist',account:'0'.repeat(32),fetcher};
  await publishUsage(args);
  assert.equal(requests[0][1].variables.day,'2026-12-14');
  assert.deepEqual(requests[1][1],{at,date:'2026-12-14',read:160,written:30});
  await assert.rejects(publishUsage({...args,fetcher:async()=>Response.json({data:{viewer:{accounts:[{}]}}})}),/unavailable/);
});

test('a quota hold costs zero D1 calls and the next UTC day gets fresh analytics',async()=>{
  let now=Date.parse('2026-12-13T23:59:55Z'), calls=0;
  const checkFinancialBudget=financialBudget({now:()=>now,report:async({now:time})=>{
    calls++;
    return {at:time,date:new Date(time).toISOString().slice(0,10),read:calls===1?3499000:0,written:0};
  }});
  assert.equal((await runFinancialHarvest({checkFinancialBudget})).deferred,'daily_reserve');
  assert.equal(await checkFinancialBudget(),'daily_reserve');
  assert.equal(calls,1);
  now+=10000;
  assert.equal(await checkFinancialBudget(),null);
  assert.equal(calls,2);
  assert.equal(await financialBudget({report:async()=>{throw Error('offline')}})(),'analytics_unavailable');
  assert.equal(quotaError(Error("7500 Your account has exceeded D1's free tier daily row read limit")),true);
  assert.equal(quotaError(Error('7500 no such table')),false);
});

test('financial event cursor handles timestamp ties, persists and catches late identities on reconciliation',async t=>{
  const raw=new DatabaseSync(':memory:');t.after(()=>raw.close());
  raw.exec('CREATE TABLE rs_events (id TEXT PRIMARY KEY, first_seen_at TEXT, cik TEXT, ticker TEXT, company TEXT,payload TEXT); CREATE INDEX rs_events_recent ON rs_events(first_seen_at DESC,id)');
  let plan;
  const db={prepare(sql){
    const run=(...params)=>({all(){
      plan=raw.prepare('EXPLAIN QUERY PLAN '+sql).all(...params);
      return {results:raw.prepare(sql).all(...params)};
    }});
    return {...run(),bind:run};
  }};
  raw.exec("INSERT INTO rs_events(id,first_seen_at,cik) VALUES ('a','01','1'),('waiting','00',NULL)");
  const initial=await financialEventDelta(db,{},1000);
  assert.deepEqual(initial.rows.map(row=>row.id),['a']);
  raw.exec("INSERT INTO rs_events(id,first_seen_at,cik) VALUES ('b','01','1'),('c','02','2'); UPDATE rs_events SET cik='2' WHERE id='waiting'");
  const delta=await financialEventDelta(db,{event_cursor:initial.cursor},2000);
  assert.deepEqual(delta.rows.map(row=>row.id).sort(),['b','c']);
  assert.ok(plan.some(p=>p.detail.includes('SEARCH rs_events USING INDEX rs_events_recent')));
  const queue=JSON.parse(JSON.stringify({event_cursor:delta.cursor}));
  assert.equal((await financialEventDelta(db,queue,3000)).rows.length,0);
  assert.equal((await financialEventDelta(db,queue,1802000)).rows.length,4);
});
const TOKEN='fixture-secret-token';
const D1_DAILY_LIMIT={result:[],success:false,errors:[{code:7500,message:"Your account has exceeded D1's free tier daily row read limit. Upgrade to a paid plan or wait until tomorrow (midnight UTC) to continue."}],messages:[]};
const remote=fetcher=>remoteEnvironment({token:TOKEN,account:'acct',database:'db',bucket:'bucket',evidenceInterval:0,fetcher});

test('daily row limit never enters the short throttle retry loop',async()=>{
  let calls=0;
  const env=remoteEnvironment({token:TOKEN,account:'acct',database:'db',bucket:'bucket',
    fetcher:async()=>{calls++;return Response.json(D1_DAILY_LIMIT,{status:429});},
    retryPause:async()=>assert.fail('daily quota must wait for reset')});
  await assert.rejects(env.DB.prepare('SELECT 1').all(),quotaError);
  assert.equal(calls,1);
});

test('an indexed original skips its duplicate PUT and repairs a missing object',async t=>{
  const db=new DatabaseSync(':memory:');
  t.after(()=>db.close());
  db.exec('CREATE TABLE rs_documents(sha256 PRIMARY KEY,url,object_key,captured_at,bytes,content_type)');
  const calls=[];
  let present=false,canceled=0;
  const env=remote(async(url,options)=>{
    calls.push([options.method||'GET',new URL(url).pathname.split('/').slice(-2).join('/')]);
    if(options.method==='PUT'){
      present=true;
      return new Response();
    }
    if(!present)return new Response(null,{status:404});
    return new Response(new ReadableStream({cancel(){canceled++;}}));
  });
  env.DB=localAdapter(db);
  const hash='a'.repeat(64),key='documents/'+hash;
  const document={hash,url:'https://www.sec.gov/fixture',bytes:new Uint8Array([1,2,3]),capturedAt:'2026-11-27T16:00:00Z',contentType:'application/octet-stream'};
  assert.equal(await archiveIndexedDocument(env,document),key);
  assert.deepEqual(calls,[['PUT',key]],'new source performs no remote existence probe');
  await archiveIndexedDocument(env,{...document,capturedAt:'2026-11-27T16:00:01Z'});
  assert.deepEqual(calls,[['PUT',key],['GET',key]]);
  assert.equal(canceled,1,'the exact-key probe never consumes the evidence body');
  present=false;
  await archiveIndexedDocument(env,document);
  assert.deepEqual(calls.slice(-2),[['GET',key],['PUT',key]]);
  assert.equal(db.prepare('SELECT captured_at FROM rs_documents').get().captured_at,document.capturedAt);
});

test('native R2 skips an exact stored length and repairs a mismatch or failed probe',async()=>{
  const bytes=new Uint8Array(3),key='documents/'+'b'.repeat(64);
  let storedSize=3,fail=false,puts=0;
  const bucket={head:async()=>{if(fail)throw new Error('temporary');return {size:storedSize};},put:async()=>{puts++;}};
  await putDocument(bucket,key,bytes,{}, {known:true});
  assert.equal(puts,0);
  storedSize=2;
  await putDocument(bucket,key,bytes,{}, {known:true});
  fail=true;
  await putDocument(bucket,key,bytes,{}, {known:true});
  assert.equal(puts,2);
});

test('D1 rejections report status, service, request path and the Cloudflare error without credentials',async()=>{
  const env=remote(async()=>Response.json(D1_DAILY_LIMIT,{status:400}));
  const error=await env.DB.prepare('SELECT 1').first().then(()=>null,e=>e);
  assert.match(error.message,/^Research storage HTTP 400 from D1 POST \/d1\/database\/db\/query: 7500 Your account has exceeded D1's free tier daily row read limit/);
  assert.equal(error.httpStatus,400);assert.equal(error.service,'D1');assert.equal(error.cloudflareCode,7500);
  assert.equal(error.message.includes(TOKEN),false);assert.equal(error.message.includes('acct'),false);
  // A storage 400/403 must never be mistaken for an SEC source cooldown or terminal 404.
  assert.equal('status' in error,false);assert.equal(isSourceCooldown(error),false);
  assert.equal(isolatedWriteFailure(error),false);
});

test('R2 write rejections name the object path, bound the body snippet and redact echoed tokens',async()=>{
  const env=remote(async()=>new Response(`<Error>bad request ${TOKEN} `+'x'.repeat(1000)+'</Error>',{status:400}));
  const error=await env.EVIDENCE.put('financials/queue.json',new Uint8Array([1])).then(()=>null,e=>e);
  assert.match(error.message,/^Research storage HTTP 400 from R2 PUT \/r2\/buckets\/bucket\/objects\/financials\/queue\.json: <Error>bad request \[redacted\] x+…$/);
  assert.ok(error.message.length<450);assert.equal(error.message.includes(TOKEN),false);
  assert.equal(isolatedWriteFailure(error),true);
  const denied=await remote(async()=>Response.json({success:false,errors:[{code:10000,message:'Authentication error'}]},{status:403})).EVIDENCE.put('k',new Uint8Array()).then(()=>null,e=>e);
  assert.match(denied.message,/HTTP 403 from R2 PUT .*: 10000 Authentication error$/);assert.equal(isolatedWriteFailure(denied),false);
});

test('D1 statement failures inside a successful envelope carry the per-statement error',async()=>{
  const env=remote(async()=>Response.json({success:true,errors:[],result:[{success:false,error:'D1_ERROR: no such table: rs_missing'}]}));
  await assert.rejects(env.DB.prepare('SELECT * FROM rs_missing').all(),{name:'ResearchStorageError',message:'Research database query failed: D1_ERROR: no such table: rs_missing'});
  assert.equal(cloudflareErrorDetail(''),'');
});

test('transient storage failures keep the recovery classification',async()=>{
  const env=remote(async()=>Response.json({success:false,errors:[{code:10001,message:'Internal error'}]},{status:503}));
  const error=await env.EVIDENCE.get('k').then(()=>null,e=>e);let calls=0,now=0;
  await assert.rejects(recoverWatch(async()=>{calls++;throw error;},{maximumMs:100000,clock:()=>now,pause:async ms=>{now+=ms;},report:()=>{}}),/HTTP 503 from R2 GET/);
  assert.equal(calls,3);
});

test('object puts send only a well-formed single media type',async()=>{
  const sent=[],env=remote(async(url,options)=>{sent.push(options.headers['content-type']);return new Response(null,{status:200});});
  for(const value of ['application/json','text/html; charset=UTF-8','application/pdf;name="10-K report.pdf"',undefined,'','text/html, text/plain','text/html\r\nx-injected: 1','<!DOCTYPE html>','a/'+'b'.repeat(300)])await env.EVIDENCE.put('k',new Uint8Array(),{httpMetadata:{contentType:value}});
  assert.deepEqual(sent,['application/json','text/html; charset=UTF-8','application/pdf;name="10-K report.pdf"',...Array(6).fill('application/octet-stream')]);
  assert.equal(safeContentType('  image/png  '),'image/png');
});

test('object metadata confirms only an exact key via a bounded prefix listing',async()=>{
  const key='collector-state/checkpoints/generation+1.sqlite.gz';
  let result=[{key:key+'.other',size:10,etag:'duplicate-prefix'}];
  const env=remote(async(url,options)=>{
    const request=new URL(url);
    assert.ok(request.pathname.endsWith('/r2/buckets/bucket/objects'));
    assert.equal(request.searchParams.get('prefix'),key);
    assert.equal(request.searchParams.get('per_page'),'1');
    assert.ok(options.signal instanceof AbortSignal);
    return Response.json({success:true,result});
  });
  const signal=AbortSignal.timeout(1000);
  assert.equal(await env.EVIDENCE.stat(key,{signal}),null);
  result=[{key,size:50,etag:'matching-etag'}];
  assert.deepEqual(await env.EVIDENCE.stat(key,{signal}),{size:50,etag:'matching-etag'});
});

function storageFixture(t,{rejectPut=()=>false}={}){
  const db=new DatabaseSync(':memory:');t.after(()=>db.close());
  for(const name of readdirSync(new URL('./reverse-split-live/migrations/',import.meta.url)).filter(n=>n.endsWith('.sql')).sort())db.exec(readFileSync(new URL('./reverse-split-live/migrations/'+name,import.meta.url),'utf8'));
  const objects=new Map(),puts=[];
  const run=({sql,params=[]})=>({success:true,results:db.prepare(sql).all(...params),meta:{rows_read:0,rows_written:0}});
  const env=remote(async(url,options)=>{
    const path=new URL(url).pathname.replace(/^\/client\/v4\/accounts\/acct/,'');
    if(path==='/d1/database/db/query'){const body=JSON.parse(options.body);return Response.json({success:true,result:body.batch?body.batch.map(run):[run(body)]});}
    const key=decodeURIComponent(path.replace('/r2/buckets/bucket/objects/',''));
    if(options.method==='PUT'){puts.push(key);if(rejectPut(key,puts))return Response.json({success:false,errors:[{code:10020,message:'Invalid object write'}]},{status:400});objects.set(key,new Uint8Array(await new Response(options.body).arrayBuffer()));return new Response(null,{status:200});}
    return objects.has(key)?new Response(objects.get(key)):new Response('',{status:404});
  });
  return {db,env,objects,puts};
}

test('financial harvest defers one rejected queue write and still publishes coverage',async t=>{
  let rejected=0;const {env,objects,puts}=storageFixture(t,{rejectPut:key=>key==='financials/queue.json'&&!rejected++});
  objects.set('financials/queue.json',new TextEncoder().encode(JSON.stringify({jobs:{'1':{cik:'1',ticker:'ABC',priority:50,attempts:0,next_attempt:0}}})));
  const logs=[];t.mock.method(console,'error',line=>logs.push(JSON.parse(line)));t.mock.method(console,'log',()=>{});
  const result=await runFinancialHarvest(env,{maxIssuers:1,offline:true});
  assert.equal(result.handled,1);
  assert.deepEqual(logs.map(r=>[r.event,r.stage,r.consecutive]),[['financial_harvest_write_deferred','queue',1]]);
  assert.match(logs[0].error,/HTTP 400 from R2 PUT \/r2\/buckets\/bucket\/objects\/financials\/queue\.json: 10020 Invalid object write/);
  assert.ok(puts.includes('financials/manifest-latest.json'));
  assert.equal(JSON.parse(new TextDecoder().decode(objects.get('financials/queue.json'))).jobs['1'].error,'Financial source is not cached');
});

test('financial harvest stops after repeated rejected writes rather than spinning silently',async t=>{
  const {env,objects}=storageFixture(t,{rejectPut:key=>key==='financials/queue.json'||key.startsWith('financials/pages/')||key==='financials/manifest-latest.json'});
  objects.set('financials/queue.json',new TextEncoder().encode(JSON.stringify({jobs:Object.fromEntries(Array.from({length:6},(_,i)=>[String(i+1),{cik:String(i+1),priority:50,attempts:0,next_attempt:0}]))})));
  t.mock.method(console,'error',()=>{});t.mock.method(console,'log',()=>{});
  await assert.rejects(runFinancialHarvest(env,{maxIssuers:6,offline:true}),/HTTP 400 from R2 PUT/);
});

test('financial harvest never defers D1 control-plane failures',async t=>{
  const env=remote(async()=>Response.json(D1_DAILY_LIMIT,{status:400}));
  await assert.rejects(runFinancialHarvest(env,{maxIssuers:1,offline:true}),/HTTP 400 from D1 POST \/d1\/database\/db\/query: 7500 Your account has exceeded D1's free tier daily row read limit/);
});
