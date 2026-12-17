import test from 'node:test';
import assert from 'node:assert/strict';
import {DatabaseSync} from 'node:sqlite';
import {readFileSync,readdirSync} from 'node:fs';
import {classifyAnnouncement,screen} from './reverse-split-live/core.mjs';
import {dispatch,enqueue,recordEvent} from './reverse-split-live/worker.mjs';
import {localAdapter} from './reverse-split-live/checkpoint.mjs';
import {EventEmitter} from 'node:events';
import {PassThrough} from 'node:stream';
import {makeDatabentoMarket} from './reverse-split-live/databento-market.mjs';
import {EXECUTION_POLICIES,DELAY_EXECUTION_POLICIES,BROAD_EXECUTION_POLICIES,brokerGates,matchedThresholdStudy} from './reverse-split-live/execution-core.mjs';
import {signalGate} from './reverse-split-live/shadow-core.mjs';
import {initializeExecution,enrollExecution} from './reverse-split-live/execution-service.mjs';
import {financialDisclosureGap} from './reverse-split-live/disclosure-gaps.mjs';
import {financialAssessment} from './reverse-split-live/financial-assessment.mjs';
import {repairNewsBindingFailures,consume,SOURCES,sha,replayAnnouncement} from './reverse-split-live/worker.mjs';
import {installFinancialImport} from './reverse-split-live/financials-import.mjs';
import {FINANCIAL_VERSION} from './reverse-split-live/financials-core.mjs';
import {registerAnnouncement,announcementQuoteTick} from './reverse-split-live/announcement-quotes.mjs';
import {issuerSplitDisclosure} from './reverse-split-live/split-review.mjs';

test('unresolved identities at the front cannot starve the rest of the subscribed names',async t=>{
 const db=new DatabaseSync(':memory:');for(const f of readdirSync(new URL('./reverse-split-live/migrations/',import.meta.url)).filter(f=>f.endsWith('.sql')).sort())db.exec(readFileSync(new URL('./reverse-split-live/migrations/'+f,import.meta.url),'utf8'));t.after(()=>db.close());
 const names=Array.from({length:128},(_,i)=>'QA'+String(i)),seen=[],start='2026-11-11T15:00:00Z',env={DB:localAdapter(db),market:{health:{per_symbol:names.map(ticker=>({ticker})),symbol_budget_remaining:0},peek:()=>null,identityKnown:()=>false,verifyIdentity:async t=>seen.push(t)}};
 for(const ticker of names)await registerAnnouncement(env,{id:ticker,ticker,cik:'123',status:'needs_review',first_seen_at:start},start);
 for(let i=0;i<64;i++)await announcementQuoteTick(env,new Date(Date.parse(start)+i*5000).toISOString());assert.equal(seen.length,128);assert.equal(new Set(seen).size,128);
});

test('broader portfolios differ only by explicit threshold and comparison identity',()=>{
 const originals=[...EXECUTION_POLICIES,...DELAY_EXECUTION_POLICIES];assert.equal(BROAD_EXECUTION_POLICIES.length,32);
 for(const broad of BROAD_EXECUTION_POLICIES){const original=originals.find(p=>p.id===broad.threshold_comparison_parent),{id,label,minimum_score,threshold_group,threshold_comparison_parent,...rest}=broad;assert.deepEqual({...rest,id:original.id,label:original.label,minimum_score:60},original);assert.equal(minimum_score,0);assert.equal(threshold_group,'all_scoreable');}
 const now='2026-11-11T15:00:00Z',e={ticker:'QA',cik:'123',status:'scheduled',ordinal_min:2,effective_date:'2026-11-20',financials:{score:34,signal_count:5,period:'2026-06-30'}};
 assert.equal(signalGate(e,EXECUTION_POLICIES[0],now).reason,'score_below_threshold');assert.equal(signalGate(e,BROAD_EXECUTION_POLICIES[0],now).state,'eligible');
 for(const f of [{score:null,signal_count:5,period:'2026-06-30'},{score:34,signal_count:2,period:'2026-06-30'},{score:34,signal_count:5,period:'2025-09-30'}])for(const p of [EXECUTION_POLICIES[0],BROAD_EXECUTION_POLICIES[0]])assert.equal(signalGate({...e,financials:f},p,now).state,'waiting');
 assert.ok(brokerGates([],now).reasons.includes('ibkr_locate_approval_missing'));
});

