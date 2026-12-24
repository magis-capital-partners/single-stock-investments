/* A single ordered set drives coverage, financial changes, specialist lists and the reading rail. */
(function(g){
  'use strict';
  const D=g.ResearchData, FC=g.FinancialChanges, F=g.DashboardFormat, P=g.StockResearchPreferences, M=g.StockResearchMetrics;
  const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const enabled=new URLSearchParams(location.search).get('researchLayout')!=='classic';
  const $=id=>document.getElementById(id), pageSize=50;
  const query=()=>new URLSearchParams(location.hash.split('?')[1]||'');
  const defaults=()=>({view:'coverage',list:'all',group:'',stage:'',priority:'',due:'',needs:false,status:'',review:'',profile:'',mode:'quarter',measure:'change',
    screen:'',rules:[],compare:false,extras:[],orders:{coverage:[['filed',-1]],changes:[['filed',-1]],desk:[['cd-state',1]]}});
  const s=defaults(), picked=new Set(), opened=new Set();
  let ctx, root, prefs, report, metrics, loadError='', metricError='', resolve=x=>x, selectedCell, scroll=0;
  let positions=new Map(), activeColumns=[], allColumns=[], ordered=[], allRows=[], ready=false, initialized=false, lastTicker;
  const prefKey='research-list-v2';
  // Quality compounders has its own columns and its own sort order: value and the call decision on one row.
  const View=g.CompounderView, deskList=()=>!!View&&s.list==='compounders'&&s.view==='coverage';
  const orderKey=()=>deskList()?'desk':s.view;
  const layout=()=>({view:s.view,list:s.list,group:s.group,stage:s.stage,priority:s.priority,due:s.due,needs:s.needs,status:s.status,review:s.review,
    profile:s.profile,mode:s.mode,measure:s.measure,screen:s.screen,rules:s.rules,extras:s.extras,orders:s.orders});
  const saved=()=>prefs?.saved||[];
  function readLegacy(key){try{return JSON.parse(localStorage.getItem(key)||'null')}catch{return null}}
  function restore(settings){
    if(!settings)return;
    const base=defaults();
    for(const key of Object.keys(base)){
      if(typeof base[key]==='string'&&typeof settings[key]==='string'||typeof base[key]==='boolean'&&typeof settings[key]==='boolean')s[key]=settings[key];
    }
    for(const key of ['extras','rules'])s[key]=Array.isArray(settings[key])?[...settings[key]]:[];
    for(const view of Object.keys(base.orders)){
      const keys=settings.orders?.[view];
      s.orders[view]=Array.isArray(keys)?keys.filter(p=>Array.isArray(p)&&typeof p[0]==='string'&&[1,-1].includes(p[1])).slice(0,2):base.orders[view];
    }
    if(!['coverage','changes'].includes(s.view))s.view='coverage';
    s.compare=false;
  }
  function loadReport(){
    loadError='';
    FC.load().then(value=>{report=value;redraw()}).catch(()=>{loadError='Financial comparisons unavailable';redraw()});
  }
  let loadingIndex=false;
  function loadMetrics(){
    if(metrics||loadingIndex||metricError)return;
    loadingIndex=true;
    g.StockResearchExplorer.index().then(value=>{
      metrics=new Map(value.companies.map(r=>[r.ticker,r]));
    }).catch(()=>{metricError='Screen data unavailable'}).finally(()=>{loadingIndex=false;redraw()});
  }
  function redraw(){if(ctx?.active())ctx.paint()}
  function lists(){
    return [['all','All companies'],['compounders','Quality compounders'],['serial-acquirers','Serial acquirers'],
      ['either','Either list'],['both','In both lists'],['owned','Owned'],['ideas','Ideas watchlist'],
      ...Object.entries(ready?P.get('watchlists')||{}:{}).map(([id,item])=>['saved-'+id,item.name])];
  }
  const date=x=>x?F.date(x):'—';
  const pct=n=>F.percentValue(n,{maximumFractionDigits:1});
  const money=(v,r)=>F.quote(v,r.units,{minimumFractionDigits:2});
  const keyed=(key,values)=>new Map((values||[]).map(item=>[key(item),item]));
  function readRows(){
    const data=ctx.data, rosters=g.Compounders.rosters();
    resolve=D.aliases(data,rosters,report);
    const maps=rosters.map(r=>keyed(c=>resolve(c.ticker),r.companies));
    const ideas=new Set((data.watchlist||[]).map(r=>resolve(r.ticker)));
    const queue=keyed(q=>resolve(q.ticker),data.valuation_queue?.items);
    const tasks=new Map(), reverse=new Map();
    const addTask=(ticker,item)=>{if(!ticker)return;const k=resolve(ticker);if(!tasks.has(k))tasks.set(k,[]);tasks.get(k).push(item)};
    for(const item of ctx.tasks||[])addTask(item.ticker,item);
    for(const rule of Object.values(ready?P.get('alerts')||{}:{})){
      if(!rule.ticker)continue;
      loadMetrics();
      const r=metrics?.get(rule.ticker);
      if(r&&M.screen([r],[rule]).length)addTask(rule.ticker,{question:(M.definitions[rule.metric]?.[0]||rule.metric)+' alert',status:'Triggered',priority:'alert',next_attempt_at:r.latest[rule.metric]?.period});
    }
    const rows=new Map();
    const alias=(a,k)=>{if(a!==k)reverse.set(k,[...(reverse.get(k)||[]),a])};
    for(const r of rosters)for(const c of r.companies||[])for(const a of c.aliases||[])alias(a,resolve(c.ticker));
    for(const a of Object.keys({...data.ticker_aliases,...report?.aliases}))alias(a,resolve(a));
    for(const row of data.tickers){
      const id=resolve(row.ticker);
      if(id!==row.ticker){alias(row.ticker,id);continue}
      rows.set(id,row);
    }
    // Registry-only listings must survive a change of column set, without acquiring invented research.
    for(const ticker of new Set([...(report?.registered||[]),...Object.keys(report?.rows||{}),...Object.keys(report?.missing||{}),...ideas,...tasks.keys(),...queue.keys()])){
      const id=resolve(ticker);
      if(id&&!rows.has(id))rows.set(id,{ticker:id,company:report?.missing?.[id]||report?.rows?.[id]?.company||queue.get(id)?.company||data.watchlist?.find(x=>x.ticker===id)?.company||id,coverage_status:'catalogued',__detail:true,links:{},recent_files:[]});
    }
    const now=Date.now();
    return ctx.filter([...rows.values()].map(r=>reverse.has(r.ticker)?{...r,legacy_tickers:[...(r.legacy_tickers||[]),...reverse.get(r.ticker)]}:r)).map(t=>{
      const ticker=t.ticker, a=maps[0]?.get(ticker), b=maps[1]?.get(ticker);
      const company=report?.rows?.[ticker]||reverse.get(ticker)?.map(a=>report?.rows?.[a]).find(Boolean), v=D.describe(t,now), q=queue.get(ticker), jobs=tasks.get(ticker)||[];
      jobs.sort((a,b)=>(b.priority==='critical')-(a.priority==='critical')||D.compare(a.next_attempt_at,b.next_attempt_at));
      const units=v.d.quote_currency?{currency:v.d.quote_currency,minor_unit_factor:1}:ctx.units(t);
      const best=D.bestCompleted?.(t)||null;
      const owner=View?.ownerRow(t) || !v.ready && g.Compounders.ownerModel?.(t);
      const idx=owner || D.indexedPrimary?.(t)||null;
      const bestUnits=(idx?.currency||best?.currency)?{currency:idx?.currency||best?.currency,minor_unit_factor:1}:units;
      return {t,ticker,a,b,idea:ideas.has(ticker),company,v,best,idx,bestUnits,units,q,jobs,desk:a?View?.row(t):null,screen:metrics?.get(ticker),
        needs:!v.ready||!!q||jobs.length>0||v.d.critical_gap_count>0,
        reason:jobs[0]?.question||q?.next_action||q?.next_gap_question||v.reason};
    });
  }
  /** `shared` leaves out every test that reads owner data, for a file that may be passed on. */
  function apply(rows,shared=false){
    const custom=ready&&s.list.startsWith('saved-')?P.get('watchlists',s.list.slice(6)):null;
    const tickers=new Set((custom?.tickers||[]).map(resolve));
    const screen=ready&&s.screen?P.get('screens',s.screen):null;
    const fields=screen?.fields||{}, rules=[...s.rules,...(screen?.rules||[])];
    if(screen&&!screen.rules?.length&&fields['screen-metric'])rules.push({metric:fields['screen-metric'],op:fields['screen-op'],value:fields['screen-value']});
    if(screen||rules.length)loadMetrics();
    return rows.filter(r=>{
      const match={all:true,compounders:r.a,'serial-acquirers':r.b,either:r.a||r.b,both:r.a&&r.b,ideas:r.idea,owned:r.t.owned?.role==='long'};
      if(!(Object.hasOwn(match,s.list)?match[s.list]:tickers.has(r.ticker)))return false;
      if(s.stage&&s.stage!==r.q?.readiness_state&&s.stage!==r.v.d.status&&!r.jobs.some(j=>j.status===s.stage))return false;
      if(s.priority&&s.priority!==r.q?.priority?.bucket&&!r.jobs.some(j=>j.priority===s.priority))return false;
      if(s.due&&!r.jobs.some(j=>j.next_attempt_at&&String(j.next_attempt_at).slice(0,10)<=s.due))return false;
      if(s.group&&s.group!==r.a?.group&&s.group!==r.b?.group)return false;
      if(s.needs&&!r.needs||s.compare&&!picked.has(r.ticker))return false;
      if(s.profile&&r.company?.profile!==s.profile)return false;
      if(s.status&&!(s.status==='completed'?Boolean(r.best&&(r.best.pv?.base!=null||r.best.irr_pct?.base!=null)):(s.status===r.v.key||s.status===r.v.label||s.status===r.best?.tier)))return false;
      if(s.review==='queue'&&!r.q||s.review==='due'&&!r.jobs.length||s.review==='critical'&&!r.jobs.some(j=>j.priority==='critical')&&!r.v.d.critical_gap_count)return false;
      if(s.review==='divergence'&&(!r.company||!FC.matchesDivergence(r.company,s.mode)))return false;
      if(s.review==='gaps'&&r.company&&!Object.values(r.company[s.mode]||{}).some(c=>c.status!=='na'&&(c.status!=='ok'||!Number.isFinite(c.prior))))return false;
      if(s.review==='entry'&&!(r.desk&&!shared?r.desk.decision.state==='buy':r.v.distance!=null&&r.v.distance<=0))return false;
      if(screen||rules.length){
        if(!r.screen||!M.screen([r.screen],rules).length)return false;
        if(fields['screen-profile']&&fields['screen-profile']!==r.screen.profile)return false;
        if(fields['screen-query']&&!(r.ticker+' '+r.t.company).toLowerCase().includes(fields['screen-query'].toLowerCase()))return false;
      }
      return true;
    });
  }
  const unit=r=>r.units?.currency||'';
  const ownerRow=r=>['owner_study','owner_model'].includes(r.idx?.tier);
  const published=r=>r.v.ready&&!ownerRow(r);
  const valUnit=r=>published(r)?unit(r):(r.idx?.currency||unit(r));
  const shownClose=r=>ownerRow(r)?r.idx.price_used:r.v.close;
  const priceDate=r=>ownerRow(r)?r.idx.price_as_of:r.v.d.dates?.price_as_of;
  const shownBase=r=>published(r)?r.v.base:(r.idx?.pv?.base??null);
  const shownIrr=r=>published(r)?r.v.irr:(r.idx?.irr_pct?.base??r.idx?.companion_irr_pct?.base??null);
  const shownEntry=r=>published(r)?r.v.entry:D.buyPrice(r.idx);
  const shownDistance=r=>{
    if(published(r))return r.v.distance;
    const ent=shownEntry(r), cl=shownClose(r);
    if(ent>0&&cl>0&&(!r.idx?.currency||!unit(r)||r.idx.currency===unit(r)))return 100*(cl/ent-1);
    return null;
  };
  const shownMoney=(v,r)=>F.quote(v,published(r)?r.units:r.bestUnits,{minimumFractionDigits:2});
  function metric(r,k){
    const c=r.company?.[s.mode]?.[k];
    if(c?.status!=='ok')return null;
    if(s.measure==='level')return {v:c.value,u:c.unit};
    const obs=FC.delta(c);
    return obs?.u==='bp'?{v:obs.v/100,u:'pp'}:obs;
  }
  const legacyIds=['stance','technical_setup','route_method','special_situation','kpi_pulse','context','cvr_stage','nav_disc','zone','technical_trend','technical_stretch','technical_relative','technical_rebound','technical_drop_risk','market','sleeve','deep_dive','pdfs','completeness','download','archetype','insight','fresh','source','needs','index','activist'];
  function columns(){
    const col=(id,label,value,fmt,section='valuation',unit)=>({id,label,value,fmt,section,unit});
    const fields=[
      col('ticker','Stock',r=>r.ticker,null,'overview'),
      col('close','Close',shownClose,money,'overview',unit),
      col('base','Base value',shownBase,shownMoney,'valuation',valUnit),
      col('irr','Forward IRR',shownIrr,pct),
      col('filed','Filed',r=>[r.v.filed,r.company?.filed].filter(Boolean).sort().at(-1),date,'sources'),
      col('model','Model',r=>r.idx?.state||r.v.label),
      col('period',s.mode==='ttm'?'TTM end':'Period end',r=>r.company?.fiscal_date,date,'financials'),
      col('method','Method',r=>(ownerRow(r)?r.idx.method:r.v.d.method_profile||r.idx?.method)?.replaceAll('_',' ')),
      col('modelDate','Model date',r=>ownerRow(r)?r.idx.as_of:r.v.d.dates?.model_as_of||r.idx?.as_of,date),
      col('priceDate','Price date',r=>priceDate(r)||r.idx?.price_as_of,date,'overview'),
      col('margin','Margin of safety',r=>{
        if(published(r))return r.v.d.margin_of_safety_pct?.base;
        const pv=shownBase(r), cl=shownClose(r);
        return pv>0&&cl>0&&(!r.idx?.currency||!unit(r)||r.idx.currency===unit(r))?100*(pv-cl)/pv:null;
      },pct),
      col('upside','Upside',r=>{
        if(published(r))return r.v.d.upside_to_value_pct?.base;
        const pv=shownBase(r), cl=shownClose(r);
        return pv!=null&&cl>0&&(!r.idx?.currency||!unit(r)||r.idx.currency===unit(r))?100*(pv/cl-1):null;
      },pct),
      col('low','Bear',r=>published(r)?r.v.d.value_per_share?.low:(r.idx?.pv?.low??null),shownMoney,'valuation',valUnit),
      col('high','Bull',r=>published(r)?r.v.d.value_per_share?.high:(r.idx?.pv?.high??null),shownMoney,'valuation',valUnit),
      col('entry','12% entry',shownEntry,shownMoney,'valuation',valUnit),
      col('distance','Above 12% entry',shownDistance,pct),
      col('completedBase','Completed PV',r=>r.best?.pv?.base,(v,r)=>F.quote(v,r.bestUnits,{minimumFractionDigits:2}),'valuation',r=>r.bestUnits?.currency||''),
      col('completedIrr','Completed IRR',r=>r.best?.irr_pct?.base,pct,'valuation'),
      col('completedTier','Completed tier',r=>r.best?.label,null,'valuation'),
      col('buyback','Shares reduced · 1Y',r=>g.BuybackViz?.metric(r.t.buyback||g.BuybackViz.company(r.ticker),'net_reduction_1y')?.value,pct,'buyback'),
      col('name','Company name',r=>r.t.company,null,'overview'),
      col('action','Next step',r=>r.reason,null,'updates'),
      col('group','Business group',r=>[...new Set([r.a?.group,r.b?.group].filter(Boolean))].join(' · '),null,'financials'),
      col('stage','Review stage',r=>r.q?.readiness_state||r.v.d.status||r.jobs[0]?.status,null,'sources'),
      col('priority','Priority',r=>r.q?.priority?.rank??(r.jobs.some(j=>j.priority==='critical')?0:null),null,'updates'),
      col('due','Next attempt',r=>r.jobs[0]?.next_attempt_at,date,'updates'),
      col('tasks','Tasks',r=>r.jobs.length+Number(!!r.q),null,'updates'),
      ...(View?.columns(allRows)||[])
    ];
    for(const [k,label] of Object.entries(report?.labels||{})){
      fields.push(col('fc-'+k,label+(s.measure==='change'?' YoY':''),r=>metric(r,k)?.v,(n,r)=>FC.format(n,metric(r,k)?.u),'financials',r=>metric(r,k)?.u||''));
    }
    for(const [key,[title]] of Object.entries(M.definitions)){
      const get=r=>r.screen?.latest?.[key];
      fields.push(col('screen-'+key,title+' · latest',r=>get(r)?.value,(n,r)=>M.format(n,get(r)?.unit,true),'financials',r=>get(r)?.unit||''));
    }
    for(const c of ctx.legacy.filter(c=>legacyIds.includes(c.id))){
      const value=r=>{
        if(c.id==='nav_disc')return ctx.nav(r.t);
        if(c.id==='route_method')return r.t.valuation_tier?.method_profile||r.v.d.method_profile;
        if(c.id==='special_situation')return r.t.cvr?.stage||r.t.fund_nav?.edge_label||r.t.separation?.stage;
        return c.sort.split('.').reduce((v,key)=>v?.[key],r.t);
      };
      fields.push({...col(c.id,c.label,value,null,'overview'),legacy:true});
    }
    return fields;
  }
  function visible(){
    if(deskList())return [...new Set(['ticker',...View.IDS,...(s.needs?['action','tasks','due']:[]),...s.extras])].map(id=>allColumns.find(c=>c.id===id)).filter(Boolean);
    const pair=report?.profiles?.[s.profile||'operating']?.slice(0,2)||[];
    const front=s.view==='changes'?['period',...pair.map(k=>'fc-'+k)]:['close','base','irr'];
    const extra=s.list==='compounders'||s.list==='serial-acquirers'||['both','either'].includes(s.list)?['entry','distance','buyback']:[];
    const ids=['ticker',...front,'filed','model',...(s.needs?['action','tasks','due']:[]),...extra,...s.extras];
    if(ids.some(k=>k.startsWith('screen-')))loadMetrics();
    return [...new Set(ids)].map(id=>allColumns.find(c=>c.id===id)).filter(Boolean);
  }
  function sortKeys(){
    const keys=s.orders[orderKey()].filter(([id])=>activeColumns.some(c=>c.id===id));
    if(!keys.length)keys.push(deskList()?['cd-state',1]:['filed',-1]);
    return keys;
  }
  function sortBy(key,secondary=false){
    const keys=sortKeys(), existing=keys.find(([id])=>id===key);
    const dir=existing?-existing[1]:activeColumns.find(c=>c.id===key)?.first||(['ticker','name','model','action','method','priority'].includes(key)?1:-1);
    s.orders[orderKey()]=secondary&&keys[0][0]!==key?[keys[0],[key,dir]]:[[key,dir]];
    change();
    const btn=$('holdings-thead').querySelector('[data-list-sort="'+CSS.escape(key)+'"]');
    btn?.focus({preventScroll:true});
  }
  function select(key,label,options,value,blank){
    const list=blank?[['',blank],...options]:options;
    return `<label><span class="sr-only">${esc(label)}</span><select data-list-field="${key}" aria-label="${esc(label)}">${list.map(([id,name])=>`<option value="${esc(id)}"${String(id)===value?' selected':''}>${esc(name)}</option>`).join('')}</select></label>`;
  }
  const btn=(action,label,active)=>`<button type="button" data-list-act="${action}"${active==null?'':' aria-pressed="'+active+'"'}>${esc(label)}</button>`;
  function controlsHTML(){
    const keys=sortKeys(),opts=activeColumns.map(c=>[c.id,c.label]);
    const sorts=select('sort','Sort by',opts,keys[0][0])+btn('reverse',keys[0][1]===1?'Ascending ↑':'Descending ↓')+
      select('second','Then by',opts.filter(([k])=>k!==keys[0][0]),keys[1]?.[0],'Then by…')+(keys[1]?btn('flip-second',keys[1][1]===1?'↑':'↓'):'');
    const profiles=Object.entries(FC.profileNames);
    const groups=new Map(g.Compounders.rosters().flatMap(r=>(r.groups||[]).map(c=>[c.id,c.label])));
    const screens=Object.entries(ready?P.get('screens')||{}:{}).map(([k,v])=>[k,v.name]);
    const types=[['ready','All current estimates'],['completed','All completed models'],['Reviewed','Independently reviewed'],['independent_underwriting','Underwritten (incl. prior)'],['stock_specific_contract','Stock-specific proofs'],['Screening','Automatic estimates'],['basis','Check listing'],['reports','New report or facts'],['model','Model inputs'],['pricing','Price update'],['review','Revision due'],['version','Version check']];
    const checks=[['due','Due tasks and alerts'],['queue','Decision queue'],['critical','Critical issues'],['divergence','Sales up, margin down'],['gaps','Financial gaps'],['entry','At or below 12% entry']];
    const options=values=>[...new Set(values.filter(Boolean))].sort().map(k=>[k,String(k).replaceAll('_',' ')]);
    const stages=options(allRows.flatMap(r=>[r.q?.readiness_state,r.v.d.status,...r.jobs.map(j=>j.status)]));
    const priorities=options(allRows.flatMap(r=>[r.q?.priority?.bucket,...r.jobs.map(j=>j.priority)]));
    const stats=ordered.filter(r=>r.v.ready).length;
    const completedCount=ordered.filter(r=>r.v.ready||(r.best&&(r.best.pv?.base!=null||r.best.irr_pct?.base!=null))).length;
    const active=ctx.filters();
    const tags=[active.market,active.sleeve,active.valuation,active.fear].filter(x=>x&&x!=='ALL');
    if(active.needs)tags.push('Needs work');
    if(active.owned)tags.push('Owned');
    const stack=(key,title,html)=>`<details data-list-menu="${key}"${opened.has(key)?' open':''}><summary>${esc(title)}</summary><div class="rl-drawer">${html}</div></details>`;
    const menu=stack('columns','Columns',`<div class="rl-line">${btn('valuation','Valuation fields')+btn('reset-cols','Reset columns')}</div><div class="rl-columns">`+allColumns.filter(c=>!['ticker','filed','model'].includes(c.id)).map(c=>`<label><input type="checkbox" data-list-column="${esc(c.id)}" ${activeColumns.some(a=>a.id===c.id)?'checked':''} ${activeColumns.some(a=>a.id===c.id)&&!s.extras.includes(c.id)?'disabled':''}>${esc(c.label)}</label>`).join('')+'</div>');
    const screensUI=select('screen','Saved screen',screens,s.screen,'Saved screens')+
      select('field','Metric',Object.entries(M.definitions).map(([id,v])=>[id,v[0]]),'revenue')+
      select('op','Condition',[['gte','≥'],['lte','≤'],['gt','>'],['lt','<']],'gte')+
      '<input type="number" step="any" data-limit placeholder="Threshold" aria-label="Threshold">'+btn('add-rule','Add rule')+
      s.rules.map((rule,i)=>btn('remove-'+i,(M.definitions[rule.metric]?.[0]||rule.metric)+' '+rule.op+' '+rule.value+' ×')).join('');
    const viewMenu=stack('save','Saved views',select('saved','Open saved view',saved().map(v=>[v.id,v.name]),prefs?.active,'Choose view')+
      '<input data-name placeholder="View or list name" maxlength="70" aria-label="View or list name">'+btn('save','Save view')+btn('watch','Save selected list')+
      (prefs?.active?btn('pin','Pin first')+btn('default','Make default')+btn('delete','Remove view'):'')+
      (s.list.startsWith('saved-')?btn('watch-add','Add selected')+btn('watch-remove','Remove selected')+btn('watch-delete','Delete list'):'')+
      '<small>'+esc(P.status())+'</small>');
    $('rl-main').innerHTML=`<div class="rl-switch">${btn('coverage','Overview',s.view==='coverage')}${btn('changes','Changes',s.view==='changes')}</div>`+
      select('list','Company list',lists(),s.list)+btn('needs','Needs review',s.needs)+menu+viewMenu+
      stack('sort','Sort',sorts)+btn('compare',s.compare?'Show all':'Compare ('+picked.size+')',s.compare)+btn('export','Export CSV');
    $('rl-filters').innerHTML=select('status','Model status',types,s.status,'All models')+select('review','Review filter',checks,s.review,'All review states')+
      select('group','Business group',[...groups],s.group,'All groups')+select('profile','Company profile',profiles,s.profile,'All profiles')+
      select('priority','Task priority',priorities,s.priority,'All priorities')+select('stage','Review stage',stages,s.stage,'All stages')+
      '<label>Due by <input type="date" data-list-field="due" value="'+esc(s.due)+'"></label>'+
      '<div class="rl-line"><strong>Screen</strong>'+screensUI+(s.screen?btn('delete-screen','Delete saved screen'):'')+'</div>';
    $('rl-stats').innerHTML=(deskList()?`<span class="cd-summary">${View.summary(ordered)}</span>`:`<button type="button" class="rl-count" data-list-act="counts"><strong>${ordered.length.toLocaleString()} stocks</strong> · ${stats} with estimates${completedCount>stats?' · '+completedCount+' completed models':''}</button>`)+`${tags.length?' · '+esc(tags.join(' · ')):''}`+
      (s.view==='changes'?select('profile','Change profile',profiles,s.profile,'All profiles')+select('mode','Window',[['quarter','Quarter'],['ttm','Trailing 12 months']],s.mode)+select('measure','Measure',[['change','Year over year'],['level','Latest level']],s.measure):'')+
      (s.view==='changes'&&!report&&!loadError?'<span>Loading reported figures…</span>':'')+
      (loadError?btn('retry',loadError+' · Retry'):'')+(metricError?btn('retry-index',metricError+' · Retry'):'')+
      (loadingIndex?'<span>Loading screen data…</span>':'')+
      (s.rules.length||s.screen?btn('clear-screen','Clear screen'):'')+
      (s.review||s.status||s.group||s.profile||s.due||s.stage||s.priority?btn('clear-state',[s.review,s.status,s.group,s.profile,s.stage,s.priority,s.due].filter(Boolean).join(' · ')+' ×'):'')+
      (s.orders[orderKey()].some(([id])=>!activeColumns.some(c=>c.id===id))?'Sort field unavailable. Showing '+esc(activeColumns.find(c=>c.id===keys[0][0])?.label)+' order.':'')+
      '<span class="rl-spacer"></span>'+btn('studies','Specialist research')+btn('reset','Clear filters');
  }

  function target(ticker,tab,metric){
    const p=new URLSearchParams();
    if(tab)p.set('section',tab);
    if(metric){p.set('metric',metric);p.set('window',s.mode)}
    const index=ticker?(positions.get(ticker)??-1):-1;
    const page=index>=0?Math.floor(index/pageSize):Number(query().get('page'));
    if(page>0)p.set('page',page);
    return '#/research/'+s.view+(ticker?'/'+encodeURIComponent(ticker):'')+(p.size?'?'+p:'');
  }
  function rowHTML(r){
    const link=(c,body)=>`<a href="${esc(target(r.ticker,c.section,c.id.startsWith('fc-')?c.id.slice(3):c.id.startsWith('screen-')?c.id.slice(7):''))}" data-rl-open="${esc(c.id)}"${c.id==='ticker'?' data-open-research':''}>${body}</a>`;
    const cells=activeColumns.map(c=>{
      const val=c.value(r);
      if(c.legacy)return ctx.cell(c.id,r.t);
      let body=D.missing(val)?'—':esc(c.fmt?c.fmt(val,r):val);
      if(c.id==='ticker'){
        body=`<div class="rl-stock"><input aria-label="Compare ${esc(r.ticker)}" type="checkbox" data-pick="${esc(r.ticker)}" ${picked.has(r.ticker)?'checked':''}>${link(c,`<strong>${esc(r.t.display_ticker||r.ticker)}</strong>${r.t.owned?.role==='long'?' <small>Owned</small>':''}<span>${esc(r.t.company||r.ticker)}</span>`)}<button class="rl-more" type="button" data-list-act="stock-menu" aria-label="Stock menu for ${esc(r.ticker)}">⋯</button></div>`;
      }else if(c.id==='model'){
        const tierSub=!published(r)&&r.idx?`<small class="rl-prior-note">${esc(r.idx.label)}</small>`:'';
        body=link(c,`<span class="rl-state ${r.v.ready?'':'rl-gap'}">${body}</span>${tierSub}`);
      }else if(c.html){
        body=link(c,c.html(r));
      }else{
        if(c.id==='close'&&val!=null&&priceDate(r))body+='<small>'+esc(date(priceDate(r)))+'</small>';
        if(c.id==='base'&&val!=null&&!published(r)&&r.idx)body+='<small class="rl-prior-note">'+esc(r.idx.label+(r.idx.as_of?' · '+date(r.idx.as_of):''))+'</small>';
        if(c.id==='completedBase'&&val!=null&&r.best?.as_of)body+='<small>'+esc(date(r.best.as_of))+'</small>';
        if(c.id==='completedIrr'&&val!=null&&r.best?.reference_only)body+='<small>ref</small>';
        if(c.id==='irr'&&val!=null){
          const hz=published(r)?r.v.d.horizon_years:(r.idx?.irr_pct?.base!=null?r.idx.horizon_years:null);
          const subLabel=!published(r)&&r.idx?.irr_pct?.base==null&&r.idx?.companion_irr_label?r.idx.companion_irr_label:(hz?+Number(hz).toFixed(1)+' yr':'');
          if(subLabel)body+='<small>'+esc(subLabel)+'</small>';
          if(!published(r)&&r.idx?.irr_pct?.base!=null&&r.idx.as_of)body+='<small class="rl-prior-note">'+esc('Model '+date(r.idx.as_of))+'</small>';
        }
        if(c.id==='action'&&r.jobs.length>1)body+='<small>+'+(r.jobs.length-1)+' more</small>';
        if(c.id.startsWith('screen-')&&val!=null)body+='<small>'+esc(date(r.screen.latest[c.id.slice(7)].period))+'</small>';
        if(c.id==='tasks')body=btn('tasks',String(val));
        else if(c.id.startsWith('fc-')&&!r.company?.[s.mode]?.[c.id.slice(3)])body='—';
        else body=link(c,body);
      }
      return `<td class="rl-${c.id}">${body}</td>`;
    }).join('');
    return `<tr data-ticker="${esc(r.ticker)}">${cells}</tr>`;
  }
  function renderGrid(){
    const keys=sortKeys();
    $('holdings-thead-row').innerHTML=activeColumns.map(c=>{
      const i=keys.findIndex(([id])=>id===c.id),dir=keys[i]?.[1];
      return `<th scope="col" aria-sort="${i!==0?'none':dir===1?'ascending':'descending'}"><button type="button" data-list-sort="${esc(c.id)}"${c.help?' title="'+esc(c.help)+'"':''}>${esc(c.label)} <span class="rt-arrow" aria-hidden="true">${i<0?'↕':(dir===1?'↑':'↓')+(keys.length>1?i+1:'')}</span></button></th>`;
    }).join('');
    const max=Math.max(0,Math.ceil(ordered.length/pageSize)-1), page=Math.min(max,Math.max(0,parseInt(query().get('page'),10)||0));
    const first=page*pageSize;
    $('tbody').innerHTML=ordered.slice(first,first+pageSize).map(rowHTML).join('');
    $('empty').style.display=ordered.length?'none':'block';
    const go=(n,label)=>n<0||n>max?'':`<a href="#/research/${s.view}?page=${n}">${label}</a>`;
    $('rl-pages').innerHTML=max?go(page-1,'Previous')+`<span>${first+1}–${Math.min(first+pageSize,ordered.length)} of ${ordered.length}</span>`+go(page+1,'Next'):'';
    $('rl-pages').hidden=!max;
  }
  function render(env){
    ctx=env;
    if(!initialized)init();
    if(!ctx.active())return;
    g.Compounders.refreshStudies?.(true);
    const rail=$('research-stock-list'), grid=$('main-grid'),wrap=grid.querySelector('.table-wrap');
    root.querySelectorAll('[data-list-menu]').forEach(el=>el.open?opened.add(el.dataset.listMenu):opened.delete(el.dataset.listMenu));
    const focus=document.activeElement?.dataset?.listField;
    allRows=readRows();allColumns=columns();activeColumns=visible();
    ordered=D.sort(apply(allRows),activeColumns,sortKeys());
    positions=new Map(ordered.map((r,i)=>[r.ticker,i]));
    if(!lastTicker&&env.selected)scroll=wrap.scrollTop;
    document.body.classList.toggle('research-focused-page',!!env.selected);
    grid.classList.toggle('research-focused',!!env.selected);
    $('research-grid').hidden=!!env.selected;
    rail.hidden=!env.selected;
    if(env.selected){
      const tab=env.tab||'overview';
      rail.innerHTML=`<div class="rw-list-count">${ordered.length} matching stocks</div>`+ordered.map(r=>
        `<a class="rw-stock-link" href="${esc(target(r.ticker,tab,query().get('metric')))}" data-research-ticker="${esc(r.ticker)}" aria-current="${env.selected===r.ticker}"><strong>${esc(r.ticker)}</strong><span>${esc(r.t.company)}</span><small>${esc(r.desk?.decision.label||r.v.label)}</small></a>`).join('');
      if(lastTicker!==env.selected)rail.querySelector('[aria-current=true]')?.scrollIntoView({block:'nearest'});
    }else{
      controlsHTML();renderGrid();
      if(lastTicker){
        wrap.scrollTop=scroll;
        const el=$('tbody').querySelector('tr[data-ticker="'+CSS.escape(lastTicker)+'"]');
        (el?.querySelector('[data-rl-open="'+CSS.escape(selectedCell||'ticker')+'"]')||el?.querySelector('a'))?.focus({preventScroll:true});
      }else if(focus)root.querySelector('[data-list-field="'+CSS.escape(focus)+'"]')?.focus({preventScroll:true});
    }
    lastTicker=env.selected;
  }
  function change(resetPage=true){
    const page=query().get('page');
    const hash='#/research/'+s.view+(!resetPage&&page?'?page='+page:'');
    if(location.hash!==hash)history.replaceState(history.state,'',hash);
    ctx.setScope(s.view);
    try{localStorage.setItem('stock-research-columns-v2',JSON.stringify({extras:s.extras,orders:s.orders,mode:s.mode,measure:s.measure}))}catch{}
    if(resetPage)$('main-grid').querySelector('.table-wrap').scrollTop=0;
    ctx.paint();
    g.DashboardDisplay?.activate(address());
  }
  /** The compounders list shares the coverage address, but it has its own title and sources. */
  function address(){return deskList()&&/^#\/research\/coverage(\?|$)/.test(location.hash)?'#/research/compounders':location.hash}
  function route(scope){
    if(query().has('metric')&&['quarter','ttm'].includes(query().get('window')))s.mode=query().get('window');
    if(scope==='valuation'){
      s.view='coverage';
      addValuation();
    }else if(['compounders','serial-acquirers'].includes(scope)){
      s.list=scope;s.view='coverage';
    }else s.view=scope==='changes'?'changes':'coverage';
    return s.view;
  }
  function switchView(view){
    const prev=s.orders[s.view], shared=k=>['ticker','filed','model',...s.extras].includes(k);
    if(shared(prev[0]?.[0])&&shared(s.orders[view]?.[0]?.[0]))s.orders[view]=prev.map(p=>[...p]);
    s.view=view;
    change(false);
  }
  function addValuation(){s.extras=[...new Set([...s.extras,'completedBase','completedIrr','completedTier','method','modelDate','priceDate','margin','low','high','entry','distance'])]}
  function open(ticker,tab,metric){ctx.go(target(ticker,tab,metric))}
  function move(by){
    const i=ordered.findIndex(r=>r.ticker===ctx.selected);
    if(i<0||!ordered[i+by])return;
    const url=target(ordered[i+by].ticker,g.ResearchWorkspace.activeTab(),query().get('metric'));
    const p=new URLSearchParams(url.split('?')[1]);p.set('page',Math.floor((i+by)/pageSize));
    ctx.go(url.split('?')[0]+'?'+p);
  }
  function footerFor(ticker){
    const i=ordered.findIndex(r=>r.ticker===ticker);
    if(i<0)return '';
    return `<span class="rl-neighbors"><button type="button" data-neighbor="-1" aria-label="Previous stock" ${i===0?'disabled':''}>←</button>${i+1} / ${ordered.length}<button type="button" data-neighbor="1" aria-label="Next stock" ${i===ordered.length-1?'disabled':''}>→</button></span>`;
  }
  function exportRows(){
    // Re-evaluate expiry at the time of export, even in a suspended background tab.
    ctx.paint();
    const quote=v=>{
      let text=String(v??'');
      if(typeof v==='string'&&/^[\s]*[=+@-]/.test(v))text="'"+text;
      return '"'+text.replaceAll('"','""')+'"';
    };
    const fields=[...activeColumns.filter(c=>!c.owner),...[
      ['company','Company',r=>r.t.company],['currency','Currency',unit],['close','Close',shownClose],['priceDate','Price date',r=>r.v.d.dates?.price_as_of],
      ['modelDate','Model date',r=>r.v.d.dates?.model_as_of],['horizon','Horizon years',r=>r.v.d.horizon_years],
      ['id','Forecast ID',r=>r.v.d.forecast_id],['reason','Model basis or issue',r=>r.v.reason],['window','Window',()=>s.mode]
    ].filter(([id])=>!activeColumns.some(c=>c.id===id)).map(([id,label,value])=>({id,label,value}))];
    const cells=fields.flatMap(c=>c.id.startsWith('fc-')?[c,{label:c.label+' unit',value:c.unit},{label:c.label+' period',value:r=>r.company?.[s.mode]?.[c.id.slice(3)]?.period}]:[c]);
    // This export carries the shared research record, never private estimates. Which rows it has and their
    // order would give those away too, so both are worked out again from the shared record.
    const shared=apply(allRows,true).map(r=>ownerRow(r)?{...r,idx:D.indexedPrimary?.(r.t)||null}:r);
    const exports=D.sort(shared,activeColumns,sortKeys().filter(([id])=>!activeColumns.find(c=>c.id===id)?.owner));
    const csv=[cells.map(c=>quote(c.label)).join(','),...exports.map(r=>cells.map(c=>quote(c.value(r))).join(','))].join('\r\n');
    const a=document.createElement('a');
    a.href=URL.createObjectURL(new Blob([csv],{type:'text/csv;charset=utf-8'}));a.download='research-'+s.view+'.csv';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000);
    if(activeColumns.some(c=>c.owner))notice('The file leaves out states, buy prices and positions, which are private, and any filter or order based on them.');
  }
  function tasksFor(ticker){
    const r=allRows.find(r=>r.ticker===ticker);
    if(!r)return '';
    const tasks=[...r.jobs];
    if(r.q)tasks.push({question:r.q.next_action||r.q.next_gap_question||'Decision review',priority:r.q.priority?.bucket,status:r.q.readiness_state,method_id:r.q.method_profile,last_error:r.q.next_gap_progress_note});
    const row=j=>`<tr><td>${esc(j.question||j.task_id)}<small>${esc(j.last_error)}</small></td><td>${esc(j.priority)}</td><td>${esc(j.status)}</td><td>${esc(j.next_attempt_at||'—')}</td><td>${esc(j.collector||j.method_id)} ${esc(j.attempts??'')}</td></tr>`;
    return `<div class="rl-tasks"><h3>Review · ${esc(ticker)}</h3><p>${esc(r.v.reason)}</p>${r.q?.blocker_codes?.length?'<p>'+esc(r.q.blocker_codes.join(' · ').replaceAll('_',' '))+'</p>':''}${tasks.length?'<div class="rl-scroll"><table><thead><tr><th>Task</th><th>Priority</th><th>Status</th><th>Due</th><th>Source / attempts</th></tr></thead><tbody>'+tasks.map(row).join('')+'</tbody></table></div>':''}</div>`;
  }
  function showDialog(title,html){
    const dialog=document.createElement('dialog');
    dialog.className='rl-dialog';dialog.setAttribute('aria-label',title);
    dialog.innerHTML='<form method="dialog"><button>Close</button></form>'+html;
    root.append(dialog);dialog.addEventListener('close',()=>dialog.remove(),{once:true});dialog.showModal();
    return dialog;
  }
  function notice(text){$('rl-notice').textContent=text}
  function writePrefs(){P.set('views',prefKey,prefs).then(()=>notice(P.status()))}
  function closeMenus(except){
    root.querySelectorAll('[data-list-menu][open]').forEach(el=>{if(!el.contains(except||null))el.open=false});
  }
  function handle(action,b){
    closeMenus();
    const name=root.querySelector('[data-name]')?.value.trim();
    if(['save','watch','default','pin','delete'].includes(action)&&!ready){notice('Wait for saved views to load.');return}
    if(['changes','coverage'].includes(action))return switchView(action);
    if(action==='needs')s.needs=!s.needs;
    if(action==='valuation')addValuation();
    if(action==='reset-cols')s.extras=[];
    if(action==='reverse')return sortBy(sortKeys()[0][0]);
    if(action==='flip-second')return sortBy(sortKeys()[1][0],true);
    if(action==='clear-state')s.status=s.group=s.review=s.profile=s.stage=s.priority=s.due='';
    if(action==='counts'){
      const counts=new Map();
      for(const r of ordered)counts.set(r.v.label,(counts.get(r.v.label)||0)+1);
      const dialog=showDialog('Model coverage','<h3>Model coverage</h3><p>'+ordered.length+' stocks match the current list and filters. Estimates include reviewed and screening models with a verified quote.</p>'+
        '<div class="rl-line">'+[...counts].map(([key,n])=>'<button type="button" data-status="'+esc(key)+'">'+esc(key)+' · '+n+'</button>').join('')+'</div>');
      dialog.onclick=e=>{if(e.target.dataset.status){s.status=e.target.dataset.status;dialog.close();change()}};
      return;
    }
    if(action==='stock-menu'){
      const ticker=b.closest('tr').dataset.ticker;
      const dialog=showDialog('Stock menu','<h3>'+esc(ticker)+'</h3><div class="rl-line">'+
        ['drew','michael'].map(id=>'<button type="button" data-sleeve-jump="'+id+'">'+(id==='drew'?'Drew':'Michael')+' · portfolio notes</button>').join('')+'</div>'+tasksFor(ticker));
      dialog.onclick=e=>{if(e.target.dataset.sleeveJump){dialog.close();ctx.note(e.target.dataset.sleeveJump,ticker)}};
      return;
    }
    if(action.startsWith('watch-')&&s.list.startsWith('saved-')){
      const id=s.list.slice(6),list=P.get('watchlists',id);
      if(!list)return;
      if(action==='watch-delete'){
        if(!confirm('Delete the saved list “'+list.name+'”?'))return;
        P.set('watchlists',id,undefined);s.list='all';
      }else{
        if(!picked.size)return notice('Select at least one stock to change the list.');
        list.tickers=action==='watch-add'?[...new Set([...list.tickers,...picked])]:list.tickers.filter(t=>!picked.has(resolve(t)));
        P.set('watchlists',id,list);
      }
    }
    if(action==='delete-screen'&&s.screen){
      if(!confirm('Delete this saved screen?'))return;
      P.set('screens',s.screen,undefined);s.screen='';
    }
    if(action==='retry'){loadReport();return}
    if(action==='retry-index'){metricError='';loadMetrics();return}
    if(action==='clear-screen'){s.screen='';s.rules=[]}
    if(action==='reset'){
      try{localStorage.removeItem('stock-research-columns-v2')}catch{}
      Object.assign(s,defaults());picked.clear();prefs.active='';
      ctx.reset();return;
    }
    if(action==='compare'){
      if(!s.compare&&picked.size<2){notice('Select at least two stocks to compare.');return}
      s.compare=!s.compare;
    }
    if(action==='export')return exportRows();
    if(action==='studies'){
      const dialog=showDialog('Specialist research','<h2>Specialist research</h2><div data-rl-studies></div>');
      g.Compounders.studies(dialog.querySelector('[data-rl-studies]'));
      return;
    }
    if(action==='tasks'){
      const id=b.closest('tr').dataset.ticker;
      showDialog('Stock review',tasksFor(id));return;
    }
    if(action==='add-rule'){
      const limit=root.querySelector('[data-limit]').value;
      if(!limit.trim()||!Number.isFinite(+limit)){notice('Enter a numeric threshold.');return}
      s.rules.push({metric:root.querySelector('[data-list-field=field]').value,op:root.querySelector('[data-list-field=op]').value,value:+limit});
    }
    if(action.startsWith('remove-'))s.rules.splice(+action.slice(7),1);
    if(action==='save'||action==='watch'){
      if(!name){notice('Give the view or watchlist a name.');return}
      const id=crypto.randomUUID();
      if(action==='watch'){
        if(!picked.size){notice('Select stocks to save a list.');return}
        P.set('watchlists',id,{name,tickers:[...picked]}).then(()=>notice(P.status()));s.list='saved-'+id;
      }else{
        prefs.saved.push({id,name,layout:structuredClone(layout()),filters:ctx.filters()});prefs.active=id;writePrefs();
      }
    }
    if(action==='delete'){prefs.saved=saved().filter(v=>v.id!==prefs.active);if(prefs.default===prefs.active)prefs.default='';prefs.active='';writePrefs()}
    if(action==='default'){prefs.default=prefs.active;writePrefs()}
    if(action==='pin'){prefs.saved=saved().sort((x,y)=>Number(y.id===prefs.active)-Number(x.id===prefs.active));writePrefs()}
    change();
  }
  function applySaved(id){
    const v=saved().find(item=>item.id===id);
    if(!v)return;
    prefs.active=id;
    closeMenus();
    restore(v.layout);
    ctx.restore(v.filters||{});
    change();
  }
  function init(){
    initialized=true; root=$('holdings-view');prefs={saved:[]};
    $('holdings-thead').closest('table').id='research-grid';
    const top=root.querySelector('.toolbar');
    top.insertAdjacentHTML('afterbegin','<div class="rl-line" id="rl-main"></div>');
    top.querySelector('.filter-drawer-body').insertAdjacentHTML('afterbegin','<div class="rl-line" id="rl-filters"></div>');
    top.querySelector('.filter-drawer > summary').textContent='Filters';
    top.insertAdjacentHTML('afterend','<div id="rl-stats" class="rl-line" role="status"></div><div id="rl-notice" role="status"></div><nav id="rl-pages" class="display-pagination" aria-label="Coverage pages"></nav>');
    document.body.classList.add('research-v2');
    g.ResearchTables.observe(root);
    const old=readLegacy('financial-changes-view');
    if(old){
      if(['quarter','ttm'].includes(old.mode))s.mode=old.mode;
      if(['change','level'].includes(old.measure))s.measure=old.measure;
      if(Object.hasOwn(FC.profileNames,old.profile))s.profile=old.profile;
      if(old.sort)s.orders.changes=[[old.sort==='ticker'?'ticker':'fc-'+old.sort,old.dir===-1?-1:1]];
    }
    const prior=readLegacy('ssp_holdings_sort_v1'), group=readLegacy('ssp_holdings_col_groups_v1');
    if(prior?.key){
      const id=({ticker:'ticker',company:'name','valuation_decision.value_per_share.base':'base','valuation_decision.status':'model',
        'valuation_decision.forward_return_at_price_pct.base':'irr','classification.analysis_irr_pct':'irr','valuation_decision.margin_of_safety_pct.base':'margin',
        'valuation_decision.dates.price_as_of':'priceDate'})[prior.key]||ctx.legacy.find(c=>c.sort===prior.key&&legacyIds.includes(c.id))?.id;
      if(id){s.orders.coverage=[[id,prior.asc?1:-1]];if(!['ticker','model','irr','base'].includes(id))s.extras.push(id)}
    }
    for(const c of ctx.legacy)if(group?.[c.group]&&legacyIds.includes(c.id))s.extras.push(c.id);
    restore(readLegacy('stock-research-columns-v2'));
    P.load().then(()=>{
      const savedPrefs=P.get('views',prefKey);
      if(Array.isArray(savedPrefs?.saved))prefs=savedPrefs;
      ready=true;
      if(prefs.default&&!ctx.selected&&location.hash==='#/research/coverage'&&!location.search)applySaved(prefs.default);
      redraw();
    });
    loadReport();
    D.loadCompletedIndex?.().then(()=>redraw());
    g.addEventListener?.('owner-valuations',redraw);
    View?.load();
    g.addEventListener?.('compounder-desk',redraw);
    const refresh=()=>{if(ctx?.active()&&!document.hidden){g.Compounders.refreshStudies?.();View?.load();}};
    g.addEventListener?.('focus',refresh);
    document.addEventListener('visibilitychange',refresh);
    g.setInterval?.(refresh,5*60*1000);
    root.addEventListener('change',e=>{
      const el=e.target,d=el.dataset;
      if(d.pick){
        if(el.checked)picked.add(d.pick);else picked.delete(d.pick);
        if(!picked.size)s.compare=false;
        if(s.compare)redraw();else root.querySelector('[data-list-act=compare]').textContent='Compare ('+picked.size+')';
        return;
      }
      if(d.listColumn){s.extras=el.checked?[...s.extras,d.listColumn]:s.extras.filter(k=>k!==d.listColumn);change();return}
      const key=d.listField;
      if(!key||['field','op'].includes(key))return;
      if(key==='sort')return sortBy(el.value);
      if(key==='second'){
        if(el.value)return sortBy(el.value,true);
        s.orders[orderKey()]=sortKeys().slice(0,1);
      }else if(key==='saved')return applySaved(el.value);
      else if(key==='screen'){
        s.screen=el.value;
        const ids=P.get('screens',el.value)?.columns||[];
        s.extras=[...new Set([...s.extras,...ids.filter(id=>M.definitions[id]).map(id=>'screen-'+id)])];
      }
      else s[key]=el.value;
      change();
    });
    root.addEventListener('click',e=>{
      const button=e.target.closest('button'),d=button?.dataset;
      if(d?.listSort)return sortBy(d.listSort,e.shiftKey);
      if(d?.listAct)return handle(d.listAct,button);
      if(d?.neighbor)return move(+d.neighbor);
      const link=e.target.closest('a[data-rl-open],a[data-research-ticker]');
      if(e.ctrlKey||e.metaKey||e.shiftKey||e.altKey)return;
      if(link){
        e.preventDefault();
        selectedCell=link.dataset.rlOpen||'ticker';
        const id=link.dataset.researchTicker;
        if(id)open(id,g.ResearchWorkspace.activeTab(),query().get('metric'));
        else ctx.go(link.hash);
      }else if(e.target.closest('#tbody tr')&&!e.target.closest('button,a,input,select,summary')){
        open(e.target.closest('tr').dataset.ticker,'overview');
      }
    });
    document.addEventListener('pointerdown',e=>closeMenus(e.target),true);
    document.addEventListener('keydown',e=>{
      if(e.key==='Escape'){
        const current=root.querySelector('[data-list-menu][open]');
        closeMenus();current?.querySelector('summary')?.focus();
      }
    });
  }
  function stock(ticker){return allRows.find(r=>r.ticker===ticker)?.t}
  function alternateFiles(ticker){
    return (ctx?.data.tickers||[]).filter(t=>t.ticker!==ticker&&resolve(t.ticker)===ticker&&
      !ctx.data.ticker_aliases?.[t.ticker]).map(t=>t.ticker);
  }
  function reset(){Object.assign(s,defaults());picked.clear()}
  g.ResearchList={enabled,render,route,target,address,resolve:t=>resolve(t),stock,alternateFiles,reset,footerFor,tasksFor,
    related:ticker=>allRows.filter(r=>r.ticker!==ticker&&r.t.security_identity?.issuer_id&&r.t.security_identity.issuer_id===stock(ticker)?.security_identity?.issuer_id).map(r=>r.ticker),
    picked:()=>[...picked],change:()=>change(),order:()=>ordered.map(r=>r.ticker)};
})(window);
