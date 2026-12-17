import test from 'node:test';
import assert from 'node:assert/strict';
import {DatabaseSync} from 'node:sqlite';
import {readFileSync,readdirSync} from 'node:fs';
import {localAdapter} from './reverse-split-live/checkpoint.mjs';
import {coverWaitingScores} from './reverse-split-live/score-refresh.mjs';
import {recoverReaderFailures} from './reverse-split-live/source-recovery.mjs';
import {dispatch} from './reverse-split-live/worker.mjs';

const start=Date.parse('2026-12-16T12:00:00Z');
const stamp=offset=>new Date(start+offset).toISOString();

function harness(t){
  const db=new DatabaseSync(':memory:');
  t.after(()=>db.close());
  const dir=new URL('./reverse-split-live/migrations/',import.meta.url);
  for(const name of readdirSync(dir).filter(n=>n.endsWith('.sql')).sort())
    db.exec(readFileSync(new URL(name,dir),'utf8'));
  const sent=[],env={controlDB:{},DB:localAdapter(db),MAX_DISPATCH:1,JOBS:{send:async body=>sent.push(body)}};
  const result={id:'event',analyzed_at:stamp(5),financials:{source_sha256:'a'.repeat(64)}};
  const row={kind:'rescore',id:'daily-rescore:completed',token:'owner',payload:'{"id":"event"}'};
  const add=(id,patch={})=>{
    const r={...row,token:null,state:'pending',attempts:0,error:null,priority:6,created_at:stamp(-2),updated_at:stamp(-1),...patch,id};
    db.prepare('INSERT INTO rs_jobs(id,kind,payload,priority,token,state,attempts,error,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)')
      .run(r.id,r.kind,r.payload,r.priority,r.token,r.state,r.attempts,r.error,r.created_at,r.updated_at);
  };
  add(row.id,{state:'complete',updated_at:stamp(10),token:row.token});
  const get=id=>db.prepare('SELECT * FROM rs_jobs WHERE id=?').get(id);
  return {db,env,sent,row,result,add,get};
}

function save(db,result){
  db.prepare(`INSERT INTO rs_events(id,first_seen_at,analyzed_at,result,payload) VALUES(?,?,?,'needs_review',?)`)
    .run(result.id,stamp(-20),result.analyzed_at,JSON.stringify(result));
}

test('only untouched identical waiting scores are covered by a saved analysis',async t=>{
  const {db,env,row,result,add,get}=harness(t);
  save(db,result);
  add('daily-rescore:a');
  add('financial-profile:b',{priority:14});
  add('history-rescore:a');
  add('daily-rescore:retry',{attempts:1});
  add('daily-rescore:active',{state:'running',token:'lease'});
  add('daily-rescore:failed',{state:'failed',attempts:6});
  add('daily-rescore:wait',{error:'deferred'});
  add('daily-rescore:different',{payload:'{"id":"other"}'});
  add('daily-rescore:new',{updated_at:stamp(1)});
  add('financial-profile:refresh',{payload:'{"id":"event","refresh":true}'});
  await coverWaitingScores(env,row,result,start,stamp(10));
  assert.equal(get(row.id).state,'complete');
  assert.match(get('financial-profile:b').error,/daily-rescore:completed/);
  assert.deepEqual(db.prepare("SELECT id FROM rs_jobs WHERE state='superseded' ORDER BY id").all().map(r=>r.id),
    ['daily-rescore:a','financial-profile:b']);
  assert.equal(get('daily-rescore:failed').state,'failed');
  assert.equal(get('daily-rescore:active').token,'lease');
});

test('no duplicate retirement on the remote database, stale evidence, missing result or lost lease',async t=>{
  const {db,env,row,result,add,get}=harness(t);
  add('daily-rescore:a');
  await coverWaitingScores(env,row,result,start,stamp(10));
  assert.equal(get('daily-rescore:a').state,'pending');
  save(db,result);
  for(const [e,r,s] of [[{...env,controlDB:env.DB},row,result],[env,{...row,token:'lost'},result],
      [env,row,{...result,analyzed_at:stamp(-2)}],[env,row,{...result,metadata_error:'timeout'}],
      [env,row,{...result,financials:null}],[env,row,{...result,financials:{source_sha256:'b'.repeat(64)}}]]){
    await coverWaitingScores(e,r,s,start,stamp(10));
    assert.equal(get('daily-rescore:a').state,'pending');
  }
});

test('reviewed repairs follow live disclosures and precede routine rechecks',async t=>{
  const {env,add,get,sent}=harness(t);
  const archived=[];
  env.EVIDENCE={put:async(key,data)=>archived.push(JSON.parse(new TextDecoder().decode(data)))};
  add('filing:reviewed',{kind:'filing',priority:10,attempts:6,error:'review',state:'failed'});
  add('filing:unrelated',{kind:'filing',priority:10,attempts:6,error:'other',state:'failed'});
  add('financial-profile:backlog',{priority:14});
  add('filing:live',{kind:'filing',payload:JSON.stringify({published_at:new Date().toISOString()}),priority:14});
  const repair=()=>recoverReaderFailures(env,{version:'test',hash:async()=>'proof',retryPriority:15,
    eligible:error=>error==='review'});
  await repair();await repair();
  assert.equal(archived.length,1);
  assert.equal(archived[0].original_job.priority,10);
  assert.equal(get('filing:unrelated').state,'failed');
  await dispatch(env);await dispatch(env);
  assert.deepEqual(sent.map(r=>r.id),['filing:live','filing:reviewed']);
});

test('active scheduled profile refreshes precede the historical rescore backlog and follow new filings',async t=>{
  t.mock.timers.enable({apis:['Date'],now:Date.parse('2026-12-16T15:35:00Z')});
  const {env,db,sent,add}=harness(t);
  for(const [id,published] of [['older','2026-12-01T21:10:15.000Z'],['active','2026-12-15T21:10:15.000Z']]){
    db.prepare('INSERT INTO rs_events(id,first_seen_at,published_at,payload) VALUES(?,?,?,?)')
      .run(id,published,published,JSON.stringify({id,status:'scheduled'}));
    add('financial-profile:'+id,{priority:14,payload:JSON.stringify({id}),
      created_at:id==='active'?stamp(10):stamp(-20)});
  }
  add('filing:new',{kind:'filing',priority:14,payload:JSON.stringify({published_at:new Date().toISOString()})});
  for(let i=0;i<3;i++)await dispatch(env);
  assert.deepEqual(sent.map(x=>x.id),['filing:new','financial-profile:active','financial-profile:older']);
});
