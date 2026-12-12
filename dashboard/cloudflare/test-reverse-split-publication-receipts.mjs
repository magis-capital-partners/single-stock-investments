import test from 'node:test';
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {readFileSync} from 'node:fs';
import {gunzipSync} from 'node:zlib';
import {operationsChannel,OPERATIONS_KEY,OPERATIONS_STAGING_KEY} from './reverse-split-live/operations-publication.mjs';

const T=Date.parse('2026-11-23T14:30:00.000Z');
const iso=ms=>new Date(ms).toISOString();
const text=(state=T,generated=T)=>JSON.stringify({schema:'reverse_split_operations.v1',state_at:iso(state),generated_at:iso(generated),candidates:[]});

test('an upload acknowledged after the age deadline is recorded but cannot be accepted',async()=>{
 let now=T+65000;const objects=new Map(),audit=[];
 const env={RS_OPERATIONS_MAX_STATE_AGE_SECONDS:'75',onOperationsAudit:r=>audit.push(r),EVIDENCE:{put:async(key,bytes)=>{objects.set(key,Buffer.from(bytes));if(key===OPERATIONS_STAGING_KEY)now+=11000;}}};
 const channel=operationsChannel(env,{clock:()=>now});
 const result=await channel.publish({text:text(T,T+64000),stateAt:iso(T),generatedAt:iso(T+64000)});
 assert.equal(result.published,false);assert.equal(result.reason,'state_too_old_at_ack');
 assert.equal(result.receipt.upload_completed_at,iso(T+76000));
 assert.equal(result.receipt.accepted,false);assert.equal(objects.has(OPERATIONS_KEY),false);assert.equal(audit[0].outcome,'state_too_old_at_ack');
});

test('full-checkpoint publication refuses state beyond the same configured 75s guard',async()=>{
 const writes=[];let now=T+76000;
 const env={RS_OPERATIONS_MAX_STATE_AGE_SECONDS:'75',EVIDENCE:{put:async(key,bytes)=>writes.push({key,bytes})}};
 const channel=operationsChannel(env,{clock:()=>now});
 const result=await channel.publish({text:text(T,T+70000),stateAt:iso(T),generatedAt:iso(T+70000)});
 assert.equal(result.published,false,'an old full checkpoint must not bypass the refresher guard');
 assert.equal(result.reason,'paused_checkpoint_too_old');
 assert.equal(writes.length,0);
});

test('guard is rechecked after queue wait, before the actual object upload',async()=>{
 let now=T+65000,release,entered;const gate=new Promise(resolve=>{release=resolve;}),waiting=new Promise(resolve=>{entered=resolve;});
 const writes=[];let first=true;
 const env={RS_OPERATIONS_MAX_STATE_AGE_SECONDS:'75',EVIDENCE:{put:async(key,bytes)=>{writes.push(key);if(key===OPERATIONS_KEY&&first){first=false;entered();await gate;}}}};
 const channel=operationsChannel(env,{clock:()=>now});
 const a=channel.publish({text:text(T,T+64000),stateAt:iso(T),generatedAt:iso(T+64000)});
 const b=channel.publish({text:text(T,T+65000),stateAt:iso(T),generatedAt:iso(T+65000)});
 await waiting;now=T+76000;release();await a;
 assert.equal((await b).published,false);
 assert.equal(writes.filter(k=>k===OPERATIONS_KEY).length,1,'the queued stale object is never uploaded');
});

