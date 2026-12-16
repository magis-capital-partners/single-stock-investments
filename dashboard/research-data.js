/* One publication boundary for the compact list, stock reader, exports and review queues. */
(function (g) {
  'use strict';
  const finite = n => typeof n === 'number' && Number.isFinite(n);
  const missing = v => v == null || typeof v === 'string' && !v.trim() || typeof v === 'number' && !finite(v);
  const cases = ['low','base','high'];
  const gated = ['value_per_share','present_value_today_per_share','forward_return_at_price_pct',
    'annualized_return_at_price_pct','margin_of_safety_pct','upside_to_value_pct','upside_downside_pct','target_price_per_share'];
  const empty = () => ({low:null,base:null,high:null});
  function withhold(d,reason,hidePrice=false) {
    const status = reason==='publication_mismatch' ? 'sync_gap' : d.calculation_status || 'model_gap';
    const blocked = {...d,calculation_status:status==='available'?'sync_gap':status,
      calculation_reason:reason,research_return_available:false,return_publishable:false,
      price_per_share:hidePrice?null:d.price_per_share,forward_return_status:'withheld',
      horizon_years:null,buy_prices:[],entry_price_12pct:null};
    for(const key of gated)blocked[key]=empty();
    return blocked;
  }
  function decision(t,now=Date.now()) {
    const d=t?.valuation_decision || {};
    if(d.calculation_status!=='available' || d.research_return_available!==true)
      return withhold(d,d.calculation_reason || 'issuer_forecast_missing',d.calculation_status==='identity_gap'||/quote_issuer_mismatch|identity_conflict/.test(d.calculation_reason));
    const expiry=Date.parse(d.market_sync?.valid_until || '');
    if(d.market_sync?.status!=='verified' || !finite(expiry) || now>=expiry)
      return withhold(d,finite(expiry)?'completed_session_quote_missing':'market_sync_expiry_unverified');
    if(!d.forecast_id || !finite(d.value_per_share?.base) || !finite(d.price_per_share) || d.price_per_share<=0 ||
       !d.dates?.price_as_of || !d.quote_currency || !finite(d.forward_return_at_price_pct?.base))
      return withhold(d,'publication_incomplete');
    return d;
  }

  // Never let a late, older shard win over the current coverage release.
  function merge(row,detail) {
    if(!detail || detail.private_snapshot || detail.ticker!==row.ticker)throw Error('Company identity not verified');
    const a=row.valuation_decision || {}, b=detail.valuation_decision || {}, f=detail.shared_forecast;
    const out={...row,...detail,__detail:true};
    const id=f?.calculation_id || f?.forecast_hash;
    const same=(x,y)=>(x??null)===(y??null);
    const mismatch=!same(a.forecast_id,b.forecast_id) || a.calculation_status!==b.calculation_status ||
      a.research_return_available!==b.research_return_available ||
      (a.forecast_id && (a.forecast_id!==id || f?.status!==a.calculation_status)) ||
      (a.research_return_available && (
        !f || !f.reconciliation?.passed || f.ticker && f.ticker!==row.ticker ||
        a.price_per_share!==b.price_per_share || a.price_per_share!==f.quote?.value ||
        a.quote_currency!==b.quote_currency || a.quote_currency!==f.quote?.currency ||
        a.dates?.price_as_of!==f.quote?.as_of ||
        ['price_as_of','model_as_of','financial_period','share_basis_as_of','calculation_as_of'].some(k=>!same(a.dates?.[k],b.dates?.[k])) ||
        ['model_as_of','financial_period'].some(k=>f[k]&&!same(a.dates?.[k],f[k])) ||
        (f.as_of&&!same(a.dates?.calculation_as_of,f.as_of)) ||
        (a.market_sync?.basis_id&&!same(a.market_sync.basis_id,f.market_sync?.basis_id)) ||
        !same(a.dates?.share_basis_as_of,f.market_sync?.share_basis_as_of) ||
        !same(a.horizon_years,b.horizon_years) || (f.horizon_years!=null&&a.horizon_years!==f.horizon_years) ||
        a.market_sync?.valid_until!==b.market_sync?.valid_until ||
        a.market_sync?.valid_until!==f.market_sync?.valid_until ||
        a.market_sync?.status!==f.market_sync?.status ||
        cases.some(k=>a.value_per_share?.[k]!==f.present_value_today_per_share?.[k] ||
          a.forward_return_at_price_pct?.[k]!==f.forward_irr_pct?.[k] ||
          gated.some(field=>a[field] && a[field]?.[k]!==b[field]?.[k]))));
    out.valuation_decision=mismatch ? withhold(a,'publication_mismatch',true) : {...b,...a,market_sync:{...b.market_sync,...a.market_sync},dates:{...b.dates,...a.dates}};
    if(mismatch) {
      out.publication_conflict=true;
      // Keep the evidence accessible, but never rank or chart a conflicting publication.
      out.archived_forecast=f;
      out.shared_forecast={status:'sync_gap',gaps:[{code:'publication_mismatch'}]};
      out.pricing_analysis=null;
    }
    return out;
  }
  const reasons={
    publication_mismatch:'List and company model versions differ. Reload the latest publication.',
    publication_incomplete:'The published estimate is incomplete.',
    issuer_forecast_missing:'A verified forecast is needed.'
  };
  function describe(t,now) {
    const d=decision(t,now);
    const problem=d.calculation_reason || '';
    const ready=d.research_return_available;
    const key=ready?'ready':d.calculation_status==='identity_gap'||/identity|issuer_succession|share_basis|share_history|listing|split_|corporate_action|diluted_share|currency/.test(problem)?'basis':
      /publication_/.test(problem)?'version':/new_financial_report|newer_balance|new_earnings|new_economic|disclosure|financial_inputs|report_discovery/.test(problem)?'reports':
      /revision/.test(problem)?'review':/^(completed_session_quote_missing|market_sync_expiry_unverified|quote_expired)$/.test(problem)?'pricing':'model';
    const label=ready?(d.economic_review_status==='passed'?'Reviewed':d.model_level==='screening_grade'?'Screening':'Current'):
      ({basis:'Check listing',reports:/new_/.test(problem)?'New report':'Update facts',review:'Revision due',pricing:'Update price',version:'Check version',model:'Missing inputs'})[key];
    const entry=ready?(d.entry_price_12pct ?? t.shared_forecast?.buy_prices?.find(z=>z.hurdle_pct===12)?.prices?.base):null;
    const reason=ready?(label==='Screening'?'Automatic first pass':'Published research estimate'):
      reasons[problem] || g.ValuationViz?.forecastGapLabel(problem) || d.next_action || label;
    return {d,key,label,reason,ready,entry,close:d.price_per_share,base:d.value_per_share?.base,irr:d.forward_return_at_price_pct?.base,
      distance:entry>0 && d.price_per_share>0 ? 100*(d.price_per_share/entry-1) : null,
      filed:d.dates?.report_filed || t.shared_forecast?.market_sync?.latest_report?.filed || null};
  }

  const collator=new Intl.Collator(undefined,{numeric:true,sensitivity:'base'});
  // Apply direction only to valid, like-for-like observations. Missing always sorts last.
  function compare(a,b,dir=1,ua='',ub='') {
    if(missing(a)||missing(b))return Number(missing(a))-Number(missing(b));
    if(ua!==ub)return collator.compare(ua,ub);
    return dir*(finite(a)&&finite(b)?a-b:collator.compare(String(a),String(b)));
  }
  function sort(rows,cols,keys) {
    const orders=keys.map(([id,dir])=>[cols.find(c=>c.id===id),dir]).filter(([c])=>c);
    return [...rows].sort((a,b)=>{
      for(const [c,dir] of orders){
        const v=compare(c.value(a),c.value(b),dir,c.unit?.(a),c.unit?.(b));
        if(v)return v;
      }
      return collator.compare(a.ticker,b.ticker);
    });
  }
  function aliases(data,rosters,changes) {
    const known=new Map(data.tickers.map(t=>[t.ticker,t])), map=new Map(), conflicts=new Set();
    function add(alias,id){
      if(!alias||!id||alias===id||conflicts.has(alias))return;
      if(map.has(alias)&&map.get(alias)!==id){conflicts.add(alias);map.delete(alias);return;}
      map.set(alias,id);
    }
    for(const [alias,id] of Object.entries(data.ticker_aliases||{}))add(alias,id);
    for(const [alias,id] of Object.entries(changes?.aliases||{}))if(!known.has(alias)||data.ticker_aliases?.[alias]===id)add(alias,id);
    for(const r of rosters)for(const c of r.companies||[]){
      const target=known.has(c.ticker)?c.ticker:c.aliases?.find(a=>known.has(a))||c.ticker;
      for(const key of [c.ticker,...(c.aliases||[])]){
        if(!known.has(key)){add(key,target);continue}
        // A curated same-class symbol variant can also have an older file of its own.
        // Keep different classes, currencies and contradictory active releases separate.
        if(key===target||key.replaceAll('-','.')!==target.replaceAll('-','.'))continue;
        const a=known.get(key)?.valuation_decision,b=known.get(target)?.valuation_decision;
        if(a?.quote_currency&&b?.quote_currency&&a.quote_currency!==b.quote_currency)continue;
        if(a?.research_return_available&&a.forecast_id!==b?.forecast_id)continue;
        add(key,target);
      }
    }
    return key=>{
      const seen=new Set();let id=key;
      while(map.has(id)){if(seen.has(id))return key;seen.add(id);id=map.get(id);}
      return known.has(id)||changes?.rows?.[id]||changes?.missing?.[id]?id:key;
    };
  }
  g.ResearchData={decision,describe,merge,compare,sort,missing,aliases};
  if(typeof module!=='undefined')module.exports=g.ResearchData;
})(typeof window==='undefined'?globalThis:window);
