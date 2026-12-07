import test from 'node:test';
import assert from 'node:assert/strict';
import {DatabaseSync} from 'node:sqlite';
import {readFileSync,readdirSync} from 'node:fs';
import {localAdapter} from './reverse-split-live/checkpoint.mjs';
import {REVIEW_PLAN,initializeReview,gradeReview} from './reverse-split-live/review-service.mjs';
import {monitorReport,monitor} from './reverse-split-live/review-monitor.mjs';
import {readinessSnapshot} from './reverse-split-live/readiness.mjs';
import {consume,dispatch,enqueue,poll,reconcile} from './reverse-split-live/worker.mjs';
import {WATCHLIST} from './reverse-split-live/split-history.mjs';
import {ISSUER_NEWSROOMS} from './reverse-split-live/issuer-newsrooms.mjs';
import {remoteEnvironment} from './reverse-split-live/collector.mjs';
const at='2026-11-06T12:00:00Z',registration={plan:REVIEW_PLAN,registered_at:at,registered_before_start:true},history=REVIEW_PLAN.observation_days.slice(0,5).map(day=>({id:'rs_live_path_'+day+'.v3',day,status:'passed_market_data_checks'}));
function setup(t){const db=new DatabaseSync(':memory:');for(const name of readdirSync(new URL('./reverse-split-live/migrations/',import.meta.url)).filter(n=>n.endsWith('.sql')).sort())db.exec(readFileSync(new URL('./reverse-split-live/migrations/'+name,import.meta.url),'utf8'));t.after(()=>db.close());const objects=new Map(),pending=[];return {db,objects,env:{DB:localAdapter(db),MAX_DISPATCH:1,pending,JOBS:{send:async p=>pending.push(p)},EVIDENCE:{put:async(k,v)=>objects.set(k,new TextDecoder().decode(v))}}};}
test('review criteria are archived before use and cannot change under their version',async t=>{const {env,db,objects}=setup(t),record=await initializeReview(env,at);assert.equal(record.registered_before_start,true);assert.equal(objects.size,1);assert.deepEqual(await initializeReview(env,'2026-11-06T13:00:00Z'),record);db.prepare("UPDATE rs_state SET value=? WHERE key='shadow_review_plan'").run(JSON.stringify({...record,plan:{...REVIEW_PLAN,minimum_consecutive_complete_sessions:1}}));await assert.rejects(initializeReview(env,at),/prospective version/);});
test('five good quiet sessions pass operations but cannot validate trading',()=>{const r=gradeReview({registration,history,now:'2026-11-13T21:30:00Z'});assert.equal(r.operational_status,'passed_observation_checks');assert.equal(r.trading_evidence_status,'no_forward_fills_to_validate');assert.equal(r.live_trading_approved,false);assert.equal(r.aws_decision,'deferred_for_user_review');});
test('older validation versions cannot satisfy the tighter observation-week targets',()=>{const r=gradeReview({registration,history:history.map(row=>({...row,id:row.id.replace('.v3','.v2')})),now:'2026-11-13T21:30:00Z'});assert.equal(r.consecutive_passing_sessions,0);assert.notEqual(r.operational_status,'passed_observation_checks');});
test('a failed or missing session breaks the consecutive-session requirement',()=>{for(const rows of [history.filter(r=>r.day!=='2026-11-10'),history.map(r=>r.day==='2026-11-10'?{...r,status:'insufficient_data'}:r)])assert.equal(gradeReview({registration,history:rows,now:'2026-11-13T21:30:00Z'}).consecutive_passing_sessions,2);});
test('source gaps, failed work and late criterion registration prevent an operating pass',()=>{for(const patch of [{sourceGaps:1},{failedJobs:1},{registration:{...registration,registered_before_start:false}}])assert.notEqual(gradeReview({registration,history,now:'2026-11-13T21:30:00Z',...patch}).operational_status,'passed_observation_checks');});
test('capacity cohorts never become executable proof and duplicate entries have a distinct event count',()=>{const tracks=[10,25,50,100].map(n=>({event_id:'same',lane:'capacity',policy_id:String(n),enrolled_at:'2026-11-06T15:00:00Z',entry_shares:10,remaining_shares:10,pnl:{estimated_net_pnl:10000,complete_net_pnl:null}})),r=gradeReview({registration,history,tracks,now:'2026-11-13T21:30:00Z'});assert.equal(r.conditional_entries,4);assert.equal(r.distinct_entered_events,1);assert.equal(r.executable_entries,0);assert.equal(r.incomplete_cost_positions,4);assert.equal(r.trading_evidence_status,'conditional_capacity_only');});
test('independent monitor detects stale heartbeats and failed sources without quotes or broker access',()=>{const now='2026-11-06T15:00:00Z',fresh={runtime:{heartbeat_at:now,status:'running'},snapshot:{readiness:{generated_at:now,sources:[{fresh:true,status:'healthy'}],jobs:[],unresolved_source_gaps:[]}},now};assert.equal(monitorReport(fresh).status,'tracking');const bad=monitorReport({...fresh,runtime:{heartbeat_at:'2026-11-06T14:50:00Z'},snapshot:{readiness:{generated_at:'2026-11-06T14:00:00Z',sources:[{fresh:false,status:'degraded'}]}}});assert.equal(bad.status,'needs_attention');assert.ok(bad.problems.includes('collector_heartbeat_missing_or_older_than_three_minutes'));assert.ok(bad.problems.includes('public_source_degraded_or_stale'));assert.equal(bad.broker_connections,0);});
test('readiness labels missing runtime and financial preparation without manufacturing coverage',t=>{const {db}=setup(t),r=readinessSnapshot(db,at);assert.equal(r.status,'collector_stale');assert.equal(r.prepared,null);assert.equal(r.entry_expiry_seconds,900);assert.equal(r.entry_expiry_is_wait,false);assert.equal(r.latency.source_to_receipt_p95_seconds,null);});
test('live filter latency excludes historical rescoring and uses the first resolved decision',t=>{const {db}=setup(t),now='2026-11-06T14:31:00Z';db.prepare('INSERT INTO rs_state VALUES(?,?,?)').run('shadow_review_summary',JSON.stringify({plan:REVIEW_PLAN}),now);const values=[{id:'old',first_seen_at:'2026-11-01T14:30:00Z',status:'scheduled',latency_seconds:538039},{id:'forward',first_seen_at:'2026-11-06T14:30:00Z',status:'scheduled',publication_clock:'timestamp',source_delay_seconds:10,latency_seconds:60}];for(const v of values)db.prepare('INSERT INTO rs_events(id,first_seen_at,payload) VALUES(?,?,?)').run(v.id,v.first_seen_at,JSON.stringify(v));for(const [id,time] of [['first','2026-11-06T14:30:03Z'],['later',now]])db.prepare('INSERT INTO rs_decisions(id,event_id,recorded_at,policy,payload) VALUES(?,?,?,?,?)').run(id,'forward',time,'fixture',JSON.stringify({financials:{score:75,signal_count:3},metadata_error:null}));const r=readinessSnapshot(db,now);assert.equal(r.latency.observations,1);assert.equal(r.latency.receipt_to_filters_p95_seconds,3);assert.equal(r.latency.source_to_receipt_p95_seconds,10);});
test('source cooldown defers a queued filing without consuming a hard-failure attempt',async t=>{const {env,db}=setup(t);await env.DB.prepare('INSERT INTO rs_state VALUES(?,?,?)').bind('sec_cooldown',String(Date.now()+300000),at).run();await enqueue(env,'filing',{url:'https://www.sec.gov/Archives/edgar/data/123/test.txt',accession:'0000000123-26-000001',cik:'123'},10,'deferred');await dispatch(env);await consume({messages:[{body:env.pending.shift(),ack(){}}]},env);const row=db.prepare("SELECT * FROM rs_jobs WHERE id='deferred'").get();assert.equal(row.state,'pending');assert.equal(row.attempts,0);assert.match(row.error,/backoff/);});
test('the new document reader reopens old size failures once and preserves original receipt clocks',async t=>{const {env,db}=setup(t),payload={cik:'123',first_seen_at:'2026-10-30T12:00:00Z'};await enqueue(env,'filing',payload,10,'large');db.prepare("UPDATE rs_jobs SET state='failed',attempts=6,error='Source exceeds document size limit' WHERE id='large'").run();await dispatch(env);const row=db.prepare("SELECT * FROM rs_jobs WHERE id='large'").get();assert.equal(row.state,'queued');assert.equal(row.attempts,0);assert.deepEqual(JSON.parse(row.payload),payload);db.prepare("UPDATE rs_jobs SET state='failed',attempts=6 WHERE id='large'").run();env.pending.length=0;await dispatch(env);assert.equal(db.prepare("SELECT state FROM rs_jobs WHERE id='large'").get().state,'failed');});
test('urgent evidence reads bypass queued background pacing while retaining abort limits',async()=>{const paths=[],env=remoteEnvironment({token:'fixture',account:'fixture',database:'fixture',bucket:'fixture',evidenceInterval:5000,fetcher:async(url,options)=>{assert.equal('urgent' in options,false);paths.push(url);return Response.json({ok:true});}});await env.EVIDENCE.get('first');const blocked=env.EVIDENCE.get('background',{signal:AbortSignal.timeout(200)});const caught=assert.rejects(blocked,/abort/i);const started=Date.now();assert.deepEqual(await (await env.EVIDENCE.get('urgent',{urgent:true,signal:AbortSignal.timeout(100)})).json(),{ok:true});assert.ok(Date.now()-started<100);await caught;assert.equal(paths.length,2);});
test('a publisher feed without overlap records a gap even when its retained list is short',async t=>{const {env,db}=setup(t),source={id:'prnewswire',kind:'news',url:'https://www.prnewswire.com/rss/news-releases-list.rss'},watermark=new Date(Date.now()-4*3600000).toISOString(),published=new Date(Date.now()-60000).toISOString();db.prepare('INSERT INTO rs_sources(id,kind,url,watermark,last_success) VALUES(?,?,?,?,?)').run(source.id,source.kind,source.url,watermark,watermark);t.mock.method(globalThis,'fetch',async()=>new Response('<rss><channel><item><title>Ordinary corporate news</title><link>https://www.prnewswire.com/news-releases/example.html</link><pubDate>'+published+'</pubDate></item></channel></rss>'));await poll(env,source);assert.equal(db.prepare('SELECT count(*) AS n FROM rs_source_gaps WHERE resolved_at IS NULL').get().n,1);assert.equal(db.prepare('SELECT status FROM rs_sources').get().status,'catching_up');});
test('SEC daily indexes can resolve SEC gaps but never erase publisher-feed gaps',async t=>{const {env,db}=setup(t);for(let ago=1;ago<=7;ago++){const day=new Date(Date.now()-ago*86400000).toISOString().slice(0,10);db.prepare('INSERT INTO rs_state VALUES(?,?,?)').run('reconcile:'+day,'complete',at);}const start=new Date(Date.now()-2*86400000).toISOString(),end=new Date(Date.now()-86400000).toISOString();for(const id of ['prnewswire','sec-8-K'])db.prepare('INSERT INTO rs_source_gaps(id,source_id,start_at,end_at,created_at) VALUES(?,?,?,?,?)').run(id,id,start,end,at);await reconcile(env);assert.equal(db.prepare("SELECT resolved_at FROM rs_source_gaps WHERE id='prnewswire'").get().resolved_at,null);assert.ok(db.prepare("SELECT resolved_at FROM rs_source_gaps WHERE id='sec-8-K'").get().resolved_at);});
test('independent checks preserve unchanged faults without repeated failure notifications',async t=>{const {env,objects}=setup(t);env.EVIDENCE.get=async key=>objects.has(key)?{json:async()=>JSON.parse(objects.get(key))}:null;const first=await monitor(env),second=await monitor(env);assert.equal(first.status,'needs_attention');assert.equal(first.changed,true);assert.equal(second.status,'needs_attention');assert.equal(second.changed,false);const now=new Date().toISOString();objects.set('collector-dashboard/runtime.json',JSON.stringify({heartbeat_at:now,status:'running'}));objects.set('collector-dashboard/shadow.json',JSON.stringify({readiness:{generated_at:now,sources:[],jobs:[],unresolved_source_gaps:[]}}));const recovered=await monitor(env);assert.equal(recovered.status,'tracking');assert.equal(recovered.changed,true);});

