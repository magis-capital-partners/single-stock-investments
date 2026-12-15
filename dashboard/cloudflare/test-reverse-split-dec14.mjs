import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync, readdirSync} from 'node:fs';
import {gunzipSync} from 'node:zlib';
import {DatabaseSync} from 'node:sqlite';
import {classifyAnnouncement, screen} from './reverse-split-live/core.mjs';
import {issuerSplitDisclosure,listedSplitSymbol,verifiedSecSplitTerms} from './reverse-split-live/split-review.mjs';
import {completedSplitEvidence} from './reverse-split-live/split-history.mjs';
import {filingText, recordEvent, poll, dispatch, SOURCES, replayAnnouncement, sha} from './reverse-split-live/worker.mjs';
import {localAdapter} from './reverse-split-live/checkpoint.mjs';
import {extractFiling} from './reverse-split-live/financials-io.mjs';
import {buildFinancialProfile} from './reverse-split-live/financials-core.mjs';
import {installFinancialImport} from './reverse-split-live/financials-import.mjs';
import {operationalEvidence} from './reverse-split-live/operational-evidence.mjs';
import {observedEntryDeadline} from './reverse-split-live/decision-timing.mjs';
import {nextFinancialJob, applyFinancialNeed, discoverReports} from './reverse-split-live/financials-harvest.mjs';

const root = new URL('./reverse-split-live/fixtures/dec14/', import.meta.url);
const issuers = JSON.parse(readFileSync(new URL('issuers.json', root)));
const bytes = name => gunzipSync(readFileSync(new URL(name + '.gz', root)));
const json = name => JSON.parse(bytes(name + '.json'));
const now = '2026-12-14T17:00:00.000Z';

function setup(t, issuer) {
  t.mock.timers.enable({apis:['Date'], now:Date.parse(now)});
  const db = new DatabaseSync(':memory:');
  t.after(() => db.close());
  const migrations = new URL('./reverse-split-live/migrations/', import.meta.url);
  for (const file of readdirSync(migrations).filter(f => f.endsWith('.sql')).sort())
    db.exec(readFileSync(new URL(file, migrations), 'utf8'));
  const objects = new Map([['sub', Buffer.from(JSON.stringify(issuer.submissions))],
    ['documents/' + issuer.notice_sha256, bytes(issuer.ticker + '-notice.txt')]]);
  const env = {DB:localAdapter(db), EVIDENCE:{
    async get(key) {
      const b = objects.get(key);
      return b ? {arrayBuffer:async()=>b, json:async()=>JSON.parse(b)} : null;
    },
    async put(key, data) { objects.set(key, data); }
  }};
  db.prepare("INSERT INTO rs_issuers(cik,ticker,submissions_key,refreshed_at) VALUES(?,?,'sub',?)")
    .run(issuer.cik, issuer.ticker, now);
  return {db,env,objects};
}

