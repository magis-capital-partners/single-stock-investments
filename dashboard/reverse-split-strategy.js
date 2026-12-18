(function (global) {
  'use strict';
  const ROOT = 'data/reverse_split_strategy/';
  const sections = [
    ['overview','Results'],['execution','Live trading'],['live','Announcements'],
    ['shadow','Shadow'],['backtest','Backtest'],['trades','Trades'],['research','Studies'],
    ['metrics','Metrics'],['assumptions','Rules'],['comparisons','Timing & costs'],
    ['screen','Screening'],['provenance','Sources']
  ];
  function navigation(section) {
    const tab = ([id,name]) => `<button type="button" data-rss-section="${id}" aria-pressed="${section===id}">${name}</button>`;
    const groups = [
      { id: 'live', label: 'Live & Feed', items: [['live','Announcements'],['execution','Live trading'],['shadow','Shadow']] },
      { id: 'overview', label: 'Results & Trades', items: [['overview','Results'],['trades','Trades']] },
      { id: 'backtest', label: 'Research & Backtest', items: [['backtest','Backtest'],['research','Studies'],['metrics','Metrics'],['assumptions','Rules'],['comparisons','Timing & costs'],['screen','Screening'],['provenance','Sources']] },
    ];
    const activeGroup = groups.find(g => g.items.some(([id]) => id === section)) || groups[1];
    return `<nav class="rss-tabs" aria-label="Reverse-split strategy groups">
      ${groups.map(g => `<button type="button" data-rss-section="${g.id}" aria-pressed="${activeGroup===g}">${g.label}</button>`).join('')}
    </nav><nav class="rss-tabs rss-study" aria-label="Reverse-split section detail">${activeGroup.items.map(tab).join('')}</nav>`;
  }
  const esc = v => String(v ?? '').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const finite = v => typeof v === 'number' && Number.isFinite(v);
  const money = (v,d=0) => finite(v) ? `${v<0?'−':''}$${Math.abs(v).toLocaleString('en-US',{minimumFractionDigits:d,maximumFractionDigits:d})}` : '—';
  const num = (v,d=0) => finite(v) ? v.toLocaleString('en-US',{maximumFractionDigits:d}) : '—';
  const pct = v => finite(v) ? `${(v*100).toFixed(2)}%` : '—';
  const ratio = v => finite(v) ? v.toFixed(2) : '—';
  const price = v => finite(v) ? money(v,v<1?4:3) : '—';
  const words = v => String(v ?? '').replaceAll('_',' ');
  const tone = v => v<0?'rss-negative':v>0?'rss-positive':'';
  const link = (url,label) => {try {const u=new URL(url);return u.protocol==='https:'?`<a href="${esc(u.href)}" target="_blank" rel="noopener noreferrer">${esc(label)}</a>`:esc(label);}catch{return esc(label);}};
  const table = (caption,heads,rows) => `<div class="rss-scroll"><table><caption>${esc(caption)}</caption><thead><tr>${heads.map(h=>`<th scope="col">${esc(h)}</th>`).join('')}</tr></thead><tbody>${rows.length?rows.map(r=>`<tr>${r.map((x,i)=>i===0?`<th scope="row">${x}</th>`:`<td>${x}</td>`).join('')}</tr>`).join(''):`<tr><td colspan="${heads.length}">No matching observations.</td></tr>`}</tbody></table></div>`;
  const metric = (name,value,hint='') => `<div><dt>${esc(name)}</dt><dd>${value}</dd><small>${esc(hint)}</small></div>`;
  const cases = new Map(),controllers = new WeakMap();
  async function checked(file,expected){
    if(!/^[a-zA-Z0-9_.-]+\.json$/.test(file))throw new Error('Invalid strategy snapshot name.');
    const response=await fetch(ROOT+file,{cache:'no-cache'});if(!response.ok)throw new Error(`Strategy snapshot unavailable (${response.status}).`);
    const bytes=await response.arrayBuffer();
    if(expected){if(!global.crypto?.subtle)throw new Error('Open the secure dashboard to verify this strategy snapshot.');const hash=Array.from(new Uint8Array(await global.crypto.subtle.digest('SHA-256',bytes)),x=>x.toString(16).padStart(2,'0')).join('');if(hash!==expected)throw new Error('Strategy files are from different builds. Reload after the update finishes.');}
    return JSON.parse(new TextDecoder().decode(bytes));
  }
  const legacyMode = mode => ['raw_target','constrained'].includes(mode);
  const singleMode = mode => ['single','range'].includes(mode);
  const horizons = mode => legacyMode(mode)?[5,10,20]:mode==='single'?[1,4,5,7]:mode==='range'?[5]:[1,5,10,20];
  const sizingLabels = {single:'One name · score tiers',range:'One name · 20% stop estimate',score:'Score tiers · up to 3 names',fixed:'Fixed limits · up to 3 names',constrained:'Original ≥60 · constrained',raw_target:'Original ≥60 · $25,000 target'};
  const timingLabels = {split_day:'Split-day open',announcement:'Announcement open',post_split:'After split day'};
  const summaries = new Map();
  async function summary(legacy=false){
    if(!summaries.has(legacy)) summaries.set(legacy,checked(legacy?'legacy.manifest.json':'manifest.json').then(async m=>{
      const d=await checked(m.summary.file,m.summary.sha256);
      const expected=legacy?'announcement_h5_raw_target_base':'split_day_h5_single_base';
      if(m.schema!=='reverse_split_strategy.manifest.v1'||d.schema!=='reverse_split_strategy.summary.v1'||
         d.dataset_version!==m.dataset_version||d.authority!=='none'||d.research_only!==true||
         d.default_id!==expected||d.rules.minimum_ordinal!==2||d.rules.minimum_distress_score!==(legacy?60:0)||
         d.rules.stop!==null||!d.models.some(row=>row.id===expected)||
         (!legacy&&JSON.stringify(d.rules.score_bands)!=='[[0,1],[50,1.25],[60,1.5],[70,2]]'))
        throw new Error('Unexpected strategy definition.');
      return d;
    }).catch(e=>{summaries.delete(legacy);throw e;}));
    return summaries.get(legacy);
  }
  async function scenario(doc,id){const model=doc.models.find(m=>m.id===id);if(!model)throw new Error('This comparison is unavailable.');const key=doc.dataset_version+'/'+id;if(!cases.has(key))cases.set(key,checked(model.file,model.sha256).then(d=>{if(d.schema!=='reverse_split_strategy.scenario.v1'||d.dataset_version!==doc.dataset_version||d.id!==id||d.trades.length!==d.summary.entered)throw new Error('Strategy ledger does not match its summary.');const total=d.trades.reduce((a,t)=>a+t.net_pnl,0);if(Math.abs(total-d.summary.net_pnl)>.01||!d.reconciliation.all_cash_ledgers_reconcile)throw new Error('Trade totals do not reconcile.');return d;}).catch(e=>{cases.delete(key);throw e;}));return cases.get(key);}
  function chart(points,field,label,{bars=false}={}){const valid=points.filter(p=>finite(p[field]));if(!valid.length)return '<p>No marked observations.</p>';const w=720,h=220,L=74,R=18,T=16,B=30,values=valid.map(p=>p[field]);let lo=Math.min(0,...values),hi=Math.max(0,...values);if(lo===hi)hi=lo+1;const x=i=>L+i/Math.max(1,valid.length-1)*(w-L-R),y=v=>T+(hi-v)/(hi-lo)*(h-T-B);const ticks=[0,.5,1].map(q=>{const v=lo+(hi-lo)*q;return `<line x1="${L}" x2="${w-R}" y1="${y(v)}" y2="${y(v)}" class="rss-grid"/><text x="${L-8}" y="${y(v)+4}" text-anchor="end">${esc(money(v))}</text>`;}).join('');const body=bars?valid.map((p,i)=>`<rect x="${x(i)-Math.max(1,(w-L-R)/valid.length*.35)}" y="${Math.min(y(0),y(p[field]))}" width="${Math.max(1,(w-L-R)/valid.length*.7)}" height="${Math.max(.8,Math.abs(y(p[field])-y(0)))}" class="${p[field]<0?'rss-loss-bar':'rss-gain-bar'}"/>`).join(''):`<path d="${valid.map((p,i)=>`${i?'L':'M'}${x(i).toFixed(2)},${y(p[field]).toFixed(2)}`).join(' ')}" class="rss-line"/>`;return `<figure><figcaption>${esc(label)}</figcaption><svg viewBox="0 0 ${w} ${h}" role="img" aria-label="${esc(label)}">${ticks}${body}<text x="${L}" y="${h-5}">${esc(valid[0].date||valid[0].month)}</text><text x="${w-R}" y="${h-5}" text-anchor="end">${esc(valid.at(-1).date||valid.at(-1).month)}</text></svg></figure>`;}
  function selection(key,label,options,value){return `<label>${esc(label)}<select data-rss-control="${key}">${options.map(([v,n])=>`<option value="${esc(v)}"${String(v)===String(value)?' selected':''}>${esc(n)}</option>`).join('')}</select></label>`;}
  function formatMetric(k,v){if(v===null||v===undefined)return 'Unavailable';if(typeof v==='boolean')return v?'Yes':'No';if(typeof v!=='number')return esc(words(v));if(/(pnl|cost|fees|proceeds|liability|margin|exposure|equity|dollars|settlement_tail_accrual|position$|winner$|loser$|raw_target|entry_dollars|^(worst|best)_(day|trade|month)$|^median_month$|^mean_monthly|^common_mean_monthly|^nav_for_)/.test(k)&&!/(positions|ratio|sessions|children|entries|breach|return|names|applied)/.test(k))return money(v,2);if(/(return|win_rate|cagr|worst_adverse|borrow_apr|profit_share)/.test(k)&&!/(dollars|positions|sessions)/.test(k))return pct(v);return num(v,4);}
  function flatten(value,prefix='',out=[]){for(const[k,v]of Object.entries(value||{})){const key=prefix?prefix+'.'+k:k;if(Array.isArray(v))continue;if(v&&typeof v==='object')flatten(v,key,out);else out.push([key,v]);}return out;}
  function bandTable(doc) {
    if(!doc.rules.score_bands) return '';
    const rows=doc.rules.score_bands.map(([floor,weight],i)=>[
      ['Below 50','50 to below 60','60 to below 70','70 to 100'][i],num(weight,2)+'×',
      num(weight*.25,4)+'%',num(weight,2)+'%',money(weight*5000),num(weight*5,2)+'%'
    ]);
    return table('Score tiers · maximums before other limits',['Distress score','Weight','Equity per name','Historical entry volume','One-name ceiling','Shadow bid limit'],rows)+
      '<p>One-name replays start with a $10,000 maximum. The prospective simulation uses displayed bid depth. The historical ledger uses volume. Borrow, liquidity and account checks can reduce size to zero.</p>';
  }
  function overview(doc,d){
    const s=d.summary,legacy=legacyMode(d.mode),entryDays=new Set(d.trades.map(t=>t.entry_date)).size;
    const other=doc.models.find(m=>m.timing===d.timing&&m.h===d.h&&(singleMode(d.mode)?m.mode===(d.mode==='single'?'range':'single'):!singleMode(m.mode)&&m.mode!==d.mode)&&m.cost===d.cost);
    const comparison=other ? `<p>Under ${esc(sizingLabels[other.mode].toLowerCase())}, this replay produced ${money(other.summary.net_pnl)} net from ${num(other.summary.entered)} trades. ${singleMode(d.mode)?'An earlier cover frees the slot for other signals. The daily high cannot verify intraday fills.':'Different sizes can change which trades fit.'}</p>` : '';
    return `<dl class="rss-metrics">
      ${metric('Net marked profit',`<span class="${tone(s.net_pnl)}">${money(s.net_pnl)}</span>`,'After execution, commissions and borrow')}
      ${metric('Closing drawdown',money(-Math.abs(s.max_drawdown_dollars)),'Intraday losses can be larger')}
      ${metric('Entry days',num(entryDays),num(new Set(d.trades.map(t=>t.entry_date.slice(0,7))).size)+' active months')}
      ${metric('Trades / issuers',num(s.entered)+' / '+num(s.issuers),num(s.overdue_positions)+' late or open')}
      ${metric('Average short',money(s.mean_position),money(s.entry_dollars)+' cumulative entries')}
      ${metric('Daily Sharpe',ratio(s.conditional_daily_sharpe),'Modeled closing marks including idle days')}
    </dl>${comparison}
    <div class="rss-proof"><strong>${num(s.open_positions)} open · ${money(s.open_liability)} liability</strong><span>Historical fills and locates are unverified. ${!s.funded_performance_valid?'Funding or settlement remains unresolved. CAGR and Calmar are withheld.':''} ${num(s.fractional_cover_assumptions)} fractional cover assumptions.</span></div>
    <div class="rss-charts">${chart(d.daily,'pnl','Cumulative net trading P&L')}${chart(d.daily,'drawdown','Drawdown from prior closing peak')}${chart(d.monthly,'pnl','Calendar-month net P&L',{bars:true})}${chart(d.daily,'exposure','Remaining marked short exposure')}</div>
    ${d.options.scoreSizing?bandTable(doc):''}
    ${table('Entry year including subsequent costs',['Year','Trades','Issuers','Net contribution','Unresolved'],d.entry_years.map(y=>[esc(y.year),num(y.n),num(y.issuers),money(y.net_pnl),num(y.open)]))}
    <div class="rss-actions"><button type="button" data-rss-section="trades">Inspect every trade</button><button type="button" data-rss-section="assumptions">Read the rules</button></div>`;
  }
  function tradeDetail(t){return `<article class="rss-trade-detail" tabindex="-1" data-rss-detail><header><div><p class="rss-kicker">Trade audit · ${esc(t.id)}</p><h3>${esc(t.ticker)} <span>${esc(t.company)}</span></h3></div><button type="button" data-rss-close-trade>Close detail</button></header><div class="rss-trade-clock"><div><small>Source availability proxy</small><strong>${esc(t.known_at)}</strong></div><div><small>Short entry</small><strong>${esc(t.entry_date)} · 09:30 ET</strong></div><div><small>Split effective</small><strong>${esc(t.event_date)}</strong></div><div><small>Planned / actual cover</small><strong>${esc(t.planned_exit)} / ${esc(t.exit_date||'Unresolved')}</strong></div></div><dl class="rss-detail-metrics">${metric('Net profit',money(t.net_pnl,2))}${metric('Net / entry notional',pct(t.net_return))}${metric('Gross price P&L',money(t.gross_pnl,2))}${metric('Execution debit',money(t.execution_cost,2))}${metric('Commission and fees',money(t.commission_and_fees,2))}${metric('Borrow charge',money(t.borrow_cost,2),`${num(t.borrow_days)} billed days`)}${metric('Entry reference / modeled sale',`${price(t.entry_reference_price)} / ${price(t.entry_fill)}`)}${metric('Initial shares / notional',`${num(t.entry_shares)} / ${money(t.entry_notional,2)}`)}${metric('Remaining shares / liability',`${num(t.remaining_nominal_shares,8)} / ${money(t.open_liability,2)}`)}${metric('Distress score / period',`${ratio(t.score)} / ${esc(t.score_period)}`)}${metric('Sizing weight',num(t.score_multiplier??1,2)+'×',words(t.coverage_source||'original'))}${metric('Documented split ordinal',num(t.ordinal))}${metric('Fractional cover assumption',t.fractional_cover_assumption?'Yes — settlement unverified':'No fractional modeled cover')}</dl><p>${link(t.source_url,'Original split filing')} · ${link(t.score_source_url,'Financial source')} · Last price: ${esc(t.last_price_date)} · Security continuity: ${t.identity_unresolved?'unresolved':'not flagged by this replay'}. ${t.overdue?'The position outlasted its planned exit.':''}</p>${chart(t.position_marks,'pnl','Trade-level marked P&L, including accrued costs')}${table('Every modeled execution; these are not broker fill records',['Date / phase','Nominal shares','Reference price','Modeled fill','Price factor','Entry-basis units','Settlement'],t.executions.map(x=>[`${esc(x.date)} · ${esc(x.phase)}`,num(x.nominal_shares,8),price(x.reference),price(x.fill),num(x.price_factor,8),num(x.entry_basis_units,8),esc(x.settlement)]))}<p>Nominal share quantities change across splits. Entry-basis units keep the liability comparable; nominal entry and cover prices must not be compared without their price factor. No price stop or profit target applies.</p><details open><summary>Score evidence available before entry</summary><p>${t.score_freeze_at?'Archived disclosure score frozen '+esc(t.score_freeze_at)+' · '+num(t.signal_count)+' factors. Component filings are unavailable in this archive. ':''}Reported period ${esc(t.score_period)} · ${esc(t.score_currency)} · ${esc(words(t.score_status))}. The original score is a deterioration screen; it is not a probability or complete thesis.</p>${table('Source-bound financial observations',['Tag','Period start','Period end','Filed','Accession','Value'],t.evidence.map(x=>[esc(x.tag),esc(x.start||'—'),esc(x.end),esc(x.filed),esc(x.accession),num(x.value,4)]))}</details><details><summary>Prior splits supporting the repeat count</summary>${table('Only earlier documented actions public by the decision clock',['Effective date','Availability','New / old ratio','Evidence'],t.prior_splits.map(x=>[esc(x.date),esc(x.known_at),num(x.ratio,8),link(x.source_url,words(x.basis))]))}</details><details><summary>Share sizing and admission calculation</summary>${table('Whole-share sizing audit',['Input','Value'],flatten(t.sizing).map(([k,v])=>[esc(words(k)),formatMetric(k,v)]))}</details><details><summary>Every cash flow, including weekend borrow charges</summary>${table('Trade cash ledger; cash balance minus remaining liability equals net P&L',['Date','Category','Cash amount'],t.cashflows.map(x=>[esc(x.date),esc(words(x.category)),money(x.amount,4)]))}</details><details><summary>Every position mark</summary>${table('Derived session-close position ledger',['Date','Nominal shares','Mark','Liability','Net marked P&L','Borrow to date','Last price / stale'],t.position_marks.map(x=>[esc(x.date),num(x.nominal_shares,8),price(x.nominal_mark),money(x.liability,2),money(x.pnl,2),money(x.borrow_to_date,2),`${esc(x.last_price_date)}${x.stale?' · stale':''}`]))}</details></article>`;}
  function trades(doc,d,state){const q=state.query.trim().toLowerCase();let rows=d.trades.filter(t=>(!q||`${t.ticker} ${t.company} ${t.issuer}`.toLowerCase().includes(q))&&(!state.year||t.entry_date.startsWith(state.year))&&(!state.outcome||state.outcome==='unresolved'&&t.status==='unresolved'||state.outcome==='winner'&&t.net_pnl>0||state.outcome==='loser'&&t.net_pnl<0));rows=rows.slice().sort((a,b)=>state.sort==='worst'?a.net_pnl-b.net_pnl:state.sort==='best'?b.net_pnl-a.net_pnl:a.entry_date.localeCompare(b.entry_date)||a.ticker.localeCompare(b.ticker));const years=[...new Set(d.trades.map(t=>t.entry_date.slice(0,4)))].sort();const detail=d.trades.find(t=>t.id===state.trade);return `<h3>Every trade in this exact scenario</h3><p>${num(d.trades.length)} total modeled positions. All matching trades are shown; no winners are omitted and unresolved liabilities remain visible.</p><div class="rss-ledger-controls"><label>Find a trade<input type="search" data-rss-search="query" value="${esc(state.query)}" placeholder="Ticker, company or SEC issuer"></label>${selection('year','Entry year',[['','All years'],...years.map(x=>[x,x])],state.year)}${selection('outcome','Outcome',[['','All outcomes'],['winner','Net winners'],['loser','Net losers'],['unresolved','Unresolved']],state.outcome)}${selection('sort','Order',[['date','Entry date'],['worst','Worst net result'],['best','Best net result']],state.sort)}</div><p role="status" data-rss-trade-count>${num(rows.length)} of ${num(d.trades.length)} trades shown · matching net P&amp;L ${money(rows.reduce((a,t)=>a+t.net_pnl,0),2)}</p>${table('Trade ledger — select a ticker for the full audit',['Ticker / company','Entry → cover','Effective split','Score / weight / ordinal','Entry shares','Short notional','Gross P&L','Execution','Fees','Borrow','Net P&L','Net return','Status'],rows.map(t=>[`<button type="button" class="rss-trade-link" data-rss-trade="${esc(t.id)}">${esc(t.ticker)}</button><small>${esc(t.company)}</small>`,`${esc(t.entry_date)} → ${esc(t.exit_date||'Open')}`,esc(t.event_date),`${ratio(t.score)} / ${num(t.score_multiplier??1,2)}× / ${num(t.ordinal)}`,num(t.entry_shares),money(t.entry_notional,2),money(t.gross_pnl,2),money(t.execution_cost,2),money(t.commission_and_fees,2),money(t.borrow_cost,2),`<span class="${tone(t.net_pnl)}">${money(t.net_pnl,2)}</span>`,pct(t.net_return),esc(words(t.status))]))}<div class="rss-actions"><button type="button" data-rss-export="trades">Download all trades as CSV</button><button type="button" data-rss-export="scenario">Download the full scenario audit</button></div>${detail?tradeDetail(detail):'<p>Select a ticker to inspect its fills, costs, financial evidence and every position mark.</p>'}`;}
  function metrics(doc,d){const metadata=new Set(['ordinal','financial','fastStats','causalCarry','target','horizon','cost','cap','nav','maximumNames','ssrMode','startDate']);return `<h3>Every reported metric</h3><p>Returns on entry notional differ from account returns. Daily ratios describe modeled marks. A dash or “Unavailable” is not a zero. Account CAGR and Calmar are withheld when positions or funding remain unresolved.</p>${table('Complete account, trade, cost, risk, capacity and coverage statistics',['Metric','Value','Definition'],flatten(d.summary).filter(([k])=>!metadata.has(k)).map(([k,v])=>[esc(words(k)),formatMetric(k,v),`<span class="rss-definition">${esc(doc.metric_definitions?.[k]||(k.startsWith('funnel.')?'Number of candidates at this admission step.':'Selected replay parameter.'))}</span>`]))}${table('Monthly marked trading P&L, including idle months',['Month','Net change'],d.monthly.map(x=>[esc(x.month),money(x.pnl,2)]))}<details><summary>Every daily account mark</summary>${table('Session ledger',['Date','Net P&L','Daily change','Drawdown','Exposure','Margin','Open names','Stale liability'],d.daily.map(x=>[esc(x.date),money(x.pnl,2),money(x.change,2),money(x.drawdown,2),money(x.exposure,2),money(x.margin,2),num(x.open_names),money(x.stale_liability,2)]))}</details>`;}
  function assumptions(doc,d){return `<h3>Strategy rules</h3>${bandTable(doc)}<p>These rules describe the selected historical research candidate. Changing an entry clock, cost, fill assumption or residual treatment changes the experiment.</p><dl class="rss-assumptions">${doc.assumptions.map(a=>`<div><dt>${esc(words(a.id))}</dt><dd>${esc(a.description)}</dd></div>`).join('')}</dl><details open><summary>How the financial distress score is calculated</summary><p>${esc(doc.score_method.basis)} ${esc(doc.score_method.formula)}</p>${table('Inherited score components; missing observations are omitted',['Signal','Definition','Weight','Zero distress','Full distress'],doc.score_method.signals.map(x=>[esc(x.name),`<span class="rss-definition">${esc(x.definition)}</span>`,num(x.weight,1),esc(x.zero),esc(x.full)]))}<p>${esc(doc.score_method.leverage_adjustments)}</p><p>${esc(doc.score_method.limitations)}</p></details><details open><summary>Selected replay parameters</summary>${table('Exact selected parameters',['Parameter','Value'],flatten(d.options).map(([k,v])=>[esc(words(k)),formatMetric(k,v)]))}</details><details><summary>Fee schedule and scenario definitions</summary><pre>${esc(JSON.stringify({cost_cases:doc.cost_cases,fees:doc.fee_schedule},null,2))}</pre></details>`;}
  function compare(doc,d){
    const rows=filter=>doc.models.filter(filter).map(m=>[
      esc(timingLabels[m.timing]+' · '+m.h+'d · '+sizingLabels[m.mode]+' · '+words(m.cost)),
      num(m.summary.entered),money(m.summary.net_pnl),money(-Math.abs(m.summary.max_drawdown_dollars)),
      ratio(m.summary.conditional_daily_sharpe),money(m.summary.borrow_cost),num(m.summary.open_positions)]);
    const grid=(title,filter)=>table(title,['Scenario','Trades','Net profit','Drawdown','Sharpe','Borrow','Open'],rows(filter));
    return `<h3>Timing, sizing and costs</h3>
      <p>${legacyMode(d.mode)?'Original study with a minimum score of 60.':'All scored repeats. Only the split-day replay includes the recovered disclosure pool. One-name studies use one attempt per date at the split-day open. The wider studies allow three concurrent names for holds longer than a day.'} Changing timing or capacity can change the trades admitted.</p>
      ${grid('Holding period',m=>m.timing===d.timing&&m.mode===d.mode&&m.cost===d.cost)}
      ${grid('Entry timing',m=>m.h===d.h&&m.mode===d.mode&&m.cost===d.cost)}
      ${grid('Cost assumptions',m=>m.timing===d.timing&&m.h===d.h&&m.mode===d.mode)}
      ${grid('Sizing',m=>m.timing===d.timing&&m.h===d.h&&m.cost===d.cost)}
      ${legacyMode(d.mode)?legacyComparison(doc):''}`;
  }
  function legacyComparison(doc){return `<h3>Original study · same cohort and exit date</h3>${table('Score≥60 cohort; fixed exit ten post-split sessions later',['Entry','Observed / eligible','Companies','Mean gross short return','Median gross short return'],doc.comparison.gross.gross.filter(r=>r.rule==='second_score60'&&r.h===10).map(r=>[esc(words(r.timing)),`${num(r.observed)} / ${num(r.eligible)}`,num(r.issuers),pct(r.mean_gross_short_return),pct(r.median_gross_short_return)]))}${table('Same admitted-event intersection; fixed common exit',['Entry','Matched trades','Gross return','Borrow drag','Net after all modeled costs'],doc.comparison.gross.economics.filter(r=>r.rule==='second_score60'&&r.h===10).map(r=>[esc(words(r.timing)),num(r.same_admitted_events),pct(r.mean_gross_return),pct(r.mean_borrow_drag),pct(r.mean_net_return)]))}<h3>Stop-loss result</h3><p>${esc(doc.comparison.stop_findings)} This selected strategy keeps no price stop.</p>`;}
  function screening(doc,d,state){const q=state.screenQuery.trim().toLowerCase(),rows=d.candidates.filter(r=>!q||`${r.ticker} ${r.company} ${r.reason_label}`.toLowerCase().includes(q));return `<h3>Every screened candidate and rejection</h3><p>These ${num(d.candidates.length)} repeat-split candidates include those missing a current score. Only the selected clock is shown. The decision uses information available by entry, with recorded volume as a retrospective fill limit.</p>${table('Decision counts',['Reason','Candidates'],Object.entries(d.screening_counts).map(([reason,n])=>[esc(doc.reason_labels[reason]||words(reason)),num(n)]))}<label class="rss-search">Find a candidate or reason<input type="search" data-rss-search="screenQuery" value="${esc(state.screenQuery)}" placeholder="Ticker, company or rejection reason"></label>${table('Complete screening and execution-admission audit',['Ticker / company','Proposed entry','Effective date','Ordinal','Score','Weight','Decision','Source'],rows.map(r=>[`${esc(r.ticker)}<small>${esc(r.company)}</small>`,esc(r.entry_date),esc(r.event_date),num(r.ordinal),ratio(r.score),r.score_multiplier?num(r.score_multiplier,2)+'×':'—',esc(r.reason_label),link(r.source_url,'Filing')]))}`;}
  function provenance(doc,d){return `<h3>Evidence and reconciliation</h3><dl class="rss-detail-metrics">${metric('Observed broker fills',num(doc.evidence.actual_broker_fills))}${metric('Approved historical locates',num(doc.evidence.approved_historical_locates))}${metric('Exact announcement timestamps',num(doc.evidence.exact_press_release_timestamps))}${metric('Scenario reproductions',num(doc.validation.scenario_reproductions))}${metric('Trade total',money(d.reconciliation.trade_sum,2))}${metric('Ledger difference',money(d.reconciliation.delta,2))}</dl><p>Forward validation: ${esc(doc.evidence.forward_validation)}. The historical grid is exploratory; this display does not confer trading authority.</p><ul>${doc.sources.map(s=>`<li>${link(s.url,s.label)}</li>`).join('')}</ul><details><summary>Build identifiers and exact research definition</summary><pre>${esc(JSON.stringify({strategy_id:doc.strategy_id,dataset_version:doc.dataset_version,scenario:d.id,as_of:doc.as_of,rules:doc.rules,validation:doc.validation,reconciliation:d.reconciliation},null,2))}</pre></details>`;}
  function csv(rows){const fields=['ticker','company','entry_date','planned_exit','exit_date','event_date','ordinal','score','score_multiplier','coverage_source','entry_fill','entry_shares','entry_notional','gross_pnl','execution_cost','commission_and_fees','borrow_cost','net_pnl','net_return','remaining_nominal_shares','open_liability','status'];const cell=v=>{let s=String(v??'');if(typeof v==='string'&&/^[\s]*[=+@\-]/.test(s))s="'"+s;return '"'+s.replaceAll('"','""')+'"';};return [fields.map(cell).join(','),...rows.map(r=>fields.map(k=>cell(r[k])).join(','))].join('\r\n');}
  async function portfolio(host,section) {
    if (!['overview','backtest','assumptions','comparisons'].includes(section)) return;
    const panel=document.createElement('div');
    panel.innerHTML='<p role="status">Checking the two-name backtest…</p>';
    host.querySelector('.rss-tabs').after(panel);
    try {
      const data=await checked('portfolio-five.json','8026fecf0ef2d4d228b90e946eac5ec2b651e1b36a638f75a1134df705b8d648');
      if(panel.isConnected) global.ReverseSplitPortfolio.attach(panel,data);
    } catch {
      panel.innerHTML='<p role="alert">Two-name replay unavailable. The figures below are from the earlier study.</p>';
    }
  }
  function render(){return '<section class="rss" data-reverse-split-strategy><p role="status">Loading the repeat-split strategy and trade audit…</p></section>';}
  async function attach(container,options={}){const host=container.matches?.('[data-reverse-split-strategy]')?container:container.querySelector('[data-reverse-split-strategy]');if(!host||controllers.has(host))return;const state={section:sections.some(x=>x[0]===options.section)?options.section:'overview',timing:'split_day',h:5,mode:'single',cost:'base',query:'',year:'',outcome:'',sort:'date',trade:'',screenQuery:''};let doc,d,generation=0;
    function extension(){
      global.ReverseSplitLiveViz?.dispose(host);
      global.ReverseSplitShadowViz?.dispose(host);
      global.ReverseSplitExecutionViz?.dispose(host);
      const views={
        overview:['Reverse-split shorts',global.ReverseSplitResults,'[data-rs-results]'],
        shadow:['Intraday shadow tracking',global.ReverseSplitShadowViz,'[data-rss-shadow]'],
        live:['Announcement monitor',global.ReverseSplitLiveViz,'[data-rsl-live]'],
        research:['Reverse-split research',global.ReverseSplitResearchViz,'[data-rsr-research]'],
        execution:['Execution',global.ReverseSplitExecutionViz,'[data-rs-execution]'],
      };
      const view=views[state.section];
      if(!view)return false;
      const [title,viz,selector]=view;
      const execution=state.section==='execution';
      ++generation;
      host.removeAttribute("aria-busy");
      host.dataset.rssReady='true';
      host.innerHTML=`<header class="rss-header"><div><p class="rss-kicker">${state.section==='overview'?'Strategy results':'Reverse-split short'}</p><h2>${title}</h2><p>${state.section==='overview'?'':execution?'Follow NY4 from its evidence checks through fills and the final position.':'Documented repeat splits · financial score bands · separate research and live results.'}</p></div><span class="rss-status">${state.section==='overview'?'Backtest + live pilot · read only':execution?'Pilot and paper · read only':'Research and simulated positions · no orders'}</span></header>${navigation(state.section)}<div data-rss-body>${viz?.render()||'<p>This view is unavailable.</p>'}</div>`;
      portfolio(host,state.section);
      viz?.attach(host.querySelector(selector), async () => {
        const doc = await summary();
        return {doc, model:await scenario(doc,doc.default_id)};
      });
      return true;
    }
    const paintStrategy=()=>{if(!host.isConnected)return;if(extension())return;if(!doc||!d){load();return;}paint();};
    const controller={setSection(section){if(sections.some(x=>x[0]===section)&&state.section!==section){state.section=section;paintStrategy();}}};controllers.set(host,controller);
    function paint(){
      if(!host.isConnected||extension()||!doc||!d)return;
      host.dataset.rssReady='true';
      host.dataset.scenario=d.id;
      const legacy=legacyMode(d.mode);
      const subtitle=d.timing==='announcement'?'First eligible open after filing availability, before the split':
        d.timing==='split_day'?'First split-adjusted open when the action was known more than five minutes earlier':'First eligible open after split day';
      const note=legacy?'Archived study. The score cutoff and sizing limits reflect the original settings.':
        d.mode==='range'?'Daily high sensitivity only. The first 20% adverse move triggers a modeled cover. Timing and fills are unverified.':
        d.mode==='single'?'One open name, one attempt per date, $10,000 maximum. Entry counts as session one. No price stop. A partial cover keeps the slot occupied.':
        d.h===1?'One-name, same-session proxy. The daily model cannot observe live arrival times, displayed depth, stops or verified locates.':
        'The historical model uses recorded trading volume and assumes borrow. Execution shows the installed NY4 policy and arm.';
      host.innerHTML=`${navigation(state.section)}<header class="rss-header"><div>
        <p class="rss-kicker">${legacy?'Original study':'Earlier study'} · data through ${esc(doc.as_of)}</p>
        <h2>${esc(timingLabels[d.timing])}${d.mode==='single'&&d.h===5?' → fifth session close':' · '+esc(sizingLabels[d.mode])}</h2><p>${esc(subtitle)}</p>
        </div><span class="rss-status">Historical simulation</span></header>
        <ol class="rss-rule-strip">
          <li><strong>2+</strong><span>documented splits</span></li>
          <li><strong>${legacy?'60+':'0–100'}</strong><span>valid distress score</span></li>
          <li><strong>${d.options.scoreSizing?'1× to 2×':'Fixed'}</strong><span>entry sizing</span></li>
          <li><strong>${d.h===1?'Same day':d.h+' sessions'}</strong><span>planned cover</span></li>
          <li><strong>${num(d.summary.funnel.selected)}</strong><span>scored candidates</span></li>
        </ol>
        <div class="rss-controls">
          ${selection('timing','Entry timing',Object.entries(timingLabels).filter(([key])=>!singleMode(state.mode)||key==='split_day'),state.timing)}
          ${selection('h','Holding period',horizons(state.mode).map(n=>[n,n===1?'1 session · one name':n+' sessions']),state.h)}
          ${selection('mode','Portfolio & sizing',Object.entries(sizingLabels),state.mode)}
          ${selection('cost','Costs',[['lower_cost','Lower · 20% borrow'],['base','Base · 50% borrow'],['stress','Stress · 150% borrow']],state.cost)}
        </div>
        <p class="rss-clock-note">${esc(note)} ${pct(doc.cost_cases[d.cost].execution)} round-trip friction${d.options.scoreSizing?', plus 1% on extra entry shares':''}.</p><div data-rss-body>${state.section==='trades'?trades(doc,d,state):state.section==='metrics'?metrics(doc,d):state.section==='assumptions'?assumptions(doc,d):state.section==='comparisons'?compare(doc,d):state.section==='screen'?screening(doc,d,state):state.section==='provenance'?provenance(doc,d):overview(doc,d)}</div><footer class="rss-footer">${esc(doc.strategy_id)} · ${esc(d.id)} · ${esc(doc.dataset_version.slice(0,16))} · No live capital or execution authority</footer>`; portfolio(host,state.section);}
    async function load(){const token=++generation;try{const nextDoc=await summary(legacyMode(state.mode));if(token!==generation||!host.isConnected)return;const id=`${state.timing}_h${state.h}_${state.mode}_${state.cost}`;host.setAttribute('aria-busy','true');const body=host.querySelector('[data-rss-body]');if(body)body.innerHTML='<p role="status">Loading the selected scenario…</p>';const next=await scenario(nextDoc,id);if(token!==generation||!host.isConnected)return;doc=nextDoc;d=next;host.removeAttribute('aria-busy');state.trade='';paint();}catch(e){if(token===generation&&host.isConnected){host.removeAttribute('aria-busy');host.innerHTML=`<p role="alert">${esc(e.message)}</p><button type="button" data-rss-retry>Retry strategy data</button>`;}}}
    host.addEventListener('change',e=>{const key=e.target.dataset.rssControl;if(!key)return;if(['timing','h','mode','cost'].includes(key)){state[key]=key==='h'?Number(e.target.value):e.target.value;if(singleMode(state.mode))state.timing='split_day';if(!horizons(state.mode).includes(state.h))state.h=5;d=null;load();}else{state[key]=e.target.value;paint();}});
    host.addEventListener('input',e=>{const key=e.target.dataset.rssSearch;if(!key)return;const start=e.target.selectionStart;state[key]=e.target.value;paint();const next=host.querySelector(`[data-rss-search="${key}"]`);next?.focus();next?.setSelectionRange(start,start);});
    host.addEventListener('click',e=>{const button=e.target.closest('button');if(!button)return;if(button.dataset.rssSection){state.section=button.dataset.rssSection;paintStrategy();options.onSectionChange?.(state.section);}if(button.dataset.rssTrade){state.trade=button.dataset.rssTrade;paint();host.querySelector('[data-rss-detail]')?.focus();}if(button.hasAttribute('data-rss-close-trade')){state.trade='';paint();}if(button.hasAttribute('data-rss-retry')){doc=null;d=null;summaries.clear();load();}if(button.dataset.rssExport&&d){const isCsv=button.dataset.rssExport==='trades',blob=new Blob([isCsv?csv(d.trades):JSON.stringify(d,null,2)],{type:isCsv?'text/csv;charset=utf-8':'application/json'}),url=URL.createObjectURL(blob),a=document.createElement('a');a.href=url;a.download=d.id+(isCsv?'-trades.csv':'.json');a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);}});
    if(!extension())await load();}
  function setSection(container,section){const host=container.matches?.('[data-reverse-split-strategy]')?container:container.querySelector('[data-reverse-split-strategy]');controllers.get(host)?.setSection(section);}
  const api={render,attach,setSection,checked,esc,csv,chart,formatMetric,sections};global.ReverseSplitStrategyViz=api;if(typeof module!=='undefined'&&module.exports)module.exports=api;
})(typeof window==='undefined'?globalThis:window);