test('matched threshold comparisons exclude the original portfolio earlier observation window',()=>{
 const p=BROAD_EXECUTION_POLICIES[0],start='2026-11-11T21:00:00Z',now='2026-11-11T22:00:00Z',registrations=[{id:p.id,registered_at:start},{id:p.threshold_comparison_parent,registered_at:'2026-11-05T14:00:00Z'}],trade={cik:'123',entry_shares:100,remaining_shares:100,entry_proceeds:1000,state:'open',pnl:{estimated_net_pnl:100,complete_net_pnl:null}};
 const rows=[{...trade,policy_id:p.threshold_comparison_parent,first_seen_at:'2026-11-06T15:00:00Z'},{...trade,policy_id:p.threshold_comparison_parent,first_seen_at:start},{...trade,policy_id:p.id,first_seen_at:start},{...trade,policy_id:p.id,first_seen_at:'2026-11-06T15:00:00Z',state:'retrospective'}],pair=matchedThresholdStudy(rows,registrations,now)[0];assert.equal(pair.score60.entries,1);assert.equal(pair.all_scoreable.entries,1);assert.equal(pair.score60.entry_notional,pair.all_scoreable.entry_notional);assert.equal(pair.common_forward_start,start);assert.equal(pair.all_scoreable.incomplete_cost_positions,1);assert.equal(pair.alternative_portfolios_not_additive,true);
});

test('new portfolio registration preserves originals and cannot backdate old detections',async t=>{
 const db=new DatabaseSync(':memory:');for(const f of readdirSync(new URL('./reverse-split-live/migrations/',import.meta.url)).filter(f=>f.endsWith('.sql')).sort())db.exec(readFileSync(new URL('./reverse-split-live/migrations/'+f,import.meta.url),'utf8'));t.after(()=>db.close());const env={DB:localAdapter(db)};
 await initializeExecution(env,'2026-11-11T20:00:00Z');const e={id:'old',first_seen_at:'2026-11-11T19:00:00Z',cik:'123',ticker:'QA',company:'QA'};await enrollExecution(env,e,'2026-11-11T20:00:01Z');
 for(const row of db.prepare('SELECT payload FROM rs_execution_tracks').all()){const track=JSON.parse(row.payload);assert.equal(track.state,'retrospective');assert.equal(track.entry_shares,0);}
 for(const p of EXECUTION_POLICIES)assert.deepEqual(JSON.parse(db.prepare('SELECT payload FROM rs_execution_policies WHERE id=?').get(p.id).payload),p);
});

test('source-backed delinquency is a data gap, never a financial fact or low-score rejection',()=>{
 const gap=financialDisclosureGap(new TextEncoder().encode('The Company has not timely filed its Annual Report on Form 10-K for 2025 and Quarterly Reports for March and June 2026.'),{url:'https://www.sec.gov/Archives/example.htm',sha256:'a'.repeat(64),published_at:'2026-10-09T13:30:12Z'},'2026-11-11T20:00:00Z');assert.ok(gap);assert.equal(gap.financial_facts_created,false);
 const missing=financialAssessment({financials:{score:null,signal_count:0,period:'2025-09-30',disclosure_gaps:[gap]}});assert.equal(missing.status,'missing_data');assert.match(missing.reason,/overdue/);assert.equal(financialAssessment({financials:{score:34,signal_count:5,disclosure_gaps:[gap]}}).status,'meets_financial_filter');
});