for (const issuer of issuers) {
  const {ticker, cik, meta} = issuer;
  const decisions = json(ticker + '-decisions');
  const original = JSON.parse(decisions.at(-1).payload);
  const companyfacts = json(ticker + '-companyfacts');

  test(ticker + ' complete SEC submission and immutable first decision survive classification replay', async t => {
    const {db,env} = setup(t,issuer);
    assert.equal(await sha(bytes(ticker + '-notice.txt')), issuer.notice_sha256);
    assert.equal(JSON.parse(decisions[0].payload).financials.status, 'financial_source_unavailable');
    assert.equal(original.financials.period, '2025-12-31');
    assert.equal(original.status, 'needs_review');
    db.prepare('INSERT INTO rs_events(id,cik,ticker,published_at,first_seen_at,payload) VALUES(?,?,?,?,?,?)')
      .run(original.id,cik,ticker,original.published_at,original.first_seen_at,decisions.at(-1).payload);
    for(const d of decisions) db.prepare('INSERT INTO rs_decisions VALUES(?,?,?,?,?)')
      .run(d.id,d.event_id,d.recorded_at,d.policy,d.payload);
    env.scoreFinancialProfile = () => original.financials;
    assert.equal((await replayAnnouncement(env,original.id)).changed,true);
    assert.equal((await replayAnnouncement(env,original.id)).changed,false);
    const event = JSON.parse(db.prepare('SELECT payload FROM rs_events WHERE id=?').get(original.id).payload);
    assert.equal(event.status,'historical');
    assert.equal(event.completed_date,'2026-11-27');
    assert.equal(event.ratio,ticker === 'INEO' ? 5 : 16);
    assert.equal(event.result,'fails_screen');
    assert.equal(event.checks.announcement.state,'fail');
    assert.equal(event.issuer_disclosure.status,'historical');
    const row = operationalEvidence(db,now).candidates[0];
    assert.equal(row.entry_deadline,null);
    assert.equal(row.first_analysis_at,decisions[0].recorded_at);
    assert.equal(row.published_at,original.published_at);
    assert.equal(row.first_seen_at,original.first_seen_at);
    assert.equal(db.prepare('SELECT count(*) n FROM rs_decisions').get().n,decisions.length+1);
    for(const d of decisions) assert.equal(db.prepare('SELECT payload FROM rs_decisions WHERE id=?').get(d.id).payload,d.payload);
  });

  test(ticker + ' verified interim exhibits join only after observation', async () => {
    const raw = bytes(ticker + '-interim.txt');
    assert.equal(await sha(raw),meta.source_sha256);
    assert.equal(await sha(bytes(ticker + '-companyfacts.json')),issuer.companyfacts_sha256);
    const {facts} = await extractFiling(raw,meta);
    const score = as_of => buildFinancialProfile({cik,facts,companyfacts,as_of}).policy_financials;
    assert.equal(score(new Date(Date.parse(meta.observed_at)-1).toISOString()).period,'2025-12-31');
    assert.equal(score(decisions[0].recorded_at).period,ticker === 'INEO' ? '2026-06-30' : '2025-12-31');
    const result = score(now);
    assert.equal(result.period,'2026-06-30');
    assert.equal(result.score,ticker === 'INEO' ? 39.7 : 23.8);
    if(ticker==='INLF'){
      const comparative=facts.filter(f=>f.metric==='operating_income'&&f.end==='2025-06-30');
      assert.ok(comparative.some(f=>f.locator.includes('ex99-1.htm using ea0306333-6k_inlif.htm')));
      assert.ok(comparative.some(f=>f.kind==='html_table'));
      assert.ok(comparative.every(f=>f.value===-2067293));
    }
    assert.ok(result.evidence.some(r=>r.source_sha256===meta.source_sha256 && r.locator));
  });
}

test('refreshing Company Facts reconciles an aged foreign profile instead of dropping its interim facts',async t=>{
  const issuer=issuers.find(x=>x.ticker==='INEO');
  const {env,objects}=setup(t,issuer), profile=json('INEO-profile'),cik=issuer.cik;
  objects.set('financials/profiles/'+cik+'/latest.json',bytes('INEO-profile.json'));
  objects.set(profile.facts_object_key,bytes('INEO-ledger.json'));
  objects.set('documents/'+issuer.companyfacts_sha256,bytes('INEO-companyfacts.json'));
  installFinancialImport(env);
  await env.ensureFinancialProfile(cik);
  assert.equal(env.scoreFinancialProfile(cik,now),null);
  const companyfacts=json('INEO-companyfacts');
  const baseline=buildFinancialProfile({cik,companyfacts,as_of:now}).policy_financials;
  const refreshed=await env.cacheFinancialFallback(cik,{...baseline,source_sha256:issuer.companyfacts_sha256},now,now,companyfacts);
  assert.equal(refreshed.period,'2026-06-30');
  assert.equal(refreshed.score,39.7);
  assert.equal(refreshed.source_profile_version,profile.version);
  assert.equal(env.scoreFinancialProfile(cik,now).score,39.7);
  assert.equal(env.scoreFinancialProfile(cik,'2026-12-14T16:59:59Z'),null);
  objects.set('documents/'+issuer.companyfacts_sha256,Buffer.from(JSON.stringify({cik,facts:{}})));
  installFinancialImport(env);
  await assert.rejects(env.ensureFinancialProfile(cik),/checksum mismatch/);
});

test('a recent unprocessed filing outranks a repeatedly incomplete older job without bypassing retry time',()=>{
  const old={cik:'1',priority:1000,next_attempt:0,last_signal:JSON.stringify({first_seen_at:'2026-12-01T15:00:00Z'}),signal_coverage_pending:true};
  const queue={jobs:{1:old}};
  assert.ok(applyFinancialNeed(queue,'0001991592',JSON.stringify({cik:'1991592',first_seen_at:now})));
  const active=queue.jobs['1991592'];
  assert.equal(nextFinancialJob(queue.jobs,Date.parse(now)),active);
  active.next_attempt=Date.parse(now)+60000;
  assert.equal(nextFinancialJob(queue.jobs,Date.parse(now)),old);
});

