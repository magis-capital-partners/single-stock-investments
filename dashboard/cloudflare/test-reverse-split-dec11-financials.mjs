import test from 'node:test';
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {DatabaseSync} from 'node:sqlite';
import {readFileSync, readdirSync} from 'node:fs';
import {gunzipSync} from 'node:zlib';
import {localAdapter} from './reverse-split-live/checkpoint.mjs';
import {buildFinancialProfile,validateReviewedFacts} from './reverse-split-live/financials-core.mjs';
import {applyFinancialNeed, harvestIssuer, nextFinancialJob} from './reverse-split-live/financials-harvest.mjs';
import {installFinancialImport} from './reverse-split-live/financials-import.mjs';
import {extractFiling} from './reverse-split-live/financials-io.mjs';
import {availableFilingFact,monetaryFacts,plain,scoreFundamentals} from './reverse-split-live/core.mjs';
import {financialInputCoverage} from './reverse-split-live/financial-inputs.mjs';
import {changesFinancialStatements,exactFilingClock} from './reverse-split-live/financial-context.mjs';
import {consume, filingText, handoffFiling, dispatch, recordVerifiedHistory, replayAnnouncement} from './reverse-split-live/worker.mjs';

const root=new URL('./reverse-split-live/fixtures/dec11/',import.meta.url);
const filings=JSON.parse(readFileSync(new URL('financials.json',root)));
const digest=bytes=>createHash('sha256').update(bytes).digest('hex');
const priorFacts={
  sha256:'561df1139d9c0d8c621a9e16696d617ab3d75cb8ae6ac4bcde1f4bc92b517fdc',
  captured_at:'2026-12-11T14:16:25.772Z',url:'https://data.sec.gov/api/xbrl/companyfacts/CIK0000015847.json',
};
function researchStore(t) {
  const db=new DatabaseSync(':memory:'), objects=new Map();
  const migrations=new URL('./reverse-split-live/migrations/',import.meta.url);
  for(const name of readdirSync(migrations).filter(n=>n.endsWith('.sql')).sort())db.exec(readFileSync(new URL(name,migrations),'utf8'));
  t.after(()=>db.close());
  const env={DB:localAdapter(db),EVIDENCE:{
    get:async key=>objects.has(key)?new Response(objects.get(key)):null,
    put:async (key,bytes)=>objects.set(key,Buffer.from(bytes))
  }};
  installFinancialImport(env);
  return {db,env,objects};
}
for (const source of filings) {
  test(`archived ${source.ticker} disclosure reaches the financial queue, ledger and cache on December 11`, async t=>{
    const {db,env,objects}=researchStore(t);
    const asOf=source.ticker==='BUKS'?'2026-12-11T14:16:30.000Z':'2026-12-11T13:59:25.532Z';
    t.mock.timers.enable({apis:['Date'],now:new Date(asOf)});
    t.mock.method(globalThis,'fetch',()=>{throw new Error('Replay has no network');});
    const bytes=gunzipSync(readFileSync(new URL(source.accession+'.txt.gz',root)));
    assert.equal(digest(bytes), source.source_sha256);
    objects.set('documents/'+source.source_sha256,bytes);
    db.prepare('INSERT INTO rs_documents VALUES(?,?,?,?,?,?)').run(source.source_sha256,source.url,
      'documents/'+source.source_sha256,source.captured_at,bytes.length,'text/plain');
    let release;
    if(source.ticker==='BUKS'){
      release=JSON.parse(readFileSync(new URL('notices.json',root))).find(n=>n.ticker==='BUKS');
      const body=gunzipSync(readFileSync(new URL(release.file,root)));
      assert.equal(digest(body),release.source_sha256);
      objects.set('documents/'+release.source_sha256,body);
      await handoffFiling(env,{...release,filed:source.filed},{url:release.url,hash:release.source_sha256,
        captured_at:release.captured_at},body.toString(),filingText(body.toString()),'complete_submission');
    }
    const raw=bytes.toString();
    const kind=release?'history_filing':'filing',id=kind+':'+source.accession;
    db.prepare('INSERT INTO rs_filings(accession,cik,form,published_at,first_seen_at,source_url) VALUES(?,?,?,?,?,?)')
      .run(source.accession,source.cik,source.form,source.published_at,source.first_seen_at,source.url);
    const job={...source,filed_on:source.filed,recovery_bundle_sha256:source.source_sha256};
    db.prepare("INSERT INTO rs_jobs(id,kind,payload,state,priority,created_at,updated_at,token) VALUES(?,?,?,'queued',?,?,?,'saved')")
      .run(id,kind,JSON.stringify(job),release?2:14,source.first_seen_at,source.first_seen_at);
    env.recoveryBundle={sha256:source.source_sha256};
    env.recoveryCapture=source.source_sha256;
    env.recoveryDocument=async url=>{
      if(url===source.url)return {url,bytes,content_type:'text/plain'};
      throw new Error('Captured replay has no other issuer metadata');
    };
    await consume({messages:[{body:{id,token:'saved'},ack(){}}]},env);
    const finished=db.prepare('SELECT state,error FROM rs_jobs WHERE id=?').get(id);
    assert.equal(finished.state,'complete',finished.error);
    const signal=db.prepare('SELECT value FROM rs_state WHERE key=?').get('financial_need:'+source.cik).value;
    const disclosure=JSON.parse(signal);
    assert.equal(disclosure.changes_financial_statements,true);
    assert.equal(disclosure.published_at,source.published_at);
    assert.equal(disclosure.observed_at,source.captured_at);
    assert.equal(disclosure.publication_clock,'sec_acceptance');
    assert.equal(exactFilingClock(raw,{...source,accession:'0000000001-26-000001'},source.captured_at),null);
    const queue={jobs:{bulk:{priority:1000,next_attempt:0}}};
    assert.ok(applyFinancialNeed(queue,source.cik,signal));
    assert.equal(nextFinancialJob(queue.jobs).cik,source.cik);
    const client={get:async url=>{
      if(url.includes('/submissions/'))return {bytes:JSON.stringify({cik:source.cik,name:source.company,filings:{recent:{}}})};
      if(source.ticker==='BUKS'&&url===priorFacts.url){
        const bytes=gunzipSync(readFileSync(new URL('buks-companyfacts.json.gz',root)));
        assert.equal(digest(bytes),priorFacts.sha256);
        objects.set('documents/'+priorFacts.sha256,bytes);
        return {...priorFacts,bytes};
      }
      throw new Error('No such saved record');
    }};
    const {profile}=await harvestIssuer(env,queue.jobs[source.cik],{client,offline:true,maximumDocuments:2});
    const ledger=JSON.parse(objects.get(profile.facts_object_key));
    const current=ledger.facts.filter(r=>r.end.startsWith('2026-')&&r.accession===source.accession);
    assert.ok(current.length);
    assert.ok(current.every(r=>r.cik===source.cik&&r.source_sha256===source.source_sha256&&r.published_at===source.published_at&&r.observed_at===source.captured_at));
    const earlier=new Date(Date.parse(source.captured_at)-1).toISOString();
    for(const [facts,cutoff] of [[current,earlier],[current.map(r=>({...r,publication_clock:'date_only_next_day'})),asOf]]){
      const replay=buildFinancialProfile({cik:source.cik,facts,as_of:cutoff});
      assert.equal(replay.facts.length,0);
    }
    await env.ensureFinancialProfile(source.cik);
    if(source.ticker==='BUKS'){
      const score=env.scoreFinancialProfile(source.cik,asOf);
      assert.ok(score);
      t.diagnostic('BUKS '+score.period+' '+score.currency+' shadow score '+score.score+' at '+asOf);
      assert.equal(score.corroborated_earnings_releases[0].accession,release.accession);
      const changed=profile.financial_context.map(ctx=>({...ctx,amounts:{...ctx.amounts,total_assets:0}}));
      const conflict=buildFinancialProfile({cik:source.cik,companyfacts:JSON.parse(objects.get('documents/'+priorFacts.sha256)),
        facts:ledger.facts,sources:profile.sources,financial_context:changed,as_of:asOf});
      assert.equal(conflict.policy_financials.corroborated_earnings_releases,undefined);
      assert.equal(score.period,'2026-10-31');
      assert.equal(score.currency,'USD');
      assert.equal(score.score,22.1);
      assert.equal(score.balances.total_assets,142093000);
      assert.ok(score.evidence.some(r=>r.accn===source.accession&&r.source_sha256===source.source_sha256));
    }else{
      const shadow=profile.policy_financials.issuer_statement_shadow;
      assert.equal(shadow.period,'2026-09-30');
      assert.equal(shadow.currency,'JPY');
      assert.equal(shadow.facts.find(r=>r.metric==='operating_income').value,-534548000);
      assert.equal(shadow.facts.find(r=>r.metric==='total_assets').value,1053274000);
      assert.equal(shadow.facts.find(r=>r.metric==='revenues').value,713368000);
      assert.equal(shadow.facts.find(r=>r.metric==='net_income').value,-3927486000);
      assert.equal(env.scoreFinancialProfile(source.cik,asOf),null);
      assert.equal(env.pendingFinancialDisclosure(source.cik,asOf).accession,source.accession);
    }
  });
}
test('urgent filing can be claimed while a routine job is held and ready history has higher priority', async t=>{
  const {env,db}=researchStore(t), messages=[];
  env.JOBS={send:async body=>messages.push(body)};
  env.MAX_DISPATCH=1;
  const add=(id,kind,priority)=>db.prepare('INSERT INTO rs_jobs(id,kind,priority,payload,created_at,updated_at) VALUES(?,?,?,?,?,?)')
    .run(id,kind,priority,'{}','2026-12-11T15:13:01Z','2026-12-11T15:13:01Z');
  add('routine','history_filing',2);
  await dispatch(env,{urgentFilings:false});
  add('history','history',15); add('filing:0001683168-26-009428','filing',14);
  await dispatch(env,{urgentFilings:true});
  assert.deepEqual(messages.map(r=>r.id),['routine','filing:0001683168-26-009428']);
});

