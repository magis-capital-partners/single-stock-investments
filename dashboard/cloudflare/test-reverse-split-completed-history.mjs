import test from 'node:test';
import assert from 'node:assert/strict';
import {completedSplitEvidence,issuerHistoryQuery,reviewedPriorHistory,REVIEWED_SPLIT_HISTORY} from './reverse-split-live/split-history.mjs';
import {dateOnlyAvailable,screen} from './reverse-split-live/core.mjs';
import {DatabaseSync} from 'node:sqlite';
import {readFileSync} from 'node:fs';
import {localAdapter} from './reverse-split-live/checkpoint.mjs';
import {queueReviewedHistoryRepair,queueWatchlistHistoryBackfill,WATCHLIST_HISTORY_VERSION} from './reverse-split-live/split-history.mjs';
import {sha} from './reverse-split-live/worker.mjs';
const clock={published_at:'2026-04-29T04:00:00Z',now:'2026-11-10T17:00:00Z'};
test('an older ticker and a zero-padded SEC company ID still identify the same issuer',()=>{
 const event={cik:'1509745',ticker:'CYPH',status:'scheduled',effective_date:'2026-12-11',
  published_at:'2026-12-09T12:05:35Z',first_seen_at:'2026-12-09T12:06:15Z'};
 const filing={cik:'0001509745',ticker:'LPTX',effective_date:'2023-06-21',
  known_at:'2025-03-27T04:00:00Z',verified:true};
 const now='2026-12-09T12:51:20Z',financials={score:65.6,status:'scored',signal_count:4,period:'2026-09-30'};
 const unrelated={...filing,cik:'1509746',ticker:'CYPH',effective_date:'2024-01-08'};
 const afterReceipt={...filing,effective_date:'2024-02-12',known_at:'2026-12-09T12:06:16Z'};
 const replay=screen(event,financials,[unrelated,afterReceipt,filing],now);
 assert.equal(replay.result,'passes_screen');
 assert.deepEqual(replay.prior_splits,[filing]);
 assert.equal(replay.ordinal_min,2);
});
test('the Leap annual report explicitly documents a completed word-ratio split',()=>{
 const text='On June 21, 2023, the Company effected a one -for-ten reverse stock split of its issued and outstanding shares of common stock.';
 const clocks={...clock,published_at:'2025-03-27T04:00:00Z',filed_on:'2025-03-26'};
 assert.deepEqual(completedSplitEvidence(text,clocks).map(row=>row.date),['2023-06-21']);
 assert.deepEqual(completedSplitEvidence(text.replace('effected','will effect'),clocks),[]);
});
test('CYPH backfill is idempotent and survives CIK formatting and a separate legal-date record',t=>{
 const db=new DatabaseSync(':memory:');
 t.after(()=>db.close());
 const migration=name=>readFileSync(new URL('./reverse-split-live/migrations/'+name,import.meta.url),'utf8');
 db.exec(migration('0001_live.sql'));
 db.exec(`INSERT INTO rs_events(id,cik,ticker,effective_date,first_seen_at,result,payload)
  VALUES('cyph','0001509745','CYPH','2099-12-11','2026-12-09T12:06:15Z','needs_review','{"status":"scheduled"}'),
        ('other','1509746','LPTX','2099-12-11','2026-12-09T12:06:15Z','needs_review','{"status":"scheduled"}');`);
 for(let i=0;i<2;i++)db.exec(migration('0008_cyph_completed_history.sql'));
 const legal={cik:'0001509745',effective_date:'2023-06-20',known_at:'2025-03-27T04:00:00Z',verified:true};
 db.prepare('INSERT INTO rs_history VALUES(?,?,?,?,?,?)').run('older-legal-date',legal.cik,legal.effective_date,legal.known_at,1,JSON.stringify(legal));
 const query=issuerHistoryQuery('0001509745','2026-12-09');
 const rows=db.prepare(query.sql).all(...query.args).map(row=>JSON.parse(row.payload));
 assert.equal(rows.length,2);
 assert.equal(rows[1].ticker,'LPTX');
 assert.equal(rows[1].ratio,10);
 assert.match(rows[1].source_sha256,/^[a-f0-9]{64}$/);
 const result=screen({cik:'0001509745',ticker:'CYPH',status:'scheduled',effective_date:'2026-12-11',
  first_seen_at:'2026-12-09T12:06:15Z'},{score:65.6,status:'scored',signal_count:4,period:'2026-09-30'},rows,'2026-12-09T12:51:20Z');
 assert.equal(result.ordinal_min,2);
 assert.equal(result.result,'passes_screen');
 assert.equal(db.prepare('SELECT id FROM rs_jobs').get().id,'history-rescore:cyph-2023:cyph');
 assert.equal(db.prepare('SELECT count(*) AS n FROM rs_jobs').get().n,1);
 assert.equal(db.prepare('SELECT count(*) AS n FROM rs_decisions').get().n,0);
});
test('completed split-adjusted trading is positive prior evidence, not merely approval',()=>{
 const text='Our Class A Ordinary Shares began trading on an adjusted basis, reflecting the Reverse Share Split, on March 3, 2025, under the existing ticker symbol LICN.';
 assert.deepEqual(completedSplitEvidence(text,clock).map(r=>r.date),['2025-03-03']);
 for(const text of ['The company effected a 1-for-15 reverse share split on July 29, 2025.','On July 29, 2025, the Company effected a 1-for-15 reverse share split.','The Reverse Share Split became effective after the close of business on July 28, 2025.'])assert.equal(completedSplitEvidence(text,{...clock,published_at:'2026-08-15T04:00:00Z'}).length,1);
});
test('review queues new bounded work only after archiving originals and never edits existing history',async t=>{
 const db=new DatabaseSync(':memory:');t.after(()=>db.close());db.exec('CREATE TABLE rs_state(key TEXT PRIMARY KEY,value TEXT,updated_at TEXT); CREATE TABLE rs_history(id TEXT PRIMARY KEY,cik TEXT,effective_date TEXT,payload TEXT); CREATE TABLE rs_events(id TEXT PRIMARY KEY,cik TEXT)');
 db.prepare('INSERT INTO rs_history VALUES(?,?,?,?)').run('original','2022416','2025-07-14','original evidence');db.prepare('INSERT INTO rs_events VALUES(?,?)').run('slxn-event','2022416');const original=db.prepare('SELECT * FROM rs_history').get(),queued=[],objects=new Map(),env={DB:localAdapter(db),EVIDENCE:{put:async()=>{throw new Error('Archive temporarily unavailable');}}},options={hash:sha,enqueue:async(...args)=>queued.push(args)};
 await assert.rejects(queueReviewedHistoryRepair(env,options),/Archive/);assert.equal(queued.length,0);assert.equal(db.prepare('SELECT count(*) AS n FROM rs_state').get().n,0);
 env.EVIDENCE.put=async(k,v)=>objects.set(k,JSON.parse(new TextDecoder().decode(v)));await queueReviewedHistoryRepair(env,options);assert.equal(queued.length,2);assert.equal(queued[0][1].expected_sha256,'b9bab50f402ebdb3e8bee8f8fa16b6a3df6f9af6e438469c11e5f34e6490618e');assert.equal(queued[0][1].published_at,'2026-04-29T04:00:00.000Z');assert.deepEqual(db.prepare('SELECT * FROM rs_history').get(),original);assert.equal(objects.values().next().value.original_history_rows[0].payload,'original evidence');await queueReviewedHistoryRepair(env,options);assert.equal(queued.length,2);
});
test('a completed meeting cannot establish a split, and future or negated implementation stays unknown',()=>{
 const texts=['The reverse share split was approved by shareholders at the annual general meeting that was completed on July 14, 2025. As announced July 16, the effective time will be after the close July 28, 2025.','The Company will have effected a reverse share split on July 29, 2025.','The Company never effected a reverse share split on July 29, 2025.','A proposed reverse share split effective July 29, 2025.','The reverse share split was approved on July 14, 2025.'];
 for(const text of texts)assert.deepEqual(completedSplitEvidence(text,{...clock,published_at:'2026-08-15T04:00:00Z'}),[],text);
 assert.deepEqual(completedSplitEvidence('The company effected a reverse share split on July 29, 2025.',{...clock,published_at:'2025-07-22T04:00:00Z'}),[]);
});
test('reviewed legal and trading dates count as one action without editing source rows or other issuers',()=>{
 const r=REVIEWED_SPLIT_HISTORY,rows=r.actions.flatMap(a=>[a.effective_date,a.trading_date].map((effective_date,i)=>({cik:r.cik,effective_date,known_at:'2026-09-01T00:00:00Z',verified:true,source_sha256:a.source_sha256[i]}))).concat(r.excluded.map(x=>({...x,cik:r.cik,known_at:'2026-09-01T00:00:00Z',verified:true})),r.preserved_completed.map(x=>({...x,cik:r.cik,known_at:'2026-09-01T00:00:00Z',verified:true}))),original=structuredClone(rows),view=reviewedPriorHistory(rows,'2026-11-10T17:30:00Z');
 assert.equal(new Set(view.filter(x=>x.verified).map(x=>x.effective_date)).size,3);assert.deepEqual(rows,original);
 const event={cik:r.cik,status:'scheduled',published_at:'2026-11-09T12:00:00Z',first_seen_at:'2026-11-09T12:03:33Z',effective_date:'2026-11-11'};
 const decision=screen(event,{score:56.5,status:'scored',signal_count:3,period:'2026-09-30'},rows,'2026-11-10T17:30:00Z');assert.equal(decision.ordinal_min,4);assert.equal(screen(event,{score:56.5,status:'scored',signal_count:3,period:'2026-09-30'},rows,'2026-11-09T20:00:00Z').ordinal_min,7);assert.equal(decision.checks.repeat.state,'pass');assert.equal(decision.checks.fundamentals.state,'pass');
 const foreign=rows.map(x=>({...x,cik:'123'}));assert.deepEqual(reviewedPriorHistory(foreign),foreign);
 const wrong=rows.map(x=>({...x,source_sha256:'f'.repeat(64)}));assert.deepEqual(reviewedPriorHistory(wrong),wrong);
});

