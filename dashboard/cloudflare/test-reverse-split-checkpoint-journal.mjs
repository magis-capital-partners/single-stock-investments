import test from 'node:test';
import assert from 'node:assert/strict';
import {DatabaseSync} from 'node:sqlite';
import {randomBytes} from 'node:crypto';
import {readFileSync} from 'node:fs';
import {openCheckpoint,localAdapter,restoreCheckpointToFile} from './reverse-split-live/checkpoint.mjs';
import {mkdtemp,rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';

const install=db=>db.exec(readFileSync(new URL('./reverse-split-live/control/checkpoint-journal.sql',import.meta.url),'utf8'));
const save=cp=>cp.save({publicationMode:'r2',checkpointOnly:true});
function fixture(t,{enable=true}={}){
  const remote=new DatabaseSync(':memory:');
  remote.exec('CREATE TABLE rs_state(key TEXT PRIMARY KEY,value TEXT NOT NULL,updated_at TEXT NOT NULL)');
  if(enable)install(remote);
  const objects=new Map(), calls=[];
  const adapter=localAdapter(remote);
  const env={pending:[],CHECKPOINT_COMPRESSION:'gzip',controlDB:{
    prepare(sql){calls.push('sql');return adapter.prepare(sql);},
  },EVIDENCE:{
    async put(key,body){calls.push('put');objects.set(key,Buffer.from(body));},
    async get(key){calls.push('get');return objects.has(key)?{arrayBuffer:async()=>Uint8Array.from(objects.get(key)).buffer}:null;},
  }};
  const head=()=>JSON.parse(remote.prepare("SELECT value FROM rs_state WHERE key='collector_checkpoint'").get()?.value??'null');
  const records=()=>remote.prepare('SELECT receipt FROM rs_checkpoint_journal').all().map(r=>JSON.parse(r.receipt));
  t.after(()=>remote.close());
  return {remote,env,objects,head,records,calls};
}

test('a journaled delta restores exact state after its live pointer and base rotate out',async t=>{
  const {env,remote,records,head}=fixture(t);
  const cp=await openCheckpoint(env,{writeDeltas:true,maxCheckpointPutBytes:1024*1024});
  t.after(()=>cp.close());
  await env.DB.prepare('CREATE TABLE archive_fixture(id INTEGER PRIMARY KEY,data BLOB)').run();
  for(let i=1;i<=4;i++)await env.DB.prepare('INSERT INTO archive_fixture VALUES(?,?)').bind(i,randomBytes(1024*1024)).run();
  const base=await save(cp);
  const expected=randomBytes(1024*1024);
  await env.DB.prepare('UPDATE archive_fixture SET data=? WHERE id=2').bind(expected).run();
  const delta=await save(cp);
  assert.ok(delta.changed_blocks.length>0);
  assert.ok(base.part_bytes&&base.block_digests_sha256);
  for(let i=0;i<2;i++){
    for(let j=1;j<=4;j++)await env.DB.prepare('UPDATE archive_fixture SET data=? WHERE id=?').bind(randomBytes(1024*1024),j).run();
    await save(cp);
  }
  assert.equal(records().length,4);
  assert.ok(!JSON.stringify(head()).includes(base.generation));
  const old=records().find(r=>r.generation===delta.generation);
  assert.deepEqual(old.changed_blocks,delta.changed_blocks);
  assert.deepEqual(old.base,base);
  assert.equal(old.sha256,delta.sha256);
  assert.equal(old.stored_sha256,delta.stored_sha256);
  remote.exec("DELETE FROM rs_state WHERE key='collector_checkpoint'");
  const dir=await mkdtemp(join(tmpdir(),'rs-receipt-test-'));
  t.after(()=>rm(dir,{recursive:true,force:true}));
  const path=join(dir,'restored.sqlite');
  await restoreCheckpointToFile(env.EVIDENCE,old,path);
  const restored=new DatabaseSync(path,{readOnly:true});
  try{
    assert.equal(restored.prepare('PRAGMA integrity_check').get().integrity_check,'ok');
    assert.deepEqual(Buffer.from(restored.prepare('SELECT data FROM archive_fixture WHERE id=2').get().data),expected);
  }finally{restored.close();}
});

test('journal installation preserves a pre-existing chain and repeated installation cannot change history',async t=>{
  const {env,remote,head,records}=fixture(t,{enable:false});
  const cp=await openCheckpoint(env,{writeDeltas:true});t.after(()=>cp.close());
  await env.DB.prepare('CREATE TABLE payload(id INTEGER PRIMARY KEY,data BLOB)').run();
  await env.DB.prepare('INSERT INTO payload VALUES(1,?)').bind(randomBytes(1024*1024)).run();
  const full=await save(cp);
  await env.DB.prepare("INSERT INTO rs_state VALUES('test','1','now')").run();
  const d1=await save(cp);
  await env.DB.prepare("UPDATE rs_state SET value='2' WHERE key='test'").run();
  const d2=await save(cp);
  assert.equal(d2.base.key,full.key);
  assert.equal(d1.format,'sqlite_block_delta.v2');
  const before=head();
  install(remote);install(remote);
  assert.deepEqual(head(),before);
  const expected=[full,d1,d2].map(r=>r.generation).sort();
  assert.deepEqual(records().map(r=>r.generation).sort(),expected);
  assert.throws(()=>remote.exec("DELETE FROM rs_checkpoint_journal"),/append.only/i);
  assert.throws(()=>remote.exec("UPDATE rs_checkpoint_journal SET recorded_at='x'"),/append.only/i);
  assert.throws(()=>remote.exec("INSERT OR REPLACE INTO rs_checkpoint_journal SELECT * FROM rs_checkpoint_journal LIMIT 1"),/append.only/i);
  assert.deepEqual(records().map(r=>r.generation).sort(),expected);
});

test('journal failure rolls back the pointer and a later save recovers without a phantom receipt',async t=>{
  const {env,remote,head,records}=fixture(t);
  const cp=await openCheckpoint(env,{retainDurableBytes:true});t.after(()=>cp.close());
  const good=await save(cp);
  remote.exec(`CREATE TRIGGER journal_fault BEFORE INSERT ON rs_checkpoint_journal
    BEGIN SELECT RAISE(ABORT,'journal unavailable'); END;`);
  await assert.rejects(save(cp),/journal unavailable/);
  assert.deepEqual(head(),good);
  assert.equal(cp.durable().generation,good.generation);
  assert.equal(records().length,1);
  remote.exec('DROP TRIGGER journal_fault');
  const recovered=await save(cp);
  assert.equal(head().generation,recovered.generation);
  assert.deepEqual(records().map(r=>r.generation).sort(),[good.generation,recovered.generation].sort());
});

test('a lost lease, stale parent and failed upload cannot create journal rows',async t=>{
  const {env,remote,records,head}=fixture(t);
  const initial=await openCheckpoint(env);await save(initial);initial.close();
  const stale=await openCheckpoint({...env});t.after(()=>stale.close());
  const cp=await openCheckpoint(env);t.after(()=>cp.close());
  const committed=await save(cp);
  await assert.rejects(save(stale),/superseded/);
  env.collectorLeaseOwner='expired';
  await assert.rejects(save(cp),/lease lost/);
  delete env.collectorLeaseOwner;
  env.EVIDENCE.put=async()=>{throw new Error('fixture upload unavailable');};
  await assert.rejects(save(cp),/upload unavailable/);
  assert.deepEqual(head(),committed);
  assert.equal(records().length,2);
  remote.exec("INSERT INTO rs_state VALUES('unrelated','not-json','now')");
  remote.exec("UPDATE rs_state SET value='different' WHERE key='unrelated'");
  assert.equal(records().length,2);
});

test('installing the journal leaves save network calls in the original order',async t=>{
  const a=fixture(t,{enable:false}),b=fixture(t);
  for(const f of [a,b]){
    const cp=await openCheckpoint(f.env,{writeDeltas:true});
    try{await save(cp);await save(cp);}finally{cp.close();}
  }
  assert.deepEqual(b.calls,a.calls);
  assert.equal(b.calls.filter(x=>x==='sql').length,3);
  assert.equal(b.records().length,2);
});

test('a pointer write checks its receipt before publishing and cannot reuse an identity',async t=>{
  const {remote,env,head,records}=fixture(t);
  remote.exec(`CREATE TRIGGER verify_order BEFORE INSERT ON rs_checkpoint_journal
    WHEN EXISTS(SELECT 1 FROM rs_state WHERE key='collector_checkpoint' AND json_extract(value,'$.generation')=NEW.generation)
    BEGIN SELECT RAISE(ABORT,'pointer already visible'); END;`);
  const cp=await openCheckpoint(env);t.after(()=>cp.close());
  const initial=await save(cp);const next=await save(cp);
  const update=remote.prepare("UPDATE rs_state SET value=? WHERE key='collector_checkpoint'");
  assert.throws(()=>update.run(JSON.stringify(initial)),/append.only/i);
  assert.throws(()=>update.run('{"generation":"bogus"}'),/constraint/i);
  assert.deepEqual(head(),next);
  assert.equal(records().length,2);
});

test('an ignored insert or a replacement cannot journal a competing pointer',async t=>{
  const {remote,env,head,records}=fixture(t);
  const cp=await openCheckpoint(env);t.after(()=>cp.close());
  const good=await save(cp);
  const other=fixture(t,{enable:false});
  const alternative=await openCheckpoint(other.env);t.after(()=>alternative.close());
  const competing=await save(alternative);
  for(const kind of ['IGNORE','REPLACE']){
    const stmt=remote.prepare(`INSERT OR ${kind} INTO rs_state VALUES('collector_checkpoint',?,?)`);
    assert.throws(()=>stmt.run(JSON.stringify(competing),competing.at),/existing checkpoint/i);
    assert.deepEqual(head(),good);
    assert.deepEqual(records(),[good]);
  }
});