test('a spent collector deadline does not extend publisher backoff', async t => {
  const {env, db} = setup(t);
  const source = {id: 'businesswire', kind: 'news', url: 'https://feed.businesswire.com/rss/home/'};
  db.prepare("INSERT INTO rs_sources(id,kind,url,status,failures) VALUES(?,?,?,'degraded',2)")
    .run(source.id, source.kind, source.url);
  const fetch = t.mock.method(globalThis, 'fetch', () => { throw new Error('unexpected source request'); });
  await poll({...env, deadline: Date.now() - 1}, source);
  const saved = db.prepare('SELECT failures,next_attempt FROM rs_sources WHERE id=?').get(source.id);
  assert.deepEqual({...saved}, {failures: 2, next_attempt: 0});
  assert.equal(fetch.mock.callCount(), 0);
});

for (const phase of ['request', 'body']) {
  test('a collector deadline during the feed ' + phase + ' preserves the last successful scan', async t => {
    const {env, db} = setup(t);
    const source = {id: 'businesswire', kind: 'news', url: 'https://feed.businesswire.com/rss/home/'};
    db.prepare("INSERT INTO rs_sources(id,kind,url,status,last_attempt,last_success,watermark) VALUES(?,?,?,'healthy',?,?,?)")
      .run(source.id, source.kind, source.url, at, at, at);
    const row = () => db.prepare('SELECT * FROM rs_sources WHERE id=?').get(source.id);
    const before = row();
    const fetch = t.mock.method(globalThis, 'fetch', async (_url, {signal}) => {
      const untilAbort = new Promise((_, reject) => {
        const keepAlive = setTimeout(() => reject(new Error('Expected collector timeout')), 2000);
        signal.addEventListener('abort', () => {
          clearTimeout(keepAlive);
          reject(phase === 'body' ? new DOMException('Response body aborted', 'AbortError') : signal.reason);
        }, {once: true});
      });
      if (phase === 'request') return untilAbort;
      return new Response(new ReadableStream({pull: () => untilAbort}));
    });

    await poll({...env, deadline: Date.now() + 50}, source);

    assert.equal(fetch.mock.callCount(), 1);
    assert.deepEqual(row(), before);
    assert.equal(db.prepare('SELECT count(*) AS n FROM rs_source_gaps').get().n, 0);
  });
}