test('an already-effective dated charter amendment proves the APRE split',()=>{
 const text='Aprea Therapeutics, Inc. (the “Company”) filed an amendment to its Certificate of Incorporation with the Secretary of State of the State of Delaware, to effect a one-for-twenty reverse stock split, effective as of 5:00 p.m. on February 10, 2023 (the “Reverse Split”). At 7:50 p.m. on February 10, 2023, Nasdaq halted trading.';
 const filed={published_at:'2023-02-14T05:00:00Z',filed_on:'2023-02-13',now:clock.now};
 assert.deepEqual(completedSplitEvidence(text,filed).map(r=>r.date),['2023-02-10']);
 for(const changed of [
  text.replace('filed an amendment','intends to file an amendment'),
  text.replace('filed an amendment','never filed an amendment'),
  text.replace('February 10, 2023 (','February 13, 2023 ('),
  text.replace('February 10, 2023 (','February 15, 2023 ('),
  text.replace('February 10, 2023 (','February 10, 2023 if approved ('),
  text.replace('February 10, 2023 (','February 30, 2023 ('),
 ])assert.deepEqual(completedSplitEvidence(changed,filed),[],changed);
 assert.deepEqual(completedSplitEvidence(text,{...filed,filed_on:undefined}),[]);
});

test('watchlist backfill archives the original view and queues APRE before older history',async t=>{
 const db=new DatabaseSync(':memory:');
 t.after(()=>db.close());
 db.exec('CREATE TABLE rs_state(key TEXT PRIMARY KEY,value TEXT,updated_at TEXT); CREATE TABLE rs_history(id TEXT PRIMARY KEY,cik TEXT,effective_date TEXT)');
 db.prepare('INSERT INTO rs_history VALUES(?,?,?)').run('keep','1435064','2024-10-03');
 db.prepare('INSERT INTO rs_history VALUES(?,?,?)').run('other','123','2024-10-03');
 const jobs=[],receipts=[];
 const env={DB:localAdapter(db),EVIDENCE:{put:async()=>{throw new Error('archive unavailable');}}};
 const helpers={hash:sha,enqueue:async(...args)=>jobs.push(args),dateOnlyAvailable};
 await assert.rejects(queueWatchlistHistoryBackfill(env,helpers),/archive unavailable/);
 assert.equal(jobs.length,0);
 env.EVIDENCE.put=async(key,bytes)=>receipts.push(JSON.parse(new TextDecoder().decode(bytes)));
 await queueWatchlistHistoryBackfill(env,helpers);
 await queueWatchlistHistoryBackfill(env,helpers);
 assert.equal(receipts.length,1);
 assert.equal(receipts[0].watchlist_ciks.length,7);
 assert.deepEqual(receipts[0].original_history_rows.map(r=>r.id),['keep']);
 assert.equal(db.prepare('SELECT COUNT(*) AS count FROM rs_history').get().count,2);
 assert.deepEqual(jobs.map(([kind,payload])=>[kind,payload.cik,payload.expected_effective_date]),[
  ['history_filing','1782303','2024-03-19'], ['history_filing','1781983','2023-02-10'],['history_filing','1104038','2020-06-18'],['history_filing','1435064','2019-06-13']
 ]);
 assert.equal(jobs[0][2], jobs[1][2]);
 assert.ok(jobs.slice(2).every(job=>jobs[1][2]>job[2]));
 assert.ok(jobs.every(([,payload,,id])=>id.includes(WATCHLIST_HISTORY_VERSION)&&/^[a-f0-9]{64}$/.test(payload.expected_sha256)));
});