const session=JSON.parse(readFileSync(new URL('session.json',root)));
function archived(file,sha256) {
  const bytes=gunzipSync(readFileSync(new URL(file,root)));
  assert.equal(digest(bytes),sha256);
  return bytes;
}
for(const item of session.financial_inputs){
  test(`September inputs and missing values reconcile to the archived ${item.ticker} Company Facts`,()=>{
    const facts=JSON.parse(archived(item.facts_file,item.source_sha256));
    assert.ok(Date.parse(item.facts_captured_at)<=Date.parse(item.as_of));
    const score=scoreFundamentals(facts,item.as_of,item.cik);
    assert.equal(score.period,item.original.period);
    assert.deepEqual(score.flows,item.original.flows);
    assert.deepEqual(score.prior,item.original.prior);
    const text=plain(filingText(archived(item.primary.file,item.primary.sha256).toString())).replace(/\s+/g,' ');
    const coverage=financialInputCoverage(score);
    assert.equal(coverage.components.profit_without_cash.status,'not_applicable');
    if(item.ticker==='IVHI'){
      assert.deepEqual(score.balances,{...item.original.balances,cash:0});
      assert.equal(coverage.inputs.revenues.status,'reported_zero');
      assert.equal(coverage.inputs.cash.status,'reported_zero');
      assert.equal(coverage.components.margin_trend.status,'not_applicable');
      assert.match(text,/notes payable\s+1,551/i);
      const gaap=facts.facts['us-gaap'];
      for(const row of gaap.CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents.units.USD){
        if(row.end===score.period)row.accn='0000000000-00-000000';
      }
      assert.equal(monetaryFacts(facts,item.as_of).metrics.cash.some(row=>row.end===score.period),false);
    }else{
      assert.deepEqual(score.balances,item.original.balances);
      assert.equal(coverage.inputs.revenues.status,'not_recovered');
      assert.equal(coverage.inputs.revenues_prior_ttm.status,'insufficient_history');
      if(item.ticker==='ARTV')assert.match(text,/never generated any revenue from product sales/i);
      else assert.match(text,/Total operating expenses/i);
    }
    assert.equal(coverage.inputs.long_term_debt.status,'not_recovered');
    assert.equal(coverage.inputs.current_debt.status,'not_recovered');
    assert.equal(score.score,null);
  });
}
test('Aurelion interim and annual releases were accepted and captured before the December 11 notices',async t=>{
  const {env,db}=researchStore(t);
  for(const row of session.periodics){
    const bytes=archived(row.file,row.sha256);
    const clock=exactFilingClock(bytes.toString('utf8',0,16384),{...row,source_sha256:row.sha256},row.captured_at);
    assert.ok(clock);
    assert.ok(Date.parse(clock.observed_at)<Date.parse('2026-12-11T14:00:00Z'));
    const text=filingText(bytes.toString());
    assert.equal(changesFinancialStatements('6-K',text),true);
    await handoffFiling(env,{...row,filed:clock.published_at.slice(0,10),published_at:clock.published_at},
      {hash:row.sha256,url:row.url,captured_at:row.captured_at},bytes.toString(),text,'complete_submission');
    if(row.period==='2026-03-31')continue; // 255 days old on December 11.
    const result=await extractFiling(bytes,{...row,...clock,filed:clock.published_at.slice(0,10),company:'Aurelion Inc.',
      require_table_identity:true,source_sha256:row.sha256,source_url:row.url});
    assert.ok(result.facts.some(r=>r.metric==='total_assets'&&r.end===row.period&&r.currency==='USD'&&
      r.value===(row.period==='2026-06-30'?135338526:140010716)));
  }
  const vote=JSON.parse(readFileSync(new URL('notices.json',root))).find(n=>n.accession==='0001213900-26-128676');
  const bytes=archived(vote.file,vote.source_sha256);
  await handoffFiling(env,{...vote,filed:'2026-12-11'},
    {hash:vote.source_sha256,url:vote.url,captured_at:vote.captured_at},bytes.toString(),filingText(bytes.toString()),vote.representation);
  const need=db.prepare('SELECT value FROM rs_state WHERE key=?').get('financial_need:'+vote.cik);
  assert.equal(JSON.parse(need.value).accession,'0001213900-26-127436');
});