test('exact failed news jobs are archived before a one-time retry',async t=>{
 const db=new DatabaseSync(':memory:');for(const f of readdirSync(new URL('./reverse-split-live/migrations/',import.meta.url)).filter(f=>f.endsWith('.sql')).sort())db.exec(readFileSync(new URL('./reverse-split-live/migrations/'+f,import.meta.url),'utf8'));t.after(()=>db.close());
 const columns=db.prepare('PRAGMA table_info(rs_jobs)').all().map(c=>c.name);assert.ok(columns.includes('error'));
 db.prepare("INSERT INTO rs_jobs(id,kind,payload,state,priority,created_at,updated_at,available_at,attempts,error) VALUES('news:qa','news','{}','failed',15,'2026-11-11','2026-11-11',0,6,'Provided value cannot be bound to SQLite parameter 2')").run();let archive;
 const realIds=['10623474fd1c16c4fed2eeb7949461c82de804727533c7906ed2d98b00c72d9e','e80f90eff98ba5147559b861a20e376395fd82161a38306483e4686d45c57c8b','786008fdecc1a7ee3c67ef861f51c5e801849da9fa9d6cf0ba8ed119367b1b50','0f04f3802a426bd34baaa6dab3980fb07ee942428b14b85e9f4a84ebc8a87baf'];
 for(const id of realIds)db.prepare("INSERT INTO rs_jobs(id,kind,payload,state,priority,created_at,updated_at,attempts,error) VALUES(?,'news','{}','failed',15,'2026-11-11','2026-11-11',6,?)").run('news:'+id,'Provided value cannot be bound to SQLite parameter 2.');
 db.prepare("INSERT INTO rs_jobs(id,kind,payload,state,priority,created_at,updated_at,error) VALUES('unrelated','news','{}','failed',15,'2026-11-11','2026-11-11','Provided value cannot be bound to SQLite parameter 3.')").run();
 db.prepare("INSERT INTO rs_jobs(id,kind,payload,state,priority,created_at,updated_at,error) VALUES('incomplete-replay','classification_replay','{}','failed',8,'2026-11-11','2026-11-11','Announcement replay source is not an original primary document')").run();
 const env={DB:localAdapter(db),EVIDENCE:{put:async(k,b)=>{assert.equal(db.prepare("SELECT state FROM rs_jobs WHERE id='news:qa'").get().state,'failed');archive=JSON.parse(new TextDecoder().decode(b));}}};await repairNewsBindingFailures(env);assert.equal(archive.original_jobs.find(r=>r.id==='news:qa').attempts,6);assert.equal(db.prepare("SELECT state FROM rs_jobs WHERE id='news:qa'").get().state,'pending');await repairNewsBindingFailures(env);
 assert.equal(archive.original_jobs.length,6);for(const id of realIds){assert.equal(db.prepare('SELECT state FROM rs_jobs WHERE id=?').get('news:'+id).state,'pending');assert.ok(archive.original_jobs.some(r=>r.id==='news:'+id&&r.error==='Provided value cannot be bound to SQLite parameter 2.'));}assert.equal(db.prepare("SELECT state FROM rs_jobs WHERE id='unrelated'").get().state,'failed');assert.equal(db.prepare("SELECT state FROM rs_jobs WHERE id='incomplete-replay'").get().state,'pending');
});

test('an incomplete primary correction is an archived data gap, not an automatic relabel or endless retry',async t=>{
 const db=new DatabaseSync(':memory:');for(const f of readdirSync(new URL('./reverse-split-live/migrations/',import.meta.url)).filter(f=>f.endsWith('.sql')).sort())db.exec(readFileSync(new URL('./reverse-split-live/migrations/'+f,import.meta.url),'utf8'));t.after(()=>db.close());
 const event={id:'correction-awaiting-body',status:'needs_review',first_seen_at:'2026-11-11T13:20:17.369Z',sources:[{url:'https://www.businesswire.com/news/home/correction',sha256:'a'.repeat(64),representation:'primary_publisher_rss_excerpt'}]},original=JSON.stringify(event);db.prepare('INSERT INTO rs_events(id,first_seen_at,payload) VALUES(?,?,?)').run(event.id,event.first_seen_at,original);let archive;const result=await replayAnnouncement({DB:localAdapter(db),EVIDENCE:{put:async(k,b)=>archive=JSON.parse(new TextDecoder().decode(b)),get:async()=>{throw new Error('Incomplete source must not be treated as a complete body');}}},event.id);assert.equal(result.changed,false);assert.equal(result.source_gap,'incomplete_primary_representation');assert.equal(archive.requires_original_body,true);assert.equal(db.prepare('SELECT payload FROM rs_events').get().payload,original);assert.equal(db.prepare('SELECT count(*)AS n FROM rs_decisions').get().n,0);
});

