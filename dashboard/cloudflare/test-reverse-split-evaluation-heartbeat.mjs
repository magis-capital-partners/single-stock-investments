import test from 'node:test';
import assert from 'node:assert/strict';
import { setImmediate as turn, setTimeout as delay } from 'node:timers/promises';
import { DatabaseSync } from 'node:sqlite';
import { mkdtempSync, readdirSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { evaluationHeartbeat } from './reverse-split-live/evaluation-heartbeat.mjs';
import { localAdapter, openCheckpoint } from './reverse-split-live/checkpoint.mjs';
import { watchCollector } from './reverse-split-live/watch.mjs';
import { FEED_STATE_KEY } from './reverse-split-live/working-checkpoint.mjs';

function fixture() {
  let now = Date.parse('2026-12-15T22:00:00Z');
  const iso = () => new Date(now).toISOString();
  const written = [], failures = [];
  const options = {
    clock: () => now, available: () => true, checkLease() {},
    publish: async (status, error, at) => { written.push({status, error, at}); },
    onError: error => failures.push(error.message),
  };
  const progress = evaluationHeartbeat({
    ...options, available: () => options.available(), checkLease: () => options.checkLease(),
    publish: (...args) => options.publish(...args),
  });
  return { options, progress, written, failures, iso, advance(ms) { now += ms; } };
}

test('a heartbeat requires new committed progress and cannot run from a clock alone', async () => {
  const {progress, written, advance, iso} = fixture();
  await progress.report('starting');
  await progress.report('running');
  assert.deepEqual(written.map(r => r.status), ['starting']);
  const first = iso();
  progress.advanced(first);
  await progress.report('running');
  advance(181000);
  progress.advanced(first);
  progress.advanced('invalid');
  progress.advanced('2080-01-01T00:00:00Z');
  await progress.report('running');
  assert.deepEqual(written.map(r => r.at), [undefined, first]);
  progress.advanced(iso());
  await turn();
  assert.equal(written.at(-1).at, iso());
  advance(15000);
  progress.advanced(iso());
  await progress.report('running');
  assert.equal(written.length, 3);
});

test('only an advancing SQLite feed write supplies a heartbeat timestamp', async t => {
  const workingDirectory = mkdtempSync(join(tmpdir(), 'rs-clock-'));
  const control = new DatabaseSync(':memory:');
  control.exec('CREATE TABLE rs_state(key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL)');
  const env = { controlDB: localAdapter(control), EVIDENCE: { get: async () => null }, pending: [] };
  let cp;
  t.after(() => { cp?.close(); control.close(); rmSync(workingDirectory, {recursive:true, force:true}); });
  cp = await openCheckpoint(env, { workingDirectory });
  const at = '2026-12-15T22:00:00.000Z';
  assert.equal(cp.markFeedState(at), at);
  assert.equal(cp.markFeedState(at), undefined);
  await env.DB.prepare('UPDATE rs_state SET updated_at=? WHERE key=?').bind('2026-12-15T22:03:00.000Z', FEED_STATE_KEY).run();
  assert.equal(cp.markFeedState('2026-12-15T22:02:00.000Z'), undefined);
  env.assertCollectorLease = () => { throw Error('expired'); };
  assert.throws(() => cp.markFeedState('2026-12-15T22:04:00.000Z'), /expired/);
});

test('overlapping evaluations coalesce and a pending write cannot supersede shutdown', async () => {
  const {options, progress, written, advance, iso} = fixture();
  progress.advanced(iso());
  await progress.report('running');
  const gate = Promise.withResolvers();
  const publish = options.publish;
  options.publish = async (...args) => { await gate.promise; await publish(...args); };
  advance(61000);
  const saved = iso();
  progress.advanced(saved);
  advance(70000);
  progress.advanced(iso());
  const stop = progress.report('stopped');
  await turn();
  assert.equal(written.length, 1);
  gate.resolve();
  await stop;
  advance(80000);
  progress.advanced(iso());
  await turn();
  assert.deepEqual(written.map(r => r.status), ['running', 'running', 'stopped']);
  assert.equal(written[1].at, saved);
});

test('lease loss, shutdown and a degraded main cycle cannot be masked by a quote notification', async () => {
  const {options, progress, written, failures, advance, iso} = fixture();
  progress.advanced(iso());
  await progress.report('running');
  options.available = () => false;
  advance(61000);
  progress.advanced(iso());
  options.available = () => true;
  options.checkLease = () => { throw Error('lost lease'); };
  advance(61000);
  progress.advanced(iso());
  await turn();
  assert.deepEqual(failures, ['lost lease']);
  assert.equal(written.length, 1);
  options.checkLease = () => {};
  await progress.report('degraded', 'cycle failed');
  await progress.report('running');
  advance(61000);
  progress.advanced(iso());
  await turn();
  assert.equal(written.at(-1).status, 'degraded');
  await progress.report('running');
  assert.equal(written.at(-1).at, iso());
});

test('a failed remote write backs off and recovers on new evidence', async () => {
  const {options, progress, written, failures, advance, iso} = fixture();
  progress.advanced(iso());
  await progress.report('running');
  const publish = options.publish;
  options.publish = async () => { throw Error('timeout'); };
  advance(61000);
  progress.advanced(iso());
  await turn();
  advance(5000);
  progress.advanced(iso());
  await turn();
  assert.deepEqual(failures, ['timeout']);
  options.publish = publish;
  advance(30000);
  progress.advanced(iso());
  await turn();
  assert.equal(written.length, 2);
  assert.equal(written[1].at, iso());
});

test('persistent watch reports completed evaluations through a blocked main cycle, then hands off', async t => {
  const work = mkdtempSync(join(tmpdir(), 'rs-pulse-watch-'));
  const db = new DatabaseSync(':memory:');
  const migrations = new URL('./reverse-split-live/migrations/',import.meta.url);
  for (const f of readdirSync(migrations).filter(x => x.endsWith('.sql')).sort()) {
    db.exec(readFileSync(new URL(f, migrations),'utf8'));
  }
  t.after(() => { db.close(); rmSync(work, {recursive:true, force:true}); });
  const storage = new Map(), reports = [];
  const env = {
    DB:localAdapter(db), SHADOW_ENABLED:'true', ENABLED:'true',
    SEC_USER_AGENT:'Synthetic offline test', pending:[], usage:{rows_read:0, rows_written:0},
    market:{health:{status:'not_configured'},quote:async()=>{throw Error('no quotes');}},
    JOBS:{send:async body=>env.pending.push(body)},
    EVIDENCE:{
      get:async key=>storage.has(key)?{arrayBuffer:async()=>storage.get(key).slice().buffer}:null,
      put:async (key,body)=>{
        storage.set(key,Uint8Array.from(body));
        if(key==='collector-dashboard/runtime.json')reports.push(JSON.parse(Buffer.from(body)));
      },
    },
  };
  env.controlDB=env.DB;
  t.mock.method(globalThis,'fetch',async()=>new Response('<feed></feed>'));
  t.mock.timers.enable({apis:['Date'], now:Date.parse('2026-12-15T22:00:00Z')});
  let stopped=false;
  const result=await watchCollector(env,{
    maximumMs:600000, workingDirectory:work, operations:{intervalMs:30000,maxStateAgeMs:75000},
    shouldStop:()=>stopped,
    sleep:async()=>{
      // The watch loop is still waiting on a long job. The independently
      // serialized evaluation must remain able to finish and publish.
      t.mock.timers.tick(200000);
      const end=performance.now()+10000;
      while (!reports.at(-1)?.cycle_delayed && performance.now()<end) await delay(50);
      const latest=reports.at(-1);
      const local=JSON.parse((await env.DB.prepare("SELECT value FROM rs_state WHERE key='shadow_runtime'").first()).value);
      const clock=(await env.DB.prepare('SELECT value FROM rs_state WHERE key=?').bind(FEED_STATE_KEY).first()).value;
      assert.equal(latest.heartbeat_at,clock);
      assert.equal(local.heartbeat_at,clock);
      assert.equal(latest.cycle_delayed,true);
      assert.equal(latest.ticks,1);
      assert.equal(latest.status,'running');
      assert.equal(latest.broker_connections,0);
      stopped=true;
    },
  });
  assert.equal(result.ticks,1);
  assert.equal(reports.at(-1).status,'handoff');
  assert.equal(db.prepare("SELECT value FROM rs_state WHERE key='collector_lease'").get().value,'0');
});