test('upload completion is recorded after acknowledgement and bound to the exact report bytes',async()=>{
 let now=T+10000;const objects=new Map(),types=new Map();
 const env={RS_OPERATIONS_MAX_STATE_AGE_SECONDS:'75',EVIDENCE:{put:async(key,bytes,options)=>{objects.set(key,Buffer.from(bytes));types.set(key,options.httpMetadata.contentType);now+=key===OPERATIONS_STAGING_KEY?2000:500;}}};
 const channel=operationsChannel(env,{clock:()=>now});
 const result=await channel.publish({text:text(),stateAt:iso(T),generatedAt:iso(T),kind:'full_checkpoint'});
 assert.equal(result.published,true);
 const stored=objects.get(OPERATIONS_KEY),body=gunzipSync(stored),report=JSON.parse(body);
 assert.equal(types.get(OPERATIONS_KEY),'application/gzip');
 assert.deepEqual(objects.get(OPERATIONS_STAGING_KEY),stored);
 assert.ok(report.publication?.receipt_key,'report must identify its immutable upload receipt');
 const receipt=JSON.parse(objects.get(report.publication.receipt_key));
 assert.equal(receipt.publication_id,report.publication.id);
 assert.equal(receipt.report_sha256,createHash('sha256').update(body).digest('hex'));
 assert.equal(receipt.upload_started_at,iso(T+10000));
 assert.equal(receipt.upload_completed_at,iso(T+12000),'this is the ACK clock, not generation or PUT start');
 assert.equal(receipt.state_age_at_upload_completion_seconds,12);
 assert.equal(receipt.kind,'full_checkpoint');
 assert.equal(receipt.accepted,true);
 assert.equal(receipt.stored_report_bytes,stored.length);
 assert.equal(receipt.report_bytes,body.length);
});

test('a receipt that exhausts the age budget leaves the previous report visible',async()=>{
 let now=T+65000;
 const previous=Buffer.from(text(T,T+60000)),objects=new Map([[OPERATIONS_KEY,previous]]);
 const env={RS_OPERATIONS_MAX_STATE_AGE_SECONDS:'75',EVIDENCE:{put:async(key,bytes)=>{
   objects.set(key,Buffer.from(bytes));
   if(key.includes('/operations-receipts/'))now=T+75001;
 }}};
 const channel=operationsChannel(env,{clock:()=>now});
 await assert.rejects(channel.publish({text:text(T,T+64000),stateAt:iso(T),generatedAt:iso(T+64000)}),/freshness budget expired/);
 assert.equal(objects.get(OPERATIONS_KEY),previous);
 assert.equal(channel.last(),null);
});

for (const readbackMs of [0,3000]) test(`December 11 staging ACK and final timeout retry one receipt with ${readbackMs} ms readback`, async () => {
  const state = Date.parse('2026-12-11T15:05:19.802Z');
  let now = state + 41032;
  const objects = new Map(), attempts = [], audit = [];
  const channel = operationsChannel({onOperationsAudit: row => audit.push(row), EVIDENCE: {
    ...(readbackMs ? {async get(key) {
      assert.equal(key, OPERATIONS_KEY);
      now += readbackMs;
      return null;
    }} : {}),
    async put(key, bytes) {
      if (key === OPERATIONS_STAGING_KEY) now += 824;
      else if (key !== OPERATIONS_KEY) now += 5730;
      else {
        attempts.push(Buffer.from(bytes));
        if (attempts.length === 1) {
          now += audit.find(row => row.event === 'publication_visibility_started').timeout_ms;
          throw new DOMException('Final write timed out', 'TimeoutError');
        }
        now += 7000;
      }
      objects.set(key, Buffer.from(bytes));
    }
  }}, {clock: () => now, maxStateAgeMs: 75000});
  const result = await channel.publish({text: text(state,state+18), stateAt: iso(state),
    generatedAt: iso(state+18), kind: 'feed_checkpoint', renderMs: 1823});
  assert.equal(result.published, true);
  assert.deepEqual(attempts[0], attempts[1]);
  assert.equal(objects.size, 3);
  const id = result.receipt.publication_id;
  const proof = JSON.parse(objects.get(JSON.parse(gunzipSync(attempts[1])).publication.receipt_key));
  assert.equal(proof.publication_id, id);
  assert.equal(proof.report_sha256, createHash('sha256').update(gunzipSync(attempts[1])).digest('hex'));
  const visible = audit.find(row => row.event === 'publication_visible');
  assert.equal(visible.publication_id, id);
  assert.deepEqual(visible.timings_ms, {render:1823, queue:0, encode:0, compression:0,
    staging:824, receipt:5730, final:18414});
  assert.ok(visible.state_age_at_visibility_ack_seconds < 75);
});