test('publisher-blocked news completes detection while its incomplete primary body stays blocked',async t=>{
 const db=new DatabaseSync(':memory:');for(const f of readdirSync(new URL('./reverse-split-live/migrations/',import.meta.url)).filter(f=>f.endsWith('.sql')).sort())db.exec(readFileSync(new URL('./reverse-split-live/migrations/'+f,import.meta.url),'utf8'));t.after(()=>db.close());
 const publisher=SOURCES.find(s=>s.id==='businesswire'),p={title:'QA announces reverse stock split',excerpt:'QA (NASDAQ: QA) announced a reverse stock split. The final date remains unresolved.',url:'https://www.businesswire.com/news/home/qa',primary_publisher:publisher.id,primary_feed_url:publisher.url,published_at:'2026-11-11T14:00:00Z',first_seen_at:'2026-11-11T14:05:00Z'};
 db.prepare("INSERT INTO rs_jobs(id,kind,payload,state,priority,created_at,updated_at,token) VALUES('news:qa','news',?,'queued',15,'2026-11-11','2026-11-11','test-token')").run(JSON.stringify(p));const objects=new Map(),env={DB:localAdapter(db),SEC_USER_AGENT:'offline-test',EVIDENCE:{put:async(k,b)=>objects.set(k,b),get:async()=>null}};
 const old=globalThis.fetch;globalThis.fetch=async u=>String(u).endsWith('company_tickers.json')?Response.json({0:{cik_str:123,ticker:'QA'}}):new Response('blocked',{status:403});t.after(()=>globalThis.fetch=old);
 await consume({messages:[{body:{id:'news:qa',token:'test-token'},ack(){}}]},env);assert.equal(db.prepare("SELECT state FROM rs_jobs WHERE id='news:qa'").get().state,'complete');const e=JSON.parse(db.prepare('SELECT payload FROM rs_events').get().payload);assert.equal(e.cik,'123');assert.equal(e.primary_content_complete,false);assert.equal(e.status,'needs_review');assert.equal(e.first_seen_at,p.first_seen_at);
});

test('reviewed filing-gap evidence is checksum-bound and does not manufacture a current score',async t=>{
 const db=new DatabaseSync(':memory:');for(const f of readdirSync(new URL('./reverse-split-live/migrations/',import.meta.url)).filter(f=>f.endsWith('.sql')).sort())db.exec(readFileSync(new URL('./reverse-split-live/migrations/'+f,import.meta.url),'utf8'));t.after(()=>db.close());
 const cik='123',version='a'.repeat(64),ledger={schema:FINANCIAL_VERSION,cik,source_profile_version:version,facts:[]},factsKey='financials/facts/'+cik+'/'+version+'.json',profile={schema:FINANCIAL_VERSION,cik,version,facts_object_key:factsKey,facts_sha256:await sha(JSON.stringify(ledger)),sources:[],collection:{api_source_sha256:null},coverage:{instrument:{type:'CS'}}};
 const bytes=new TextEncoder().encode('The issuer has not timely filed its Annual Report on Form 10-K for 2025.'),digest=await sha(bytes),source={cik,url:'https://www.sec.gov/Archives/edgar/data/123/000000012326000001/a.htm',sha256:digest,published_at:'2026-10-09T13:30:00Z'};db.prepare('INSERT INTO rs_state VALUES(?,?,?)').run('reviewed_disclosure_source:'+cik,JSON.stringify(source),new Date().toISOString());
 const objects=new Map([['financials/profiles/'+cik+'/latest.json',JSON.stringify(profile)],[factsKey,JSON.stringify(ledger)],['documents/'+digest,bytes]]),env={DB:localAdapter(db),EVIDENCE:{get:async k=>objects.has(k)?{json:async()=>JSON.parse(objects.get(k)),arrayBuffer:async()=>objects.get(k).slice().buffer}:null}};installFinancialImport(env);await env.ensureFinancialProfile(cik);const score=env.scoreFinancialProfile(cik,new Date().toISOString());assert.equal(score.score,null);assert.equal(score.disclosure_gaps[0].source_sha256,digest);
 objects.set('documents/'+digest,new Uint8Array([1,2,3]));const corrupt={...env};installFinancialImport(corrupt);await assert.rejects(corrupt.ensureFinancialProfile(cik),/checksum/);
});