test('archived first decisions can be repaired without changing their audit trail or duplicating CIK history',async t=>{
  const {env,db,objects}=researchStore(t);
  const notices=JSON.parse(readFileSync(new URL('notices.json',root)));
  const originals=JSON.parse(gunzipSync(readFileSync(new URL('first-decisions.json.gz',root))));
  t.mock.timers.enable({apis:['Date'],now:new Date('2026-12-11T16:00:00Z')});
  t.mock.method(globalThis,'fetch',()=>{throw new Error('Replay has no network');});
  const pcla=session.prior_pcla,padded=pcla.cik.padStart(10,'0');
  db.prepare('INSERT INTO rs_history VALUES(?,?,?,?,?,?)').run(padded+':'+pcla.effective_date,padded,pcla.effective_date,
    pcla.known_at,1,JSON.stringify(pcla));
  assert.equal(session.ivhi_history_rows,0);
  for(const original of originals){
    const source=original.sources[0],notice=notices.find(n=>n.source_sha256===source.sha256);
    assert.equal(original.result,'needs_review');
    const bytes=archived(notice.file,notice.source_sha256);
    const key='documents/'+source.sha256;
    objects.set(key,bytes);
    db.prepare('INSERT INTO rs_documents VALUES(?,?,?,?,?,?)').run(source.sha256,source.url,key,notice.captured_at,bytes.length,'text/plain');
    const snapshot=JSON.stringify(original);
    db.prepare('INSERT INTO rs_events(id,cik,ticker,published_at,first_seen_at,payload) VALUES(?,?,?,?,?,?)')
      .run(original.id,original.cik,original.ticker,original.published_at,original.first_seen_at,snapshot);
    db.prepare('INSERT INTO rs_decisions(id,event_id,recorded_at,policy,payload) VALUES(?,?,?,?,?)')
      .run('original:'+original.id,original.id,original.decision_at,original.policy.id||'original',snapshot);
    if(original.cik){
      const key='test-metadata/'+original.cik;
      objects.set(key,Buffer.from(JSON.stringify({cik:original.cik,tickers:original.multiple_securities?[original.ticker,'WARRANT']:[original.ticker]})));
      db.prepare('INSERT OR REPLACE INTO rs_issuers(cik,ticker,company,submissions_key,refreshed_at) VALUES(?,?,?,?,?)')
        .run(original.cik,original.ticker,original.company,key,new Date().toISOString());
    }
    env.scoreFinancialProfile=()=>original.financials;
    const repair=await replayAnnouncement(env,original.id);
    assert.ok(repair.changed,original.id);
    const revised=JSON.parse(db.prepare('SELECT payload FROM rs_events WHERE id=?').get(original.id).payload);
    assert.equal(revised.status,notice.expected_status);
    assert.equal(revised.result,'fails_screen');
    assert.equal(revised.first_seen_at,original.first_seen_at);
    assert.equal(db.prepare('SELECT payload FROM rs_decisions WHERE id=?').get('original:'+original.id).payload,snapshot);
    if(!notice.cik){assert.equal(revised.primary_content_complete,false);assert.equal(revised.cik,null);}
  }
  const history=db.prepare('SELECT cik,effective_date,known_at FROM rs_history WHERE cik IN (?,?,?) ORDER BY effective_date').all(padded,pcla.cik,'1009919').map(r=>({...r}));
  assert.deepEqual(history,[{cik:padded,effective_date:'2026-01-26',known_at:pcla.known_at},
    {cik:'1009919',effective_date:'2026-12-08',known_at:'2026-12-11T15:29:00.965Z'}]);
  const ivhi=JSON.parse(db.prepare('SELECT payload FROM rs_history WHERE cik=?').get('1009919').payload);
  assert.equal(ivhi.legal_effective_date,'2026-11-20');
  assert.equal(ivhi.first_adjusted_trading_date,'2026-12-08');
  assert.equal(ivhi.ratio,1000);
  assert.equal(await recordVerifiedHistory(env,ivhi),false);
  // A legacy row for the charter date may have a different primary source.
  db.prepare('UPDATE rs_history SET effective_date=?,payload=? WHERE cik=?').run('2026-11-20','{}',ivhi.cik);
  assert.equal(await recordVerifiedHistory(env,ivhi),false);
});