test('retrospective history recognizes common stock charter language and a dated completed trading transition',()=>{
 const verified={published_at:'2022-03-15T04:00:00Z',filed_on:'2022-03-14',now:clock.now};
 const charter='The Company filed a Certificate of Amendment to the Company’s Amended and Restated Articles of Incorporation, as amended, with the Nevada Secretary of State to effect a 50-to-1 reverse stock split of the Company’s issued and outstanding common stock and treasury stock, effective on June 18, 2020 (the “Reverse Stock Split”).';
 assert.deepEqual(completedSplitEvidence(charter,verified).map(r=>r.date),['2020-06-18']);
 const trading='On June 13, 2019, the Reverse Stock Split became effective and that trading in its common stock on the NASDAQ Capital Markets Exchange on a split-adjusted basis began on the morning of June 13, 2019.';
 assert.deepEqual(completedSplitEvidence(trading,verified).map(r=>r.date),['2019-06-13']);
 assert.deepEqual(completedSplitEvidence(trading.replace('became effective','was approved'),verified),[]);
});

test('completed pre-IPO split history recognizes the written decimal ratio in the filed 10-Q', () => {
 const text = 'On March 19, 2024, the Company effected a one-for-19.5 reverse stock split of its issued and outstanding shares of common stock.';
 const clocks = {published_at:'2024-05-14T04:00:00Z',filed_on:'2024-05-13',now:clock.now};
 assert.deepEqual(completedSplitEvidence(text,clocks).map(row=>row.date), ['2024-03-19']);
 assert.deepEqual(completedSplitEvidence(text.replace('effected','planned to effect'),clocks), []);
 assert.deepEqual(completedSplitEvidence(text.replace('effected','never effected'),clocks), []);
});

test('the history upgrade requeues only the new checksum-pinned BOLD filing', async t => {
 const db = new DatabaseSync(':memory:');
 t.after(() => db.close());
 db.exec('CREATE TABLE rs_state(key TEXT PRIMARY KEY,value TEXT,updated_at TEXT); CREATE TABLE rs_history(id TEXT PRIMARY KEY,cik TEXT,effective_date TEXT)');
 db.prepare('INSERT INTO rs_state VALUES(?,?,?)').run('repair:watchlist_completed_history.2026-12-04.v1','{}',clock.published_at);
 const jobs = [];
 const env = {DB:localAdapter(db),EVIDENCE:{put:async () => {}}};
 const options = {hash:sha,enqueue:async (...args) => jobs.push(args),dateOnlyAvailable};
 await queueWatchlistHistoryBackfill(env,options);
 await queueWatchlistHistoryBackfill(env,options);
 assert.equal(jobs.length,1);
 assert.equal(jobs[0][1].accession,'0000950170-24-058188');
 assert.equal(jobs[0][1].reviewed_ratio,19.5);
 assert.equal(jobs[0][1].expected_sha256,'7f6cc16742e6b968c02e17f47de6bf8b081f2b5480da3cbbbf94e9dd03610d69');
});