test('an amendment repair uses its current publication while retaining original detection clocks',async t=>{
 const db=new DatabaseSync(':memory:');for(const f of readdirSync(new URL('./reverse-split-live/migrations/',import.meta.url)).filter(f=>f.endsWith('.sql')).sort())db.exec(readFileSync(new URL('./reverse-split-live/migrations/'+f,import.meta.url),'utf8'));t.after(()=>db.close());
 const bytes=new TextEncoder().encode('The Board approved a stock split ratio of 1-for-20. The Reverse Stock Split will be effective on November 13, 2026, and the Certificate of Amendment will be effective on November 12, 2026.'),hash=await sha(bytes),event={id:'amended',cik:null,ticker:null,status:'needs_review',effective_date:null,published_at:'2026-11-10T13:00:00Z',latest_publication_at:'2026-11-11T13:00:00Z',first_seen_at:'2026-11-10T13:00:01Z',sources:[{url:'https://www.sec.gov/Archives/edgar/data/123/000000012326000001/a.txt',sha256:'b'.repeat(64),representation:'complete_submission',form:'8-K'},{url:'https://www.sec.gov/Archives/edgar/data/123/000000012326000002/a.txt',sha256:hash,representation:'complete_submission',form:'8-K/A'}]};
 db.prepare('INSERT INTO rs_events(id,first_seen_at,payload) VALUES(?,?,?)').run(event.id,event.first_seen_at,JSON.stringify(event));const env={DB:localAdapter(db),EVIDENCE:{get:async k=>k==='documents/'+hash?{arrayBuffer:async()=>bytes.slice().buffer}:null,put:async()=>{}}};await replayAnnouncement(env,event.id);const current=JSON.parse(db.prepare('SELECT payload FROM rs_events').get().payload);assert.equal(current.status,'scheduled');assert.equal(current.effective_date,'2026-11-13');assert.equal(current.legal_effective_date,'2026-11-12');assert.equal(current.published_at,event.published_at);assert.equal(current.first_seen_at,event.first_seen_at);assert.equal(current.sources.length,2);
});

test('a detected issuer announcement with unresolved terms persists before enrichment',async t=>{
 const db=new DatabaseSync(':memory:');for(const f of readdirSync(new URL('./reverse-split-live/migrations/',import.meta.url)).filter(f=>f.endsWith('.sql')).sort())db.exec(readFileSync(new URL('./reverse-split-live/migrations/'+f,import.meta.url),'utf8'));t.after(()=>db.close());
 const event={id:'publisher-unresolved',cik:'123',ticker:'QA',company:'QA',status:'needs_review',published_at:'2026-11-11T14:00:00Z',first_seen_at:'2026-11-11T14:05:02.319Z',sources:[]};let detected=0;
 const env={DB:localAdapter(db),onAnnouncementDetection:async()=>detected++,EVIDENCE:{get:async()=>null},SEC_USER_AGENT:'offline-test',fetch:async()=>{throw new Error('offline');}};
 const before=globalThis.fetch;globalThis.fetch=async()=>{throw new Error('offline');};t.after(()=>{globalThis.fetch=before;});
 await recordEvent(env,event);assert.ok(db.prepare('SELECT id FROM rs_events WHERE id=?').get(event.id));assert.ok(detected>0);
});

test('filing replay separates explicitly listed warrants while preserving the prior-split gate and clocks',async t=>{
 const db=new DatabaseSync(':memory:');
 for(const file of readdirSync(new URL('./reverse-split-live/migrations/',import.meta.url)).filter(f=>f.endsWith('.sql')).sort()){
  db.exec(readFileSync(new URL('./reverse-split-live/migrations/'+file,import.meta.url),'utf8'));
 }
 t.after(()=>db.close());
 const at=new Date().toISOString(),future=new Date(Date.now()+7*86400000);
 const date=future.toISOString().slice(0,10);
 const writtenDate=new Intl.DateTimeFormat('en-US',{dateStyle:'long',timeZone:'UTC'}).format(future);
 const text=`The company will implement a 1-for-20 share consolidation of its ordinary shares. The company's ordinary shares are expected to begin trading on a post-consolidation basis on ${writtenDate}, under the existing trading symbol &ldquo;QA,&rdquo; with a new CUSIP number of G4R52R129. The company's warrants are expected to continue trading on Nasdaq under the existing trading symbol &ldquo;QAW&rdquo;.`;
 const bytes=new TextEncoder().encode(text),hash=await sha(bytes),accession='0000000123-26-000001';
 const url='https://www.sec.gov/Archives/edgar/data/123/000000012326000001/'+accession+'.txt';
 const source={url,sha256:hash,accession,captured_at:at,complete:true};
 const terms=classifyAnnouncement(text,{published_at:at,form:'6-K'});
 const disclosure=issuerSplitDisclosure({terms,text,source,ticker:'QA',cik:'123',publishedAt:at,receivedAt:at,publicationClock:'timestamp'});
 const {split_adjusted_ticker,continuing_warrant_symbols,...oldDisclosure}=disclosure;
 const event={...terms,id:'sec:'+accession,cik:'123',ticker:'QA',company:'QA Inc.',
  published_at:at,first_seen_at:at,publication_clock:'timestamp',multiple_securities:true,
  issuer_disclosure:oldDisclosure,sources:[{url,sha256:hash,accession,form:'6-K',representation:'complete_submission'}]};
 let tickers=['QA','QAW'];
 db.prepare('INSERT INTO rs_issuers(cik,ticker,company,submissions_key,refreshed_at) VALUES(?,?,?,?,?)').run('123',null,'QA Inc.','submissions',at);
 db.prepare('INSERT INTO rs_events(id,cik,ticker,effective_date,published_at,first_seen_at,payload) VALUES(?,?,?,?,?,?,?)')
  .run(event.id,event.cik,event.ticker,date,at,at,JSON.stringify(event));
 const env={DB:localAdapter(db),scoreFinancialProfile:()=>({score:64.3,status:'scored'}),
  EVIDENCE:{get:async key=>key==='submissions'?{json:async()=>({tickers})}:{arrayBuffer:async()=>bytes.slice().buffer},put:async()=>{}}};
 assert.equal((await replayAnnouncement(env,event.id)).changed,true);
 const revised=JSON.parse(db.prepare('SELECT payload FROM rs_events WHERE id=?').get(event.id).payload);
 assert.equal(revised.published_at,at);
 assert.equal(revised.first_seen_at,at);
 assert.equal(revised.checks.security.state,'pass');
 assert.equal(revised.multiple_securities,false);
 assert.equal(revised.checks.repeat.state,'unknown');
 assert.equal(revised.result,'needs_review');
 assert.equal(revised.execution_ready,false);
 tickers=['QA','QAW','QAB'];
 assert.equal((await recordEvent(env,revised)).checks.security.state,'unknown');
 tickers=['QA','QAW'];
 assert.equal((await recordEvent(env,{...revised,issuer_disclosure:{...revised.issuer_disclosure,split_adjusted_ticker:'QAW'}})).checks.security.state,'unknown');
});

