'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '../../..');
const read = file => fs.readFileSync(path.join(root,file),'utf8');
const serial = JSON.parse(read('dashboard/data/serial_acquirers.json'));

async function harness() {
  const context = {window:{}, navigator:{languages:['en-US']}, Date, Intl, Map, Set, URLSearchParams,
    fetch:async url=>({ok:true,json:async()=>JSON.parse(read('dashboard/'+url))})};
  vm.createContext(context);
  for (const name of ['ui-format.js','valuation-viz.js','compounders.js']) vm.runInContext(read('dashboard/'+name),context);
  await context.window.Compounders.load();
  return context.window.Compounders;
}

test('review status follows the live quote gate and never converts a screen into a current return', async()=>{
  const roster={companies:[{ticker:'TEST',name:'Example',group:'one',review:{
    screen_status:'available',route:'parent_book_value',screen_as_of:'2026-12-14',
    next_check:'Cash <script>unsafe</script>',quarter:{period:'2027-01-01',status:'pending',as_of:'2026-12-14'}
  }}],groups:[]};
  const ctx={window:{},navigator:{languages:['en-US']},Date,Intl,Map,Set,URLSearchParams,
    fetch:async()=>({ok:true,json:async()=>roster})};
  vm.createContext(ctx);
  for (const name of ['ui-format.js','valuation-viz.js','compounders.js']) vm.runInContext(read('dashboard/'+name),ctx);
  const c=ctx.window.Compounders, viz=ctx.window.ValuationViz;
  await c.load();
  const d={calculation_status:'available',research_return_available:true,model_level:'screening_grade',
    market_sync:{status:'verified',valid_until:'2099-12-31'},value_per_share:{base:100},
    forward_return_at_price_pct:{base:11.5}};
  const record={ticker:'TEST',valuation_decision:d};
  assert.equal(viz.progressRow(record).review,'automatic');
  d.model_level='stock_specific';
  d.economic_review_status='passed';
  assert.equal(viz.progressRow(record).review,'reviewed');
  d.market_sync.valid_until='2000-01-01';
  assert.equal(viz.progressRow(record).review,'stale');
  const html=c.reviewPanel(record);
  assert.match(html,/Prior review · update due/);
  assert.match(html,/Parent book value screen/);
  assert.match(html,/Pending as of/);
  assert.match(html,/No observations for this company/);
  assert.match(html,/&lt;script&gt;/);
  assert.doesNotMatch(html,/<script>|11.5%/);
  assert.equal(c.rows([record])[0].irr,null);
  d.economic_review_status='revision_required';
  assert.equal(viz.progressRow(record).review,'withheld');
  assert.equal(c.reviewPanel({ticker:'UNKNOWN'}),'');
});

test('both universes reach coverage without replacing existing research or publishing invented returns', async()=>{
  const c = await harness();
  const prior = {ticker:'CSU', company:'Original', valuation_decision:{return_publishable:false}, owned:{role:'long'}};
  const coverage = [prior]; c.mergeCoverage(coverage); c.mergeCoverage(coverage);
  assert.equal(coverage[0],prior);
  assert.equal(new Set(coverage.map(r=>r.ticker)).size,coverage.length);
  assert.equal(c.rows(coverage,'serial-acquirers',true).length,141);
  assert.equal(c.rows(coverage,'compounders',true).length,46);
  for (const r of coverage.slice(1)) {
    assert.equal(r.valuation_decision.return_publishable,false);
    assert.equal(r.valuation_decision.model_level,'unmodeled');
    assert.equal(r.owned,undefined);
  }
  assert.equal(c.member('TOI'),undefined);
  assert.equal(c.member('BG'),undefined);
  assert.equal(c.member('CMG'),undefined);
});

test('global market and search results intersect the selected universe',async()=>{
  const c = await harness(), coverage=[]; c.mergeCoverage(coverage);
  const swedish = coverage.filter(r=>r.market==='SE');
  const rows = c.rows(swedish,'serial-acquirers',true);
  assert.equal(rows.length,serial.companies.filter(r=>r.market==='SE').length);
  assert.ok(rows.every(r=>r.record.market==='SE'));
  assert.equal(c.rows(coverage.filter(r=>r.ticker==='TOI'),'serial-acquirers',true).length,0);
  assert.deepEqual(Array.from(c.rows(coverage.filter(r=>r.company.includes('Sunbelt')),'serial-acquirers',true),r=>r.ticker),['SUNB']);
});

