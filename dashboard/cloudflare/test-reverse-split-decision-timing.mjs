import test from 'node:test';
import assert from 'node:assert/strict';
import {DatabaseSync} from 'node:sqlite';
import {readFileSync,readdirSync} from 'node:fs';
import {decisionTiming, observedEntryDeadline, openingResearch, nextSessionResearch} from './reverse-split-live/decision-timing.mjs';
import {POLICY} from './reverse-split-live/core.mjs';
import {operationalEvidence} from './reverse-split-live/operational-evidence.mjs';
function setup(t){const db=new DatabaseSync(':memory:');for(const n of readdirSync(new URL('./reverse-split-live/migrations/',import.meta.url)).filter(n=>n.endsWith('.sql')).sort())db.exec(readFileSync(new URL('./reverse-split-live/migrations/'+n,import.meta.url),'utf8'));t.after(()=>db.close());return db;}
test('later rescoring cannot replace initial decision latency on the operations dashboard',t=>{
 const db=setup(t),event={id:'forward',first_seen_at:'2026-11-09T14:30:58.067Z',analyzed_at:'2026-11-09T14:34:36.950Z',latency_seconds:218.883,financials:{score:27.8,signal_count:4}};
 db.prepare('INSERT INTO rs_events(id,first_seen_at,payload) VALUES(?,?,?)').run(event.id,event.first_seen_at,JSON.stringify(event));const put=db.prepare('INSERT INTO rs_decisions(id,event_id,recorded_at,policy,payload) VALUES(?,?,?,?,?)');
 put.run('first',event.id,'2026-11-09T14:31:03.922Z','frozen',JSON.stringify({...event,latency_seconds:5.855}));put.run('rescore',event.id,event.analyzed_at,'frozen',JSON.stringify(event));
 const row=operationalEvidence(db,'2026-11-09T19:00:00Z').candidates[0];assert.equal(row.receipt_to_filters_seconds,5.855);assert.equal(row.first_scored_decision_id,'first');assert.equal(row.analyzed_at,event.analyzed_at);assert.equal(db.prepare('SELECT count(*) AS n FROM rs_decisions').get().n,2);
});
test('an incomplete score and a future saved decision never manufacture filters-ready latency',t=>{
 const db=setup(t),event={id:'waiting',first_seen_at:'2026-11-09T12:00:00Z'},put=db.prepare('INSERT INTO rs_decisions(id,event_id,recorded_at,policy,payload) VALUES(?,?,?,?,?)');
 put.run('partial',event.id,'2026-11-09T12:00:02Z','frozen',JSON.stringify({financials:{score:null,signal_count:2}}));put.run('future',event.id,'2026-11-09T13:00:00Z','frozen',JSON.stringify({financials:{score:70,signal_count:3}}));
 const timing=decisionTiming(db,event,'2026-11-09T12:15:00Z');assert.equal(timing.receipt_to_analysis_seconds,2);assert.equal(timing.first_scored_at,null);assert.equal(timing.receipt_to_filters_seconds,null);
});