test('a separately fetched exhibit uses its own observation and retains the date-only cutoff', async t=>{
  const {env,objects}=researchStore(t);
  const source=filings[0], later='2026-12-11T16:00:00.000Z';
  t.mock.timers.enable({apis:['Date'],now:new Date(later)});
  const original=gunzipSync(readFileSync(new URL(source.accession+'.txt.gz',root)));
  const parent=Buffer.concat([original,Buffer.from('\n<FILENAME>q-review.pdf\n')]);
  const parentHash=digest(parent), child=Buffer.from('%PDF- exhibit fixture');
  const url=new URL('q-review.pdf',source.url).href;
  objects.set('documents/'+parentHash,parent);
  const client={get:async target=>{
    if(target===url)return {url,bytes:child,sha256:digest(child),captured_at:later};
    if(target.includes('/submissions/'))return {bytes:JSON.stringify({cik:source.cik,name:source.company,filings:{recent:{}}})};
    throw new Error('No such replay object');
  }};
  const documents=new Map();
  await harvestIssuer(env,{cik:source.cik,last_signal:JSON.stringify({...source,source_sha256:parentHash})},
    {client,offline:true,maximumDocuments:20,extract:async (bytes,meta)=>{
      documents.set(meta.source_url,meta);
      return {facts:[],candidates:[],issues:[]};
    }});
  assert.equal(documents.get(source.url).publication_clock,'sec_acceptance');
  assert.equal(documents.get(url)?.observed_at,later);
  assert.equal(availableFilingFact(documents.get(url),later),false);
});

