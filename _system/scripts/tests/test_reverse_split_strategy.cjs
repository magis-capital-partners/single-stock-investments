'use strict';
const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),crypto=require('node:crypto');
const context={module:{exports:{}},console,URL,TextEncoder,TextDecoder,crypto:crypto.webcrypto};context.globalThis=context;vm.createContext(context);vm.runInContext(fs.readFileSync('dashboard/reverse-split-strategy.js','utf8'),context);const api=context.module.exports;
test('untrusted company names and filing strings are escaped',()=>{assert.equal(api.esc('<img src=x onerror="bad()">'),'&lt;img src=x onerror=&quot;bad()&quot;&gt;');});
test('CSV retains numeric losses and neutralizes text formulas',()=>{const csv=api.csv([{ticker:'=HYPERLINK("x")',company:'a,b',net_pnl:-12.5}]);assert.ok(csv.includes("\"'=HYPERLINK"));assert.ok(csv.includes('"a,b"'));assert.ok(csv.includes('"-12.5"'));});
test('metric units distinguish annual borrow percentages and dollar outcomes',()=>{assert.equal(api.formatMetric('break_even_borrow_apr',2.397269),'239.73%');assert.equal(api.formatMetric('top5_issuer_profit_share',.6797),'67.97%');assert.equal(api.formatMetric('worst_trade',-7202.05),'−$7,202.05');assert.equal(api.formatMetric('mean_monthly_since_first_entry',2129.35),'$2,129.35');assert.equal(api.formatMetric('conditional_profit_to_drawdown',4.487068),'4.4871');assert.equal(api.formatMetric('settlement_tail_accrual',1.5),'$1.50');assert.equal(api.formatMetric('cagr',null),'Unavailable');});
test('charts handle empty, zero and negative observations without invalid SVG',()=>{assert.match(api.chart([],'pnl','empty'),/No marked observations/);for(const points of [[{date:'2024',pnl:0}],[{date:'2024',pnl:-10},{date:'2025',pnl:4}]]){const html=api.chart(points,'pnl','net trading P&L');assert.ok(!html.includes('NaN'));assert.match(html,/role="img"/);assert.match(html,/aria-label="net trading P&amp;L"/);}});
test('snapshot fetch rejects traversal and mixed builds',async()=>{await assert.rejects(api.checked('../private.json'),/Invalid strategy/);context.fetch=async()=>({ok:true,arrayBuffer:async()=>new TextEncoder().encode('{"a":1}').buffer});await assert.rejects(api.checked('summary.json','bad'),/different builds/);});
test('strategy routes consolidate retired Shorts before the shared workbench router',()=>{const html=fs.readFileSync('dashboard/index.html','utf8'),start=html.indexOf('function parseRouteFromHashString(hash) {'),end=html.indexOf('function parseRouteFromHash()',start),source=html.slice(start,end);const routeContext={StrategyWorkbench:{parseRoute:()=>{throw Error('Retired route reached the shared router');}}};vm.createContext(routeContext);vm.runInContext(source,routeContext);
for(const [old,section] of [['#/ideas/short-alpha/backtest','research'],['#/ideas/short-alpha/announcement','research'],['#/ideas/short-alpha/forward','live'],['#/strategies/systematic-shorts/research','research'],['#/strategies/systematic-shorts/risk','assumptions'],['#/strategies/systematic-shorts/overview','overview'],['#/ideas/short-alpha?buyback=TEST','overview'],['#/short-alpha','overview']]){const r=routeContext.parseRouteFromHashString(old);assert.equal(r.view,'reverse-split-strategy');assert.equal(r.reverseSplitStrategySection,section);}
routeContext.StrategyWorkbench.parseRoute=()=>null;for(const section of ['overview','trades','research','live','execution','metrics','assumptions','comparisons','screen','provenance']){const r=routeContext.parseRouteFromHashString('#/strategies/reverse-split/'+section);assert.equal(r.view,'reverse-split-strategy');assert.equal(r.reverseSplitStrategySection,section);}assert.match(html,/data-view="reverse-split-strategy"/);assert.match(html,/reverse-split-strategy\.css/);assert.match(html,/reverse-split-strategy\.js/);assert.doesNotMatch(html,/data-view="(?:short-alpha|systematic-shorts)"/);assert.doesNotMatch(html,/<script src="(?:short-profit-program|short-framework-viz|third-plus-[^"]+)\.js/);const registry=JSON.parse(fs.readFileSync('dashboard/display-registry.json','utf8')),live=registry.views.find(r=>r.path==='#/strategies/reverse-split/live');assert.equal(live.frozen,false);assert.equal(live.module,'reverse-split-live.js');});
test('curated research retains announcement comparisons and only relevant filters with verified inputs',()=>{const root='dashboard/data/reverse_split_research/',m=JSON.parse(fs.readFileSync(root+'manifest.json','utf8')),raw=fs.readFileSync(root+m.file);assert.equal(crypto.createHash('sha256').update(raw).digest('hex'),m.sha256);const d=JSON.parse(raw),a=d.announcement;assert.equal(d.authority,'none');assert.equal(a.cases.length,4*3*3*17);assert.deepEqual([...new Set(a.cases.map(r=>r.ordinal))].sort(),['all','first','second','third_plus']);assert.deepEqual([...new Set(d.filter_cases.map(r=>r.h))].sort((a,b)=>a-b),[1,5,10,20]);assert.ok(!a.arms.some(r=>r.requires.some(s=>/rally|weak/.test(s))));for(const r of a.cases){assert.ok(r.signal_pass+r.signal_unknown<=r.candidates);assert.ok(r.feature_covered<=r.candidates);assert.ok(Number.isFinite(r.summary.pnl_without_price_imputation));}assert.ok(d.third_plus.primary.every(r=>['baseline','score60','S1','S2','S3','S4','C1'].includes(r.arm)));assert.equal(d.third_plus.signals.length,4);const selected=d.filter_cases.find(r=>r.h===5&&r.timing==='announcement'&&r.mode==='raw_target'&&r.cost==='base'&&r.rule==='o2_no_veto_no_cash_gate_no_dilution');assert.equal(selected.summary.entered,21);assert.ok(Math.abs(selected.summary.net_pnl-85174.31069869363)<.01);});
test('all 54 archived scenarios verify and reconcile every trade and cash flow',()=>{const root='dashboard/data/reverse_split_strategy/',manifest=JSON.parse(fs.readFileSync(root+'legacy.manifest.json','utf8')),hash=file=>crypto.createHash('sha256').update(fs.readFileSync(root+file)).digest('hex');assert.equal(manifest.scenarios.length,54);assert.equal(hash(manifest.summary.file),manifest.summary.sha256);const doc=JSON.parse(fs.readFileSync(root+manifest.summary.file,'utf8'));assert.equal(doc.default_id,'announcement_h5_raw_target_base');assert.equal(doc.rules.minimum_ordinal,2);assert.equal(doc.rules.minimum_distress_score,60);assert.equal(doc.rules.stop,null);assert.equal(doc.authority,'none');assert.equal(doc.models.length,54);assert.equal(doc.production_policy_changed,false);
 for(const part of manifest.scenarios){assert.equal(hash(part.file),part.sha256,part.file);const raw=fs.readFileSync(root+part.file,'utf8');assert.ok(!/C:[\\/]|THETADATA_API_KEY|account_id|clientId/.test(raw),'private host/broker field published');const d=JSON.parse(raw);assert.equal(d.dataset_version,doc.dataset_version);assert.equal(d.trades.length,d.summary.entered);assert.ok(Math.abs(d.trades.reduce((a,t)=>a+t.net_pnl,0)-d.summary.net_pnl)<.01);assert.equal(d.candidates.filter(r=>r.reason==='admitted').length,d.trades.length);if(!d.summary.funded_performance_valid){assert.equal(d.summary.cagr,null);assert.equal(d.summary.calmar,null);}for(const t of d.trades){assert.ok(t.score>=60&&t.ordinal>=2);assert.ok(t.evidence.every(e=>e.filed<t.entry_date));assert.ok(t.executions.length>=1);assert.ok(Math.abs(t.cashflows.reduce((a,x)=>a+x.amount,0)-t.open_liability-t.net_pnl)<.01);assert.ok(Math.abs(t.gross_pnl-t.execution_cost-t.commission_and_fees-t.borrow_cost-t.net_pnl)<.01);}}
 const d=JSON.parse(fs.readFileSync(root+doc.default_id+'.json','utf8'));assert.equal(d.trades.length,21);assert.equal(d.summary.issuers,20);assert.ok(Math.abs(d.summary.net_pnl-85174.31069869363)<.01);assert.ok(d.summary.peak_margin>6000000);assert.equal(d.summary.funded_performance_valid,false);assert.ok(d.summary.fractional_cover_assumptions>0);
 const settings=new Set(['ordinal','financial','fastStats','causalCarry','target','horizon','cost','cap','ssrMode','startDate','nav','maximumNames','funnel','common_monthly','entry_years']);for(const k of Object.keys(d.summary))assert.ok(settings.has(k)||doc.metric_definitions[k],'undocumented metric: '+k);assert.equal(doc.score_method.signals.length,6);assert.match(doc.score_method.limitations,/not all component scores/);assert.equal(doc.fee_schedule.per_share_allowance,.000003);assert.equal(doc.fee_schedule.TAF_sale_schedule.length,5);
});

