import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync, readdirSync} from 'node:fs';
import {DatabaseSync} from 'node:sqlite';
import {localAdapter} from './reverse-split-live/checkpoint.mjs';
import {DAY, etDay} from './reverse-split-live/core.mjs';
import {buildFinancialProfile, FINANCIAL_VERSION} from './reverse-split-live/financials-core.mjs';
import {installFinancialImport, FINANCIAL_EVIDENCE_REVISION} from './reverse-split-live/financials-import.mjs';
import {changesFinancialStatements, preRevenueDisclosure, transactionContext} from './reverse-split-live/financial-context.mjs';
import {recordEvent, sha} from './reverse-split-live/worker.mjs';

const cik='12345', accession='0000012345-26-000001', newerAccession='0000012345-26-000002';
const form='10-Q', period='2026-09-30', cutoff='2026-12-07T14:00:00Z';
const source={cik,accession,form,report_end:period,sha256:'a'.repeat(64),
  url:'https://www.sec.gov/Archives/edgar/data/12345/000001234526000001/issuer.htm',
  published_at:'2026-11-10T12:00:00Z',observed_at:'2026-12-06T13:00:00Z'};
const filed='2026-11-10';
const balance=(val)=>({end:period,filed,accession,accn:accession,form,val});
const flow=(val)=>({...balance(val),start:'2025-10-01'});
const facts=(unit,rows)=>({units:{[unit]:rows}});
const basic=[
  {...balance(13000000),start:'2026-01-01'},
  {...balance(10000000),start:'2025-01-01',end:'2025-09-30'},
];
function companyfacts(){
  return {cik,facts:{'us-gaap':{
    CashAndCashEquivalentsAtCarryingValue:facts('USD',[balance(1500000)]),
    Assets:facts('USD',[balance(20000000)]),
    ShortTermInvestments:facts('USD',[balance(0)]),
    Liabilities:facts('USD',[balance(10000000)]),
    NetIncomeLoss:facts('USD',[flow(-9000000)]),
    NetCashProvidedByUsedInOperatingActivities:facts('USD',[flow(-10000000)]),
    WeightedAverageNumberOfSharesOutstandingBasic:facts('shares',basic),
  }}};
}
function profile(raw=companyfacts(),contexts=[preRevenueDisclosure(
  '<p>The Company has not generated any revenue to date.</p>',source)]){
  return buildFinancialProfile({cik,companyfacts:raw,sources:[source],
    financial_context:contexts.filter(Boolean),as_of:cutoff});
}

test('an overnight cache hit preserves verified absence of a numeric score and original computation time',async t=>{
  const db=new DatabaseSync(':memory:');
  t.after(()=>db.close());
  db.exec('CREATE TABLE rs_state(key TEXT PRIMARY KEY,value TEXT,updated_at TEXT)');
  const env={DB:localAdapter(db)};
  const now=Date.now(), computed=new Date(now-26*3600000).toISOString(), at=new Date(now).toISOString();
  const reportingPeriod=new Date(now-60*DAY).toISOString().slice(0,10);
  assert.notEqual(etDay(computed),etDay(at));
  const old={schema:FINANCIAL_VERSION,cik,calculation_revision:FINANCIAL_EVIDENCE_REVISION,computed_at:computed,
    score:{score:null,period:reportingPeriod,source_sha256:'b'.repeat(64),status:'fewer_than_three_independent_signals',signal_count:2,
      flows:{cfo:-10000000},signals:{cash_burn:{value:1}}}};
  db.prepare('INSERT INTO rs_state VALUES(?,?,?)').run('financial_score_cache:'+cik,JSON.stringify(old),computed);
  installFinancialImport(env);
  await env.restoreFinancialScores();
  const hit=env.scoreFinancialProfile(cik,at);
  assert.equal(hit.score,null);
  assert.equal(hit.signal_count,2);
  assert.equal(hit.financial_cache.computed_at,computed);
  assert.equal(hit.inputs.long_term_debt.status,'not_recovered');
  assert.equal(env.scoreFinancialProfile(cik,new Date(Date.parse(computed)-1000).toISOString()),null);
  assert.equal(env.scoreFinancialProfile(cik,new Date(now+5*DAY).toISOString()),null);
  assert.equal(await env.ensureFinancialProfile(cik),true); // no source adapter installed
});

