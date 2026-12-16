#!/usr/bin/env node
'use strict';
// Offline export. The previous 54 studies and their hashes stay in legacy.manifest.json.
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),crypto=require('node:crypto');
const B=require('../reverse_split_repeat_study.cjs');
const E=require('./engine.cjs'), M=require('../reverse_split_sizing/study.cjs');
const S=require('../third_plus_signal/statistics.cjs');
const {expand,inputs,snapshot}=require('./universe.cjs');
const {SCORE_BANDS,SCREEN,scoreMultiplier}=require('../../../dashboard/cloudflare/reverse-split-live/repeat-score.mjs');
const ROOT=M.ROOT,OUT=path.join(ROOT,'dashboard/data/reverse_split_strategy'),read=f=>JSON.parse(fs.readFileSync(f,'utf8')),sha=f=>crypto.createHash('sha256').update(fs.readFileSync(f)).digest('hex'),digest=x=>crypto.createHash('sha256').update(JSON.stringify(x)).digest('hex');
const definitions=require('./definitions.cjs');
const START='2023-01-03';
const DEFAULT='split_day_h5_single_base';
const reasonLabels={daily_attempt_used:'Daily attempt already used',split_factor_conflict:'Conflicting split factors',admitted:'Modeled entry',score_below_60:'Distress score below 60',score_unknown:'Point-in-time score unavailable',common_maturity_excluded:'Final 20-session maturity window',missing_entry:'Entry price unavailable',missing_liquidity:'Prior liquidity history incomplete',issuer_already_open:'Issuer already open',ssr_restricted:'SSR restriction',ssr_unknown:'SSR state unknown',maximum_open_names:'Open-name limit occupied',risk_or_margin_capacity:'Risk or margin capacity exhausted',zero_whole_share_capacity:'No whole share fits capacity'};
const pinned={
  features:'2b5d045d122927c6ae9b51e9428c221f61360eeaf2ec81c39fc78a44988706dc',
  events:'c81afa537145a12befe573434c033e943771176cad31d827619622ebf6631a07',
  actions:'4470658051f5767037e49ef89fec5f47a67c3a714ff8317dac4539f9ea82f40b',
  scores:'6146d8a0fa3b962c973776c8fa08be11f8906c1fa446c9d4c7165ef74320dd18',
};
// Independent December 16 replay. Dollars are rounded only for the cross-check.
const controls={
  split_day_h5_single_base:[62,62,9015.29,641.75],
  split_day_h5_single_stress:[62,62,7045.98,701.43],
  split_day_h5_range_base:[80,80,-6762.55],
  split_day_h5_range_stress:[80,80,-8894.85],
  split_day_h5_score_base:[105,97,14336.77,1518.99],
  split_day_h5_score_stress:[105,97,10837.14,1586.88],
  split_day_h5_fixed_base:[105,97,10507.26,1516.64],
  split_day_h5_fixed_stress:[105,97,7824.04,1583.60],
  split_day_h1_fixed_stress:[101,101,-1358.09],
};
function build(){
 fs.mkdirSync(OUT,{recursive:true});
 const bindings=Object.fromEntries(Object.entries(inputs).map(([k,file])=>[k,sha(file)]));
 for (const [k,hash] of Object.entries(pinned)) assert.equal(bindings[k],hash,'Changed input '+k);
 const codeFiles=['engine.cjs','export.cjs','definitions.cjs','universe.cjs','disclosures.py',
   '../../../dashboard/cloudflare/reverse-split-live/repeat-score.mjs'].map(n=>path.join(__dirname,n));
 const version=digest({bindings,code:codeFiles.map(sha),snapshot,default:DEFAULT});
 const ctx=B.load(),events=new Map(ctx.events.map(e=>[e.id,e]));
 const files=[],models=[],validation=[];
 function save(file,doc){const text=JSON.stringify(doc)+'\n';fs.writeFileSync(path.join(OUT,file),text);return {file,sha256:crypto.createHash('sha256').update(text).digest('hex'),bytes:Buffer.byteLength(text)};}
 function historyFor(r){const at=Date.parse(r.decision_at),ds=new Map();for(const e of ctx.catalogue.filter(x=>x.issuer===r.issuer&&x.ex_date<r.event_date&&x.ex_date<r.day&&x.available_at&&Date.parse(x.available_at)<=at&&['primary_schedule_matched','structured_corporate_action'].includes(x.verification)&&x.ratio>0&&x.ratio<1))ds.set(e.ex_date,{date:e.ex_date,known_at:e.available_at,ratio:e.ratio,source_url:e.source_url||e.source?.url||null,basis:e.verification});for(const e of ctx.events.filter(x=>x.family==='split'&&x.issuer===r.issuer&&x.event_date<r.event_date&&x.event_date<r.day&&Date.parse(x.known_at)<=at))if(!ds.has(e.event_date))ds.set(e.event_date,{date:e.event_date,known_at:e.known_at,ratio:1/e.features.ratio,source_url:e.source_url,basis:'provider_completed_action'});return [...ds.values()].sort((a,b)=>a.date.localeCompare(b.date));}
 function trade(p){const e=events.get(p.id),fin=p.recovery?{period:p.score_period,status:'scored',source_url:p.source_url}:e?.financials||{},covers=p.executions.filter(x=>x.phase==='cover'),cash=S.sum(p.cashflows.map(x=>x.amount)),net=cash-p.open_liability;if(Math.abs(net-p.pnl)>.01)throw new Error('Trade cash ledger mismatch');const evidence=(fin.evidence||[]).map(x=>({tag:x.tag,start:x.start||null,end:x.end,filed:x.filed,accession:x.accn,value:x.val}));return {id:p.id,score_multiplier:p.sizing_audit.score_multiplier,score_freeze_at:p.score_freeze_at||null,signal_count:p.signal_count??null,coverage_source:p.recovery||'provider',ticker:p.ticker,company:p.name,issuer:p.issuer,source_url:p.source_url,event_date:p.event_date,known_at:p.known_at,decision_at:p.decision_at,entry_date:p.day,planned_exit:p.planned_exit,exit_date:p.closed||null,last_cover:p.last_cover||null,loan_return_dates:p.pending_returns.map(x=>x.day),ordinal:p.ordinal,split_multiple:p.multiple,score:p.score,score_period:fin.period||null,score_currency:fin.currency||null,score_status:fin.status,score_source_url:fin.source_url||null,score_source_sha256:fin.source_sha256||null,evidence,prior_splits:historyFor(p),signals:p.signals,
   target:p.raw_target||25000,entry_reference_price:p.entry_price,entry_fill:p.entry_fill,entry_shares:p.entry_units,entry_notional:p.entry_reference_notional,entry_proceeds:p.entry_proceeds,equivalent_cover_fill_entry_basis:covers.length?-p.covers/S.sum(covers.map(x=>x.entry_basis_units)):null,gross_pnl:p.gross_pnl,execution_cost:p.execution_cost,commission_and_fees:-p.fees,borrow_cost:-p.borrow,borrow_days:p.borrow_days,net_pnl:p.pnl,net_return:p.net_return,remaining_entry_basis_units:p.units,remaining_nominal_shares:p.units/p.factor,remaining_loan_entry_basis_units:p.loan_units,open_liability:p.open_liability,price_factor:p.factor,last_price_date:p.last_mark,stale_sessions:p.stale_sessions,identity_unresolved:!!p.identity_unresolved,action_conflict:!!p.action_conflict,overdue:!!p.overdue,...(p.stop_due?{stop_day:p.stop_due,exit_basis:p.exit_price_basis}:{}),fractional_cover_assumption:covers.some(x=>Math.abs(x.nominal_shares-Math.round(x.nominal_shares))>1e-8),max_daily_bar_adverse_price_return:p.max_adverse_price_return,status:p.units<=1e-9?'modeled_closed':'unresolved',sizing:p.sizing_audit,executions:p.executions,cashflows:p.cashflows,position_marks:p.position_marks};}
 try {
 const pools=expand(ctx,read(inputs.features).filter(r=>r.day>=START));
 assert.equal(ctx.prices.last,'2026-10-12');
 for(const [timing,pool] of Object.entries(pools)) {
  const selected=pool.filter(r=>r.ordinal>=2 && r.scored && scoreMultiplier(r.score)!==null);
  const grid={score:[1,5,10,20],fixed:[1,5,10,20]};
  if(timing==='split_day')Object.assign(grid,{single:[1,4,5,7],range:[5]});
  for(const [mode,horizons] of Object.entries(grid)) for(const h of horizons) for(const cost of ['lower_cost','base','stress']){
   const id=`${timing}_h${h}_${mode}_${cost}`;
   const single=h===1||mode==='single'||mode==='range';
   const options={...M.options('constrained',h,cost),financial:'scored',scoredRepeats:true,
     scoreSizing:mode!=='fixed',singleAttempt:single,
     ...(mode==='range'?{stopHighFraction:.20}:{}),
     ...(single?{maximumNames:1,target:10000}:{})};
   const result=S.normalise(E.replay({...ctx,candidates:selected},options),START);
   const summary=M.metrics(result);
   summary.entry_days=new Set(result.positions.map(p=>p.day)).size;
   summary.active_months=new Set(result.positions.map(p=>p.day.slice(0,7))).size;
   summary.boosted_entries=result.positions.filter(p=>p.sizing_audit.score_multiplier>1).length;
   if (single) {
     assert.equal(summary.entry_days,summary.entered);
     assert.ok(result.daily.every(d=>d.names<=1));
     assert.ok(result.positions.every(p=>p.entry_reference_notional<=10000));
   }
   if(mode==='range')summary.range_triggers=result.positions.filter(p=>p.stop_due).length;
   if (controls[id]) {
     const [trades,days,net,dd]=controls[id];
     assert.equal(summary.entered,trades,id);
     assert.equal(summary.entry_days,days,id);
     assert.ok(Math.abs(summary.net_pnl-net)<.005,id+' net '+summary.net_pnl);
     if (dd) assert.ok(Math.abs(-summary.max_drawdown_dollars-dd)<.005,id+' drawdown '+summary.max_drawdown_dollars);
     validation.push({id,delta:Math.abs(summary.net_pnl-net)});
   }
   const decisions=new Map(result.decisions.map(d=>[d.id,d]));
   const audit=pool.map(r=>{
     const reason=!r.scored||scoreMultiplier(r.score)===null?'score_unknown':decisions.get(r.id)?.reason;
     assert.ok(reason,id+' missing decision '+r.id);
     return {id:r.id,ticker:r.ticker,company:r.name,issuer:r.issuer,event_date:r.event_date,known_at:r.known_at,
       decision_at:r.decision_at,entry_date:r.day,ordinal:r.ordinal,score:r.score,
       score_period:r.score_period||events.get(r.id)?.financials?.period||null,
       score_multiplier:reason==='score_unknown'?null:options.scoreSizing?scoreMultiplier(r.score):1,
       coverage_source:r.recovery||'provider',reason,reason_label:reasonLabels[reason]||reason,source_url:r.source_url};
   });
   assert.equal(audit.filter(r=>r.reason==='admitted').length,result.positions.length);
  const trades=result.positions.map(trade);if(Math.abs(S.sum(trades.map(t=>t.net_pnl))-summary.net_pnl)>.01)throw new Error('Trade total mismatch');const gains=trades.filter(t=>t.net_pnl>0),losses=trades.filter(t=>t.net_pnl<0),entryDollars=S.sum(trades.map(t=>t.entry_notional));summary.fractional_cover_assumptions=trades.filter(t=>t.fractional_cover_assumption).length;summary.mean_trade_net_pnl=S.mean(trades.map(t=>t.net_pnl));summary.median_trade_net_pnl=S.quant(trades.map(t=>t.net_pnl),.5);summary.average_winner=S.mean(gains.map(t=>t.net_pnl));summary.average_loser=S.mean(losses.map(t=>t.net_pnl));summary.breakeven_trades=trades.length-gains.length-losses.length;summary.exposure_weighted_net_return=entryDollars?summary.net_pnl/entryDollars:null;
  let peak=0;const daily=result.daily.map(d=>{peak=Math.max(peak,d.pnl);return {date:d.date,pnl:d.pnl,change:d.change,drawdown:d.pnl-peak,exposure:d.exposure,margin:d.margin,open_names:d.names,liability:d.liability,stale_liability:d.stale};});const counts=Object.fromEntries([...S.grouped(audit,r=>r.reason)].map(([k,rs])=>[k,rs.length]));const file=save(id+'.json',{schema:'reverse_split_strategy.scenario.v1',dataset_version:version,id,timing,h,mode,cost,options,summary,screening_counts:counts,candidates:audit,trades,daily,monthly:result.summary.common_monthly,entry_years:result.summary.entry_years,reconciliation:{trade_sum:S.sum(trades.map(t=>t.net_pnl)),account_net:summary.net_pnl,delta:0,all_cash_ledgers_reconcile:true},research_only:true,authority:'none'});files.push(file);models.push({id,timing,h,mode,cost,summary,screening_counts:counts,file:file.file,sha256:file.sha256,bytes:file.bytes});}
 }
 assert.equal(validation.length,Object.keys(controls).length);
 const assumptions=[
   ['universe','US reverse splits from January 2023. The split-day pool adds verified earlier announcements and common-share actions with matching SEC issuer, symbol, date and ratio. Conflicting split factors, near-duplicates and unverified terms cannot add positions. Comparisons at other times use their own original disclosure coverage.'],
 ['repeat_count','At least the second documented split for the same SEC issuer, using distinct prior effective dates and source availability before entry. This is a lower bound on lifetime splits.'],
   ['financial_score','Any valid distress score from 0 to 100 qualifies. The score uses at least three supported signals. Filings must be available by the decision time and the period must be at most 200 days old. Missing data exclude the candidate.'],
   ['score_sizing','A score below 50 uses 1×. Starting at 50, 60 and 70 the weights are 1.25×, 1.5× and 2×. Each weight scales the 0.25% equity budget and both 1% volume limits at entry. Fixed sizing holds them at 1×. The cover cap stays at 1%.'],
   ['capacity','The reference account starts with $1 million. Each entry is limited to whole shares, 1% remaining gross exposure across the portfolio, a share of trailing 20-session ADV and recorded entry-day volume, and 80% equity in modeled margin. Full-day volume is a retrospective capacity estimate.'],
   ['timing','The default enters at the first split-adjusted open if known more than five minutes earlier. Announcement timing uses filing date plus one Eastern day before the action. The post-split comparison starts after split day. Each is an independent replay.'],
   ['holding','The default admits one name at the split-adjusted open. Entry is session one. The target cover is the fifth session close. Partial covers can take longer and keep the slot occupied. Compare one, four or seven sessions on the same basis.'],
   ['single_name','One-name paths allow one attempt per date, ordered by disclosure time. The wider comparisons allow three names and a $25,000 outer target beyond one session. The score bands set ceilings of $5,000, $6,250, $7,500 and $10,000. Fixed sizing uses $10,000. Daily opens cannot reproduce live arrival times, displayed quotes, intraday stops or borrow approval.'],
   ['live_limits','The current NY4 pilot requires same-session cover and an owner arm. Its pre-split entry and adverse stop differ from the five-session study. No simulation authorizes orders.'],
   ['stop','The default has no price stop or profit target. The separate 20% sensitivity uses the daily high and the worse of the threshold or opening price, then later opens for residual shares. Daily data cannot verify the order of prints or executable fills.'],
 ['modeled_margin','Per nominal share, the frozen replay reserves max(price, max($2.50, price)) below $5 and max(price, $5, 30% of price) at or above $5. Multiply by remaining nominal shares, then sum positions. Very low pre-split prices can therefore require many times short notional. This is the inherited research reserve, not verified broker margin. The funded-performance diagnostic requires the peak to stay at or below $800,000 against the $1m reference.'],
 ['SSR','Restricted or unknown SSR entries are excluded. An unrestricted historical status still does not prove an approved locate or actual fill.'],
 ['prices','Cached official opening and closing references with nominal share quantities. Mechanical split factors adjust quantity and price inversely; a split itself creates no P&L. Per-trade marks are derived ledger entries, not executable quotes.'],
   ['execution_cost','Round-trip execution costs are 1% in the lower case, 1.72% at base and 4.25% under stress. Half applies on each side. Entry shares above the original liquidity cap incur another 1% of their reference value.'],
 ['borrow','Lower/base/stress APR 20%/50%/150%, ACT/360 on nominal shares × ceil(102% × prior closing nominal price), across modeled settled calendar days; at least one billed day. These are sensitivities, not historical loan invoices.'],
 ['settlement','Inherited exchange-session settlement proxy: T+2 before 2024-05-28, T+1 thereafter. Calendar-day accrual includes weekends. Bank-only settlement holiday and actual loan-return differences require reconciliation.'],
 ['commissions','Per modeled execution: min(max($0.005/share, $1), 1% of execution value), plus the dated SEC Section 31 and FINRA TAF schedules and the inherited per-share allowance. Every child cover is charged separately.'],
   ['fractional_shares','Covers require whole nominal shares. Fractional remnants continue to occupy capacity and accrue costs.'],
 ['missing_prices','After a gap of more than seven calendar days, security continuity is unresolved and later ticker prints are not automatically trusted. Admitted obligations remain marked. No future price availability is an entry filter.'],
   ['maturity','The same final 20-session exclusion applies across holding periods, using the original event anchor or the split session for recovered disclosures.'],
 ['omitted_costs','Actual locate charges, recalls, forced buy-ins, dividends, corporate-action cash adjustments, proceeds interest, taxes and operating overhead are not fully observed and are omitted.'],
 ['metrics','Dollar marked P&L and daily closing drawdown include idle sessions and retained liabilities. Sharpe uses modeled daily P&L with zero cash benchmark; it is conditional historical research. Any CAGR/Calmar refers to the stated $1m reference, not an actual account, and is suppressed on unresolved/breached paths. Intraday drawdown is unobserved.'],
   ['validation','Exploratory historical data. No independent forward validation, approved locates or actual historical fills are available.'],
 ].map(([id,description])=>({id,description}));
 const summaryFile=save('summary.json',{
   schema:'reverse_split_strategy.summary.v1',dataset_version:version,as_of:ctx.prices.last,window_start:START,
   strategy_id:'reverse_split_scored_repeats.v2',title:'Repeat reverse splits',selected_by_user:'2026-12-16',
   default_id:DEFAULT,default_settings:{timing:'split_day',h:5,mode:'single',cost:'base'},
   rules:{minimum_ordinal:2,minimum_distress_score:0,minimum_signals:3,maximum_financial_age_days:200,
     score_bands:SCORE_BANDS,screen_version:SCREEN.id,entry_latency_minutes:5,entry_clock:'09:30 America/New_York',
     stop:null,profit_target:null,default_hold_sessions:5,default_maximum_names:1,default_maximum_notional:10000,name_fraction:.0025,participation:.01,extra_entry_cost:.01},
   models,assumptions,...definitions,cost_cases:E.CASES,
   fee_schedule:{SEC_rate_units:'Dollars per $1 million of sale value, rate selected by modeled sale settlement date',TAF_basis:'Sale-side charge selected by trade date; per-execution share cap',per_share_allowance:.000003,rounding:'Round total fee upward to the next cent, per modeled execution',TAF_sale_schedule:[{start:'2022-01-01',per_share:.000130,cap:6.49},{start:'2023-01-01',per_share:.000145,cap:7.27},{start:'2024-01-01',per_share:.000166,cap:8.3},{start:'2026-01-01',per_share:.000195,cap:9.79},{start:'2026-10-01',end:'2026-12-31',per_share:0,cap:0}],commission_per_share:.005,minimum:1,maximum_notional_fraction:.01,settlement_based_SEC_schedule:[['2020-02-18',22.1],['2021-02-25',5.1],['2022-05-14',22.9],['2023-02-27',8],['2024-05-22',27.8],['2025-05-14',0],['2026-04-04',20.6]],source:'Inherited frozen replay fee schedule; research assumptions'},
   reason_labels:reasonLabels,sources:[{label:'SEC reverse-stock-split explanation',url:'https://www.investor.gov/introduction-investing/investing-basics/glossary/reverse-stock-splits'},{label:'IBKR borrow collateral calculation',url:'https://www.ibkrguides.com/reportingreference/reportguide/borrowfeedetails_default.htm'},{label:'SEC stop-order execution explanation',url:'https://www.investor.gov/introduction-investing/general-resources/news-alerts/alerts-bulletins/investor-bulletins-15'}],
   evidence:{actual_broker_fills:0,approved_historical_locates:0,exact_press_release_timestamps:0,forward_validation:'not established'},
   validation:{scenario_reproductions:validation.length,maximum_net_delta:Math.max(...validation.map(x=>x.delta)),
     trade_and_cash_reconciliations:'all passed'},research_only:true,authority:'none',
 });
 save('manifest.json',{schema:'reverse_split_strategy.manifest.v1',dataset_version:version,summary:summaryFile,
   scenarios:files,source_bindings:{snapshot,...bindings,exporter_sha256:sha(__filename),audit_engine_sha256:sha(codeFiles[0])},
   research_only:true,authority:'none'});
 console.log(JSON.stringify({dataset_version:version,scenarios:models.length,validated:validation.length,
    bytes:files.reduce((n,f)=>n+f.bytes,0),largest:Math.max(...files.map(f=>f.bytes))}));
 for (const entry of models.filter(m=>m.timing==='split_day'&&m.h<=5&&m.cost!=='lower_cost')) {
   const s=entry.summary;
   console.log(entry.id,s.entered,s.entry_days,s.net_pnl,s.max_drawdown_dollars,s.overdue_positions,s.open_positions);
 }
 }finally{ctx.prices.close();}
}
module.exports={build,OUT};if(require.main===module)build();
