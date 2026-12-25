import {test} from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import {createHash} from 'node:crypto';
import {onRequestGet, sessionResult} from '../functions/api/v2/portfolio/rs-pilot.js';
import '../reverse-split-results.js';
import '../valuation-viz.js';

const day = '2026-12-11';
const at = day + 'T19:30:00Z';
const reference = side => 'RSLIVE|' + (side === 'SELL' ? 'a' : 'b').repeat(20);
function sample() {
  const order = side => ({ref:reference(side), ticker:'TEST', conid:99, side, shares:10, filled:10, state:'filled'});
  const fill = (side, shares, price) => ({at, ref:reference(side), shares, price, commission:1, commission_source:'broker'});
  return {
    schema:'rs_pilot_status.v1', observed_at:day+'T21:10:00Z', session_day:day,
    post_close_review:true, client_id:60, max_names:1, target_notional:10000, account:'U***1234',
    armed:true, host_approved:true, candidates_omitted:0, candidates:[{result:'passes_screen'}],
    ticket:{journal_status:'current', journal_present:true, broker_confirmed_flat:true, shares_short:0,
      orders:[order('SELL'), order('BUY')], fills:[fill('SELL', 5, 12),fill('SELL',5,10),fill('BUY',10,9)]}
  };
}

test('reported round trips require a complete journal, same-session matching and broker commissions', () => {
  const row = sessionResult(sample(),day);
  assert.equal(row.state,'closed');
  assert.equal(row.entry,11);
  assert.equal(row.pnl,17);
  assert.equal(row.gross,20);
  assert.equal(row.notional,110);
  const missing = sample();
  missing.ticket.journal_present = false;
  assert.equal(sessionResult(missing,day).orders,null);
  const pending = sample();
  pending.ticket.fills[0].commission_source = 'estimate';
  assert.equal(sessionResult(pending,day).state,'fees_pending');
  assert.equal(sessionResult(pending,day).pnl,null);
  assert.equal(sessionResult({...sample(),post_close_review:false},day),null);
  assert.equal(sessionResult(sample(),'2026-12-10'),null);
  for (const mutate of [
    t=>t.broker_confirmed_flat=false, t=>t.shares_short=1, t=>t.fills.pop(),
    t=>t.orders[0].ref='RSPAPER|invalid', t=>t.orders[0].conid=100,
    t=>t.fills[1].at='2026-12-10T19:00:00Z', t=>t.fills[2].shares=9,
    t=>t.orders[0].filled=2, t=>t.orders[1].state='working'
  ]) {
    const report=sample();
    mutate(report.ticket);
    assert.equal(sessionResult(report,day).pnl,null);
  }
});

test('a short held for several sessions reads as held, then overdue or bought back, never as unmatched fills', () => {
  const program = JSON.parse(fs.readFileSync(new URL('./fixtures/rs-program-reports.json', import.meta.url)));
  const state = (name, change=()=>{}) => {
    const report = structuredClone(program[name]);
    report.post_close_review = true;
    change(report);
    const row = sessionResult(report, report.session_day);
    assert.equal(row.pnl, null);
    return row.state;
  };
  assert.equal(state('sold'), 'holding');
  assert.equal(state('review'), 'overdue');
  assert.equal(state('closed'), 'bought_back');
  // The list and the share count have to agree, and IBKR has to have confirmed a buy-back.
  assert.equal(state('sold', r=>{r.ticket.shares_short=400;}), 'unreconciled');
  assert.equal(state('sold', r=>{delete r.positions;}), 'unreconciled');
  assert.equal(state('sold', r=>{r.ticket.orders[0].state='working';}), 'unreconciled');
  assert.equal(state('closed', r=>{r.ticket.broker_confirmed_flat=false;}), 'unreconciled');
  assert.equal(state('sold', r=>{r.entry_method='portfolio_open';}), 'unreconciled');
});

test('history only exposes dated metrics to owners, never report internals',async()=>{
  let reads=0;
  const ctx={request:new Request('https://ssi.invalid/api/v2/portfolio/rs-pilot?history=1'),
    data:{humanViewer:{role:'reader'}},
    env:{RS_PILOT_EVIDENCE:{
      async list({prefix}) { reads++; return {objects:[{key:prefix+day+'.json'}, {key:prefix+'unrelated.json'}]}; },
      async get(key){reads++;assert.equal(key,'pilot/ny4/daily/'+day+'.json');return {size:100,json:sample};}
    }}};
  assert.equal((await onRequestGet(ctx)).status,403);
  assert.equal(reads,0);
  ctx.data.humanViewer.role='owner';
  const res=await onRequestGet(ctx);
  assert.equal(res.headers.get('cache-control'),'no-store, private');
  const out=await res.json();
  assert.equal(out.sessions[0].pnl,17);
  assert.doesNotMatch(JSON.stringify(out),/account|RSLIVE|conid|ticket|candidates/);
  assert.equal(reads,2);
});