test('selected action keeps separate legal and split-adjusted trading dates',()=>{
 const text='The Board approved a reverse stock split of 1-for-40. The Reverse Stock Split is expected to become effective on November 20, 2026. The shares are expected to begin trading on a split-adjusted basis on November 23, 2026, subject to NYSE American approval.';
 const result=classifyAnnouncement(text,{published_at:'2026-11-11T17:30:00Z'});
 assert.equal(result.status,'scheduled');assert.equal(result.ratio,40);assert.equal(result.effective_date,'2026-11-20');assert.equal(result.trading_date,'2026-11-23');
});

test('a name-change trading date and a split-adjusted trading date describe different actions',()=>{
 const text='In connection with the name change, common stock will begin trading under its new name effective December 9, 2026. The board approved a 1-for-30 reverse stock split of its common stock, expected to become effective at 12:01 a.m. Eastern Time on December 11, 2026. The Common Stock is expected to begin trading on a split-adjusted basis on December 11, 2026.';
 const result=classifyAnnouncement(text,{published_at:'2026-12-08T13:30:26Z'});
 assert.equal(result.status,'scheduled');
 assert.equal(result.ratio,30);
 assert.deepEqual(result.date_candidates,['2026-12-11']);
});
test('a decimal split effective after the close keeps the next split-adjusted session distinct',()=>{
 const text='The Board of Directors has approved a 1-for-2.65 reverse stock split of its common stock that is scheduled to become effective after trading closes on December 10, 2026. Beginning on December 11, 2026, the common stock will trade on Nasdaq on a split adjusted basis.';
 const result=classifyAnnouncement(text,{published_at:'2026-12-09T13:00:00Z'});
 assert.equal(result.status,'scheduled');
 assert.equal(result.ratio,2.65);
 assert.equal(result.legal_effective_date,'2026-12-10');
 assert.equal(result.trading_date,'2026-12-11');
});
test('a legal afternoon effective time does not hide the next trading date or exchange condition',()=>{
 const result=classifyAnnouncement('The board approved a 1-for-19 reverse stock split. The Reverse Split will legally take effect at 4:01 p.m. Eastern Time, on November 12, 2026. The common stock will open for trading on November 13, 2026, on a split-adjusted basis.',{published_at:'2026-11-11T14:00:00Z'});assert.equal(result.ratio,19);assert.equal(result.legal_effective_date,'2026-11-12');assert.equal(result.trading_date,'2026-11-13');
 const conditional=classifyAnnouncement('The board approved a 1-for-40 reverse stock split. The reverse stock split is effective on November 20, 2026, subject to NYSE American approval.',{published_at:'2026-11-11T17:30:00Z'});assert.ok(conditional.implementation_conditions.length);assert.equal(signalGate({...conditional,cik:'123',ticker:'QA',ordinal_min:2},BROAD_EXECUTION_POLICIES[0],'2026-11-11T18:00:00Z').reason,'implementation_conditions_unresolved');
});

