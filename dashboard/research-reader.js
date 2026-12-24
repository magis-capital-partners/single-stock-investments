/* Context shared by complete briefs and companies that only have a partial record. */
(function(g){
  'use strict';
  const fmt=g.DashboardFormat, D=g.ResearchData, P=g.StockResearchPreferences;
  const e=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const date=x=>x?fmt.date(x):'—';
  const pct=n=>fmt.percentValue(n,{maximumFractionDigits:1});
  const q=()=>new URLSearchParams(location.hash.split('?')[1]||'');
  const go=(id,label,key='')=>`<button type="button" class="sp-text-link" data-rw-go="${id}" data-rl-metric="${e(key)}">${e(label)} →</button>`;
  const fold=(label,html)=>html?`<details class="sp-method"><summary>${e(label)}</summary>${html}</details>`:'';
  const prefsKey='ssp-research-sections-v2';
  function orderedTabs(tabs){
    let order;
    try{order=JSON.parse(localStorage.getItem(prefsKey))}catch{}
    if(!Array.isArray(order)||order.length!==tabs.length||tabs.some(([id])=>!order.includes(id)))return [...tabs];
    return order.map(k=>tabs.find(([id])=>id===k));
  }
  function header(t,h) {
    const own=g.CompounderView?.ownerRow(t),v=own?{...D.describe(t),ready:false}:D.describe(t),d=v.d,owner=own || !v.ready && g.Compounders?.ownerModel?.(t);
    const idx=owner || (!v.ready?D.indexedPrimary?.(t):null);
    const money=n=>fmt.quote(n,d.quote_currency?{currency:d.quote_currency}:h.quoteUnitsOf(t),{minimumFractionDigits:2});
    const idxMoney=n=>fmt.quote(n,idx?.currency?{currency:idx.currency}:(d.quote_currency?{currency:d.quote_currency}:h.quoteUnitsOf(t)),{minimumFractionDigits:2});
    const headBase=v.ready?money(v.base):(idx?.pv?.base!=null?idxMoney(idx.pv.base):money(v.base));
    const headBaseLabel=owner?owner.label+' · '+date(owner.as_of):v.ready||!idx?.pv?.base?'Base value':`Base value · ${idx.label}`;
    const headIrrVal=owner?owner.irr_pct.base:v.ready?v.irr:(idx?.irr_pct?.base??idx?.companion_irr_pct?.base??v.irr);
    const headHz=v.ready?d.horizon_years:(idx?.irr_pct?.base!=null?idx.horizon_years:null);
    const headIrrLabel=v.ready||headIrrVal==null?'Forward IRR'+(headHz?' · '+headHz+' yr':''):`Forward IRR · ${idx?.irr_pct?.base!=null?(headHz?headHz+' yr':idx.label):(idx?.companion_irr_label||'ref')}`;
    // A compounder whose model is out of date shows that model's date, never its value or return.
    const desk=g.CompounderView?.row(t)?.decision, outdated=!own&&desk?.state==='update'&&desk.model_as_of;
    const related=g.ResearchList.related(t.ticker);
    const title=`<div class="rl-company"><strong>${e(t.display_ticker||t.ticker)}</strong> ${e(t.company)}
        <small>${e([t.exchange||t.market,d.quote_currency,t.quote_ticker!==t.ticker?t.quote_ticker:null].filter(Boolean).join(' · '))}</small>
        ${related.map(id=>`<a href="${e(g.ResearchList.target(id,'overview'))}">${e(id)}</a>`).join(' ')}</div>`;
    const value=(label,text,tab)=>`<button type="button" data-rw-go="${tab}"><small>${e(label)}</small><b>${e(text)}</b></button>`;
    return `<div class="rl-top"><button type="button" data-detail-close>← ${e(h.originLabel||'Back to list')}</button>
      ${g.ResearchList.footerFor(t.ticker)}<span class="rl-spacer"></span>
      <details class="rl-settings"><summary>Arrange tabs</summary><div class="rl-drawer">
      <button type="button" data-tab-move="-1">Move current tab left</button><button type="button" data-tab-move="1">Move current tab right</button>
      <button type="button" data-tab-move="0">Restore order</button></div></details></div>
      <div class="rl-headline">${title}${value('Close · '+date(owner?.price_as_of||d.dates?.price_as_of),owner?idxMoney(owner.price_used):money(v.close),'overview')}
      ${own?value('Buy below',idxMoney(own.entry_12pct),'valuation'):outdated?value('Last model',date(outdated),'valuation'):value(headBaseLabel,headBase,'valuation')}${outdated?'':value(own?'Return a year · '+own.label.toLowerCase():headIrrLabel,pct(headIrrVal),'valuation')}
      <button type="button" class="rl-state ${v.ready?'':'rl-gap'}" data-rw-go="valuation">${e(own?.state||[desk?.label,!desk||desk.state==='update'&&!v.ready?v.label:''].filter(Boolean).join(' · '))}</button></div>`;
  }
  function bind(root,tabs,activate){
    root.querySelectorAll('[data-tab-move]').forEach(b=>b.onclick=()=>{
      const nav=root.querySelector('.rw-tabs'),active=nav.querySelector('[aria-selected=true]').dataset.rwTab;
      const step=Number(b.dataset.tabMove),i=tabs.findIndex(([id])=>id===active);
      if(step===0)tabs.splice(0,tabs.length,...g.StockOnePager.tabs);
      else {const j=Math.max(0,Math.min(i+step,tabs.length-1));tabs.splice(j,0,...tabs.splice(i,1))}
      try{localStorage.setItem(prefsKey,JSON.stringify(tabs.map(([k])=>k)))}catch{}
      for(const [id] of tabs)nav.append(nav.querySelector('[data-rw-tab="'+id+'"]'));
      b.closest('details').open=false;
      activate(active,true);
    });
  }
  function sourceLink(ref,h,label='Model source'){
    if(!ref)return '—';
    const url=g.SourceLinks?g.SourceLinks.reference(ref):/^https?:\/\//i.test(ref)?ref:null;
    return url?h.linkHtml(url,e(label)):e(label);
  }
  function externalPulse(t){
    const chips=[];
    if(t.owned?.role==='long')chips.push(`<a class="rl-pulse-chip" href="#/portfolio/all/positions">Portfolio position</a>`);
    if((t.activist?.long_count||0)+(t.activist?.short_count||0)>0)chips.push(`<a class="rl-pulse-chip" href="#/insights/activism">Activist filings · ${(t.activist.long_count||0)+(t.activist.short_count||0)}</a>`);
    const bb=g.BuybackViz?.metric?.(t.buyback||g.BuybackViz?.company?.(t.ticker),'net_reduction_1y')?.value;
    if(Number.isFinite(bb)&&bb>=2)chips.push(`<a class="rl-pulse-chip" href="#/ideas/buybacks">1Y share reduction · ${e(pct(bb))}</a>`);
    if(t.cvr?.stage||t.separation?.stage)chips.push(`<a class="rl-pulse-chip" href="#/ideas/situations">Special situation · ${e(t.cvr?.stage||t.separation?.stage)}</a>`);
    if(t.index_membership?.status&&t.index_membership.status!=='n_a')chips.push(`<a class="rl-pulse-chip" href="#/ideas/situations/forced-sellers">Index watch · ${e(String(t.index_membership.status).replaceAll('_',' '))}</a>`);
    if((t.letter_discussants||[]).length)chips.push(`<a class="rl-pulse-chip" href="#/insights/investors/signals">Fund letters · ${t.letter_discussants.length}</a>`);
    const dive=D.deepDiveOf?.(t);
    if(dive?.ref){
      const url=g.SourceLinks?g.SourceLinks.reference(dive.ref):null;
      if(url)chips.push(url.startsWith('#')?`<a class="rl-pulse-chip" href="${e(url)}">Deep dive · ${e(date(dive.date))}</a>`:`<a class="rl-pulse-chip" href="${e(url)}" target="_blank" rel="noopener">Deep dive · ${e(date(dive.date))}</a>`);
    }
    return chips.length?`<div class="rl-pulse-bar" aria-label="Cross-workspace signals">${chips.join(' ')}</div>`:'';
  }
  function completedLedgerHTML(t,h){
    const models=D.completedModels?.(t)||[];
    if(!models.length)return '';
    const rows=models.map(m=>{
      const units=m.currency?{currency:m.currency}:h.quoteUnitsOf(t);
      const qVal=n=>n==null?'—':fmt.quote(n,units,{minimumFractionDigits:2});
      const pvBase=m.pv?.base!=null?qVal(m.pv.base):'—';
      const pvSpan=m.pv?.low!=null&&m.pv?.high!=null?`<small>${e(qVal(m.pv.low))} – ${e(qVal(m.pv.high))}</small>`:'';
      const irrCell=m.irr_pct?.base!=null?e(pct(m.irr_pct.base))+(m.horizon_years?`<small>${e(m.horizon_years)} yr</small>`:''):(m.output_basis==='present_value_today'?'<span class="rw-meta">Unavailable · undated PV</span>':'—');
      const statusText=m.reference_only?'Reference only · not Contract v3':m.active_status==='available'?'Active forecast':m.gaps?.length?m.gaps.map(gName=>g.ValuationViz?.forecastGapLabel?.(gName)||String(gName).replaceAll('_',' ')).join('; '):String(m.active_status||'Recorded').replaceAll('_',' ');
      return `<tr><th scope="row">${e(m.label)}${m.method?`<small>${e(String(m.method).replaceAll('_',' '))}</small>`:''}</th><td>${date(m.as_of)}${m.financial_period?`<small>Period ${date(m.financial_period)}</small>`:''}</td><td><strong>${e(pvBase)}</strong>${pvSpan}</td><td>${irrCell}</td><td>${D.buyPrice(m)!=null?e(qVal(m.entry_12pct)):'<span class="rw-meta">'+e(D.standing(m).label)+'</span>'}</td><td>${e(statusText)}<small>${sourceLink(m.source_ref,h,m.deep_dive_date?'Deep dive '+date(m.deep_dive_date):'Source')}</small></td></tr>`;
    }).join('');
    return `<section class="rl-block" data-completed-valuations><h3>Completed valuations on file · ${models.length}</h3><p class="rw-meta">Every completed valuation for ${e(t.ticker)} is preserved below with its model tier, dates and publication status. Reference and prior-filing models never override active ranking gates or capital authority.</p><div class="rl-scroll"><table><thead><tr><th scope="col">Model tier</th><th scope="col">Model date</th><th scope="col">Present value / share</th><th scope="col">Implied IRR</th><th scope="col">12% entry</th><th scope="col">Status &amp; source</th></tr></thead><tbody>${rows}</tbody></table></div></section>`;
  }
  function brief(t,h){
    const p=t.one_pager?.profile;
    const thesis=t.one_line_thesis||t.classification?.thesis||p?.focus;
    const risk=t.one_pager?.risks?.[0]||t.valuation_workbench?.valuation?.monitoring?.falsifiers?.[0];
    const riskText=typeof risk==='string'?risk:risk?.falsifier||risk?.metric||risk?.description;
    const negative=p?.countercase||t.investment_committee?.strongest_dissent;
    const keys=[...new Set([thesis,p?.focus].filter(Boolean))];
    const v=D.describe(t), best=!v.ready?D.bestCompleted?.(t):null;
    const bestUnits=best?.currency?{currency:best.currency}:h.quoteUnitsOf(t);
    const priorBanner=best&&(best.pv?.base!=null||best.irr_pct?.base!=null)?`<div class="rl-block rl-prior-callout"><strong>Archived · ${e(best.label)} on file (${date(best.as_of)})</strong> · ${best.pv?.base!=null?'PV '+e(fmt.quote(best.pv.base,bestUnits,{minimumFractionDigits:2})):'IRR '+e(pct(best.irr_pct.base))} · Active status: ${e(v.label)}. ${go('valuation','Inspect all completed valuations')}</div>`:'';
    return `${h.headerExtras||''}${externalPulse(t)}${priorBanner}<div class="sp-reading-grid"><section><h3>Investment thesis</h3><p>${e(keys.join(' ')||'No thesis recorded yet.')}</p>
      ${negative?'<p class="sp-counter">'+e(negative)+'</p>':''}${go('financials','Business drivers and financials')}</section>
      <section><h3>What to watch</h3><p>${e(riskText||h.watch?.title||v.reason)}</p>
      ${go('sources','Risks, events and evidence')}</section></div><section data-rl-review></section>
      ${t.one_pager?.quarantine_library?'':'<section data-company-library="summary"></section>'}
      ${fold('Research status, ownership and approvals',h.researchStatus?.())}
      ${fold('Market history and technical signals',h.marketHistory?.())}`;
  }
  function valuation(t,h){
    const v=D.describe(t),d=v.d;
    const quote=n=>fmt.quote(n,d.quote_currency?{currency:d.quote_currency}:h.quoteUnitsOf(t),{minimumFractionDigits:2});
    const f=t.shared_forecast, report=f?.market_sync?.latest_report;
    const label=d.method_profile||f?.model_basis||t.one_pager?.profile?.type||'Valuation';
    const issues=[...new Set((f?.gaps||[]).map(gap=>gap.code).filter(Boolean))];
    const gaps=issues.map(code=>g.ValuationViz?.forecastGapLabel(code)||code.replaceAll('_',' ')).filter(x=>!v.reason.includes(x));
    const archive=t.archived_forecast?fold('Conflicting publication · historical record only','<pre>'+e(JSON.stringify(t.archived_forecast,null,2))+'</pre>'):'';
    const cases=v.ready?`<div class="rl-band"><span>Bear <b>${e(quote(d.value_per_share.low))}</b></span>
      <span>Bull <b>${e(quote(d.value_per_share.high))}</b></span><span>Margin of safety <b>${pct(d.margin_of_safety_pct?.base)}</b></span></div>`:'';
    return `<div data-compounder-section></div><section class="rl-block"><h3>Shared forecast · ${e(String(label).replaceAll('_',' ').replace(/^./,c=>c.c?c:c.toUpperCase()))}</h3>
      <p>${e(v.reason)}</p>${gaps.length?'<ul>'+gaps.map(x=>'<li>'+e(x)+'</li>').join('')+'</ul>':''}${cases}${archive}
      <div class="rl-line">Model · ${date(d.dates?.model_as_of)}<span>Financial period · ${date(d.dates?.financial_period)}</span>
      <span>Filing · ${date(v.filed)}</span>${report?.source_url?h.linkHtml(report.source_url,'Open '+e(report.form||'filing')):''}</div>
      ${go('financials','Check reported figures')} ${go('sources','See evidence and reviews')}
      </section>${completedLedgerHTML(t,h)}<section data-rl-review></section>
      ${fold(f?'Forecast, cash flows, entry thresholds and reconciliation':'Historical calculations and research checklist',g.ResearchWorkspace.irrReadiness(t,h))}
      ${g.Compounders?.rosters?.()[0].companies.some(c=>c.ticker===t.ticker||c.aliases?.includes(t.ticker))?
        '<details class="sp-method" data-rl-owner><summary>Owner study and sensitivity cases</summary><div></div></details>':''}
      ${fold('Company models, sector screens and commodity exposures','<section data-company-models></section><section data-connected-screens></section><section data-company-commodities></section>')}`;
  }
  function events(t,h){
    if(t.one_pager?.quarantine_library)return [];
    const report=t.shared_forecast?.market_sync?.latest_report;
    const risks=(t.one_pager?.risks||[]).map(r=>typeof r==='string'?r:r.falsifier||r.metric||r.description);
    const rows=(h.developments||[]).map(r=>({date:r.date||r.as_of,label:r.label||r.title,type:r.type||'Development',url:r.url,source:r.source}));
    if(report?.filed)rows.unshift({date:report.filed,label:(report.form||'Report')+' · period ended '+date(report.period),type:'Filing',url:report.source_url});
    for(const label of risks.filter(Boolean))rows.push({type:'Risk trigger',label});
    const seen=new Set();
    return rows.filter(r=>{
      const id=[r.url,r.date,r.type,r.label].join('|');
      if(!r.label||seen.has(id))return false;seen.add(id);return true;
    }).sort((a,b)=>D.compare(a.date,b.date,-1));
  }
  function evidence(t,h){
    const items=events(t,h);
    const html=items.map(r=>`<tr><td data-order="${e(r.date)}">${date(r.date)}</td><td>${e(r.type)}</td><td>${e(r.source||'—')}</td>
      <td>${r.url?h.linkHtml(r.url,e(r.label)):e(r.label)}</td></tr>`).join('');
    const timeline=html?`<details class="sp-method" data-rl-events><summary>Risks and developments · ${items.length}</summary>
      <input type="search" placeholder="Find an event or risk" aria-label="Find an event or risk" data-rl-find>
      <div class="rl-scroll"><table><thead><tr><th>Date</th><th>Type</th><th>Source</th><th>Evidence</th></tr></thead><tbody>${html}</tbody></table></div></details>`:'';
    const archives=g.ResearchList.alternateFiles(t.ticker).map(id=>{
      const file='data/tickers/'+id.replace(/[^A-Za-z0-9._-]/g,'_')+'.json';
      return fold('Research filed under '+id,'<p><a href="'+e(file)+'" target="_blank" rel="noopener">Original company record · JSON</a></p><section data-company-library="alternate" data-company-ticker="'+e(id)+'"></section>');
    });
    return timeline+fold('Tasks and decision queue',g.ResearchList.tasksFor(t.ticker))+archives.join('');
  }
  async function review(host,t,h){
    const key='review:'+t.ticker;
    await P.load();
    if(!host.isConnected)return;
    const saved=P.get('views',key),v=D.describe(t),d=v.d;
    const currency=d.quote_currency, basis=t.shared_forecast?.market_sync?.basis_id;
    const snapshot={at:new Date().toISOString(),close:v.close,base:v.base,irr:v.irr,currency,basis,
      model:d.dates?.model_as_of,price:d.dates?.price_as_of,id:d.forecast_id,modelHash:t.shared_forecast?.forecast_hash||t.shared_forecast?.source_model_hash};
    const items=events(t,h).filter(x=>x.date&&x.label);
    snapshot.events=items.slice(0,12).map(r=>[r.date,r.label,r.url].join('|'));
    const updates=items.filter(x=>!saved||String(x.date)>=saved.at.slice(0,10)&&!saved.events?.includes([x.date,x.label,x.url].join('|'))).slice(0,3);
    const compare=saved&&saved.currency===currency&&saved.basis===basis&&basis;
    const pairs=[['Close','close'],['Base value','base'],['Forward IRR','irr']];
    const delta=compare?pairs.map(([label,k])=>{
      const a=saved[k],b=snapshot[k],changed=Number.isFinite(a)&&Number.isFinite(b);
      const show=n=>k==='irr'?pct(n):fmt.quote(n,{currency});
      return `<tr><th scope="row">${label}</th><td>${e(show(a))}</td><td>${changed?e(k==='irr'?fmt.points(b-a):show(b-a)):'—'}</td></tr>`;
    }).join(''):'';
    const explanation=saved?.modelHash&&snapshot.modelHash?(saved.modelHash===snapshot.modelHash?'Model inputs are unchanged.':'Model inputs changed. The individual contributions have not been reconciled.'):'';
    host.innerHTML=`<div class="rl-review"><div class="rl-line"><h3>${saved?'Since your review · '+date(saved.at):'Recent developments'}</h3>
      <button type="button" data-rl-mark>Save review snapshot</button></div>
      ${saved?'<p class="rw-meta">'+e(explanation)+' '+(compare?'':'No comparable verified share basis.')+'</p>':''}
      ${delta?'<table><thead><tr><th>Metric</th><th>At review</th><th>Change</th></tr></thead><tbody>'+delta+'</tbody></table>':''}
      ${updates.map(x=>'<p>'+date(x.date||x.as_of)+' · '+(x.url?h.linkHtml(x.url,e(x.label)):e(x.label))+'</p>').join('')}
      <small>Personal comparison only. Saving leaves tasks, model approval and research unchanged.</small></div>`;
    host.querySelector('[data-rl-mark]').onclick=async()=>{
      const current=D.describe(t);
      if(current.ready!==v.ready)return review(host,t,h);
      snapshot.at=new Date().toISOString();
      await P.set('views',key,snapshot);
      host.closest('#detail')?.querySelectorAll('[data-rl-review]').forEach(el=>review(el,t,h));
    };
  }
  async function focusMetric(panel,t,k,windowName){
    const host=panel.querySelector('[data-rl-result]');if(!host)return;
    const token={};host._request=token;
    try{
      const data=await g.FinancialChanges.load();
      if(!host.isConnected||host._request!==token)return;
      const mode=windowName==='ttm'?'ttm':'quarter';
      const id=data.aliases?.[t.ticker]||[t.ticker,...g.ResearchList.alternateFiles(t.ticker)].find(id=>data.rows?.[id])||t.ticker,row=data.rows?.[id];
      const c=row?.[mode]?.[k], fc=g.FinancialChanges;
      if(!k||!c){host.innerHTML=k?'<p>No comparable observation in this window. See the available series below.</p>':'';return}
      const d=c.status==='ok'?fc.delta(c):null;
      const change=d?d.u==='bp'?fmt.points(d.v/100):fc.format(d.v,d.u):fc.reason(c);
      const observation=(dateKey,value,refs)=>`<tr><td>${date(dateKey)}</td><td>${e(fc.format(value,c.unit,false))}</td><td>${fc.refLinks(row,refs)||'—'}</td></tr>`;
      host.innerHTML=`<div class="rl-block"><h3>${e(data.labels[k])} · ${mode==='ttm'?'Trailing 12 months':'Fiscal quarter'}</h3>
        <p>Year over year · ${e(change)}</p><table><thead><tr><th>Period</th><th>Reported</th><th>Sources</th></tr></thead><tbody>
        ${observation(c.period,c.value,c.sources)}${observation(c.prior_period,c.prior,c.prior_sources)}</tbody></table>
        <div class="rl-line"><button type="button" class="sp-text-link" data-rl-proof>Peer statistics and history</button>
        ${go('valuation','Review model')} ${go('sources','Source library')}</div></div>`;
      host.querySelector('[data-rl-proof]').onclick=()=>fc.proof(host,data,id,k,mode);
    }catch{if(host.isConnected)host.textContent='Comparison unavailable. The financial history remains below.'}
  }
  function hydrate(panel,t,h,id){
    D.loadCompletedIndex?.();
    panel.querySelectorAll('[data-rl-review]').forEach(el=>review(el,t,h));
    panel.querySelectorAll('[data-compounder-section]').forEach(el=>g.CompounderView?.mount(el,t,h));
    panel.querySelectorAll('[data-connected-screens]').forEach(el=>g.CompanyModels?.mountConnectedScreens?.(el,t.ticker,h));
    const owner=panel.querySelector('[data-rl-owner]');
    if(owner)owner.ontoggle=()=>{if(owner.open&&!owner.dataset.started){
      owner.dataset.started='yes';g.Compounders.studies(owner.querySelector('div'),t.ticker);
    }};
    const find=panel.querySelector('[data-rl-find]');
    if(find)find.oninput=()=>panel.querySelectorAll('[data-rl-events] tbody tr').forEach(row=>row.hidden=!row.textContent.toLowerCase().includes(find.value.toLowerCase()));
    if(id==='financials'){
      const strip=panel.querySelector('[data-rl-comparisons]');
      if(strip)g.FinancialChanges.mount(strip,null,t.ticker);
      focusMetric(panel,t,q().get('metric'),q().get('window'));
    }
    if(id==='sources'&&['updates','risks'].includes(q().get('section'))){
      const events=panel.querySelector('[data-rl-events]');if(events)events.open=true;
    }
  }
  function partial(id,t,h,r){
    if(id==='overview')return brief(t,h);
    if(id==='financials')return comparisons+'<section data-connected-screens></section>'+r.business();
    if(id==='valuation')return valuation(t,h)+fold('Recorded methods and calculation history',r.valuation())+'<section data-company-library="models"></section>';
    return evidence(t,h)+'<section data-company-library="sources"></section>'+fold('Research and decision history',r.evidence());
  }
  const comparisons='<section data-rl-result></section><details class="sp-method"><summary>Reported changes and peer comparisons</summary><div class="fc-summary" data-rl-comparisons></div></details>';
  g.ResearchReader={events,partial,comparisons,orderedTabs,header,brief,valuation,evidence,bind,hydrate,focusMetric,fold};
})(window);