test('reviewed input cannot supply its own same-day acceptance and accession',()=>{
  const source=filings[1], now='2026-12-11T16:00:00.000Z';
  const captured={...source,sha256:source.source_sha256,publication_clock:'date_only_next_day'};
  const [fact]=validateReviewedFacts({cik:source.cik,reason:'Verify reported assets',facts:[{
    source_sha256:source.source_sha256,accession:'0000000001-26-000001',publication_clock:'sec_acceptance',
    metric:'total_assets',end:'2026-10-31',currency:'USD',value:142093000,locator:'balance sheet'
  }]},[captured],now);
  assert.equal(fact.accession,source.accession);
  assert.equal(availableFilingFact(fact,now),false);
  assert.equal(availableFilingFact(fact,'2026-12-12T16:00:00Z'),true);
});


test('retrying a failed filing watermark keeps the newer filing pending after restart',async t=>{
  const {env,db}=researchStore(t);
  const disclosure={...filings[1],changes_financial_statements:true};
  db.exec("CREATE TRIGGER fail_watermark BEFORE INSERT ON rs_state WHEN NEW.key LIKE 'financial_material_filing:%' BEGIN SELECT RAISE(ABORT,'test write failure'); END");
  await assert.rejects(env.onFinancialDisclosure(disclosure),/test write failure/);
  assert.equal(env.pendingFinancialDisclosure(disclosure.cik,disclosure.captured_at)?.accession,disclosure.accession);
  db.exec('DROP TRIGGER fail_watermark');
  await env.onFinancialDisclosure(disclosure);
  installFinancialImport(env);
  await env.restoreFinancialScores();
  assert.equal(env.pendingFinancialDisclosure(disclosure.cik,disclosure.captured_at)?.accession,disclosure.accession);
});