test('an old-shares-for-new-shares selected ratio overrides an earlier authorization range',()=>{
 const text='Shareholders approved a consolidation range of 2 to 1000 shares. The Company will implement a share consolidation of eight (8) ordinary shares into one (1) ordinary share, effective on November 16, 2026. Its prior 25-for-1 reverse stock split took effect September 17, 2026.';
 const result=classifyAnnouncement(text,{published_at:'2026-11-10T15:00:01Z'});
 assert.equal(result.status,'scheduled');assert.equal(result.ratio,8);assert.equal(result.effective_date,'2026-11-16');
});

test('a filed certificate joins the enacted ratio to its separate market-open date',()=>{
 const text='The company filed a Certificate of Change with the Nevada Secretary of State to effect a 1-for-40 reverse stock split. The reverse stock split will be effective at market open on December 10, 2026.';
 const result=classifyAnnouncement(text,{published_at:'2026-12-08T11:03:34Z',form:'8-K'});
 assert.deepEqual([result.status,result.ratio,result.effective_date],['scheduled',40,'2026-12-10']);
});

test('the final board ratio displaces the old authorization range while conditions block the screen',()=>{
 const text='Stockholders previously approved an authorization to effect a reverse stock split between 1-for-10 and 1-for-50. The Board has authorized and directed the Company to pursue a reverse stock split at a final ratio of 1-for-25. The Company currently intends for the effective time of the reverse stock split to be December 22, 2026 at 5:00 p.m. Eastern Time, subject to the satisfaction of applicable legal and Nasdaq requirements.';
 const result=classifyAnnouncement(text,{published_at:'2026-12-08T12:00:16Z',form:'8-K'});
 assert.deepEqual([result.ratio,result.effective_date],[25,'2026-12-22']);
 assert.equal(result.implementation_conditions.length,1);
 const decision=screen({...result,cik:'123',published_at:'2026-12-08T12:00:16Z',first_seen_at:'2026-12-08T12:01:07Z'},{score:66.7,status:'scored'},[],'2026-12-08T12:01:38Z');
 assert.equal(decision.checks.announcement.state,'unknown');
 assert.equal(decision.result,'needs_review');
});

test('an exhausted filing retries enrichment on its own clock ahead of the filing backlog',async t=>{
 const db=new DatabaseSync(':memory:');
 for(const f of readdirSync(new URL('./reverse-split-live/migrations/',import.meta.url)).filter(f=>f.endsWith('.sql')).sort())db.exec(readFileSync(new URL('./reverse-split-live/migrations/'+f,import.meta.url),'utf8'));
 t.after(()=>db.close());
 const pending=[],now=new Date().toISOString(),objects=new Map();
 const event={id:'test:event',cik:'123',status:'scheduled',published_at:now,first_seen_at:now,sources:[]};
 const env={DB:localAdapter(db),MAX_DISPATCH:1,JOBS:{send:async body=>pending.push(body)},EVIDENCE:{get:async key=>objects.get(key),put:async(key,bytes)=>objects.set(key,{json:async()=>JSON.parse(new TextDecoder().decode(bytes))})},scoreFinancialProfile:()=>({score:70,status:'scored',signal_count:3})};
 const fetch=t.mock.method(globalThis,'fetch',async()=>Response.json({cik:'123',name:'Fixture',tickers:['QA']}));
 const partial=await recordEvent({...env,deadline:Date.now()-1},event);
 assert.match(partial.metadata_error,/deadline/);
 assert.equal(fetch.mock.callCount(),0);
 const retry=db.prepare("SELECT id FROM rs_jobs WHERE kind='enrich'").get();
 await enqueue(env,'filing',{published_at:now},14,'normal-filing');
 await dispatch(env,{enrichment:true});
 const repairKey='repair:recent_enrichment_retries.v1';
 const repairValue=()=>db.prepare('SELECT value FROM rs_state WHERE key=?').get(repairKey).value;
 assert.ok(Number.isFinite(Date.parse(JSON.parse(repairValue()).at)));
 assert.equal(pending[0].id,retry.id);
 await consume({messages:[{body:pending.shift(),ack(){}}]},{...env,deadline:Date.now()+50_000});
 assert.equal(fetch.mock.callCount(),1);
 const saved=JSON.parse(db.prepare('SELECT payload FROM rs_events WHERE id=?').get(event.id).payload);
 assert.equal(saved.metadata_error,null);
 assert.equal(saved.ticker,'QA');
 assert.equal(saved.first_seen_at,now);
 assert.equal(db.prepare('SELECT count(*) AS n FROM rs_decisions WHERE event_id=?').get(event.id).n,2);
 assert.equal(db.prepare('SELECT state FROM rs_jobs WHERE id=?').get(retry.id).state,'complete');
 assert.equal(db.prepare("SELECT state FROM rs_jobs WHERE id='normal-filing'").get().state,'pending');
 db.prepare('UPDATE rs_state SET value=? WHERE key=?').run(now,repairKey);
 await dispatch(env,{enrichment:true});
 assert.deepEqual(JSON.parse(repairValue()),{at:now});
});

