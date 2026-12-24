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

  // Large workbenches repeat the same proof under business and valuation.
  // Restore every scenario and source before the detail reaches any renderer.
  async function restoreTraces(detail) {
    const wb = detail?.valuation_workbench;
    if (!wb?.trace_archive) return detail;
    const traces = await Promise.all(wb.trace_archive.map(async encoded => {
      const bytes = Uint8Array.from(atob(encoded), c => c.charCodeAt(0));
      const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream('gzip'));
      return new Response(stream).json();
    }));
    for (const section of [wb.business, wb.valuation]) {
      for (const component of section?.components || []) {
        const proof = component?.calculation_proof;
        if (proof?.trace_index == null) continue;
        if (!Number.isInteger(proof.trace_index) || !traces[proof.trace_index])
          throw Error('Invalid calculation trace reference');
        proof.traces = traces[proof.trace_index];
        delete proof.trace_index;
      }
    }
    delete wb.trace_archive;
    return detail;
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

  let completedStore=null, completedPromise=null;
  const tierOrder={independent_underwriting:0,owner_study:1,stock_specific_contract:2,component_proof:3,cashflow_forecast:4,autonomous_compounder:5,first_pass_screen:6,marvin_reference:7,tci_bridge:8,scenario_worksheet:9};
  function setCompletedIndex(doc) {
    completedStore = doc && typeof doc === 'object' ? (doc.companies || doc) : null;
  }
  function loadCompletedIndex() {
    if (completedStore) return Promise.resolve(completedStore);
    if (completedPromise) return completedPromise;
    if (typeof g.fetch !== 'function') return Promise.resolve(null);
    completedPromise = g.fetch('data/completed_valuations.json', {credentials:'same-origin', cache:'no-cache'})
      .then(r => r.ok ? r.json() : null)
      .then(doc => { if (doc && !doc.private_snapshot) setCompletedIndex(doc); return completedStore; })
      .catch(() => null)
      .finally(() => { if (!completedStore) completedPromise = null; });
    return completedPromise;
  }
  function validRange(obj) {
    if (!obj || typeof obj !== 'object') return null;
    const out = {low:finite(obj.low)?obj.low:null, base:finite(obj.base)?obj.base:null, high:finite(obj.high)?obj.high:null};
    return (out.low!==null || out.base!==null || out.high!==null) ? out : null;
  }
  function completedModels(t) {
    if (!t || !t.ticker) return [];
    const rawD = t.valuation_decision || {};
    const reasonStr = String(rawD.calculation_reason || '');
    if (rawD.calculation_status === 'identity_gap' || /quote_issuer_mismatch|identity_conflict/.test(reasonStr)) return [];
    const out = [], seen = new Set();
    const push = item => {
      const effective = completedStore?.[t.ticker]?.issuer_effective;
      if (!item || (effective && !(item.as_of >= effective))) return;
      const pv = validRange(item.pv), irr = validRange(item.irr_pct);
      if (!pv && !irr && !item.deep_dive_date) return;
      const sig = `${item.tier}|${item.as_of||''}`;
      if (seen.has(sig)) return;
      seen.add(sig);
      out.push({...item, pv, irr_pct:irr});
    };
    const indexed = completedStore?.[t.ticker];
    for (const m of indexed?.models || []) push(m);

    // Recover pre-expiry or audit-preserved shared forecast values from the row/shard itself.
    const sf = t.shared_forecast || {};
    const sfPv = validRange(sf.present_value_today_per_share) || validRange(sf.audit_only_present_value_today_per_share) || validRange(sf.model_present_value_per_share) || validRange(rawD.value_per_share) || validRange(rawD.present_value_today_per_share);
    const sfIrr = validRange(sf.forward_irr_pct) || validRange(sf.audit_only_forward_irr_pct) || validRange(rawD.forward_return_at_price_pct);
    if (sfPv || sfIrr) {
      const basis = sf.model_basis || (rawD.model_level === 'screening_grade' ? 'automatic_operating_first_pass' : 'issuer_valuation');
      const tier = basis === 'independent_underwriting' ? 'independent_underwriting' :
        basis === 'automatic_operating_first_pass' ? 'first_pass_screen' :
        basis === 'legacy_issuer_cashflow_forecast' ? 'cashflow_forecast' :
        rawD.model_level === 'stock_specific' ? 'stock_specific_contract' : 'component_proof';
      const labels = {independent_underwriting:'Underwritten',stock_specific_contract:'Stock-specific proof',component_proof:'Component proof',cashflow_forecast:'Cash-flow model',first_pass_screen:'1st-pass screen'};
      if (!out.some(m => m.tier === tier)) {
        push({
          tier, label: labels[tier] || 'Completed model', reference_only: false,
          as_of: sf.model_as_of || rawD.dates?.model_as_of || rawD.dates?.assumptions_as_of || null,
          financial_period: sf.financial_period || rawD.dates?.financial_period || null,
          method: rawD.method_profile || basis,
          pv: sfPv, irr_pct: sfIrr,
          entry_12pct: finite(rawD.entry_price_12pct) ? rawD.entry_price_12pct : (sf.buy_prices?.find(z=>z.hurdle_pct===12)?.prices?.base ?? null),
          currency: rawD.quote_currency || sf.quote?.currency || t.units?.currency || 'USD',
          price_used: finite(rawD.price_per_share) ? rawD.price_per_share : (finite(sf.quote?.value) ? sf.quote.value : null),
          price_as_of: rawD.dates?.price_as_of || sf.quote?.as_of || null,
          output_basis: sfIrr ? 'dated_cashflows' : 'present_value_today',
          horizon_years: rawD.horizon_years ?? sf.horizon_years ?? null,
          active_status: sf.status || rawD.calculation_status || 'recorded',
          gaps: (sf.gaps || []).map(x => x.code).filter(Boolean).slice(0, 4),
          source_ref: sf.source_model_ref || `${t.ticker}/research/valuation.json`,
        });
      }
    }

    // Recover historical component comparison preserved on detail shards.
    const hist = t.valuation_evidence?.historical_component_comparison;
    const histPv = validRange(hist?.total_equity_value_per_share);
    if (histPv && !out.some(m => m.tier === 'stock_specific_contract' || m.tier === 'component_proof' || m.tier === 'independent_underwriting')) {
      push({
        tier: rawD.model_level === 'stock_specific' ? 'stock_specific_contract' : 'component_proof',
        label: rawD.model_level === 'stock_specific' ? 'Stock-specific proof' : 'Component proof',
        reference_only: false,
        as_of: hist.as_of || rawD.dates?.model_as_of || null,
        financial_period: rawD.dates?.financial_period || null,
        method: rawD.method_profile || 'component_valuation',
        pv: histPv, irr_pct: null, entry_12pct: null,
        currency: rawD.quote_currency || t.units?.currency || 'USD',
        price_used: finite(hist.market_price_per_share) ? hist.market_price_per_share : null,
        price_as_of: hist.as_of || null,
        output_basis: 'present_value_today',
        active_status: rawD.calculation_status || 'recorded',
        gaps: reasonStr ? reasonStr.split('; ').filter(Boolean) : [],
        source_ref: t.valuation_evidence?.source_model_ref || `${t.ticker}/research/valuation_contract.json`,
      });
    }

    // One-pager scenario worksheet when calculable and not invalidated.
    const vm = t.one_pager?.valuation_model;
    if (vm && !vm.invalidate_recorded_model && g.StockValuation?.calculate) {
      try {
        const calc = g.StockValuation.calculate(vm, {});
        if (calc?.ready) {
          push({
            tier: 'scenario_worksheet', label: 'Scenario worksheet', reference_only: true,
            as_of: vm.inputs?.entry_date || t.one_pager?.model?.as_of || null,
            financial_period: vm.anchor?.period || null,
            method: vm.label || vm.method,
            pv: {low:calc.cases.bear?.value, base:calc.cases.base?.value, high:calc.cases.bull?.value},
            irr_pct: {low:finite(calc.cases.bear?.irr)?calc.cases.bear.irr*100:null, base:finite(calc.cases.base?.irr)?calc.cases.base.irr*100:null, high:finite(calc.cases.bull?.irr)?calc.cases.bull.irr*100:null},
            entry_12pct: null,
            currency: vm.currency || rawD.quote_currency || 'USD',
            price_used: vm.inputs?.entry_price ?? null,
            price_as_of: vm.inputs?.entry_date || null,
            output_basis: 'scenario_worksheet',
            horizon_years: vm.inputs?.horizon ?? null,
            active_status: 'worksheet',
            gaps: [],
            source_ref: t.one_pager?.model?.source_ref || null,
          });
        }
      } catch (_) { /* ignore incomplete worksheet */ }
    }

    // TCI 7-year return bridge diagnostic when present on shard.
    const tci = t.compounder_monitor?.tci_return_bridge;
    if (tci?.scenarios && finite(tci.scenarios.base?.exact_irr_pct)) {
      push({
        tier: 'tci_bridge', label: '7-yr return bridge (ref)', reference_only: true,
        as_of: tci.model_as_of || null, financial_period: null, method: 'tci_return_bridge',
        pv: null,
        irr_pct: {low:tci.scenarios.bear?.exact_irr_pct, base:tci.scenarios.base?.exact_irr_pct, high:tci.scenarios.bull?.exact_irr_pct},
        currency: rawD.quote_currency || 'USD',
        output_basis: 'diagnostic_bridge',
        horizon_years: tci.horizon_years || 7,
        active_status: 'diagnostic', gaps: [], source_ref: `${t.ticker}/research/valuation.json`,
      });
    }

    out.sort((a, b) => (tierOrder[a.tier] ?? 99) - (tierOrder[b.tier] ?? 99));
    return out;
  }
  function bestCompleted(t) {
    const list = completedModels(t);
    return list.find(m => !m.reference_only && (finite(m.pv?.base) || finite(m.irr_pct?.base)))
      || list.find(m => finite(m.pv?.base) || finite(m.irr_pct?.base))
      || list[0] || null;
  }
  function indexedPrimary(t) {
    if (!t?.ticker || !completedStore) return null;
    const rawD = t.valuation_decision || {};
    const reasonStr = String(rawD.calculation_reason || '');
    if (rawD.calculation_status === 'identity_gap' || /quote_issuer_mismatch|identity_conflict/.test(reasonStr)) return null;
    const record = completedStore[t.ticker];
    const models = (record?.models || []).filter(m => !record.issuer_effective || m.as_of >= record.issuer_effective);
    return models.find(m => !m.reference_only && (finite(m.pv?.base) || finite(m.irr_pct?.base)))
      || models.find(m => finite(m.pv?.base) || finite(m.irr_pct?.base))
      || null;
  }
  // A stored model backs a buy price only while the pipeline still accepts it. A flagged
  // model stays readable with its date. The two mechanical formulas are a cross-check on a
  // real model, so they never set a price to buy at, however fresh they are.
  const formulas=new Set(['autonomous_compounder','first_pass_screen']);
  function standing(m) {
    if(!m)return {usable:false,kind:'none',label:'No model yet'};
    if(m.tier==='owner_study')return {usable:true,kind:'current',label:m.label};
    if(formulas.has(m.tier))return {usable:false,kind:'formula',label:'Formula only'};
    if(m.reference_only)return {usable:false,kind:'reference',label:'Old reference'};
    if(m.gaps?.length||m.active_status&&m.active_status!=='available')return {usable:false,kind:'stale',label:'Needs update'};
    return {usable:true,kind:'current',label:m.label};
  }
  const buyPrice=m=>standing(m).usable&&finite(m.entry_12pct)?m.entry_12pct:null;
  function deepDiveOf(t) {
    return completedStore?.[t?.ticker]?.deep_dive || (t?.deep_dive?.date ? t.deep_dive : null);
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
  g.ResearchData={decision,describe,restoreTraces,merge,compare,sort,missing,aliases,setCompletedIndex,loadCompletedIndex,completedModels,bestCompleted,indexedPrimary,deepDiveOf,standing,buyPrice};
  if(typeof module!=='undefined')module.exports=g.ResearchData;
})(typeof window==='undefined'?globalThis:window);
