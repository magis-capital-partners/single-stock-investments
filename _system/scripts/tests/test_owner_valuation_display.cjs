'use strict';
const assert=require('node:assert/strict');
const test=require('node:test');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const read=file=>fs.readFileSync(path.resolve(__dirname,'../../../dashboard',file),'utf8');
const now='2026-12-21';
function example(ticker='CSU'){
  return {schema:'compounder-study/1',ticker,currency:'CAD',hurdle_pct:10,holding_years:7,
    part:1,sha256:'a'.repeat(64),status:'draft',return_publishable:false,
    as_of:'2026-12-01',review_due:'2027-12-01',
    quote:{ticker,price:50,as_of:'2026-12-01'},close:{price:60,as_of:'2026-12-18'},
    cases:{base:{status:'draft',years:10,sale:100,annual:Array.from({length:10},(_,i)=>({year:i+1,dividend_ps:2}))}}};
}
const roster=JSON.parse(read('data/compounders.json'));
function harness(){
  const win={}, context=vm.createContext({window:win,Intl,Date,TextDecoder,TextEncoder,
    fetch:async (url,options)=>{
      if(!url.startsWith('/api/'))return {ok:true,json:async()=>JSON.parse(read(url))};
      assert.equal(options.cache,'no-store');
      if(win.denied)return {ok:false,status:403};
      return {ok:true,arrayBuffer:async()=>new TextEncoder().encode(JSON.stringify(win.index))};
    }});
  for(const js of ['compounder-study','compounders','research-data'])vm.runInContext(read(js+'.js'),context);
  win.index={schema:'compounder-index/1',studies:[example()]};
  return win;
}
test('a dated dividend stream plus one sale prices both hurdles and the IRR at the same close',()=>{
  const w=harness();
  const m=w.CompounderStudy.valuationRows(w.index,roster.companies,now).get('CSU');
  const value=r=>Array.from({length:7},(_,i)=>(i===6?102:2)/(1+r)**(i+1-17/365.25)).reduce((x,y)=>x+y,0);
  assert.ok(Math.abs(m.pv.base-value(.1))<1e-9);
  assert.ok(Math.abs(m.entry_12pct-value(.12))<1e-9);
  assert.ok(Math.abs(value(m.irr_pct.base/100)-60)<1e-9);
  assert.equal(m.price_as_of,'2026-12-18');
  assert.equal(m.return_publishable,false);
});
test('unfunded, wrong-currency, overdue, stale and malformed studies cannot supply a value',()=>{
  const w=harness();
  for(const edit of [s=>s.cases.base.status='funding_gap',s=>s.currency='USD',
    s=>s.status='review_due',s=>s.close.as_of='2026-12-05',s=>s.cases.base.annual[1].year=1]){
    const s=example();edit(s);w.index.studies=[s];
    assert.equal(w.CompounderStudy.valuationRows(w.index,roster.companies,now).size,0);
  }
});
test('a successor never falls back to a trust model, including a row without a decision',()=>{
  const w=harness();
  const p={ticker:'PBT'};
  w.ResearchData.setCompletedIndex({schema_version:'completed_valuations.v1',research_only:true,capital_actionable:false,
    companies:{PBT:{issuer_effective:'2026-12-01',models:[{as_of:'2026-06-03',pv:{base:4}}]}}});
  assert.equal(w.ResearchData.indexedPrimary(p),null);
  assert.equal(w.ResearchData.bestCompleted(p),null);
});

test('only live, authorized research can supply an owner figure and active forecasts still win',async()=>{
  const w=harness(), c=w.Compounders;
  const day=new Intl.DateTimeFormat('sv-SE',{timeZone:'America/New_York'}).format(new Date());
  const s=w.index.studies[0];
  s.quote.as_of=s.as_of=s.close.as_of=day;
  s.review_due=new Date(Date.parse(day)+30*86400000).toISOString().slice(0,10);
  await c.load();
  const row={ticker:'CSU',units:{currency:'CAD'},valuation_decision:{calculation_status:'model_gap'}};
  await c.refreshStudies();
  assert.equal(c.ownerModel(row).tier,'owner_study');
  assert.equal(c.ownerModel({...row,units:{currency:'USD'}}),null);
  assert.equal(c.ownerModel({...row,valuation_decision:{return_publishable:true}}),null);
  assert.equal(c.ownerModel({...row,valuation_decision:{calculation_status:'identity_gap'}}),null);
  assert.equal(w.ResearchData.describe(row).ready,false);
  assert.equal(w.ResearchData.indexedPrimary(row),null);
  w.denied=true;
  await c.refreshStudies();
  assert.equal(c.ownerModel(row),null);
  w.denied=false;
  w.index.private_snapshot=true;
  await c.refreshStudies();
  assert.equal(c.ownerModel(row),null);
});

test('same symbol cannot join a successor study to a predecessor stock page',async()=>{
  const w=harness(), c=w.Compounders;
  const s=example('PBT');
  s.currency='USD';
  const day=new Intl.DateTimeFormat('sv-SE',{timeZone:'America/New_York'}).format(new Date());
  s.quote.as_of=s.as_of=s.close.as_of=day;
  s.review_due=new Date(Date.parse(day)+30*86400000).toISOString().slice(0,10);
  w.index.studies=[s];
  await c.load();
  await c.refreshStudies();
  assert.equal(c.ownerModel({ticker:'PBT',company:'Permian Basin Royalty Trust'}),null);
  assert.equal(c.ownerModel({ticker:'PBT',company:c.member('PBT').name})?.tier,day>='2026-12-01'?'owner_study':undefined);
});