test('a stopped quote helper is restarted and all selected subscriptions are restored',t=>{
 let now='2026-11-11T15:00:00Z';const children=[];
 const market=makeDatabentoMarket({key:'offline-test',clock:()=>now,reference:{identity:async()=>({})},spawnProcess:()=>{const c=new EventEmitter();c.stdin=new PassThrough();c.stdout=new PassThrough();c.stderr=new PassThrough();c.kill=()=>{};c.commands='';c.stdin.on('data',b=>c.commands+=b.toString());children.push(c);return c;}});t.after(()=>market.close());
 market.warm('QA');assert.equal(children.length,1);children[0].emit('exit',3);children[0].emit('close',3);now='2026-11-11T15:00:05Z';market.warm('QA');assert.equal(children.length,2);assert.match(children[1].commands,/QA/);
});

test('verified raw-symbol mapping can identify a common share without inventing a FIGI',async t=>{
 const now='2026-11-11T15:00:00Z';let c;
 const market=makeDatabentoMarket({key:'offline-test',clock:()=>now,reference:{health:{quote_access:'not_entitled'},identity:async ticker=>({ticker,cik:'123',type:'CS',currency:'usd',active:true,security_id:null,source_url:'https://api.massive.com/v3/reference/tickers/QA',observed_at:now})},spawnProcess:()=>{c=new EventEmitter();c.stdin=new PassThrough();c.stdout=new PassThrough();c.stderr=new PassThrough();c.kill=()=>{};return c;}});t.after(()=>market.close());
 market.warm('QA');await market.verifyIdentity('QA');const row={kind:'quote',ticker:'QA',dataset:'EQUS.MINI',schema:'mbp-1',quote_at:now,observed_at:now,bid:10,ask:10.1,bid_size:100,ask_size:200,flags:0,instrument_id:12345,mapping_verified:true,raw_symbol:'QA'};
 c.stdout.write(JSON.stringify({...row,mapping_verified:false})+'\n');await assert.rejects(market.quote('QA',{quote_feed:'databento_mini'}),/identity/);
 c.stdout.write(JSON.stringify(row)+'\n');const q=await market.quote('QA',{quote_feed:'databento_mini'});assert.equal(q.security_id,'databento:EQUS.MINI:12345');assert.equal(q.identity_basis,'exact_reference_ticker_CIK_type_and_live_raw_mapping');assert.equal(q.cik,'123');
});

test('a FIGI alone cannot turn an invalid issuer or inactive reference into a verified common share',async t=>{
 for(const extra of [{cik:'NaN'},{cik:'0'},{active:false}]){
  const now='2026-11-11T15:00:00Z';let c;const reference={ticker:'QA',cik:'123',active:true,security_id:'actual-reference-figi',type:'CS',currency:'usd',...extra};
  const market=makeDatabentoMarket({key:'offline-test',clock:()=>now,reference:{health:{},identity:async()=>reference},spawnProcess:()=>{c=new EventEmitter();c.stdin=new PassThrough();c.stdout=new PassThrough();c.stderr=new PassThrough();c.kill=()=>{};return c;}});t.after(()=>market.close());market.warm('QA');await market.verifyIdentity('QA');c.stdout.write(JSON.stringify({kind:'quote',ticker:'QA',dataset:'EQUS.MINI',schema:'mbp-1',quote_at:now,observed_at:now,bid:10,ask:10.1,bid_size:100,ask_size:200,flags:0,instrument_id:123,mapping_verified:true,raw_symbol:'QA'})+'\n');assert.equal(market.peek('QA').identity_verified,false);await assert.rejects(market.quote('QA',{quote_feed:'databento_mini'}),/identity/);
 }
});
