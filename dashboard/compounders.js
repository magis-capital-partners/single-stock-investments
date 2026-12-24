(function (global) {
  'use strict';
  let roster = null, serialRoster = null, pending = null;
  const filterSets = {
    compounders: {group:'all', status:'all', sort:'distance', query:''},
    'serial-acquirers': {group:'all', status:'all', sort:'distance', query:''},
  };
  const rosterFor = scope => scope === 'serial-acquirers' ? serialRoster : roster;
  const esc = s => String(s ?? '').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const num = n => typeof n === 'number' && Number.isFinite(n) ? n : null;
  const pct = n => global.DashboardFormat.percentValue(n);
  function load() {
    if (!pending) pending = Promise.all(['compounders', 'serial_acquirers'].map(name =>
      fetch(`data/${name}.json`).then(r=>{if(!r.ok)throw Error('Company list unavailable');return r.json();})
    )).then(([quality, serial])=>{roster=quality;serialRoster=serial;return quality;}).catch(e=>{pending=null;throw e;});
    return pending;
  }
  function member(ticker) { return [...(roster?.companies || []), ...(serialRoster?.companies || [])].find(r=>r.ticker===ticker || r.aliases?.includes(ticker)); }
  function count(scope) { return rosterFor(scope)?.companies.length || 0; }
  function mergeCoverage(tickers) {
    // Catalogued listings are visible immediately while the research pipeline
    // builds their first detail shard. Never synthesize financial estimates.
    const known = new Set(tickers.map(t=>t.ticker));
    for (const c of [...(roster?.companies || []), ...(serialRoster?.companies || [])]) {
      if (known.has(c.ticker) || c.aliases?.some(alias=>known.has(alias))) continue;
      tickers.push({ticker:c.ticker, company:c.name, display_ticker:c.ticker,
        quote_ticker:c.quote_ticker || c.ticker, market:c.market, exchange:c.exchange, units:c.units,
        classification:c.classification || {}, coverage_status:'catalogued',
        valuation_decision:{status:'missing', model_level:'unmodeled', return_publishable:false},
        recent_files:[], links:{}, completeness:0, pdf_count:0, __detail:true});
      known.add(c.ticker);
    }
  }
  function reset() { Object.values(filterSets).forEach(f=>Object.assign(f,{group:'all',status:'all',sort:'distance',query:''})); }
  function rows(tickers, scope='compounders', coveredOnly=false) {
    return (rosterFor(scope)?.companies || []).filter(c=>!coveredOnly || tickers.some(t=>t.ticker===c.ticker || c.aliases?.includes(t.ticker))).map(c=>{
      const t=tickers.find(t=>t.ticker===c.ticker) || tickers.find(t=>c.aliases?.includes(t.ticker)) || {};
      const d=global.ValuationViz?.decisionOf?.(t) || t.valuation_decision || {}, f=t.shared_forecast;
      // Consume the same publication decision as the company page; never resurrect a withheld return.
      const verified=Boolean(d.research_return_available ?? d.return_publishable);
      const price=verified ? num(d.price_per_share ?? f?.quote?.value) : null;
      const entries=verified ? (f?.status==='available'?f.buy_prices || []:d.buy_prices || (t.pricing_analysis?.buy_zones?.status==='available'?t.pricing_analysis.buy_zones.zones:[]) || []) : [];
      const entry=entries.find(z=>z.hurdle_pct===12) || entries[0];
      const target=num(entry?.prices?.base ?? entry?.price);
      const distance=price>0 && target>0 ? 100*(price/target-1) : null;
      const irr=verified ? num(d.forward_return_at_price_pct?.base) : null;
      const status=distance===null ? 'needs_evidence' : distance<=0 ? 'entry_zone' : 'watch';
      return {...c, record:t, ticker:t.ticker || c.ticker, price,target,distance,irr,status,entry};
    });
  }
  const methods = {retained_owner_cash:'Cash after reinvestment', parent_book_value:'Parent book value', royalty_distribution:'Royalty distributions'};
  const checkStatus = {pending:'Pending', awaiting_comparable_evidence:'Awaiting comparable filing', observed:'Reported'};

  function reviewLabel(record) {
    const viz = global.ValuationViz;
    return viz?.reviewLabels?.[viz.progressRow?.(record)?.review] || 'Review unavailable';
  }

  function screenLabel(info) {
    if (!info?.screen_status) return 'Screen unknown';
    if (info.screen_status !== 'available') return 'Screen unavailable';
    return (methods[info.route] || 'Research') + ' screen';
  }

  function cashTable(companies, total) {
    const samples=companies.filter(c=>c.review?.cash).map(c=>[c.ticker,c.review.cash]);
    if (total) samples.unshift(['All tested',total]);
    if (!samples.length) return '';
    return `<div class="desk-table" tabindex="0" role="region" aria-label="Annual cash comparison">
      <table><thead><tr><th>Sample</th><th>Years</th><th>Flat error</th><th>Screen error</th><th>Driver error</th><th>Joint error</th>
      <th>Screen hits</th><th>Joint hits</th><th>Fixed width hits</th><th>Screen width</th><th>Joint width</th></tr></thead>
      <tbody>${samples.map(([name,c])=>`<tr><td>${esc(name)}</td><td>${esc(c.n)}</td>${['flat','screen','driver','joint'].map(k=>`<td>${pct(c.mae[k])}</td>`).join('')}
        <td>${esc(c.screen_hits)}</td><td>${esc(c.joint_hits)}</td><td>${esc(c.fixed_hits)}</td><td>${pct(c.screen_width)}</td><td>${pct(c.joint_width)}</td></tr>`).join('')}</tbody></table></div>
      <p class="desk-caption">Errors are mean absolute errors as a percentage of prior cash. Flat repeats the last year. Driver estimates sales and margins separately. Joint pairs each year’s sales growth and cash margin. Fixed width moves the original range to the joint estimate without widening it.</p>`;
  }

  function researchSummary(list) {
    const sample=list.cash_comparison, all=sample?.total;
    if (!all) return '';
    const available=list.companies.filter(c=>c.review?.screen_status==='available').length;
    return `<details class="cr-comparison"><summary>Historical cash checks · ${esc(all.n)} outcomes across ${esc(sample.issuers)} companies</summary>
      <p>Across the full watchlist, ${available} of ${list.companies.length} companies have a separate research screen. Only the companies below contributed to this annual cash test through ${esc(sample.as_of)}.</p>
      <p>The original screen captured ${esc(all.screen_hits)} of ${esc(all.n)} outcomes. The joint method captured ${esc(all.joint_hits)} and captured ${esc(all.fixed_hits)} at the original width. These tests measure company cash. They do not validate investment returns.</p>
      ${cashTable(list.companies, all)}</details>`;
  }

  function reviewPanel(record) {
    const company=roster?.companies.find(c=>c.ticker===record.ticker), info=company?.review;
    if (!info) return '';
    const q=info.quarter;
    const reason=global.ValuationViz?.progressRow?.(record)?.reason;
    return `<section class="cr-checks" aria-label="Valuation review">
      <h3>${esc(reviewLabel(record))}</h3>
      ${reason ? `<p>${esc(reason)}</p>` : ''}
      <p class="desk-caption">${esc(screenLabel(info))} · ${esc(info.screen_as_of)}. Screening results do not establish an independently reviewed return.</p>
      ${info.next_check ? `<p><strong>What to check next</strong> · ${esc(info.next_check)}</p>` : ''}
      ${q ? `<p>Sales and operating profit for the quarter ending ${esc(q.period)} · ${esc(checkStatus[q.status] || 'Unknown')} as of ${esc(q.as_of)}</p>` : ''}
      ${info.cash ? `<details><summary>Annual cash checks · ${esc(info.cash.n)} observations through ${esc(roster.cash_comparison?.as_of)}</summary>${cashTable([company])}</details>` :
        '<p class="desk-caption">No observations for this company in the annual cash comparison. The group error rate does not apply here.</p>'}
    </section>`;
  }

  // Keep owner estimates only in memory. The signed-in index is the sole
  // source for these rows. Never cache a local preview or a static fallback.
  let estimates=new Map(), generation=0, lastCheck=0, pendingCheck=null;
  function updateEstimates(next) {
    const changed=JSON.stringify([...estimates])!==JSON.stringify([...next]);
    estimates=next;
    if (changed) global.dispatchEvent?.(new Event('owner-valuations'));
  }
  function ownerModel(t) {
    const m=estimates.get(t.ticker);
    if (!m || Date.now()-lastCheck>300000) return null;
    const d=t.valuation_decision || {};
    if (d.research_return_available ?? d.return_publishable) return null;
    if (d.dates?.price_as_of>m.price_as_of) return null;
    const currency=d.quote_currency || t.units?.currency || t.shared_forecast?.quote?.currency;
    if (currency && currency!==m.currency) return null;
    // Never join the predecessor's detail page to the new Class A claim.
    const issuer=member(t.ticker);
    if (issuer?.issuer_effective) {
      if (m.as_of<issuer.issuer_effective || t.company!==issuer.name) return null;
    } else if (d.calculation_status==='identity_gap' || /quote_issuer_mismatch|identity_conflict/.test(d.calculation_reason)) return null;
    return m;
  }
  function refreshStudies(ifStale=false) {
    if (ifStale && Date.now()-lastCheck<300000) return;
    if (!roster || !global.CompounderStudy?.valuationRows) return;
    if (!pendingCheck) pendingCheck=studyLoader(false)('index').then(()=>{},()=>{}).finally(()=>{pendingCheck=null;});
    return pendingCheck;
  }
  function studyLoader(allowSnapshot=true) {
    let snapshot=false;
    return async function loadStudy(part,digest) {
      const ticket=part==='index'?++generation:generation;
      try {
        const data=await request(part,digest);
        if (part==='index' && ticket===generation && global.CompounderStudy?.valuationRows) {
          lastCheck=Date.now();
          updateEstimates(snapshot?new Map():global.CompounderStudy.valuationRows(data,roster.companies));
        }
        return data;
      } catch (error) {
        if (error.denied || (part==='index' && ticket===generation)) {
          generation++;
          lastCheck=Date.now();
          updateEstimates(new Map());
        }
        throw error;
      }
    };
    async function request(part,digest) {
      const options={credentials:'same-origin',mode:'same-origin',cache:'no-store',redirect:'error'};
      let response;
      if (part==='index') snapshot=false;
      if (!snapshot) {
        response=await fetch('/api/compounder-studies?part='+encodeURIComponent(part),options);
        if (allowSnapshot && part==='index' && [404,503].includes(response.status)) snapshot=true;
      }
      if (snapshot) response=await fetch(`data/compounder-studies/${part}.json`,options);
      if (!response.ok) throw Object.assign(Error('Study unavailable'),{denied:[401,403].includes(response.status)});
      const bytes=await response.arrayBuffer();
      if (digest) {
        const hash=new Uint8Array(await crypto.subtle.digest('SHA-256',bytes));
        if (Array.from(hash,n=>n.toString(16).padStart(2,'0')).join('')!==digest) throw Error('Revision mismatch');
      }
      return JSON.parse(new TextDecoder().decode(bytes));
    }
  }
  const statusLabels = {entry_zone:'At entry threshold',watch:'Above 12% entry',modeled:'Valued · check entry',needs_evidence:'Check listing / model'};
  function enrichDisplayRow(r) {
    const d = global.ValuationViz?.decisionOf?.(r.record) || r.record.valuation_decision || {};
    const identityBlocked = d.calculation_status === 'identity_gap' || /quote_issuer_mismatch|identity_conflict/.test(String(d.calculation_reason || ''));
    const activeReady = Boolean(d.research_return_available ?? d.return_publishable);
    const owner = !activeReady && ownerModel(r.record);
    const idx = owner || (!activeReady && !identityBlocked ? global.ResearchData?.indexedPrimary?.(r.record) : null);
    const recCur = d.quote_currency || r.record.units?.currency || r.record.shared_forecast?.quote?.currency || r.record.currency || 'USD';
    const idxCur = idx?.currency || recCur;
    const sameCur = !idx?.currency || !recCur || idx.currency === recCur;
    const dPrice = owner?.price_used ?? r.price ?? (!identityBlocked ? num(d.price_per_share ?? r.record.shared_forecast?.quote?.value ?? (sameCur ? idx?.price_used : null)) : null);
    const dBase = activeReady ? num(d.value_per_share?.base) : num(idx?.pv?.base);
    // A stored model sets a price to buy at only while it is current. ResearchData decides that for every page.
    const standing = idx && global.ResearchData?.standing?.(idx) || null;
    const dTarget = r.target ?? (sameCur ? num(global.ResearchData?.buyPrice?.(idx)) : null);
    const dDistance = r.distance ?? (dPrice > 0 && dTarget > 0 && sameCur ? 100 * (dPrice / dTarget - 1) : null);
    const dIrr = r.irr ?? num(idx?.irr_pct?.base ?? idx?.companion_irr_pct?.base);
    const dStatus = r.status !== 'needs_evidence'
      ? r.status
      : (dDistance !== null ? (dDistance <= 0 ? 'entry_zone' : 'watch') : (dBase !== null || dIrr !== null ? 'modeled' : 'needs_evidence'));
    const dModelDate = owner?.as_of || d.dates?.model_as_of || idx?.as_of || null;
    const dTierLabel = activeReady ? 'Active forecast' : (idx?.label || null);
    const dStatusLabel = dStatus === 'modeled' && standing && !standing.usable ? standing.label : statusLabels[dStatus];
    return {...r, idx, recCur, idxCur, activeReady, dPrice, dBase, dTarget, dDistance, dIrr, dStatus, dStatusLabel, dModelDate, dTierLabel};
  }

  function render(host,tickers,scope='compounders') {
    if (!host) return;
    const roster=rosterFor(scope), filters=filterSets[scope];
    const title=scope==='serial-acquirers'?'Serial acquirers':'Quality compounders';
    const study=scope==='compounders' && global.CompounderStudy;
    const previous=study && host.querySelector('[data-private-study]');
    const all=rows(tickers,scope,true).map(enrichDisplayRow);
    const chosen=all.filter(r=>(filters.group==='all'||r.group===filters.group)&&(filters.status==='all'||r.dStatus===filters.status)&&(!filters.query||`${r.ticker} ${r.name}`.toLowerCase().includes(filters.query.toLowerCase())));
    chosen.sort((a,b)=>{
      const av=filters.sort==='buybacks'?global.BuybackViz?.metric(global.BuybackViz.company(a.ticker),'net_reduction_1y').value:filters.sort==='irr'?a.dIrr:filters.sort==='base'?a.dBase:a.dDistance;
      const bv=filters.sort==='buybacks'?global.BuybackViz?.metric(global.BuybackViz.company(b.ticker),'net_reduction_1y').value:filters.sort==='irr'?b.dIrr:filters.sort==='base'?b.dBase:b.dDistance;
      return av==null && bv==null ? a.ticker.localeCompare(b.ticker) : av==null?1:bv==null?-1:(av-bv)*(filters.sort==='distance'?1:-1);
    });
    const money=(n,r,curOverride)=>n===null||n===undefined?'—':global.DashboardFormat?.quote ? esc(global.DashboardFormat.quote(n,curOverride?{currency:curOverride,minor_unit_factor:1}:(r.record.units || {currency:r.recCur}))) : new Intl.NumberFormat(undefined,{maximumFractionDigits:2}).format(n);
    const valuedCount=all.filter(r=>r.dBase!==null||r.dIrr!==null).length;
    const sharedOpen=!previous || host.querySelector('[data-shared]')?.open !== false;
    host.innerHTML=`<section class="compounder-desk"><header class="compounder-head"><div><h1>${title}</h1><p>${scope==='serial-acquirers'?'Acquisition-led businesses · established, banks and emerging acquirers.':'Compare completed valuations, 12% entry prices, forward returns and share buybacks across the watchlist.'}</p></div><a href="#/ideas/buybacks">Explore buyback radar →</a></header>
      <div class="desk-stats"><div><strong>${all.length}</strong><span>Companies followed</span></div><div><strong>${valuedCount} / ${all.length}</strong><span>Valuations on file</span></div><div><strong>${all.filter(r=>r.dStatus==='entry_zone').length}</strong><span>At or below 12% entry</span></div><div><strong>${all.filter(r=>r.dStatus==='needs_evidence').length}</strong><span>Needs valuation</span></div></div>
      ${scope==='compounders'&&study?`<details class="cr-comparison" data-shared ${sharedOpen?'open':''}><summary>Historical cash checks &amp; methodology notes</summary>${researchSummary(roster)}</details>`:(scope==='compounders'?researchSummary(roster):'')}
      <div class="desk-controls"><label>Business group<select data-comp-group><option value="all">All groups</option>${(roster.groups||[]).map(g=>`<option value="${esc(g.id)}"${filters.group===g.id?' selected':''}>${esc(g.label)}</option>`).join('')}</select></label><label>Entry status<select data-comp-status>${[['all','All companies'],['entry_zone','At or below 12% entry'],['watch','Above 12% entry'],['modeled','Modeled (PV or IRR)'],['needs_evidence','Valuation needs evidence']].map(([k,v])=>`<option value="${k}"${filters.status===k?' selected':''}>${v}</option>`).join('')}</select></label><label>Order by<select data-comp-sort>${[['distance','Closest to 12% entry'],['irr','Highest forward IRR'],['buybacks','Share reduction · 1Y']].map(([k,v])=>`<option value="${k}"${filters.sort===k?' selected':''}>${v}</option>`).join('')}</select></label></div><p class="desk-caption">Shows active forecasts alongside completed underwritings, stock-specific proofs, cash-flow models, book-value compounder models and first-pass screens. Each row labels its model tier and date.</p><div class="desk-table" tabindex="0" role="region" aria-label="${title}"><table><thead><tr><th>Company</th><th>Entry status</th>${scope==='compounders'?'<th>Model review</th>':''}<th>Close / 12% entry</th><th>Base value</th><th>Above entry</th><th>Forward IRR</th><th>Shares reduced · 1Y</th></tr></thead><tbody>${chosen.map(r=>`<tr data-comp-ticker="${esc(r.ticker)}"><td><a class="desk-ticker" href="#/research/${scope}/${encodeURIComponent(r.ticker)}">${esc(r.ticker)}</a><small>${esc(r.name)}</small><small>${esc(roster.groups.find(g=>g.id===r.group)?.label)}</small></td><td><span class="desk-status ${r.dStatus}">${esc(r.dStatusLabel)}</span><small>${esc(r.dModelDate || 'No dated model')}</small></td>
      ${scope==='compounders'?`<td class="cr-status"><a href="#/research/compounders/${encodeURIComponent(r.ticker)}?section=valuation">${esc(r.dTierLabel || reviewLabel(r.record))}</a><small>${esc(reviewLabel(r.record))}</small></td>`:''}
      <td class="comp-price">${money(r.dPrice,r)}${r.idx?.tier==='owner_study'?'<small>'+esc(r.idx.price_as_of)+'</small>':''}<small>Entry ${money(r.dTarget,r,r.idxCur)}${r.entry?.hurdle_pct?' · '+esc(r.entry.hurdle_pct)+'% hurdle':(r.dTarget!=null?' · 12% hurdle':'')}</small></td><td class="comp-base">${money(r.dBase,r,r.idxCur)}${r.dTierLabel&&!r.activeReady?`<small>${esc(r.dTierLabel)}</small>`:''}</td><td class="comp-distance">${pct(r.dDistance)}</td><td class="comp-irr">${pct(r.dIrr)}${!r.activeReady&&r.idx?.irr_pct?.base==null&&r.idx?.companion_irr_label?`<small>${esc(r.idx.companion_irr_label)}</small>`:(r.idx?.horizon_years?`<small>${esc(r.idx.horizon_years)} yr</small>`:'')}</td><td><a href="#/research/${scope}/${encodeURIComponent(r.ticker)}?section=models&focus=buyback">${pct(global.BuybackViz?.metric(global.BuybackViz.company(r.ticker),'net_reduction_1y').value)}</a><small>Net share count change</small></td></tr>`).join('')}</tbody></table>${chosen.length?'':'<p class="desk-empty">No companies match these filters.</p>'}</div><p role="status" class="desk-caption">${chosen.length} of ${roster.companies.length} companies · ${scope==='serial-acquirers'?'Source: <a href="https://mcricenti.github.io/ma-compounders-tracker/" target="_blank" rel="noopener noreferrer">M&A Compounders Tracker</a>, updated '+esc(roster.source_updated)+'. Research candidates; membership is not a quality rating.':'Owner-maintained quality watchlist.'}</p>
      ${study?'<details open class="cr-comparison" data-private-study><summary>Deep multi-year owner studies</summary><div data-study-host></div></details>':''}</section>`;
    if (previous) host.querySelector('[data-private-study]').replaceWith(previous);
    else if (study) study.mountPublished(host.querySelector('[data-study-host]'),roster.companies,studyLoader());
    ['group','status','sort'].forEach(key=>host.querySelector('[data-comp-'+key+']').addEventListener('change',e=>{filters[key]=e.target.value;render(host,tickers,scope);}));
  }
  async function mount(host,tickers,loadDetail,scope='compounders') {
    const currentTickers=typeof tickers==='function'?tickers:()=>tickers;
    const version=String(Number(host.dataset.version||0)+1);host.dataset.version=version;
    host._ownerRefresh?.abort();
    const controller=global.AbortController && new global.AbortController();
    host._ownerRefresh=controller;
    global.addEventListener?.('owner-valuations',()=>{
      if (!host.isConnected || host.dataset.version!==version) controller?.abort();
      else if (host.querySelector('[data-private-study]')) render(host,currentTickers(),scope);
    },{signal:controller?.signal});
    try {
      await Promise.all([load(), global.BuybackViz?.load(), global.ResearchData?.loadCompletedIndex?.()]);
      if(!host.isConnected||host.dataset.version!==version)return;
      render(host,currentTickers(),scope);
      const queue=rows(currentTickers(),scope,true).filter(r=>r.record.detail_shard&&!r.record.__detail).map(r=>r.ticker);
      if(loadDetail)await Promise.all(Array.from({length:4},async()=>{while(queue.length && host.dataset.version===version && !host.hidden){const ticker=queue.shift();await loadDetail(ticker).catch(()=>{});}}));
      if(host.isConnected&&host.dataset.version===version&&!host.hidden)render(host,currentTickers(),scope);
    }catch(e){if(host.isConnected&&host.dataset.version===version)host.textContent=e.message;}
  }
  function studies(host, ticker) {
    if(!roster){host.textContent='Company studies unavailable.';return}
    const members=ticker?roster.companies.filter(c=>c.ticker===ticker||c.aliases?.includes(ticker)):roster.companies;
    host.innerHTML='<p class="desk-caption">Private scenarios and historical comparisons. Separate from the published forecast.</p><div data-study-host></div>'+(ticker?'':researchSummary(roster));
    return global.CompounderStudy?.mountPublished(host.querySelector('[data-study-host]'),members,studyLoader());
  }
  global.Compounders={load,member,ownerModel,refreshStudies,rows,mount,count,mergeCoverage,reset,reviewPanel,studies,rosters:()=>[roster,serialRoster].map(r=>r||{companies:[]})};
})(window);
