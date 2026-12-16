import test from 'node:test';
import assert from 'node:assert/strict';
import {DatabaseSync} from 'node:sqlite';
import {readFileSync,readdirSync} from 'node:fs';
import {classifyAnnouncement} from './reverse-split-live/core.mjs';
import {issuerSplitDisclosure,verifiedSecSplitTerms} from './reverse-split-live/split-review.mjs';
import {replayAnnouncement,sha} from './reverse-split-live/worker.mjs';
import {localAdapter} from './reverse-split-live/checkpoint.mjs';
import {installFinancialImport} from './reverse-split-live/financials-import.mjs';
import {financialAssessment} from './reverse-split-live/financial-assessment.mjs';
import * as engine from './reverse-split-live/execution-core.mjs';

const now='2026-12-16T15:35:00.000Z',published='2026-12-15T21:10:15.000Z';
const received='2026-12-15T21:11:01.000Z',accession='0000000010-26-000123';
const url='https://www.sec.gov/Archives/edgar/data/10/000000001026000123/'+accession+'.txt';
const body='The Board approved a 1-for-5 share consolidation of Class A ordinary shares and Class B ordinary shares. '+
  'The share consolidation is expected to take effect on December 18, 2026. '+
  'The Class A ordinary shares will begin trading on Nasdaq on a split-adjusted basis on December 18, 2026, under the existing trading symbol &ldquo;TEST.&rdquo; '+
  'The new CUSIP number for the Class A ordinary shares will be G4465R152. '+
  'At the opening of the market on December 18, 2026, Class A ordinary shares will begin trading on Nasdaq on a post-Share Consolidation basis under the current symbol “TEST.” '+
  'Every five Class A ordinary shares or Class B ordinary shares combine into one of the same class.';

async function candidate(text){
  const source={url,sha256:await sha(text),accession,complete:true,captured_at:'2026-12-15T21:23:17.000Z'};
  const terms=classifyAnnouncement(text,{published_at:published,form:'6-K'});
  const disclosure=issuerSplitDisclosure({terms,text,source,ticker:'TEST',cik:'10',publishedAt:published,
    receivedAt:received,publicationClock:'timestamp'});
  return {...terms,id:'sec:'+accession,cik:'10',ticker:'TEST',published_at:published,
    first_seen_at:received,publication_clock:'timestamp',issuer_disclosure:disclosure,
    sources:[{...source,form:'6-K',representation:'complete_submission'}],checks:{announcement:{state:'pass'}}};
}

test('quoted symbol ends the trading sentence without absorbing other share classes',async()=>{
  for(const end of ['&rdquo;', '”', '"', '&#8221;']){
    const event=await candidate(body.replace('TEST.”','TEST.'+end));
    const proof=verifiedSecSplitTerms(event,[],now);
    assert.equal(proof?.security_class,'class a ordinary shares');
    assert.equal(proof.new_cusip,'G4465R152');
    assert.equal(verifiedSecSplitTerms(event,[{ticker:'TEST',observed_at:now,title:'Split postponed'}],now),null);
  }
  for(const text of [body.replace('market on December 18, 2026, Class A','market on December 18, 2026, Class B'),
    body.replace('for the Class A','for the Class B'),body.replace('TEST.”','BAD.”'),
    body.replace('G4465R152','unknown')]){
    assert.equal(verifiedSecSplitTerms(await candidate(text),[],now),null);
  }
});

const conditional=body.replace('take effect on December 18, 2026.', 'take effect on December 18, 2026, '+
  'subject to the Company having notified The Nasdaq Stock Market LLC of the Share Consolidation in accordance with the Nasdaq Listing Rules and Nasdaq not having objected to it.');

test('Nasdaq non-objection remains an open condition even with unambiguous terms',async()=>{
  const event=await candidate(conditional);
  assert.ok(event.implementation_conditions.length);
  assert.equal(event.issuer_disclosure.open_conditions,true);
  assert.equal(verifiedSecSplitTerms(event,[],now),null);
});

async function archivedClassReview(t,document){
  t.mock.timers.enable({apis:['Date'],now:Date.parse(now)});
  const db=new DatabaseSync(':memory:');
  t.after(()=>db.close());
  const root=new URL('./reverse-split-live/migrations/',import.meta.url);
  for(const n of readdirSync(root).filter(n=>n.endsWith('.sql')).sort())db.exec(readFileSync(new URL(n,root),'utf8'));
  const event=await candidate(document);
  delete event.issuer_disclosure.share_conversion_dates;
  Object.assign(event.issuer_disclosure,{listed_security_class:null,new_cusip:null,contradictory_mechanics:false});
  const original=JSON.stringify(event);
  db.prepare('INSERT INTO rs_events(id,cik,ticker,published_at,first_seen_at,effective_date,payload) VALUES(?,?,?,?,?,?,?)')
    .run(event.id,event.cik,event.ticker,published,received,event.effective_date,original);
  db.prepare('INSERT INTO rs_decisions VALUES(?,?,?,?,?)').run('old',event.id,received,'old',original);
  db.prepare("INSERT INTO rs_issuers(cik,ticker,submissions_key,refreshed_at) VALUES('10','TEST','sub',?)").run(now);
  const store=new Map([['sub',Buffer.from('{"tickers":["TEST"]}')],['documents/'+await sha(document),Buffer.from(document)]]);
  const env={DB:localAdapter(db),scoreFinancialProfile:()=>({score:null,status:'stale_or_missing_period'}),
    EVIDENCE:{get:async k=>({arrayBuffer:async()=>store.get(k),json:async()=>JSON.parse(store.get(k))}),put:async(k,v)=>store.set(k,v)}};
  return {db,env,event,original};
}