test('a later material filing invalidates overnight scores until that accession contributes verified evidence',async t=>{
  const db=new DatabaseSync(':memory:');
  t.after(()=>db.close());
  db.exec('CREATE TABLE rs_state(key TEXT PRIMARY KEY,value TEXT,updated_at TEXT)');
  const env={DB:localAdapter(db)};
  const now=Date.now(), prior=new Date(now-26*3600000).toISOString(), after=new Date(now+10000).toISOString();
  const filingAt=new Date(now-60000).toISOString(), reportPeriod=new Date(now-60*DAY).toISOString().slice(0,10);
  const score={score:75,status:'scored',period:reportPeriod,source_sha256:'a'.repeat(64),evidence:[{accn:accession}]};
  installFinancialImport(env);
  await env.cacheFinancialFallback(cik,score,prior,prior);
  await env.onFinancialDisclosure({cik,form:'8-K',accession:newerAccession,published_at:filingAt,changes_financial_statements:false});
  assert.equal(env.scoreFinancialProfile(cik,after).score,75);
  await env.onFinancialDisclosure({cik,form:'10-Q',accession:newerAccession,published_at:filingAt,changes_financial_statements:true});
  assert.equal(env.scoreFinancialProfile(cik,after),null);

  const restarted={DB:localAdapter(db)};
  installFinancialImport(restarted);
  await restarted.restoreFinancialScores();
  assert.equal(restarted.scoreFinancialProfile(cik,after),null);
  assert.equal((await restarted.cacheFinancialFallback(cik,score,after,after)).status,'financial_disclosure_pending');
  assert.equal(restarted.scoreFinancialProfile(cik,after),null);
  const fresh={...score,score:32,evidence:[{accn:newerAccession}]};
  assert.equal((await restarted.cacheFinancialFallback(cik,fresh,after,after)).score,32);
  assert.equal(restarted.scoreFinancialProfile(cik,after).score,32);
});

test('structural inapplicability, missing debt and filed zero investments stay distinct',()=>{
  const result=profile();
  assert.equal(result.policy_financials.score,null);
  assert.equal(result.coverage.metrics.long_term_debt.status,'not_recovered');
  assert.equal(result.coverage.metrics.revenues.status,'not_applicable');
  assert.equal(result.coverage.metrics.revenues_prior_ttm.status,'not_applicable');
  assert.equal(result.coverage.components.revenue_turn.status,'not_applicable');
  assert.equal(result.coverage.components.leverage.status,'missing_inputs');
  const shadow=result.policy_financials.pre_revenue_shadow;
  assert.equal(shadow.status,'scored');
  assert.equal(shadow.score,100);
  assert.equal(shadow.components.reported_liquidity_runway.inputs.short_term_investments.value,0);
  assert.equal(shadow.authority,'none');

  const missing=companyfacts();
  delete missing.facts['us-gaap'].ShortTermInvestments;
  const pending=profile(missing).policy_financials.pre_revenue_shadow;
  assert.equal(pending.status,'insufficient_inputs');
  assert.equal(pending.score,null);
  assert.equal(pending.components.reported_liquidity_runway.inputs.cash_only_months,1.8);

  const debt=companyfacts();
  debt.facts['us-gaap'].LongTermDebtNoncurrent=facts('USD',[balance(0)]);
  assert.equal(profile(debt).coverage.metrics.long_term_debt.status,'reported_zero');
});

test('a source-bound no-revenue disclosure is required when filings omit revenue tags',()=>{
  assert.equal(preRevenueDisclosure('We have not generated any commercial revenue to date.',source),null);
  assert.equal(preRevenueDisclosure('The Company has not generated any revenue to date.',{...source,cik:'54321'}),null);
  assert.equal(profile(companyfacts(),[]).policy_financials.pre_revenue_shadow.status,'pre_revenue_unverified');
  const sentence='The Company has not generated any revenue to date.';
  const afterCutoff=preRevenueDisclosure(sentence,{...source,observed_at:'2026-12-08T14:00:00Z'});
  assert.equal(profile(companyfacts(),[afterCutoff]).policy_financials.pre_revenue_shadow.status,'pre_revenue_unverified');

  const normal=companyfacts();
  normal.facts['us-gaap'].Revenues=facts('USD',[flow(4000000)]);
  assert.equal(profile(normal).policy_financials.pre_revenue_shadow.status,'not_applicable');
  const zeros=companyfacts();
  zeros.facts['us-gaap'].Revenues=facts('USD',[flow(0),{...flow(0),start:'2024-10-01',end:'2025-09-30'}]);
  const explicit=profile(zeros,[]);
  assert.equal(explicit.coverage.metrics.revenues.status,'reported_zero');
  assert.equal(explicit.coverage.components.margin_trend.status,'not_applicable');
  assert.equal(explicit.policy_financials.pre_revenue_shadow.status,'scored');
});

test('zero operating cash flow makes runway inapplicable, while zero liquidity is measured',()=>{
  const noBurn=companyfacts();
  noBurn.facts['us-gaap'].NetCashProvidedByUsedInOperatingActivities=facts('USD',[flow(0)]);
  const noRunway=profile(noBurn).policy_financials.pre_revenue_shadow;
  assert.equal(noRunway.status,'not_applicable');
  assert.equal(noRunway.components.reported_liquidity_runway.inputs.ttm_operating_cash_flow.status,'reported_zero');
  assert.equal(noRunway.score,null);

  const noLiquidity=companyfacts();
  noLiquidity.facts['us-gaap'].CashAndCashEquivalentsAtCarryingValue=facts('USD',[balance(0)]);
  const runway=profile(noLiquidity).policy_financials.pre_revenue_shadow.components.reported_liquidity_runway;
  assert.equal(runway.status,'reported_zero');
  assert.equal(runway.pressure,1);
});