test('expanded ledgers reconcile to the registered score tiers, limits and reference results',()=>{
 const root='dashboard/data/reverse_split_strategy/';
 const read=file=>JSON.parse(fs.readFileSync(root+file,'utf8'));
 const manifest=read('manifest.json'), doc=read(manifest.summary.file);
 const {scoreMultiplier,SCORE_BANDS,SCREEN}=require('../../../dashboard/cloudflare/reverse-split-live/repeat-score.mjs');
 assert.equal(doc.default_id,'split_day_h5_single_base');
 assert.equal(doc.rules.minimum_ordinal,2);
 assert.equal(doc.rules.minimum_distress_score,0);
 assert.equal(doc.rules.screen_version,SCREEN.id);
 assert.deepEqual(doc.rules.score_bands,SCORE_BANDS);
 assert.equal(doc.models.length,87);
 assert.equal(manifest.scenarios.length,87);
 assert.equal(doc.authority,'none');
 for(const m of doc.models){
   const raw=fs.readFileSync(root+m.file,'utf8'), d=JSON.parse(raw);
   assert.equal(crypto.createHash('sha256').update(raw).digest('hex'),m.sha256);
   assert.ok(!/C:[\\/]|THETADATA_API_KEY|account_id|clientId/.test(raw));
   assert.deepEqual(d.summary,m.summary);
   assert.equal(d.trades.length,d.summary.entered);
   assert.equal(new Set(d.trades.map(t=>t.entry_date)).size,d.summary.entry_days);
   assert.equal(d.candidates.filter(c=>c.reason==='admitted').length,d.trades.length);
   assert.ok(d.candidates.every(c=>c.ordinal>=2 && (c.reason!=='admitted'||Number.isFinite(c.score))));
   if(d.options.singleAttempt) assert.equal(d.summary.entry_days,d.trades.length);
   for(const t of d.trades){
     const weight=m.mode!=='fixed'?scoreMultiplier(t.score):1;
     assert.ok(t.score>=0 && t.score<=100 && t.ordinal>=2 && weight);
     assert.equal(t.score_multiplier,weight);
     assert.ok(t.evidence.every(e=>e.filed<t.entry_date));
     const days=(Date.parse(t.entry_date)-Date.parse(t.score_period))/86400000;
     assert.ok(days>=0 && days<=200,t.id);
     assert.ok(t.entry_shares<=Math.min(t.sizing.prior_ADV_whole_share_cap,t.sizing.recorded_volume_whole_share_cap));
     assert.ok(t.entry_notional<=t.sizing.marked_equity*.0025*weight+1e-6);
     assert.equal(t.sizing.cover_participation,.01);
     assert.equal(t.sizing.entry_participation,.01*weight);
     if(d.options.singleAttempt)assert.ok(t.entry_notional<=(d.mode!=='fixed'?5000*weight:10000));
     const spread=doc.cost_cases[d.cost].execution/2+.01*t.sizing.shares_above_original_liquidity/t.entry_shares;
     assert.ok(Math.abs(t.entry_fill-t.entry_reference_price*(1-spread))<1e-7);
     assert.ok(Math.abs(t.cashflows.reduce((a,c)=>a+c.amount,0)-t.open_liability-t.net_pnl)<.01);
   }
 }
 const primary=read(doc.default_id+'.json');
 assert.equal(primary.summary.funnel.selected,230);
 assert.equal(primary.trades.length,62);
 assert.equal(primary.summary.entry_days,62);
 assert.ok(primary.trades.some(t=>t.score<60));
 assert.ok(primary.trades.some(t=>t.coverage_source!=='provider'));
 assert.equal(primary.summary.net_pnl.toFixed(2),'9015.29');
 assert.equal(primary.summary.overdue_positions,19);
 assert.ok(primary.daily.every(d=>d.open_names<=1));
 assert.ok(primary.trades.every(t=>t.event_date===t.entry_date&&Date.parse(t.known_at)<Date.parse(t.decision_at)&&!t.stop_day));
 assert.equal(read('split_day_h5_single_stress.json').summary.net_pnl.toFixed(2),'7045.98');
 const stopped=read('split_day_h5_range_base.json');
 assert.equal(stopped.summary.net_pnl.toFixed(2),'-6762.55');
 assert.equal(stopped.trades.filter(t=>t.stop_day).length,51);
 assert.equal(read('split_day_h5_score_base.json').summary.net_pnl.toFixed(2),'14336.77');
 assert.equal(read('split_day_h5_score_stress.json').summary.net_pnl.toFixed(2),'10837.14');
 assert.equal(read('split_day_h1_score_stress.json').summary.net_pnl.toFixed(2),'-655.68');
});