test('a text-search hit cannot replace an inline interim acceptance clock or remap its issuer',async t=>{
  const issuer=issuers[1],{cik,submissions,meta}=issuer;
  t.mock.timers.enable({apis:['Date'],now:Date.parse(now)});
  const client={get:async()=>({bytes:JSON.stringify({hits:{hits:[
    {_source:{file_date:meta.filed,adsh:meta.accession,ciks:[cik]}},
    {_source:{file_date:meta.filed,adsh:'0001493152-26-047032',ciks:['1933951']}}
  ]}})})};
  const reports=await discoverReports(client,cik,submissions);
  const interim=reports.find(r=>r.accession===meta.accession);
  assert.equal(interim.published_at,meta.published_at);
  assert.ok(interim.financial_match);
  assert.ok(interim.inline_interim);
  assert.ok(!reports.some(r=>r.accession==='0001493152-26-047032'));
  await assert.rejects(discoverReports(client,'1933951',submissions),/mismatch/);
});

const magic=JSON.parse(readFileSync(new URL('MEGL.json',root)));

test('MEGL future combination passes research with filed June results and prior proof only, late recovery cannot qualify at open',async t=>{
  const {announcement:a,prior_source:prior,sha256}=magic;
  const {db,env}=setup(t,{ticker:'MEGL',cik:a.cik,submissions:{tickers:['MEGL']}});
  const raw=bytes('MEGL-notice.txt');
  assert.equal(await sha(raw),sha256);
  const text=filingText(raw.toString(),{includeCertificates:true});
  const parsed=classifyAnnouncement(text,a);
  assert.equal(listedSplitSymbol(text),'MEGL');
  assert.equal(parsed.status,'scheduled');
  assert.equal(parsed.ratio,100);
  assert.equal(parsed.effective_date,'2026-12-17');
  const ledger=json('MEGL-ledger');
  assert.equal(await sha(bytes('MEGL-ledger.json')),magic.ledger_sha256);
  assert.equal(await sha(bytes('MEGL-companyfacts.json')),magic.companyfacts_sha256);
  const financials=buildFinancialProfile({cik:a.cik,facts:ledger.facts,companyfacts:json('MEGL-companyfacts'),
    as_of:a.first_seen_at}).policy_financials;
  assert.equal(financials.period,'2026-06-30');
  assert.equal(financials.score,64.3);
  assert.equal(financials.signal_count,3);
  const event={...a,...parsed,id:'sec:'+a.accession,ticker:'MEGL',publication_clock:'timestamp',
    sources:[{url:a.url,sha256,accession:a.accession,representation:'complete_submission',form:a.form}]};
  const disclosure=issuerSplitDisclosure({terms:parsed,text,ticker:'MEGL',cik:a.cik,publishedAt:a.published_at,
    receivedAt:a.first_seen_at,publicationClock:'timestamp',source:{url:a.url,sha256,accession:a.accession,complete:true,
      captured_at:now}});
  assert.equal(disclosure.trading_date,'2026-12-17');
  assert.ok(disclosure.security_classes.length>1);
  const termsEvent={...event,issuer_disclosure:disclosure,checks:{announcement:{state:'pass'}}};
  const approval=verifiedSecSplitTerms(termsEvent,[],now);
  assert.equal(approval?.security_class,'class a ordinary shares');
  assert.equal(approval.new_cusip,'G5865E139');
  assert.equal(verifiedSecSplitTerms({...termsEvent,issuer_disclosure:{...disclosure,listed_security_class:null}},[],now),null);
  const contradictory=issuerSplitDisclosure({terms:parsed,ticker:'MEGL',cik:a.cik,publishedAt:a.published_at,
    receivedAt:a.first_seen_at,publicationClock:'timestamp',source:disclosure.source,
    text:text.replace(/for the Company(?:&rsquo;|['’])s ordinary shares is G5865E139/gi,
      'for the Class B ordinary shares is G5865E139')});
  assert.equal(verifiedSecSplitTerms({...termsEvent,issuer_disclosure:contradictory},[],now),null);
  assert.equal(screen(event,financials,[],a.first_seen_at).result,'needs_review');
  const evidence=completedSplitEvidence(magic.prior_clauses[0].clause+' (1).',prior);
  assert.equal(evidence[0].date,'2025-02-06');
  const previous={cik:a.cik,effective_date:evidence[0].date,verified:true,known_at:'2026-11-18T11:38:01.226Z',source_url:prior.url};
  assert.equal(screen(event,financials,[previous],a.first_seen_at).result,'passes_screen');
  db.prepare('INSERT INTO rs_history VALUES(?,?,?,?,1,?)').run('prior',a.cik,previous.effective_date,previous.known_at,JSON.stringify(previous));
  env.scoreFinancialProfile=()=>financials;
  const recovered=await recordEvent(env,event);
  assert.equal(recovered.result,'passes_screen');
  t.mock.timers.tick(120000);
  await recordEvent(env,{...event,id:'wire:duplicate',first_seen_at:new Date().toISOString(),
    published_at:'2026-12-14T16:58:00Z',sources:[{url:'https://example.org/duplicate',sha256}]});
  const rows=operationalEvidence(db,new Date().toISOString()).candidates;
  assert.equal(rows.length,1);
  assert.equal(rows[0].first_analysis_at,now);
  assert.equal(rows[0].first_seen_at,a.first_seen_at);
  assert.equal(rows[0].published_at,a.published_at);
  assert.equal(rows[0].opening_research,null);
  assert.equal(rows[0].first_pass_at,now);
  assert.equal(rows[0].entry_deadline,null);
  assert.equal(rows[0].opening_research_due_before,'2026-12-14T14:30:00.000Z');
  assert.ok(Date.parse(rows[0].first_analysis_at)>Date.parse('2026-12-14T14:30:00Z'));
  assert.equal(db.prepare('SELECT count(*) n FROM rs_decisions').get().n,2);
});

test('SEC overlap recovers skipped accessions without resetting either clock and dispatches new filings ahead of backlog',async t=>{
  const {db,env}=setup(t,issuers[0]), source=SOURCES.find(r=>r.id==='sec-6-K');
  const a=magic.announcement;
  db.prepare('INSERT INTO rs_sources(id,kind,url,watermark) VALUES(?,?,?,?)').run(source.id,source.kind,source.url,'2026-12-14T16:59:00.000Z');
  const atom=(url,at)=>'<entry><title>6-K - issuer</title><link href="'+url+'"/><updated>'+at+'</updated></entry>';
  const fetchDocument=async()=>({bytes:Buffer.from('<feed>'+atom(a.url,a.published_at)+
    atom(a.url.replaceAll('056578','056579'),'2026-12-14T16:58:58Z')+'</feed>')});
  await poll(env,source,{fetchDocument});
  t.mock.timers.tick(1000);
  await poll(env,source,{fetchDocument});
  const row=db.prepare('SELECT * FROM rs_filings WHERE accession=?').get(a.accession);
  assert.equal(row.published_at,a.published_at);
  assert.equal(row.first_seen_at,now);
  assert.equal(db.prepare('SELECT count(*) n FROM rs_jobs').get().n,2);
  const sent=[];
  await dispatch({...env,MAX_DISPATCH:1,JOBS:{send:async body=>sent.push(body.id)}},{announcementOnly:true});
  assert.deepEqual(sent,['filing:0001493152-26-056579']);
});

test('scheduled aliases of the same issuer and action day retain only the first window',t=>{
  const {db}=setup(t,issuers[0]);
  for(const [id,cik,at] of [['first','1991592','16:15'],['late','0001991592','16:56']]){
    const when='2026-12-14T'+at+':00.000Z';
    const event={id,cik,status:'scheduled',effective_date:'2026-12-17',first_seen_at:when,published_at:when,publication_clock:'timestamp'};
    db.prepare('INSERT INTO rs_events(id,cik,published_at,first_seen_at,payload) VALUES(?,?,?,?,?)')
      .run(id,cik,when,when,JSON.stringify(event));
  }
  const [later,first]=operationalEvidence(db,now).candidates;
  assert.equal(first.entry_deadline,'2026-12-14T16:30:00.000Z');
  assert.equal(later.duplicate_of,first.id);
  assert.equal(later.entry_deadline,null);
});
