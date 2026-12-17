import test from 'node:test';
import assert from 'node:assert/strict';
import {mkdtempSync, readFileSync, readdirSync, rmSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {gunzipSync} from 'node:zlib';
import {DatabaseSync} from 'node:sqlite';
import {localAdapter} from './reverse-split-live/checkpoint.mjs';

const modulePath = process.env.RS_FRESHNESS_WATCH_MODULE || './reverse-split-live/watch.mjs';
const {watchCollector} = await import(modulePath);

test('operations remain fresh while the collector waits between full checkpoints', async t => {
  const db = new DatabaseSync(':memory:');
  for (const name of readdirSync(new URL('./reverse-split-live/migrations/', import.meta.url)).filter(n => n.endsWith('.sql')).sort()) {
    db.exec(readFileSync(new URL('./reverse-split-live/migrations/' + name, import.meta.url), 'utf8'));
  }
  t.after(() => db.close());
  const env = {DB: localAdapter(db), SHADOW_ENABLED: 'true', pending: [], usage: {rows_read: 0, rows_written: 0}};
  env.controlDB = env.DB;
  env.JOBS = {send: async body => env.pending.push(body)};
  env.ENABLED = 'true';
  env.SEC_USER_AGENT = 'Synthetic offline regression';
  env.market = {health: {status: 'not_configured'}, quote: async () => {throw new Error('No quotes in this offline test');}};
  const objects = new Map(), generated = [], ages = [], stateAges = [];
  let lastGenerated = null, lastState = null;
  env.EVIDENCE = {
    put: async (key, bytes) => {
      const copy = new Uint8Array(bytes);
      objects.set(key, copy);
      if (key === 'collector-dashboard/operations.json') {
        const snapshot = JSON.parse(gunzipSync(copy));
        lastGenerated = Date.parse(snapshot.generated_at);
        lastState = Date.parse(snapshot.state_at || snapshot.generated_at);
        generated.push(lastGenerated);
      }
    },
    get: async key => objects.has(key) ? {arrayBuffer: async () => objects.get(key).slice().buffer} : null,
  };
  const savedFetch = globalThis.fetch;
  globalThis.fetch = async () => new Response('<feed></feed>');
  t.after(() => {globalThis.fetch = savedFetch;});
  let stopped = false;
  await watchCollector(env, {
    maximumMs: 20000,
    operations: {intervalMs: 500, maxStateAgeMs: 2000},
    shouldStop: () => stopped,
    sleep: async () => {
      // Start measuring steady-state freshness once the checkpoint worker is ready.
      const startupDeadline = Date.now() + 6000;
      while (lastGenerated === null && Date.now() < startupDeadline) {
        await new Promise(resolve => setTimeout(resolve, 100));
      }
      assert.notEqual(lastGenerated, null, 'the first operation report must publish');
      for (let i = 0; i < 9; i++) {
        await new Promise(resolve => setTimeout(resolve, 400));
        if (lastGenerated !== null) ages.push(Date.now() - lastGenerated);
        if (lastState !== null) stateAges.push(Date.now() - lastState);
      }
      stopped = true;
    },
  });
  assert.ok(ages.length >= 8, 'must observe the actual published object between full saves');
  assert.ok(Math.max(...ages) < 2000,
    `published feed became stale between checkpoints: maximum observed age ${Math.max(...ages)} ms, limit 2000 ms`);
  assert.ok(Math.max(...stateAges) < 2000,
    `underlying saved data became stale: maximum observed age ${Math.max(...stateAges)} ms, limit 2000 ms`);
  assert.ok(new Set(generated).size >= 3, 'must publish genuinely re-evaluated snapshots between full saves');
});

test('the Box R watch loop keeps advancing state when its archive is blocked', {timeout:15000}, async t => {
  const db = new DatabaseSync(':memory:');
  for (const name of readdirSync(new URL('./reverse-split-live/migrations/', import.meta.url)).filter(n => n.endsWith('.sql')).sort()) {
    db.exec(readFileSync(new URL('./reverse-split-live/migrations/' + name, import.meta.url), 'utf8'));
  }
  const workingDirectory = mkdtempSync(join(tmpdir(), 'rs-test-watch-checkpoint-'));
  const objects = new Map(), reports = [];
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async () => new Response('<feed></feed>');
  t.after(() => { globalThis.fetch=originalFetch; db.close(); rmSync(workingDirectory,{recursive:true,force:true}); });
  const controlDB = localAdapter(db);
  let blocked = true, archiveStarted = false, stopped = false, releaseArchive;
  const pendingArchive = new Promise(resolve => { releaseArchive = resolve; });
  const env = {
    DB:controlDB, controlDB, SHADOW_ENABLED:'true', pending:[], usage:{rows_read:0,rows_written:0},
    ENABLED:'true', SEC_USER_AGENT:'Synthetic offline regression', market:{health:{status:'not_configured'}},
    EVIDENCE:{
      async get(key){return objects.has(key)?{arrayBuffer:async()=>objects.get(key).slice().buffer}:null;},
      async put(key,body){
        if(blocked&&key.startsWith('collector-state/checkpoints/')){
          archiveStarted=true;
          await pendingArchive;
          throw new Error('Injected full archive timeout');
        }
        const data=Uint8Array.from(body);objects.set(key,data);
        if(key==='collector-dashboard/operations.json')reports.push(JSON.parse(gunzipSync(data)));
      },
    },
  };
  env.JOBS={send:async body=>env.pending.push(body)};
  const cutoff = setTimeout(() => { blocked=false;stopped=true;releaseArchive(); }, 6500);
  try {
    await watchCollector(env,{
      workingDirectory, maximumMs:10000, operations:{intervalMs:500,maxStateAgeMs:2200}, shouldStop:()=>stopped,
      sleep:async()=>{
        await new Promise(resolve=>setTimeout(resolve,3600));
        try {
          assert.ok(archiveStarted&&blocked);
          assert.equal((await controlDB.prepare("SELECT value FROM rs_state WHERE key='collector_checkpoint'").first()),null);
          assert.ok(new Set(reports.map(r=>r.state_at)).size>=3);
          for(const report of reports)assert.ok(Date.parse(report.generated_at)-Date.parse(report.state_at)<2200);
        } finally { blocked=false;stopped=true;releaseArchive(); }
      },
    });
  } finally { clearTimeout(cutoff); releaseArchive(); }
  assert.ok(await controlDB.prepare("SELECT value FROM rs_state WHERE key='collector_checkpoint'").first(),
    'the healthy final full archive must still commit');
});
