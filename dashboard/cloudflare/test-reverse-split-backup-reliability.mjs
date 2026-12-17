import test from 'node:test';
import assert from 'node:assert/strict';
import {mkdtempSync,rmSync,writeFileSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {createHash,randomBytes} from 'node:crypto';
import {gzipSync} from 'node:zlib';
import {DatabaseSync} from 'node:sqlite';
import {createCheckpointCompressor,COMPACT_BLOCK_BYTES} from './reverse-split-live/checkpoint-codec.mjs';
import {captureWorkingCopy,WORKING_COPY_KEY} from './reverse-split-live/working-checkpoint.mjs';
const hash=b=>createHash('sha256').update(b).digest('hex');
const dir=t=>{const p=mkdtempSync(join(tmpdir(),'rs-codec-'));t.after(()=>rmSync(p,{recursive:true,force:true}));return p;};

test('compression needs one reply from the worker, preserves exact blocks and bounds the cache',async t=>{
 const path=join(dir(t),'raw.sqlite'),bytes=randomBytes(128*COMPACT_BLOCK_BYTES+27);
 writeFileSync(path,bytes);
 const compressor=createCheckpointCompressor();
 t.after(()=>compressor.close?.());
 const image={path,length:bytes.length};
 const full=await compressor(image);
 assert.ok(full.payload,'assemble inside the worker before returning to the collector');
 const zipped=[],digests=[];
 for(let j=0;j<bytes.length;j+=COMPACT_BLOCK_BYTES){
   const part=bytes.subarray(j,j+COMPACT_BLOCK_BYTES);zipped.push(gzipSync(part,{level:1}));digests.push(hash(part));
 }
 assert.equal(full.sha256,hash(bytes));assert.deepEqual(full.digests,digests);
 assert.deepEqual(full.payload.stored,Buffer.concat(zipped));
 assert.equal(full.payload.stored_sha256,hash(full.payload.stored));
 assert.equal(full.reused_compression_blocks,0);
 bytes[67]^=1;writeFileSync(path,bytes);
 const next=await compressor(image,full.digests);
 assert.equal(next.reused_compression_blocks,128);
 assert.deepEqual(next.payload.indices,[0]);
 assert.deepEqual(next.payload.stored,gzipSync(bytes.subarray(0,COMPACT_BLOCK_BYTES),{level:1}));
 await assert.rejects(compressor({...image,length:bytes.length+123}),/Incomplete/);
 assert.equal((await compressor(image)).sha256,hash(bytes));
 await compressor.close();
 await assert.rejects(compressor(image),/closed/);
});

test('a WAL capture keeps its original snapshot through a concurrent commit',async t=>{
 let db,read;t.after(()=>{read?.close();db?.close();});
 const p=dir(t),file=join(p,'test.sqlite'),dst=join(p,'copy.sqlite');
 db=new DatabaseSync(file);
 db.exec("PRAGMA journal_mode=WAL; CREATE TABLE rs_state(key TEXT PRIMARY KEY,value TEXT); CREATE TABLE x(data BLOB); INSERT INTO x VALUES(zeroblob(12000000))");
 db.prepare('INSERT INTO rs_state VALUES(?,?)').run(WORKING_COPY_KEY,JSON.stringify({id:'00000000-0000-4000-8000-000000000001'}));
 const pending=captureWorkingCopy(file,dst);
 db.exec("INSERT INTO x VALUES('new')");
 await pending;
 read=new DatabaseSync(dst,{readOnly:true});
 assert.equal(read.prepare('SELECT COUNT(*) AS n FROM x').get().n,1);
 assert.equal(read.prepare('PRAGMA integrity_check').get().integrity_check,'ok');
 assert.equal(db.prepare('SELECT COUNT(*) AS n FROM x').get().n,2);
});
import {setTimeout as pause} from 'node:timers/promises';
import {localAdapter,openCheckpoint} from './reverse-split-live/checkpoint.mjs';
import {BACKUP_PREFIX} from './reverse-split-live/checkpoint-proofs.mjs';
function fixture(t){
 const remote=new DatabaseSync(':memory:');
 remote.exec('CREATE TABLE rs_state(key TEXT PRIMARY KEY,value TEXT NOT NULL,updated_at TEXT NOT NULL)');
 const blobs=new Map(),removed=[],env={controlDB:localAdapter(remote),pending:[],CHECKPOINT_COMPRESSION:'gzip',EVIDENCE:{
  put:async(k,b)=>blobs.set(k,Buffer.from(b)),
  get:async k=>blobs.has(k)?{arrayBuffer:async()=>Uint8Array.from(blobs.get(k)).buffer}:null,
  listBackupProofs:async function*(){},
  delete:async k=>{removed.push(k);blobs.delete(k);}
 }};
 const opts={workingDirectory:mkdtempSync(join(tmpdir(),'rs-prune-')),pruneRetryDelays:[45,70]};
 const all=new Set();
 const open=async()=>{const cp=await openCheckpoint(env,opts);all.add(cp);return cp;};
 const close=cp=>{all.delete(cp);cp.close();};
 t.after(()=>{for(const cp of all)close(cp);remote.close();rmSync(opts.workingDirectory,{recursive:true,force:true});});
 return {env,opts,open,close,blobs,removed,remote};
}
const save=cp=>cp.save({publicationMode:'r2',backgroundViews:true,checkpointOnly:true});
async function until(predicate){
 const end=performance.now()+3000;
 while(!predicate()&&performance.now()<end)await pause(10);
 assert.ok(predicate(),'timed out awaiting background work');
}
for(const mode of ['retry','pin','pointer','lease','exhaust','restart']){
 test('deferred cleanup checks the proof and live pointer again: '+mode,async t=>{
  const {env,opts,open,close,blobs,removed,remote}=fixture(t);
  if(mode==='restart')opts.pruneRetryDelays=[150,200];
  const cp=await open();
  const first=await save(cp);
  await save(cp);
  let reads=0,lease=true;
  env.assertCollectorLease=()=>{if(!lease)throw Error('lease lost');};
  env.EVIDENCE.listBackupProofs=async function*(){
    reads++;
    if(reads===1||mode==='exhaust')throw new DOMException('test timeout','TimeoutError');
    if(mode==='pin'){
      const key=BACKUP_PREFIX+'verified.json';
      const proof=Buffer.from(JSON.stringify({proof_key:key,receipt:first,uploads:[{key:first.key}]}));
      blobs.set(key,proof);yield {key,size:proof.length};
    }
  };
  await save(cp);await until(()=>reads>0);
  if(mode==='pointer')remote.prepare("UPDATE rs_state SET value=? WHERE key='collector_checkpoint'").run(JSON.stringify(first));
  if(mode==='lease')lease=false;
  if(mode==='restart'){await new Promise(setImmediate);close(cp);await open();}
  if(mode==='lease')await pause(160);
  else await until(()=>reads>=(mode==='exhaust'?3:2));
  await pause(100);
  if(['retry','restart'].includes(mode))assert.deepEqual(removed,[first.key]);
  else {assert.deepEqual(removed,[]);assert.ok(blobs.has(first.key));}
  if(mode==='exhaust')assert.equal(reads,3);
 });
}
import {createReceiptArchive,readCommittedReceipt} from './reverse-split-live/checkpoint-receipts.mjs';
function withReceipts(t){
 const f=fixture(t),store=new Map();
 const adapter={
   get:async k=>store.get(k)??null,
   put:async(k,v)=>{assert.ok(!store.has(k),'immutable key');store.set(k,Buffer.from(v));}
 };
 f.env.checkpointReceipts=createReceiptArchive(adapter);
 return {...f,store,adapter};
}
const head=db=>JSON.parse(db.prepare("SELECT value FROM rs_state WHERE key='collector_checkpoint'").get()?.value??'null');

test('a busy background save can reconcile a delayed D1 response without changing startup or replaying a write',async t=>{
 const {env,open,remote,adapter}=withReceipts(t);
 const timeout=AbortSignal.timeout,budgets=new WeakMap(),control=env.controlDB,prepare=control.prepare;
 t.mock.method(AbortSignal,'timeout',ms=>{
   const signal=timeout(ms);budgets.set(signal,ms);return signal;
 });
 const reads=[],writes=[];
 function reply(budget,latency){
   if(budget<latency)throw new DOMException('delayed D1 response','TimeoutError');
 }
 control.prepare=(sql,options)=>{
   const stmt=prepare(sql,options);
   const ms=budgets.get(options?.signal);
   if(sql==="SELECT value FROM rs_state WHERE key='collector_checkpoint'")return {async first(){
     reads.push(ms);
     const row=await stmt.first();
     if(reads.length>1)reply(ms,11000);
     return row;
   }};
   if(!sql.includes('RETURNING key'))return stmt;
   return {bind(...args){
     const bound=stmt.bind(...args);
     return {async first(){
       writes.push(ms);
       const result=await bound.first();
       reply(ms,writes.length===1?45000:11000);
       return result;
     }};
   }};
 };
 const cp=await open();
 await assert.rejects(save(cp),{name:'TimeoutError'});
 const first=head(remote);
 assert.ok(first);
 await assert.rejects(readCommittedReceipt(adapter,first.generation));
 const next=await save(cp);
 assert.equal(next.previous.generation,first.generation);
 assert.equal((await readCommittedReceipt(adapter,first.generation)).generation,first.generation);
 assert.equal((await readCommittedReceipt(adapter,next.generation)).generation,next.generation);
 assert.deepEqual(reads,[5000,20000]);
 assert.deepEqual(writes,[20000,20000]);
});

test('the background pointer budget still respects a shorter operations age limit',async t=>{
 const {env,opts,open}=withReceipts(t);
 opts.operationsOptions={maxStateAgeMs:4000};
 const timeout=AbortSignal.timeout,budgets=new WeakMap(),control=env.controlDB,prepare=control.prepare;
 t.mock.method(AbortSignal,'timeout',ms=>{
   const signal=timeout(ms);budgets.set(signal,ms);return signal;
 });
 const budgetsUsed=[];
 control.prepare=(sql,options)=>{
   if(sql.includes('collector_checkpoint'))budgetsUsed.push(budgets.get(options.signal));
   return prepare(sql,options);
 };
 await save(await open());
 assert.deepEqual(budgetsUsed,[2000,2000]);
});

test('archive verification gates the pointer, and an uncommitted upload has no committed marker',async t=>{
 const {open,env,remote,adapter,store}=withReceipts(t);
 const cp=await open();
 const first=await save(cp),put=adapter.put;
 assert.deepEqual(await readCommittedReceipt(adapter,first.generation),first);
 adapter.put=async(k,b)=>{store.set(k,b.subarray(0,3));};
 await assert.rejects(save(cp));
 assert.equal(head(remote).generation,first.generation);
 adapter.put=put;
 env.collectorLeaseOwner='other';
 await assert.rejects(save(cp),/lease|superseded/);
 assert.equal(head(remote).generation,first.generation);
 assert.equal([...store.keys()].filter(k=>k.startsWith('v1/committed/')).length,1);
 assert.equal(remote.prepare("SELECT COUNT(*) AS n FROM sqlite_schema WHERE name LIKE 'rs_checkpoint_%'").get().n,0);
 const prepared=[...store.keys()].find(k=>k.endsWith('.gz')&&k.includes(first.generation));
 store.set(prepared,Buffer.from('garbage'));
 await assert.rejects(readCommittedReceipt(adapter,first.generation));
});

test('lost commit confirmation is repaired from the real pointer at restart before advancing again',async t=>{
 const {open,close,remote,adapter,env,removed}=withReceipts(t);
 const cp=await open(),put=adapter.put;
 adapter.put=async(k,b)=>{if(k.startsWith('v1/committed/'))throw new Error('marker unavailable');await put(k,b);};
 const first=await save(cp);
 assert.equal(head(remote).generation,first.generation);
 await assert.rejects(readCommittedReceipt(adapter,first.generation));
 await assert.rejects(save(cp),/marker unavailable|receipt/);
 assert.equal(head(remote).generation,first.generation);assert.deepEqual(removed,[]);
 close(cp);adapter.put=put;
 env.checkpointReceipts=createReceiptArchive(adapter);
 const cp2=await open();
 const second=await save(cp2);
 assert.deepEqual(await readCommittedReceipt(adapter,first.generation),first);
 assert.equal((await readCommittedReceipt(adapter,second.generation)).previous,undefined);
 assert.equal(second.previous.generation,first.generation);
});

test('a rejected pointer change leaves the prepared record uncommitted',async t=>{
 const {open,remote,adapter,store}=withReceipts(t);
 remote.exec("CREATE TRIGGER fail BEFORE INSERT ON rs_state WHEN NEW.key='collector_checkpoint' BEGIN SELECT raise(ABORT,'reject'); END");
 await assert.rejects(save(await open()),/reject/);
 assert.equal(head(remote),null);assert.equal(store.size,1);
 const k=[...store.keys()][0];assert.ok(k.startsWith('v1/prepared/'));
 await assert.rejects(readCommittedReceipt(adapter,k.split('/')[2].slice(0,36)));
});
import {sendCheckpointUpload} from './reverse-split-live/checkpoint-upload.mjs';
import {remoteEnvironment} from './reverse-split-live/collector.mjs';

test('only a configured large checkpoint PUT takes the isolated upload path',async()=>{
 const calls=[];
 const handler=kind=>async (url,{body})=>{calls.push([kind,body.length]);return new Response(null,{status:204});};
 const env=remoteEnvironment({token:'fixture',account:'fixture',bucket:'fixture',database:'fixture',fetcher:handler('normal'),checkpointUpload:handler('background'),evidenceInterval:0});
 const large=Buffer.alloc(1024*1024),key='collector-state/checkpoints/'+'a'.repeat(64)+'-00000000-0000-4000-8000-000000000004.sqlite.gz';
 await env.EVIDENCE.put(key,large);await env.EVIDENCE.put(key,large.subarray(0,128));await env.EVIDENCE.put('collector-dashboard/operations.json',large);
 assert.deepEqual(calls,[['background',large.length],['normal',128],['normal',large.length]]);
 const base='https://api.cloudflare.com/client/v4/accounts/'+'a'.repeat(32)+'/r2/buckets/fixture/objects/';
 const opt={method:'PUT',body:large,signal:AbortSignal.abort()};
 await assert.rejects(sendCheckpointUpload(base+key,opt),{name:'AbortError'});
 await assert.rejects(sendCheckpointUpload(base+'collector-dashboard/operations.json',opt),/Invalid backup/);
 await assert.rejects(sendCheckpointUpload(base.replace('api.cloudflare.com','example.invalid')+key,opt),/Unexpected/);
});

test('a stale remote lease prevents the replay of a queued delete',async t=>{
 const {env,remote,open,removed}=fixture(t);
 const cp=await open();
 await save(cp);await save(cp);
 env.collectorLeaseOwner='first';
 remote.prepare("INSERT INTO rs_state VALUES('collector_lease',?,?)").run((Date.now()+600000)+':first','now');
 let attempts=0;
 env.EVIDENCE.listBackupProofs=async function*(){
   if(++attempts===1){
     remote.prepare("UPDATE rs_state SET value=? WHERE key='collector_lease'").run((Date.now()+600000)+':second');
     throw Error('transient');
   }
 };
 await save(cp);
 await until(()=>attempts===3);
 assert.deepEqual(removed,[]);
});

test('receipt archive accepts a lost write response only after a matching readback',async t=>{
 const {adapter,open,store}=withReceipts(t);
 const put=adapter.put;
 adapter.put=async(k,v)=>{await put(k,v);throw new DOMException('lost','TimeoutError');};
 const p=await save(await open());
 assert.equal((await readCommittedReceipt(adapter,p.generation)).generation,p.generation);
 const marker=[...store.keys()].find(k=>k.startsWith('v1/committed/'));
 store.set(marker,Buffer.from('{}'));
 await assert.rejects(readCommittedReceipt(adapter,p.generation),/checksum/);
 await assert.rejects(readCommittedReceipt(adapter,'../'),/Invalid/);
});

test('a lost CAS reply is reconciled from D1, never from a pending receipt',async t=>{
 const {env,open,remote,adapter}=withReceipts(t);
 const control=env.controlDB,prepare=control.prepare;let lose=true;
 control.prepare=(sql,...rest)=>{
   const stmt=prepare(sql,...rest);
   if(!sql.includes('RETURNING key')||!lose)return stmt;
   return {bind(...a){const bound=stmt.bind(...a);return {async first(){await bound.first();lose=false;throw Error('lost ACK');}};}};
 };
 const cp=await open();
 await assert.rejects(save(cp),/lost ACK/);
 const active=head(remote);
 await assert.rejects(readCommittedReceipt(adapter,active.generation));
 const next=await save(cp);
 assert.equal(next.previous.generation,active.generation);
 assert.deepEqual(await readCommittedReceipt(adapter,active.generation),active);
});
test('R2 can deny a delete in a successful HTTP response and cleanup must defer it',async()=>{
 const key='collector-state/checkpoints/'+'a'.repeat(64)+'-00000000-0000-4000-8000-000000000004.sqlite.gz';
 for(const result of [{success:false,errors:[{code:10069}]},{success:true,result:{key:key+'-other'}},{}]){
   const env=remoteEnvironment({token:'fixture',account:'fixture',database:'fixture',bucket:'fixture',evidenceInterval:0,
      fetcher:async()=>Response.json(result)});
   await assert.rejects(env.EVIDENCE.deleteCheckpoint(key,{signal:AbortSignal.timeout(1000),allowed:async()=>true}),/deletion/);
 }
});
