const {test}=require('node:test');
const assert=require('node:assert/strict');
const D=require('../../../dashboard/research-data.js');
const library=require('../../../dashboard/company-research.js');
const series=base=>({low:base-3,base,high:base+3});
function release(){
  const dates={price_as_of:'2026-11-15',model_as_of:'2026-10-01',financial_period:'2026-09-30',
    share_basis_as_of:'2026-11-15',calculation_as_of:'2026-11-15'};
  const market_sync={valid_until:'2026-11-16T21:10Z',status:'verified',basis_id:'share-A',share_basis_as_of:dates.price_as_of};
  const valuation_decision={calculation_status:'available',forecast_id:'calc',market_sync,dates,
    research_return_available:true,value_per_share:series(110),forward_return_at_price_pct:series(0),
    price_per_share:90,quote_currency:'USD',model_level:'screening_grade',entry_price_12pct:85};
  const detail=structuredClone({ticker:'ABC',valuation_decision,shared_forecast:{
    status:'available',ticker:'ABC',market_sync,forecast_hash:'inputs',calculation_id:'calc',
    quote:{as_of:dates.price_as_of,value:90,currency:'USD'},reconciliation:{passed:true},
    present_value_today_per_share:series(110),forward_irr_pct:series(0),model_as_of:dates.model_as_of,
    financial_period:dates.financial_period,as_of:dates.calculation_as_of
  }});
  return [{ticker:'ABC',valuation_decision},detail];
}
const before=Date.parse('2026-11-16T21:09:59Z');
test('One decision supplies close, base, zero return and entry for the list and the reader',()=>{
  const [row,detail]=release(), v=D.describe(row,before);
  assert.deepEqual(v,D.describe(D.merge(row,detail),before));
  assert.deepEqual([v.label,v.close,v.base,v.irr,v.entry],['Screening',90,110,0,85]);
  const expired=D.describe(row,before+1000);
  assert.deepEqual([expired.key,expired.close,expired.base,expired.irr,expired.entry],['pricing',90,null,null,null]);
  assert.equal(D.describe(row,before).ready,true);
});
test('The publisher hash fallback is accepted only if the calculation ID is absent',()=>{
  const [row,d]=release();
  delete d.shared_forecast.calculation_id;
  d.shared_forecast.forecast_hash='calc';
  assert.equal(D.describe(D.merge(row,d),before).base,110);
  d.shared_forecast.calculation_id='another';
  assert.equal(D.describe(D.merge(row,d),before).base,null);
});
test('Any conflicting shard loses all ranking values while retaining evidence',()=>{
  const mutations=[
    f=>f.quote.value++,f=>f.quote.currency='JPY',f=>f.quote.as_of='2026-11-14',
    f=>f.financial_period='2025-01-01',f=>f.model_as_of='2024-12-20',f=>f.market_sync.basis_id='other',
    f=>f.market_sync.valid_until='2099-12-31',f=>f.reconciliation.passed=false,
    f=>f.forward_irr_pct.low++,f=>f.present_value_today_per_share.base++,f=>f.ticker='DEF'
  ];
  for(const change of mutations){
    const [row,detail]=release();
    change(detail.shared_forecast);
    detail.insights=[{title:'Keep this original research'}];
    const out=D.merge(row,detail),v=D.describe(out,before);
    assert.deepEqual([v.key,v.close,v.base,v.irr,v.entry],['version',null,null,null,null],String(change));
    assert.deepEqual(out.insights,detail.insights);
    assert.equal(out.archived_forecast,detail.shared_forecast);
    assert.equal(row.valuation_decision.value_per_share.base,110);
  }
  const [row,d]=release();
  assert.throws(()=>D.merge(row,{...d,ticker:'DEF'}));
  assert.throws(()=>D.merge(row,{...d,private_snapshot:true}));
});
test('A research gap, issuer mismatch or private study cannot supply a current estimate',()=>{
  const [row]=release();
  row.valuation_decision.research_return_available=false;
  row.valuation_decision.calculation_reason='new_financial_report_after_model';
  row.one_pager={valuation_model:{value_per_share:series(999)}};
  row.compounder_study={irr:19};
  assert.equal(D.describe(row,before).base,null);
  assert.equal(D.describe(row,before).key,'reports');
  row.valuation_decision.calculation_status='identity_gap';
  assert.equal(D.describe(row,before).close,null);
});
test('Sort raw values before paging, preserving units, missing-last and deterministic ties',()=>{
  const cols=[{id:'base',value:r=>r.n,unit:r=>r.currency},{id:'changed',value:r=>r.changed}];
  const rows=[['D',null],['C',0],['B',-10],['A',0],['M',999,'EUR'],['F',NaN]].map(([ticker,n,currency='USD'])=>({ticker,n,currency,changed:ticker==='C'?5:1}));
  const order=keys=>D.sort(rows,cols,keys).map(r=>r.ticker).join('');
  assert.equal(order([['base',1]]),'MBACDF');
  assert.equal(order([['base',-1],['changed',-1]]),'MCABDF');
  assert.equal(rows[0].ticker,'D');
});
test('Aliases preserve distinct covered securities and ambiguous roster names',()=>{
  const data={tickers:[{ticker:'BRK.B'},{ticker:'BRK.A'}],ticker_aliases:{'BRK-B':'BRK.B'}};
  const rosters=[{companies:[{ticker:'BRK.A',aliases:['X']},{ticker:'BRK.B',aliases:['X']}]}];
  const resolve=D.aliases(data,rosters,{aliases:{'BRK.A':'BRK.B'}});
  assert.deepEqual(['BRK-B','BRK.A','X'].map(resolve),['BRK.B','BRK.A','X']);
});
test('Only identical document versions coalesce, preserving passages and dated events',()=>{
  const row={id:'report',date:'2025-12-12',revision:1,title:'Business update',locations:[{url:'https://example.org/report'}]};
  const rows=library.combineSources([row,{...row,passages:[{text:'A second observation'}]},{...row,revision:2,is_latest:false}],
    [{label:'Margin guidance',url:'https://example.org/report',date:row.date},{type:'Risk',label:'Lower volume'}]);
  assert.equal(rows.length,3);
  assert.equal(rows[0].passages[0].text,'A second observation');
  assert.equal(library.filter(rows,{query:'guidance'},{}).length,1);
  assert.equal(library.filter(rows,{query:'volume'},{}).length,1);
  assert.equal(library.filter(rows,{versions:'current'}).length,2);
});

test('Two saved files for a verified punctuation alias share one row without conflating classes',()=>{
  const data={tickers:['BRK.B','BRK-B','BRK.A'].map(ticker=>({ticker}))};
  const rosters=[{companies:[{ticker:'BRK.B',aliases:['BRK-B','BRK.A']}]}];
  const resolve=D.aliases(data,rosters);
  assert.deepEqual(data.tickers.map(t=>resolve(t.ticker)),['BRK.B','BRK.B','BRK.A']);
  data.tickers[1].valuation_decision={research_return_available:true,forecast_id:'other'};
  assert.equal(D.aliases(data,rosters)('BRK-B'),'BRK-B');
});