test('cash alone can determine runway pressure while the exact runway stays unknown',()=>{
  const raw=companyfacts();
  const gaap=raw.facts['us-gaap'];
  delete gaap.CashAndCashEquivalentsAtCarryingValue;
  delete gaap.ShortTermInvestments;
  gaap.Cash=facts('USD',[balance(15000000)]);

  const p=profile(raw).policy_financials;
  const shadow=p.pre_revenue_shadow;
  const runway=shadow.components.reported_liquidity_runway;
  assert.equal(p.inputs.cash.status,'not_recovered');
  assert.equal(runway.inputs.cash.tag,'us-gaap:Cash');
  assert.equal(runway.inputs.cash_only_months,18);
  assert.equal(runway.inputs.short_term_investments,null);
  assert.equal(runway.value,null);
  assert.equal(runway.status,'verified_lower_bound');
  assert.equal(runway.pressure,0);
  assert.equal(shadow.score,66.7);

  gaap.Cash=facts('USD',[balance(14999999)]);
  const below=profile(raw).policy_financials.pre_revenue_shadow;
  assert.equal(below.components.reported_liquidity_runway.pressure,null);
  assert.equal(below.score,null);
});

test('share growth needs a matched comparative period from the same filing',()=>{
  const raw=companyfacts();
  raw.facts['us-gaap'].WeightedAverageNumberOfSharesOutstandingBasic=facts('shares',[basic[0],{...basic[1],accn:newerAccession}]);
  const shadow=profile(raw).policy_financials.pre_revenue_shadow;
  assert.equal(shadow.status,'insufficient_inputs');
  assert.equal(shadow.score,null);
  assert.equal(shadow.components.comparable_basic_share_growth.status,'not_recovered');
});

test('transaction disclosures are kept distinct from stand-alone scoring and filing refreshes',()=>{
  const text='The board approved a reverse stock split in connection with closing the merger. A pre-closing dividend will be payable in cash.';
  const transaction=transactionContext(text,source);
  assert.equal(transaction.cash_distribution_disclosed,true);
  assert.equal(transaction.post_transaction_financials,'pro_forma_review_required');
  assert.equal(transactionContext('The reverse split will be reflected in due bills.',source),null);
  assert.equal(changesFinancialStatements('8-K',text),false);
  assert.equal(changesFinancialStatements('8-K','Item 2.02 Results of Operations and Financial Condition'),true);
  assert.equal(changesFinancialStatements('6-K','Consolidated statements of cash flows'),true);
});

test('a high shadow score is recorded beside the registered result without opening a research entry',async t=>{
  const db=new DatabaseSync(':memory:');
  t.after(()=>db.close());
  for(const name of readdirSync(new URL('./reverse-split-live/migrations/',import.meta.url)).filter(name=>name.endsWith('.sql')).sort()){
    db.exec(readFileSync(new URL('./reverse-split-live/migrations/'+name,import.meta.url),'utf8'));
  }
  const checked=new Date().toISOString(), future=new Date(Date.now()+7*DAY).toISOString().slice(0,10);
  const recorded=[];
  const env={DB:localAdapter(db),scoreFinancialProfile:()=>profile().policy_financials,
    onShadowDecision:async event=>recorded.push(event),
    EVIDENCE:{get:async key=>key==='issuer'?{json:async()=>({cik,tickers:['TEST'],filings:{recent:{}}})}:null}};
  db.prepare('INSERT INTO rs_issuers(cik,ticker,submissions_key,refreshed_at) VALUES(?,?,?,?)').run(cik,'TEST','issuer',checked);
  const event=await recordEvent(env,{id:'test-shadow-only',ticker:'TEST',cik,status:'scheduled',ratio:10,
    effective_date:future,published_at:checked,first_seen_at:checked,publication_clock:'timestamp'});
  assert.equal(event.financials.pre_revenue_shadow.score,100);
  assert.equal(recorded[0].financials.pre_revenue_shadow.score,100);
  assert.equal(event.financials.score,null);
  assert.equal(event.result,'needs_review');
  assert.equal(event.execution_ready,false);
  assert.equal(db.prepare("SELECT count(*) AS n FROM rs_alerts WHERE kind='research_screen_pass'").get().n,0);
  const decision=JSON.parse(db.prepare("SELECT payload FROM rs_decisions WHERE event_id='test-shadow-only'").get().payload);
  assert.equal(decision.financials.pre_revenue_shadow.authority,'none');
});