test('OPNW conflict at the open stays blocked after an overnight passing rescore',t=>{
 const db=setup(t), source={sha256:'a'.repeat(64),representation:'complete_submission'};
 const checked=Object.fromEntries(['announcement','repeat','fundamentals','timing'].map(key=>[key,{state:'pass'}]));
 const opnw={id:'sec:0001214659-26-015043',cik:'1104038',ticker:'OPNW',ratio:10,effective_date:'2026-12-07',
  trading_date:'2026-12-07',status:'scheduled',publication_clock:'timestamp',published_at:'2026-12-03T13:00:00Z',
  first_seen_at:'2026-12-03T13:01:31.670Z',sources:[source],financials:{score:60.5,signal_count:5},
  result:'passes_screen',checks:checked};
 const conflict={...opnw,financials:{score:null,signal_count:5,status:'financial_source_conflict'},result:'needs_review',
  checks:{...checked,fundamentals:{state:'unknown',reason:'financial_source_conflict'}}};
 const insert=db.prepare('INSERT INTO rs_decisions(id,event_id,recorded_at,policy,payload) VALUES(?,?,?,?,?)');
 insert.run('conflict',opnw.id,'2026-12-03T13:01:58.385Z',POLICY.id,JSON.stringify(conflict));
 insert.run('late-pass',opnw.id,'2026-12-04T05:12:11.573Z',POLICY.id,JSON.stringify(opnw));
 assert.equal(observedEntryDeadline(opnw),'2026-12-03T13:15:00.000Z');
 assert.equal(openingResearch(db,conflict,'2026-12-03T14:30:00Z'),null);
 assert.equal(openingResearch(db,opnw,'2026-12-04T05:12:12Z'),null);

 for(const day of ['2026-12-03','2026-12-04']){
  const verified={...opnw,id:'verified-control:'+day,published_at:day+'T13:00:00Z',first_seen_at:day+'T13:01:31.670Z'};
  const beforeOpen=day+'T14:29:59Z',afterOpen=day+'T14:30:01Z';
  insert.run('verified:'+day,verified.id,beforeOpen,POLICY.id,JSON.stringify(verified));
  assert.deepEqual(openingResearch(db,verified,afterOpen),{
   decision_id:'verified:'+day,completed_at:beforeOpen,source_sha256s:[source.sha256],
  });
  assert.equal(openingResearch(db,{...verified,ratio:20},afterOpen),null);
  insert.run('withdrawn:'+day,verified.id,day+'T14:29:59.990Z',POLICY.id,JSON.stringify({...conflict,id:verified.id}));
  assert.equal(openingResearch(db,verified,afterOpen),null);
 }
});

test('next-session research accepts a passing intraday decision and rejects a later conflict',t=>{
 const db=setup(t),source={sha256:'a'.repeat(64),representation:'complete_submission'};
 const event={id:'overnight',cik:'1234',ticker:'TEST',ratio:10,effective_date:'2026-12-11',
  status:'scheduled',publication_clock:'timestamp',published_at:'2026-12-08T21:05:39Z',first_seen_at:'2026-12-08T21:06:52Z',
  sources:[source],financials:{score:67.2,signal_count:4},result:'passes_screen',
  checks:Object.fromEntries(['announcement','repeat','fundamentals','timing'].map(key=>[key,{state:'pass'}]))};
 const insert=db.prepare('INSERT INTO rs_decisions(id,event_id,recorded_at,policy,payload) VALUES(?,?,?,?,?)');
 insert.run('pass',event.id,'2026-12-09T19:45:00Z',POLICY.id,JSON.stringify(event));
 assert.equal(nextSessionResearch(db,event,'2026-12-09T14:30:00Z'),null);
 assert.equal(nextSessionResearch(db,event,'2026-12-09T19:50:00Z')?.session_day,'2026-12-09');
 assert.equal(nextSessionResearch(db,{...event,effective_date:'2026-12-09'},'2026-12-09T19:50:00Z'),null);
 insert.run('conflict',event.id,'2026-12-09T20:00:00Z',POLICY.id,JSON.stringify({...event,result:'needs_review'}));
 assert.equal(nextSessionResearch(db,event,'2026-12-09T20:01:00Z'),null);
});

test('the operations report flags a late priority filing before it has a candidate row',t=>{
 const db=setup(t);
 db.prepare("INSERT INTO rs_jobs(id,kind,payload,priority,state,created_at,updated_at) VALUES('filing:late','filing',?,14,'pending',?,?)")
  .run(JSON.stringify({published_at:'2026-12-14T11:59:58Z'}),'2026-12-14T12:01:27Z','2026-12-14T12:01:27Z');
 const analysis=at=>operationalEvidence(db,at).dependencies.find(item=>item.id==='document_analysis');
 assert.equal(analysis('2026-12-14T12:03:26Z').delayed_jobs,0);
 const late=analysis('2026-12-14T12:03:27Z');
 assert.equal(late.status,'blocked');
 assert.equal(late.delayed_jobs,1);
 db.prepare("UPDATE rs_jobs SET state='complete' WHERE id='filing:late'").run();
 assert.equal(analysis('2026-12-14T12:03:28Z').delayed_jobs,0);
});