test('a session-sized operations body survives compression, staging and final publication',async t=>{
  const input=process.env.RS_DEC11_OPERATIONS_REPLAY;
  const body=input?JSON.parse(readFileSync(input,'utf8')):{candidates:[],padding:'x'.repeat(7534000)};
  const audit=[],objects=new Map();
  const channel=operationsChannel({onOperationsAudit:r=>audit.push(r),EVIDENCE:{
    put:async (key,bytes)=>objects.set(key,Buffer.from(bytes))
  }},{maxStateAgeMs:75000});
  const stateAt=new Date().toISOString(),start=performance.now();
  const prepared=JSON.stringify({...body,state_at:stateAt,generated_at:stateAt});
  const result=await channel.publish({text:prepared,stateAt,generatedAt:stateAt,renderMs:Math.round(performance.now()-start)});
  assert.equal(result.published,true);
  assert.deepEqual(objects.get(OPERATIONS_STAGING_KEY),objects.get(OPERATIONS_KEY));
  assert.ok(result.receipt.report_bytes>=7500000);
  assert.equal(createHash('sha256').update(gunzipSync(objects.get(OPERATIONS_KEY))).digest('hex'),result.receipt.report_sha256);
  const measured=audit.find(r=>r.event==='publication_visible').timings_ms;
  assert.ok(Object.values(measured).every(ms=>Number.isFinite(ms)&&ms>=0));
  t.diagnostic(JSON.stringify({report_bytes:result.receipt.report_bytes,compressed_bytes:objects.get(OPERATIONS_STAGING_KEY).length,timings_ms:measured}));
});

test('a lost response at any publication phase can be confirmed by exact readback',async()=>{
 const objects=new Map(),writes=[],audit=[];
 const env={onOperationsAudit:row=>audit.push(row),EVIDENCE:{
   async put(key,bytes){
     writes.push(key);
     objects.set(key,Buffer.from(bytes));
     throw new DOMException('Lost acknowledgement','TimeoutError');
   },
   async get(key,{urgent,signal}){
     assert.equal(urgent,true);
     assert.ok(signal instanceof AbortSignal);
     const body=objects.get(key);
     return body?{size:body.length,arrayBuffer:async()=>Uint8Array.from(body).buffer}:null;
   },
 }};
 const channel=operationsChannel(env,{clock:()=>T+90000});
 const result=await channel.publish({text:text(T,T+89000),stateAt:iso(T),generatedAt:iso(T+89000)});
 assert.equal(result.published,true);
 assert.equal(result.receipt.upload_confirmation,'readback');
 assert.equal(result.receipt.max_state_age_seconds,120);
 assert.deepEqual(writes,[OPERATIONS_STAGING_KEY,...[...objects.keys()].filter(k=>k.includes('/operations-receipts/')),OPERATIONS_KEY]);
 assert.deepEqual(audit.filter(row=>row.event==='publication_write_confirmed').map(row=>row.phase),['staging','receipt','visibility']);
});

test('a timeout with different staged bytes cannot write a receipt or publish',async()=>{
 const previous=Buffer.from(text(T,T+30000)),writes=[];
 const env={EVIDENCE:{
   async put(key){writes.push(key);throw new DOMException('No acknowledgement','TimeoutError');},
   async get(){return {arrayBuffer:async()=>Uint8Array.from(previous).buffer};},
 }};
 const channel=operationsChannel(env,{clock:()=>T+35000});
 await assert.rejects(channel.publish({text:text(T,T+35000),stateAt:iso(T),generatedAt:iso(T+35000)}),{name:'TimeoutError'});
 assert.deepEqual(writes,[OPERATIONS_STAGING_KEY]);
 assert.equal(channel.last(),null);
});
