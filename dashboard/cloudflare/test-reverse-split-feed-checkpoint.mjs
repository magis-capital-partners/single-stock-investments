import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import test from 'node:test';
import { gunzipSync } from 'node:zlib';
import { localAdapter, openCheckpoint } from './reverse-split-live/checkpoint.mjs';
import { OPERATIONS_KEY, operationsRefresher } from './reverse-split-live/operations-publication.mjs';

test('a committed decision reaches the receipt-verified feed while the full checkpoint is blocked, and survives restart', async t => {
  const workingDirectory = mkdtempSync(join(tmpdir(), 'rs-test-feed-checkpoint-'));
  const control = new DatabaseSync(':memory:');
  control.exec('CREATE TABLE rs_state(key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL)');
  const controlDB = localAdapter(control);
  const objects = new Map();
  const bytes = key => objects.get(key);
  let archiveEntered, releaseArchive, archiveBlocked=true;
  const archiveStarted = new Promise(resolve => { archiveEntered = resolve; });
  const keepArchiveBlocked = new Promise(resolve => { releaseArchive = resolve; });
  const env = {
    controlDB, pending: [], CHECKPOINT_COMPRESSION: 'gzip',
    EVIDENCE: {
      async get(key) { return bytes(key) ? { arrayBuffer: async () => bytes(key).slice().buffer,
        httpMetadata: key === OPERATIONS_KEY ? {contentType:'application/gzip'} : undefined } : null; },
      async put(key, body) {
        if (archiveBlocked&&key.startsWith('collector-state/checkpoints/')) {
          archiveEntered();
          await keepArchiveBlocked;
          throw new Error('Injected archive upload outage');
        }
        objects.set(key, Uint8Array.from(body));
      },
    },
  };
  let clock = Date.parse('2026-11-30T15:00:00.000Z');
  const options = { workingDirectory, operationsOptions: { clock: () => clock, maxStateAgeMs: 75000 } };
  let checkpoint, refresher;
  const read = key => JSON.parse(key === OPERATIONS_KEY ? gunzipSync(bytes(key)) : Buffer.from(bytes(key)));
  t.after(async () => {
    releaseArchive();
    await refresher?.close();
    checkpoint?.close();
    control.close();
    rmSync(workingDirectory, { recursive: true, force: true });
  });
  checkpoint = await openCheckpoint(env, options);
  const refresh = () => operationsRefresher({ checkpoint, clock: () => clock, intervalMs: 10000, maxStateAgeMs: 75000 });
  refresher = refresh();
  const archive = checkpoint.save({ publicationMode: 'r2', backgroundViews: true, checkpointOnly: true });
  const archiveFailure = assert.rejects(archive, /Injected archive upload outage/);
  const iso = () => new Date(clock).toISOString();
  try {
    await archiveStarted;
    clock += 480000;
    const at = iso();
    const event = { id: 'test:decision', ticker: 'RSEX', cik: '0000123401', first_seen_at: at, analyzed_at: at, result: 'passes_screen' };
    await env.DB.prepare('INSERT INTO rs_events (id,ticker,cik,first_seen_at,analyzed_at,result,payload) VALUES (?,?,?,?,?,?,?)')
      .bind(event.id, event.ticker, event.cik, at, at, event.result, JSON.stringify(event)).run();
    await env.DB.prepare('INSERT INTO rs_decisions (id,event_id,recorded_at,policy,payload) VALUES (?,?,?,?,?)')
      .bind('test:score', event.id, at, 'fixture', JSON.stringify({ financials: { score: 0.75, signal_count: 3 } })).run();
    await env.DB.prepare('INSERT INTO rs_state VALUES (?,?,?)')
      .bind('shadow_runtime', JSON.stringify({ status: 'running', heartbeat_at: at }), at).run();
    checkpoint.markFeedState(at);
    const result = await refresher.refresh();
    assert.equal(result.published, true, JSON.stringify(result));
    const report = read(OPERATIONS_KEY);
    assert.equal(report.state_at, at);
    assert.deepEqual(report.candidates.map(candidate => candidate.id), [event.id]);
    assert.equal(report.candidates[0].first_scored_decision_id, 'test:score');
    const proof = read(report.publication.receipt_key);
    assert.equal(proof.kind, 'feed_checkpoint');
    assert.equal(proof.state_at, report.state_at);
    assert.equal(proof.accepted, true);
    assert.equal(proof.report_sha256, createHash('sha256').update(gunzipSync(bytes(OPERATIONS_KEY))).digest('hex'));
    assert.equal((await controlDB.prepare("SELECT value FROM rs_state WHERE key='collector_checkpoint'").first()), null);
  } finally {
    releaseArchive();
    await archiveFailure;
  }
  await refresher.close();
  checkpoint.close();
  checkpoint = null;
  refresher = null;
  clock += 10000;
  checkpoint = await openCheckpoint(env, options);
  refresher = refresh();
  assert.equal((await refresher.refresh()).published, true);
  assert.deepEqual(read(OPERATIONS_KEY).candidates.map(candidate => candidate.id), ['test:decision']);
  assert.equal(Date.parse(read(OPERATIONS_KEY).state_at), clock - 10000);
  assert.equal((await env.DB.prepare('SELECT count(*) AS n FROM rs_decisions').first()).n, 1);
  clock += 76000;
  assert.equal((await refresher.refresh()).reason, 'paused_checkpoint_too_old');
  assert.equal(Date.parse(read(OPERATIONS_KEY).state_at), clock - 86000);
  await assert.rejects(openCheckpoint(env, {...options,workingDirectory:join(workingDirectory, 'lost-disk')}),
    /working database is missing and the archive predates the published feed/);
  archiveBlocked=false;
  const stored=await checkpoint.save({publicationMode:'r2',backgroundViews:true,checkpointOnly:true});
  const restored=await openCheckpoint(env,{...options,workingDirectory:join(workingDirectory, 'restored-disk')});
  try {
    const decision=await env.DB.prepare('SELECT event_id FROM rs_decisions WHERE id=?').bind('test:score').first();
    assert.equal(decision.event_id,'test:decision');
    assert.equal(stored.working_copy_id,read(OPERATIONS_KEY).state_checkpoint.working_copy_id);
  } finally { restored.close(); }
});