test('the two views retain separate group controls and correct company routes',async()=>{
  const c = await harness(), coverage=[]; c.mergeCoverage(coverage);
  const events={};
  const host={isConnected:true,hidden:false,dataset:{},innerHTML:'',querySelector:selector=>({addEventListener:(_event,fn)=>{events[selector]=fn;}})};
  await c.mount(host,coverage,null,'serial-acquirers');
  assert.match(host.innerHTML,/Serial acquirers/);
  events['[data-comp-group]']({target:{value:'banks'}});
  assert.match(host.innerHTML,/14 of 141 companies/);
  assert.match(host.innerHTML,/#\/research\/serial-acquirers\/FCNCA/);
  await c.mount(host,coverage,null,'compounders');
  assert.match(host.innerHTML,/Quality compounders/);
  assert.match(host.innerHTML,/46 of 46 companies/);
  assert.match(host.innerHTML,/#\/research\/compounders\/MA/);
  await c.mount(host,coverage,null,'serial-acquirers');
  assert.match(host.innerHTML,/14 of 141 companies/);
  c.reset(); await c.mount(host,coverage,null,'serial-acquirers');
  assert.match(host.innerHTML,/141 of 141 companies/);
});

test('toolbar filters combine, toggle off and clear together',()=>{
  const html=read('dashboard/index.html');
  const code=html.slice(html.indexOf('function onFilterClick(btn) {'),html.indexOf('\nfunction renderOwnedFilter()'));
  const ctx={marketFilter:'SE',sleeveFilter:'ALL',valuationFilter:'ALL',fearFilter:'ALL',
    researchScope:'coverage',needsWork:false,ownedOnly:false, search:{value:'Lifco'},
    document:{getElementById:()=>ctx.search},window:{Compounders:{reset(){}}},
    renderMarketFilters(){},renderSleeveFilters(){},renderValuationFilters(){},renderTechnicalFilters(){},
    renderOwnedFilter(){},clearTickerSelection(){},syncHoldingsQuery(){},setAppHash(hash){ctx.hash=hash;}};
  vm.createContext(ctx);vm.runInContext(code,ctx);
  ctx.onFilterClick({dataset:{universe:'serial-acquirers'}});
  ctx.onFilterClick({dataset:{valuationFilter:'evidence-blocked'}});
  ctx.onFilterClick({dataset:{filter:'owned'}});
  assert.equal(ctx.marketFilter,'SE');assert.equal(ctx.researchScope,'serial-acquirers');
  assert.equal(ctx.valuationFilter,'evidence-blocked');assert.equal(ctx.ownedOnly,true);
  ctx.onFilterClick({dataset:{filter:'owned'}});assert.equal(ctx.ownedOnly,false);
  ctx.onFilterClick({dataset:{filter:'reset'}});
  assert.equal(ctx.marketFilter,'ALL');assert.equal(ctx.researchScope,'coverage');
  assert.equal(ctx.valuationFilter,'ALL');assert.equal(ctx.search.value,'');
  assert.equal(ctx.hash,'#/research/coverage');
  assert.doesNotMatch(html,/id="compounder-entry"|class="view-tab compounder-tab"/);
});

test('lazy company details refresh the filtered view after core objects are replaced',async()=>{
  const c=await harness();
  const coverage=[{ticker:'MA',detail_shard:'data/tickers/MA.json'}];
  const host={isConnected:true,hidden:false,dataset:{},innerHTML:'',querySelector:()=>({addEventListener(){}})};
  await c.mount(host,()=>coverage,async ticker=>{
    coverage[0]={ticker,__detail:true,units:{currency:'USD'},
      valuation_decision:{research_return_available:true,calculation_status:'complete',price_per_share:100,
        market_sync:{status:'verified',valid_until:'2099-01-01'},forward_return_at_price_pct:{base:15}},
      shared_forecast:{status:'available',buy_prices:[{hurdle_pct:12,prices:{base:110}}]}};
  },'compounders');
  assert.match(host.innerHTML,/class="desk-status entry_zone"/);
});

const ctx = {window:{}};
vm.runInNewContext(read('dashboard/compounder-study.js'),ctx);
const ui = ctx.window.CompounderStudy;
test('new market closes retain original cash flows and expire',()=>{
  const s=fundedExample().studies[0];
  Object.assign(s,{part:1,sha256:'a'.repeat(64),close:{price:37.5,as_of:'2027-01-31'}});
  const index={schema:'compounder-index/1',studies:[s]};
  const show=day=>ui.publication(index,[{ticker:s.ticker}],day).html;
  assert.match(show('2027-02-01'),/Valuations at the latest close/);
  assert.match(show('2027-02-01'),/USD 37.50/);
  assert.match(show('2027-02-09'),/Stale close/);
  assert.doesNotMatch(show('2027-02-09'),/USD 37\.50/);
  s.status='review_due';
  assert.doesNotMatch(show('2027-02-01'),/Valuations at the latest close/);
});
test('mixed model dates use one close table, with assigned funding gaps and no review gate',()=>{
  const s=fundedExample().studies[0];
  s.cases.base={...s.cases.alternative,sale:40};
  Object.assign(s,{part:1,sha256:'a'.repeat(64)});
  const second=JSON.parse(JSON.stringify(s));
  second.ticker=second.quote.ticker='OTHER';
  Object.assign(second,{part:2,sha256:'b'.repeat(64),close:{price:37.5,as_of:'2026-12-15'}});
  const show=()=>ui.publication({schema:'compounder-index/1',studies:[s,second]},[s,second],'2026-12-15').html;
  const html=show();
  assert.match(html,/2 of 2 companies with published valuations/);
  assert.doesNotMatch(html,/independent review|approval|published drafts/i);
  assert.match(html,/USD 37\.50[\s\S]+?40\.01<\/strong>[\s\S]+?6\.3%/);
  assert.match(html,/USD 40\.00[\s\S]+?40\.00<\/strong>[\s\S]+?10\.0%/);
  assert.equal((html.match(/data-scenario="base"/g)||[]).length,2);
  for (const invalid of [{currency:'GBP'},{as_of:'2026-12-16'},{as_of:'2026-02-30'},{ticker:'WRONG'},{price:NaN}]) {
    second.close={price:37.5,as_of:'2026-12-15',...invalid};
    assert.match(show(),/Stale close/);
    assert.doesNotMatch(show(),/USD 37\.50/);
  }
});
test('owner view refreshes marks in place, survives a network failure and clears on denial',async()=>{
  let timer,stopped=false,mode='ok',fetches=0;
  const win={addEventListener(){},removeEventListener(){},
    setInterval(fn,ms){timer=fn;assert.equal(ms,300000);return 1;},clearInterval(){stopped=true;}};
  vm.runInNewContext(read('dashboard/compounder-study.js'),{window:win});
  const today=new Intl.DateTimeFormat('sv-SE',{timeZone:'America/New_York'}).format(new Date());
  const date=delta=>new Date(Date.parse(today)+delta*86400000).toISOString().slice(0,10);
  const s=fundedExample().studies[0];
  s.as_of=s.quote.as_of=date(-1);s.review_due=date(300);s.cases.alternative.sale=40;
  const row={...s,part:1,sha256:'a'.repeat(64),close:{price:39,as_of:today}};
  const load=async part=>{
    if (mode!=='ok') throw Object.assign(Error(),{denied:mode==='denied'});
    if (part==='index') return {schema:'compounder-index/1',studies:[row]};
    fetches++;
    return s;
  };
  function stub(){
    const children=new Map();
    return {classList:{add(){}},addEventListener(){},insertAdjacentHTML(){},
      querySelector(k){if(!children.has(k))children.set(k,stub());return children.get(k);}};
  }
  const host=stub(),shared=stub(),list=host.querySelector('[data-study-list]');
  const detail=host.querySelector('[data-study-detail]'),refresh=host.querySelector('[data-refresh]');
  detail.firstElementChild=stub();
  Object.assign(host,{isConnected:true,ownerDocument:win,closest:()=>shared});
  await win.CompounderStudy.mountPublished(host,[s],load);
  assert.match(list.innerHTML,/USD 39\.00/);
  assert.equal(shared.querySelector('[data-shared]').open,false);
  await refresh.onclick();
  assert.equal(fetches,1);
  host.querySelector('[data-preview]').localFile='keep';
  detail.querySelector('[data-study-case]').value='alternative';
  row.close.price=37;
  await refresh.onclick();
  assert.match(list.innerHTML,/USD 37\.00/);
  assert.match(detail.firstElementChild.querySelector('[data-study-content]').innerHTML,/Alternative<\/h3>.*USD 37\.00/);
  assert.equal(fetches,2);
  mode='offline';
  await refresh.onclick();
  assert.match(host.querySelector('[data-update]').textContent,/previous/);
  assert.match(list.innerHTML,/USD 37\.00/);
  mode='denied';
  await refresh.onclick();
  assert.match(list.textContent,/Sign in/);
  assert.equal(detail.textContent,'');
  assert.equal(host.querySelector('[data-preview]').localFile,'keep');
  host.isConnected=false;
  timer();
  assert.ok(stopped);
});
test('the live endpoint restricts reads to an owner and the current index',async()=>{
  const {onRequest}=await import('../../../dashboard/functions/api/compounder-studies.js');
  const sha256='a'.repeat(64);
  const keys=[];
  const bucket={async get(key){
    keys.push(key);
    if (key.endsWith('index.json')) return {json:async()=>({schema:'compounder-index/1',studies:[{part:1,sha256}]})};
    return {body:'{"ok":true}\n'};
  }};
  const get=(part,role='owner',method='GET')=>onRequest({
    request:new Request('https://example.org/api/compounder-studies?part='+part,{method}),
    env:{PRIVATE_ARTIFACTS:bucket},data:{humanViewer:{role}}
  });
  assert.equal((await get('index','reader')).status,403);
  assert.equal((await get('1','owner','POST')).status,405);
  for (const key of ['1&part=2','../audit','0',sha256]) assert.equal((await get(key)).status,400);
  assert.equal(keys.length,0);
  assert.equal((await get('2')).status,404);
  const res=await get('1');
  assert.match(res.headers.get('cache-control'),/private/);
  assert.equal(await res.text(),'{"ok":true}\n');
  assert.equal(keys.at(-1),'dashboard/compounder-studies/v1/'+sha256+'.json');
});
test('the published comparison follows the roster, screens expired drafts and flags new results',()=>{
  const s=fundedExample().studies[0];
  s.part=1;s.sha256='a'.repeat(64);
  const index={schema:'compounder-index/1',studies:[s]};
  const companies=[{ticker:'TEST',review:{quarter:{period:'2026-12-31',status:'observed'}}},
    {ticker:'NEW',review:{next_check:'Margins <script>',plan:{question:'<script>renewals?',
      method:'Check retention',joint_stress:'Higher churn <svg>',as_of:'2026-12-13'}}}];
  const show=(now='2027-02-01')=>ui.publication(index,companies,now);
  const current=show();
  assert.equal(current.live.length,1);
  assert.match(current.html,/1 of 2 companies/);
  assert.match(current.html,/New results/);
  assert.match(current.html,/No study/);
  assert.match(current.html,/Margins &lt;script&gt;/);
  assert.match(current.html,/Check retention/);
  assert.match(current.html,/Higher churn &lt;svg&gt;/);
  assert.match(current.html,/compounders\/NEW\?section=valuation/);
  assert.doesNotMatch(current.html,/<svg>|<script>/);
  assert.match(current.html,/TEST · Alternative/);
  assert.equal(ui.publication(index,companies.slice(1),'2027-02-01').live.length,0);
  const late=show('2027-12-14');
  assert.match(late.html,/Review due/);
  assert.doesNotMatch(late.html,/Funding gap|Base scenarios|Alternative/);
  assert.throws(()=>show('2026-12-13'));
  s.part='../api';
  assert.throws(()=>show());
  s.part=1;
  index.studies.push(s);
  assert.throws(()=>show());
});
test('public study files are checksum-bound placeholders with no issuer content',()=>{
  const crypto=require('node:crypto');
  const files=JSON.parse(read('dashboard/private-assets.json')).assets;
  assert.ok(files['data/compounder-studies/index.json']);
  for(const [name,record] of Object.entries(files).filter(([n])=>n.startsWith('data/compounder-studies/'))){
    const raw=read('dashboard/'+name);
    assert.equal(crypto.createHash('sha256').update(raw).digest('hex'),record.public_sha256);
    assert.match(record.private_sha256,/^[a-f0-9]{64}$/);
    const stub=JSON.parse(raw);
    assert.deepEqual(stub,{private_snapshot:true,source_shape:'object',entry_count:stub.entry_count,collection_counts:{}});
    assert.ok(Number.isInteger(stub.entry_count));
  }
});
function sample(){
  const gap = {status:'funding_gap',annual:[],gap:3,period:1,phase:'settlement',pv:12345,irr_pct:888,multiples:[]};
  return {schema:'compounder-book/1',studies:[{schema:'compounder-study/1',status:'draft',ticker:'TEST',
    as_of:'2026-12-14',review_due:'2027-12-14',currency:'USD',hurdle_pct:10,holding_years:7,return_publishable:false,
    advantage:'Network <img src=x>',monitor:'Watch volume',quote:{ticker:'TEST',price:40,as_of:'2026-12-14'},
    cases:{base:gap},sources:[],notes:[]}]};
}

test('failures display the gap and never a price or IRR from injected fields',()=>{
  const html=ui.render(sample(),0,'base','2026-12-14');
  assert.match(html,/Funding gap/);
  assert.match(html,/&lt;img/);
  assert.doesNotMatch(html,/12,345|12345|888|<img/);
});

test('stale, future and unrelated data stay out of the research view',()=>{
  assert.match(ui.render(sample(),0,'base','2027-12-14'),/Annual review due/);
  assert.doesNotMatch(ui.render(sample(),0,'base','2027-12-14'),/Funding gap/);
  assert.throws(()=>ui.render(sample(),0,'base','2026-12-13'));
  const book=sample();
  book.studies[0].quote.ticker='OTHER';
  assert.throws(()=>ui.render(book,0,'base','2026-12-14'));
  book.studies[0].return_publishable=true;
  assert.throws(()=>ui.render(book,0,'base','2026-12-14'));
});

function fundedExample(){
  const book=sample(), s=book.studies[0];
  // A level $4 dividend forever at 10% is worth $40 on every anniversary.
  const annual=Array.from({length:10},(_,i)=>({year:i+1,dividend_ps:4,segments:{},
    eps:i===7?5:i===8?6:4}));
  s.cases.alternative={status:'draft',years:10,annual,terminal_growth:0,tail_ps:40,
    pv:40,exit_pe:10,irr_pct:10,required_pe:10,multiples:[]};
  s.exit_review={metrics:{ticker:'TEST',case:'alternative'},watch:'Check <svg>',
    comparisons:['exit','forward','two-year'].map(basis=>({ticker:'TEST',basis,
      investor:'A <img>',vintage:'2010Q4',original_pe:10,context:'Check <b onclick=x>',
      translated_pe:9911,equivalent_irr_pct:9912}))};
  return book;
}
test('the next buyer owns cash after the sale and the hurdle reprices the funded perpetuity',()=>{
  const book=fundedExample();
  const render=()=>ui.render(book,0,'alternative','2026-12-14');
  const html=render();
  assert.match(html,/8\.0%<\/td><td>12\.5×<\/td><td>50\.00/);
  assert.match(html,/10\.0%<\/td><td>10\.0×<\/td><td>40\.00<\/td><td>10\.0%/);
  assert.match(html,/Exit<\/td><td>10\.0×<\/td><td>10\.0×<\/td><td>10\.0%<\/td><td>10\.0%/);
  assert.match(html,/1Y forward<\/td><td>10\.0×<\/td><td>12\.5×/);
  assert.match(html,/2Y forward<\/td><td>10\.0×<\/td><td>15\.0×/);
  assert.match(html,/&lt;svg&gt;/);
  assert.doesNotMatch(html,/99[1][12]|<img|<svg|<b onclick/);
  book.studies[0].cases.alternative.exit_pe=30;
  assert.match(render(),/Unable to reconcile this exit/);
  assert.doesNotMatch(render(),/Buyer sensitivity/);
});
test('keep an alternate funded case separate and suppress other companies’ comparisons',()=>{
  const book=fundedExample(), s=book.studies[0];
  const render=k=>ui.render(book,0,k,'2026-12-14');
  assert.match(render('base'),/TEST · Alternative/);
  assert.doesNotMatch(render('base'),/Buyer sensitivity|Historical investor|12345|888/);
  s.exit_review.comparisons.forEach(c=>c.ticker='OTHER');
  assert.doesNotMatch(render('alternative'),/Historical investor/);
  s.exit_review.metrics.ticker='OTHER';
  assert.doesNotMatch(render('base'),/TEST · Alternative/);
  s.cases.alternative.annual[6].eps=0;
  assert.doesNotMatch(render('alternative'),/Buyer sensitivity|Historical investor/);
});

test('the durability comparison excludes stale studies and failed scenarios',()=>{
  const book=fundedExample(), s=book.studies[0], render=()=>ui.render(book,0,'base','2026-12-15');
  s.cases.durable=s.cases.alternative;
  const stale=JSON.parse(JSON.stringify(s));
  stale.ticker=stale.quote.ticker='STALE';
  stale.review_due='2026-12-15';
  book.studies.push(stale);
  const html=render();
  assert.match(html,/Durable scenarios/);
  assert.match(html,/12\.50×/);
  assert.doesNotMatch(html,/STALE<\/td>/);
  s.cases.durable=s.cases.base;
  assert.doesNotMatch(render(),/Durable scenarios/);
});