test('replay can record a conversion conflict without resolving the listed class',async t=>{
  const document=body.replaceAll('TEST.','UNMAPPED.')+
    ' At 12:01 a.m. Eastern Time on December 29, 2026 (the “Effective Time”) each set of five shares shall be combined into one share.';
  const {db,env,event,original}=await archivedClassReview(t,document);
  assert.equal((await replayAnnouncement(env,event.id)).changed,true);
  const saved=JSON.parse(db.prepare('SELECT payload FROM rs_events').get().payload);
  assert.deepEqual(saved.issuer_disclosure,{...JSON.parse(original).issuer_disclosure,
    share_conversion_dates:['2026-12-29'],contradictory_mechanics:true});
  assert.equal(saved.legal_effective_date,'2026-12-18');
  assert.equal(saved.published_at,published);
  assert.equal(saved.first_seen_at,received);
  assert.equal(saved.ticker,'TEST');
  assert.equal(verifiedSecSplitTerms(saved,[],now),null);
  assert.equal((await replayAnnouncement(env,event.id)).changed,false);
});

test('replay repairs an explicit null using only the archived submission and preserves earlier clocks',async t=>{
  const {db,env,event,original}=await archivedClassReview(t,body);
  const result=await replayAnnouncement(env,event.id);
  assert.equal(result.changed,true);
  const saved=JSON.parse(db.prepare('SELECT payload FROM rs_events').get().payload);
  assert.equal(saved.published_at,published);
  assert.equal(saved.first_seen_at,received);
  assert.equal(saved.issuer_disclosure.listed_security_class,'class a ordinary shares');
  assert.equal(db.prepare("SELECT payload FROM rs_decisions WHERE id='old'").get().payload,original);
  assert.equal((await replayAnnouncement(env,event.id)).changed,false);
});

test('evicting a stale exhibit ledger cannot disguise the 200-day refusal as a refresh',async()=>{
  const env={};
  installFinancialImport(env);
  env.financialScoreCache.set('10',{score:{source_profile_version:'a'.repeat(64),status:'stale_or_missing_period',
    score:null,period:'2026-03-31',issuer_financials:{status:'stale_or_missing_period',period:'2026-03-31',score:null}}});
  const financials=await env.cacheFinancialFallback('10',{period:'2026-03-31',score:95},now,now);
  assert.equal(financials.status,'stale_or_missing_period');
  assert.equal(financials.score,null);
  assert.match(financialAssessment({financials}).reason,/2026-03-31.*stale/i);
});

test('one dated rate lookup per ticker preserves late reports, weekends, and same-day cutoffs',t=>{
  const rows=Array.from({length:220},(_,i)=>({kind:'indicative',status:'quoted',id:String(i),conid:1,apr:i/100,
    as_of:new Date(Date.parse('2026-12-11T12:00:00Z')+i*60000).toISOString(),observed_at:published}));
  rows.push({...rows.at(-1),id:'future',as_of:'2026-12-11T20:00:00Z',observed_at:'2026-12-16T17:00:00Z'});
  const parse=Date.parse;
  let calls=0;
  t.mock.method(Date,'parse',value=>{calls++;return parse(value);});
  const rates=engine.indexBorrowRates(rows,now);
  for(let i=0;i<16;i++){
    const track={entry_at:'2026-11-20T14:35:00Z',daily_marks:[{day:'2026-12-11',price:4,borrow_shares:10,end_shares:10}]};
    engine.accrueBorrow(track,rows,now,rates);
    for(const day of ['2026-12-11','2026-12-12','2026-12-13']){
      const item=track.borrow_ledger.find(x=>x.day===day);
      assert.equal(item.rate_id,'219');
      assert.equal(item.carried_non_session_rate,day!=='2026-12-11');
    }
    assert.equal(track.borrow_ledger.find(x=>x.day==='2026-12-14').rate_id,null);
  }
  assert.ok(calls<5000,'Clock reads per tick: '+calls);
});

test('an explicit share conversion date must agree with the filed split date',async()=>{
  const certificate=day=>' Section 4.1 At 12:01 a.m. Eastern Time on December '+day+
    ', 2026 (the &ldquo;Effective Time&rdquo;) each set of five (5) shares of Class A and Class B ordinary shares '+
    'outstanding immediately before the Effective Time shall be combined into one (1) ordinary share. '+
    'The effective time of the amendment herein certified shall be 09:01 a.m. Eastern Time on December 17, 2026.';
  const matching=await candidate(body+certificate(18));
  assert.ok(verifiedSecSplitTerms(matching,[],now));
  const conflict=await candidate(body+certificate(29).replace('Effective Time','<b>Effective Time</b>'));
  assert.equal(verifiedSecSplitTerms(conflict,[],now),null);
  assert.deepEqual(conflict.issuer_disclosure.share_conversion_dates,['2026-12-29']);
  assert.equal(conflict.issuer_disclosure.contradictory_mechanics,true);
  assert.equal(conflict.issuer_disclosure.legal_effective_date,'2026-12-18');
  assert.equal(conflict.issuer_disclosure.trading_date,'2026-12-18');
  const mixed=await candidate(body+certificate(18)+certificate(29));
  assert.equal(verifiedSecSplitTerms(mixed,[],now),null);
});