test('the published trade ledger agrees with the comparison to the cent, including fractional dust',()=>{
  const path=new URL('../data/reverse_split_strategy/announcement_h5_raw_target_base.json',import.meta.url);
  const model=JSON.parse(fs.readFileSync(path));
  const {stats,closedTrade}=globalThis.ReverseSplitResults;
  const summary=stats(model.trades.map(closedTrade));
  assert.equal(summary.count,model.summary.closed);
  if(!model.summary.open_positions) assert.ok(Math.abs(summary.pnl-model.summary.net_pnl)<0.01);
  assert.deepEqual(stats([{state:'missing'},{state:'no_fill'},{state:'fees_pending'}]),{count:0});
});

test('all published scenarios match their manifest, cost bridge, and daily account',()=>{
  const root=new URL('../data/reverse_split_strategy/',import.meta.url);
  const manifest=JSON.parse(fs.readFileSync(new URL('manifest.json',root)));
  assert.ok(manifest.scenarios.length > 0);
  for (const item of [manifest.summary,...manifest.scenarios]) {
    const bytes=fs.readFileSync(new URL(item.file,root));
    assert.equal(bytes.length,item.bytes,item.file);
    assert.equal(createHash('sha256').update(bytes).digest('hex'),item.sha256,item.file);
    const scenario=JSON.parse(bytes);
    assert.equal(scenario.dataset_version,manifest.dataset_version);
    assert.equal(scenario.authority,'none');
    if(item===manifest.summary) continue;
    const near=(a,b)=>assert.ok(Math.abs(a-b)<.005,item.file+' failed to reconcile');
    const net=scenario.summary.net_pnl;
    for (const t of scenario.trades) near(t.net_pnl,t.gross_pnl-t.execution_cost-t.commission_and_fees-t.borrow_cost);
    near(net,scenario.trades.reduce((n,t)=>n+t.net_pnl,0));
    near(net,scenario.daily.reduce((n,r)=>n+r.change,0));
    near(net,scenario.daily.at(-1).pnl);
  }
});

test('a missing market session cannot turn into a zero and owner history pages never overlap',async()=>{
  const days=Array.from({length:24},(_,i)=>new Date(Date.UTC(2026,11,11-i)).toISOString().slice(0,10));
  const ctx={data:{humanViewer:{role:'owner'}},env:{RS_PILOT_EVIDENCE:{
    async list({prefix}) {return {objects:days.map(day=>({key:prefix+day+'.json'}))};},
    async get(key){return {size:100,json:()=>({...sample(),session_day:key.slice(-15,-5)})};}
  }}};
  function page(query='') {
    ctx.request=new Request('https://ssi.invalid/api/v2/portfolio/rs-pilot?history=1'+query);
    return onRequestGet(ctx);
  }
  const first=await (await page()).json();
  assert.equal(first.sessions.length,20);
  assert.equal(first.more,true);
  const next=await (await page('&before='+first.sessions.at(-1).day)).json();
  assert.equal(next.more,false);
  assert.deepEqual(first.sessions.concat(next.sessions).map(r=>r.day),days);
  assert.equal((await page('&before=x')).status,400);
  const rows=globalThis.ReverseSplitResults.coverage([{day:days[0]},{day:days[2]}],{completed:()=>days[0],session:()=>true});
  assert.deepEqual(rows[1],{day:days[1],state:'absent'});
});

test('status groups honor shared-forecast expiry and give evidence priority over prices',()=>{
  const {progressRow}=globalThis.ValuationViz;
  const decision={calculation_status:'available',research_return_available:true,value_per_share:{base:29},
    market_sync:{status:'verified',valid_until:'2099-01-01'},forward_return_at_price_pct:{base:12}};
  assert.equal(progressRow({valuation_decision:decision}).irr,12);
  const stale=progressRow({valuation_decision:{...decision,market_sync:{status:'verified',valid_until:'2020-01-01'}}});
  assert.equal(stale.key,'pricing');
  assert.equal(stale.irr,null);
  assert.equal(progressRow({valuation_decision:{calculation_reason:'completed_session_quote_missing; new_financial_report_after_model'}}).key,'reports');
  assert.equal(progressRow({valuation_decision:{calculation_reason:'completed_session_quote_missing; pre_listing_share_basis_unverified'}}).key,'basis');
  assert.equal(progressRow({}).key,'model');
});