test('priority feeds retry transient timeouts within five minutes and honor an HTTP denial', async t => {
  const {env, db} = setup(t);
  const source = {id: 'businesswire', kind: 'news', url: 'https://feed.businesswire.com/rss/home/'};
  const now = Date.now();
  db.prepare("INSERT INTO rs_sources(id,kind,url,status,error,failures,last_attempt,next_attempt) VALUES(?,?,?,'degraded',?,?,?,?)")
    .run(source.id, source.kind, source.url, 'The operation was aborted due to timeout', 15,
      new Date(now - 6 * 60000).toISOString(), now + 50 * 60000);
  let attempts = 0;
  const fetch = t.mock.method(globalThis, 'fetch', async () => {
    if (++attempts === 1) throw new DOMException('The operation was aborted due to timeout', 'TimeoutError');
    return new Response('', {status: 403});
  });

  await poll(env, source);
  const row = () => db.prepare('SELECT failures,next_attempt,error FROM rs_sources WHERE id=?').get(source.id);
  assert.equal(row().failures, 16);
  assert.ok(row().next_attempt >= now + 299000 && row().next_attempt <= Date.now() + 300000);
  db.prepare('UPDATE rs_sources SET next_attempt=0 WHERE id=?').run(source.id);
  await poll(env, source);
  assert.equal(row().error, 'Source returned HTTP 403');
  assert.ok(row().next_attempt > now + 300000);
  await poll(env, source);
  assert.equal(fetch.mock.callCount(), 2);
});

test('history and newsroom use the same SEC registrants for YMAT and MDXH', () => {
  for (const [ticker, cik] of [['YMAT', '1875016'], ['MDXH', '1872529']]) {
    assert.equal(WATCHLIST.find(row => row.ticker === ticker).cik, cik);
    assert.equal(ISSUER_NEWSROOMS.find(row => row.ticker === ticker).cik, cik);
  }
});
