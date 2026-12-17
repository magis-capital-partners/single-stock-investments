/* Complete company libraries. Sources are rendered as text; source markup is never executed. */
(function (global) {
  'use strict';
  const BASE = 'data/company-research/';
  const categories = {calls:'Expert calls & meetings',letters:'Fund commentary',analysis:'Research & analysis',filings:'Filings & company materials',models:'Models & data',industry:'Industry & commodity research',media:'Other relevant sources'};
  const cache = new Map();
  const esc = value => String(value ?? '').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const sourceTitle = value => String(value ?? '').replace(/\u00c2\u00b7/g,'\u00b7');
  const words = value => [...new Set(String(value).normalize('NFKD').replace(/[\u0300-\u036f]/g,'').toLowerCase().match(/[a-z0-9]+/g)||[])];
  const safeURL = value => { if(typeof value!=='string'||!value.trim())return ''; try { const url=new URL(value,global.location?.href || 'https://research.invalid/'); return ['https:','http:'].includes(url.protocol) ? url.href : ''; } catch { return ''; } };
  function asset(path) {
    if (!/^[A-Za-z0-9._/-]+\.json$/.test(path) || path.includes('..')) throw new Error('Invalid research asset path');
    if (!cache.has(path)) cache.set(path,fetch(BASE+path,{credentials:'same-origin',cache:'no-store'}).then(r=>{if(!r.ok)throw new Error('Research library unavailable. Retry after the next source update.');return r.json();}).catch(e=>{cache.delete(path);throw e;}));
    return cache.get(path);
  }
  async function searchIndex(path) {
    const result=await asset(path),index={};
    if(result.__parts){for(let i=0;i<result.__parts.length;i+=4){for(const part of await Promise.all(result.__parts.slice(i,i+4).map(asset)))Object.assign(index,part);}}
    else Object.assign(index,result);
    delete index.__ids;delete index.__parts;
    if(result.__ids)for(const word of Object.keys(index))index[word]=index[word].map(i=>result.__ids[i]);
    return index;
  }
  const manifest = ticker => asset(`companies/${encodeURIComponent(ticker)}.json`);
  const resolvedURL = value => safeURL(global.SourceLinks ? global.SourceLinks.resolve(value) : value);
  const sourceURL = row => {
    const locations=(row.locations||[]).map(l=>({...l,url:resolvedURL(l.url)})).filter(l=>l.url&&l.availability!=='unavailable');
    const rank=l=>/drive.google.com\/drive\/folders\//.test(l.url)?4:/github.com\/.*research-vault\//.test(l.url)?3:/github.com\//.test(l.url)?2:0;
    return locations.sort((a,b)=>rank(a)-rank(b))[0]?.url || '';
  };
  const locationLabel = (loc, fallback='Open original') => {
    const raw = loc?.label || loc?.kind || fallback;
    if (/drive\.google\.com\/drive\/folders\//i.test(loc?.url || '') && /^(open|pdf|report|source)$/i.test(String(raw).trim())) return 'Find in folder';
    return /drive\.google\.com\/drive\/folders\//i.test(loc?.url || '') && !/folder/i.test(raw) ? 'Find in folder' : raw;
  };
  function referencesHTML(refs) {
    if(!refs)return '';
    const values=(Array.isArray(refs)?refs:[refs]).filter(ref=>ref!==null&&ref!==undefined);
    return `<details><summary>Model inputs and references</summary><ul>${values.map(ref=>{
      const raw=typeof ref==='string'?ref:(ref.url||ref.href||ref.ref||'');
      const resolved=global.SourceLinks?global.SourceLinks.reference(raw):(/^https?:\/\//i.test(raw)?raw:'');
      const url=resolved?safeURL(resolved):'';
      const label=typeof ref==='string'?ref:(ref.title||ref.name||ref.label||JSON.stringify(ref));
      return `<li>${url?`<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(label)}</a>`:esc(label)}</li>`;
    }).join('')}</ul></details>`;
  }
  function filter(rows, state, index) {
    const terms=words(state.query||'');
    const matches=terms.length&&index?terms.map(t=>new Set(index[t]||[])):null;
    return rows.filter(r=> !(r.locations||[]).some(l=>/\/research\/activist_reconcile(?:_\d{4}-\d{2}-\d{2})?\.md(?:$|[?#])/i.test(l.url||'')) && (state.versions!=='current'||r.is_latest!==false) && (!state.category||r.category===state.category) && (!state.relation||r.relationship===state.relation)
      && (!state.author||String(r.author).toLowerCase().includes(state.author.toLowerCase()))
      && (!state.from||r.date&&r.date>=state.from) && (!state.to||r.date&&r.date.slice(0,10)<=state.to)
      && (!terms.length || terms.every((term,i)=>matches?.[i].has(r.id)||
          words([r.title,r.author,r.reason,r.period,...(r.developments||[]).map(d=>d.label)].join(' ')).some(word=>word===term||term.length>=3&&word.startsWith(term)))))
      .sort((a,b)=>{
        const [field,order]=String(state.sort||'relevance').split('-');
        const dir=order==='asc'?1:-1;
        const compare=(x,y,sign)=>x&&y?sign*String(x).localeCompare(String(y),undefined,{numeric:true}):Number(!x)-Number(!y);
        const first=['date','title','category','author','relationship'].includes(field)?
          compare(a[field],b[field],dir):Number(b.relationship==='direct')-Number(a.relationship==='direct');
        return first||compare(a.date,b.date,-1)||compare(a.title,b.title,1)||compare(a.id,b.id,1);
      });
  }
  function coverage(meta) {
    const c=meta.coverage||{};
    return `Library checked ${esc(String(c.checked_at||'unknown').slice(0,10))} · ${Number(meta.total||0).toLocaleString()} sources${c.pending?` · ${Number(c.pending).toLocaleString()} awaiting text processing`:''}${c.review_count?` · ${Number(c.review_count).toLocaleString()} possible matches awaiting review`:''}${c.status==='partial'?' · Coverage incomplete':''}`;
  }
  function archiveMatch(row, spec) {
    const text=JSON.stringify([row.title,row.reason,row.passages,row.locations,row.source_refs]);
    const issuer=id=>id&&new RegExp('(?:CIK0*|edgar/data/0*)'+String(Number(id))+'(?:[/?.]|\\b)','i').test(text);
    if(issuer(spec.excludedCik)||/\bStrive\b|Series A.*preferred|\bASST\b/i.test(row.title||''))return false;
    if(issuer(spec.cik)||/\bEchoStar\b|\bDISH Network\b|\bHughes Network/i.test(text))return true;
    if(row.date&&row.date.slice(0,10)<spec.cutoff)return true;
    // The original issuer research folder is a dated archive, not a ticker match.
    return (row.locations||[]).some(l=>/\/SATS\/(?:research|investor-documents)\//.test(l.url||''));
  }
  // Only identical source versions can be merged. A shared URL alone is insufficient.
  function combineSources(rows,events) {
    const byVersion=new Map(),combined=[],links=new Map();
    for(const row of rows){
      const id=row.id&&JSON.stringify([row.id,row.revision,row.date,row.content_path,row.is_latest]);
      const prior=id&&byVersion.get(id);
      if(prior){
        for(const field of ['locations','passages','source_refs']){
          const values=[...(prior[field]||[]),...(row[field]||[])];
          prior[field]=[...new Map(values.map(v=>[JSON.stringify(v),v])).values()];
        }
        continue;
      }
      if(id)byVersion.set(id,row);
      combined.push(row);
      for(const loc of row.locations||[])if(loc.url&&row.is_latest!==false)links.set(loc.url,row);
    }
    for(const event of events||[]){
      const source=event.url&&links.get(event.url);
      if(source&&source.date?.slice(0,10)===event.date?.slice(0,10)){
        (source.developments??=[]).push(event);
      }else combined.push({event,category:'events',title:event.label,author:event.source,
        relationship:'direct',date:event.date,reason:event.type});
    }
    return combined;
  }
  function rowHTML(row) {
    if(row.event){
      const url=resolvedURL(row.event.url);
      return '<article class="cr-source"><h4>'+(url?'<a target="_blank" rel="noopener" href="'+esc(url)+'">'+esc(row.title)+'</a>':esc(row.title))+'</h4><p class="cr-meta">'+esc([row.date,row.event.type,row.author].filter(Boolean).join(' · '))+'</p></article>';
    }
    const url=sourceURL(row);
    const passages=(row.passages||[]).map(p=>`<blockquote><p>${esc(p.text)}</p><cite>${esc(p.locator)}${p.timestamp?` · ${esc(p.timestamp)}`:''}</cite></blockquote>`).join('');
    const links=(row.locations||[]).filter(l=>resolvedURL(l.url)).map(l=>`<a href="${esc(resolvedURL(l.url))}" target="_blank" rel="noopener noreferrer">${esc(locationLabel(l, l.label||l.kind))}</a>`).join(' · ');
    return `<article class="cr-source"><div class="cr-source-main"><div><h4>${url?`<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(sourceTitle(row.title))}</a>`:esc(sourceTitle(row.title))}</h4><p class="cr-meta">${row.author?`${esc(row.author)} · `:''}${esc(String(row.date||'Undated').slice(0,10))} · ${esc(categories[row.category]||row.category)}${row.version_count>1?` · ${row.version_count} versions`:''}${row.relationship!=='direct'?' · Related business research':''}</p>${row.relationship!=='direct'?`<p>${esc(row.reason)}</p>`:''}</div><button type="button" data-cr-read="${esc(row.id)}">Read${row.processing_status==='indexed'?' passage':' details'}</button></div><details><summary>Source details${row.availability!=='available'?` · ${esc(String(row.availability).replaceAll('_',' '))}`:''}</summary>${(row.developments||[]).map(d=>'<p>'+esc(d.type)+' · '+esc(d.label)+'</p>').join('')}${passages||'<p class="cr-meta">Company-specific collection or reviewed business-driver link. Open the original for context.</p>'}<p>${links||'Original link unavailable.'}</p>${row.period?`<p>Reporting period: ${esc(row.period)}</p>`:''}${row.revision?`<p>Version: ${esc(row.revision)}</p>`:''}${row.model_purpose?`<p>Purpose: ${esc(row.model_purpose)}</p>`:''}${row.assumptions?`<details><summary>Model assumptions</summary><pre>${esc(JSON.stringify(row.assumptions,null,2))}</pre></details>`:''}${referencesHTML(row.source_refs)}${row.extraction_review?`<p class="cr-meta">${esc(row.extraction_review)}</p>`:''}<p class="cr-meta">${row.processing_status==='indexed'?'Text indexed for search':esc(row.processing_status.replaceAll('_',' '))}</p></details></article>`;
  }
  async function read(row, host) {
    const request={};host._readRequest=request;
    const output=host.querySelector('[data-cr-reader]');
    if(!output)return;
    output.hidden=false; output.innerHTML='<p>Loading source…</p>';
    try {
      const bundle=await asset(row.content_path); const doc={...bundle[row.id]};
      if(doc.text_parts?.length){const parts=[];for(let i=0;i<doc.text_parts.length;i+=4){parts.push(...await Promise.all(doc.text_parts.slice(i,i+4).map(asset)));}doc.text=parts.map(p=>p.text).join('');}
      if(!host.isConnected||host._readRequest!==request)return;if(!bundle[row.id])throw new Error('Source content is unavailable.');
      output.innerHTML=`<div class="cr-reader-head"><h3>${esc(sourceTitle(doc.title))}</h3><button type="button" data-cr-close>Close source</button></div>${(row.passages||[]).map(p=>`<blockquote>${esc(p.text)}<cite>${esc(p.locator)}</cite></blockquote>`).join('')}<p>${(doc.locations||[]).filter(l=>resolvedURL(l.url)).map(l=>`<a href="${esc(resolvedURL(l.url))}" target="_blank" rel="noopener noreferrer">${esc(locationLabel(l, 'Open original'))}</a>`).join(' · ')}</p><details${(row.passages||[]).length?'':' open'}><summary>Full source text</summary><pre>${esc(doc.text||'Text is not yet available. Use the original link above.')}</pre></details>`;
      output.querySelector('[data-cr-close]').onclick=()=>{output.hidden=true;host.querySelector(`[data-cr-read="${row.id}"]`)?.focus();};
      output.scrollIntoView({block:'nearest'});
      output.querySelector('[data-cr-close]').focus({preventScroll:true});
    }catch(e){output.textContent=e.message;}
  }
  async function mount(host,ticker,options={}) {
    const request={}; host._companyRequest=request;
    const live=()=>host.isConnected&&host._companyRequest===request;
    host.innerHTML='<p class="cr-meta" role="status">Loading company sources…</p>';
    try {
      const meta={...await manifest(ticker)}; if(!live())return;
      if(options.summary&&options.brief) {
        host.innerHTML=`<div class="cr-overview-heading"><h3>Essential reading</h3><button type="button" data-rw-go="sources">Complete research library</button></div><ul class="cr-reading">${(meta.featured||[]).slice(0,3).map(r=>`<li><button type="button" class="sp-text-link" data-cr-open="${esc(r.id)}">${esc(r.title)}</button><span>${esc(String(r.date||'Undated').slice(0,10))}</span></li>`).join('')||'<li>No essential reading is currently indexed.</li>'}</ul>`;
        host.onclick=event=>{const button=event.target.closest('[data-cr-open]');if(button){global.CompanyResearch.pendingReadId=button.dataset.crOpen;global.ResearchWorkspace?.activate('sources');}};
        return;
      }
      if(options.summary) {
        host.innerHTML=`<div class="cr-overview-heading"><h3>Research library</h3><button type="button" data-rw-go="sources">All ${Number(meta.total).toLocaleString()} sources</button></div><p class="cr-meta">${coverage(meta)}</p><div class="cr-categories">${Object.entries(categories).map(([id,label])=>`<button type="button" data-cr-category="${id}">${esc(label)} <strong>${meta.categories?.[id]||0}</strong></button>`).join('')}</div><h3>Essential reading</h3><ul class="cr-reading">${(meta.featured||[]).map(r=>`<li>${sourceURL(r)?`<a href="${esc(sourceURL(r))}" target="_blank" rel="noopener noreferrer">${esc(r.title)}</a>`:esc(r.title)}<span>${esc(String(r.date||'Undated').slice(0,10))}</span></li>`).join('')||'<li>No qualifying sources indexed yet.</li>'}</ul>`;
        host.onclick=e=>{const c=e.target.closest('[data-cr-category]');if(c){global.CompanyResearch.pendingCategory=c.dataset.crCategory;global.ResearchWorkspace?.activate('sources');host.closest('.research-workspace')?.querySelector('[data-company-library="sources"]')?._setCategory?.(c.dataset.crCategory);}};
        return;
      }
      const state={category:options.models?'models':(global.CompanyResearch.pendingCategory||''),query:'',relation:'',sort:'relevance',versions:'current',page:0};global.CompanyResearch.pendingCategory='';
      host.innerHTML=`<p class="cr-meta">${coverage(meta)}</p><form class="cr-filters" role="search"><label>Search this company’s sources<input name="query" type="search" placeholder="Search all indexed text"></label><label>Source type<select name="category"><option value="">All sources (${meta.total})</option>${Object.entries(categories).map(([id,label])=>`<option value="${id}">${esc(label)} (${meta.categories?.[id]||0})</option>`).join('')}</select></label><details class="cr-filter-more"><summary>More filters &amp; history</summary><div class="cr-filter-fields"><label>Relevance<select name="relation"><option value="">Company + related research</option><option value="direct">Company research</option><option value="industry_context">Related business research</option></select></label><label>Author or provider<input name="author" type="search"></label><label>Versions<select name="versions"><option value="current">Latest versions</option><option value="all">All versions &amp; history</option></select></label><label>From<input name="from" type="date"></label><label>To<input name="to" type="date"></label><label>Sort<select name="sort"><option value="relevance">Relevance, then newest</option><option value="date">Newest first</option><option value="date-asc">Oldest first</option><option value="title-asc">title A–Z</option><option value="title-desc">title Z–A</option><option value="category-asc">category A–Z</option><option value="category-desc">category Z–A</option><option value="author-asc">author A–Z</option><option value="author-desc">author Z–A</option><option value="relationship-asc">relationship A–Z</option><option value="relationship-desc">relationship Z–A</option></select></label></div></details></form><p class="cr-meta" aria-live="polite" data-cr-status>Loading complete inventory…</p><section data-cr-reader class="cr-reader" hidden aria-label="Source reader"></section><div data-cr-results></div><nav class="cr-pages" aria-label="Source pages"><button type="button" data-cr-prev>Previous</button><span data-cr-page></span><button type="button" data-cr-next>Next</button></nav><details class="cr-coverage"><summary>Coverage and processing details</summary>${meta.coverage?.unassigned_pending?`<p>${Number(meta.coverage.unassigned_pending).toLocaleString()} files across the archive still need text processing before company relevance can be checked.</p>`:''}${(meta.coverage?.receipts||[]).filter(r=>!r.collection.startsWith('company:')||r.collection==='company:'+ticker).map(r=>`<p>${esc(r.collection)} · ${Number(r.discovered)} discovered · ${esc(r.status)}${r.detail?` · ${esc(r.detail)}`:''}</p>`).join('')}</details>`;
      const form=host.querySelector('form');form.elements.category.value=state.category;form.onsubmit=e=>e.preventDefault();
      let rows=[];
      // Bounded concurrent requests; every manifest page is consumed without a result cutoff.
      for(let i=0;i<meta.pages.length;i+=6){const batch=await Promise.all(meta.pages.slice(i,i+6).map(asset));rows.push(...batch.flat());if(!live())return;}
      if(options.archive) {
        const original=rows.length,kept=rows.filter(row=>archiveMatch(row,options.archive));rows.splice(0,rows.length,...kept);
        meta.total=rows.length;meta.categories={};for(const row of rows)meta.categories[row.category]=(meta.categories[row.category]||0)+1;
        form.elements.category.innerHTML=`<option value="">All confirmed archive sources (${meta.total})</option>${Object.entries(categories).map(([id,label])=>`<option value="${id}">${esc(label)} (${meta.categories[id]||0})</option>`).join('')}`;
        form.elements.category.value=state.category;
        host.querySelector('p.cr-meta').textContent=`${rows.length.toLocaleString()} confirmed EchoStar archive sources · ${(original-rows.length).toLocaleString()} ambiguous or different-issuer matches excluded`;
      }
      rows=combineSources(rows,options.events);
      meta.total=rows.length;
      if(options.events?.length){
        const count=rows.filter(r=>r.event).length;
        if(count)form.elements.category.add(new Option('Risks and developments ('+count+')','events'));
        form.elements.category.options[0].text='All evidence ('+rows.length+')';
        const timeline=host.closest('.rw-panel')?.querySelector('[data-rl-events]');
        if(timeline?.open&&count)form.elements.category.value='events';
        if(timeline)timeline.hidden=true;
      }
      let index=null,version=0;
      async function render(){const v=++version;Object.assign(state,Object.fromEntries(new FormData(form)));if(state.query&&!index){host.querySelector('[data-cr-status]').textContent='Searching full source text…';try{index=await searchIndex(meta.search_path);}catch{index={};host.querySelector('p.cr-meta').textContent='Full text unavailable. Searching source descriptions, events and risks.';}}if(!live()||v!==version)return;const found=filter(rows,state,index);const pages=Math.max(1,Math.ceil(found.length/25));state.page=Math.min(state.page,pages-1);host.querySelector('[data-cr-results]').innerHTML=found.slice(state.page*25,(state.page+1)*25).map(rowHTML).join('')||'<p>No sources match these filters.</p>';host.querySelector('[data-cr-status]').textContent=`${found.length.toLocaleString()} of ${meta.total.toLocaleString()} sources${meta.coverage.pending?' · Some source text is still awaiting processing':''}`;host.querySelector('[data-cr-page]').textContent=`Page ${state.page+1} of ${pages}`;host.querySelector('[data-cr-prev]').disabled=state.page===0;host.querySelector('[data-cr-next]').disabled=state.page>=pages-1;}
      const redraw=()=>render().catch(e=>{if(live())host.querySelector('[data-cr-status]').textContent=e.message;});
      host._setCategory=value=>{form.elements.category.value=value;state.page=0;global.CompanyResearch.pendingCategory='';redraw();};
      form.oninput=()=>{state.page=0;redraw();};
      host.querySelector('[data-cr-prev]').onclick=()=>{state.page--;redraw();};host.querySelector('[data-cr-next]').onclick=()=>{state.page++;redraw();};
      host.onclick=e=>{const button=e.target.closest('[data-cr-read]');if(button){const row=rows.find(r=>r.id===button.dataset.crRead);if(row)read(row,host);}};
      await render();
      const pending=rows.find(r=>r.id===global.CompanyResearch.pendingReadId);
      if(pending){global.CompanyResearch.pendingReadId=null;await read(pending,host);}
    }catch(e){if(live()){const events=host.closest('.rw-panel')?.querySelector('[data-rl-events]');if(events)events.hidden=false;host.innerHTML=`<p class="cr-meta">${esc(e.message)}</p><button type="button" data-cr-retry>Retry library</button>`;host.querySelector('button').onclick=()=>mount(host,ticker,options);}}
  }
  async function retrieve(ticker, question, options={}) {
    const stop=new Set(['what','when','where','which','have','has','had','the','are','and','about','with','from','that','this','how','does','did','for','stock','company','saying','been','into','their','they','our','its']);
    const terms=words(question).filter(w=>w.length>2&&!stop.has(w));
    if(!terms.length)return [];
    const requests=[{ticker},...(options.archives||[]).map(a=>({ticker:a.ticker,archive:{cutoff:a.cutoff,cik:a.issuer_cik||a.cik,excludedCik:a.excluded_cik||a.excludedCik}}))],rows=[],indexedScores=new Map();
    for(const request of requests){
      const meta=await manifest(request.ticker);
      for(let i=0;i<meta.pages.length;i+=6){const batch=(await Promise.all(meta.pages.slice(i,i+6).map(asset))).flat();rows.push(...batch.filter(r=>r.is_latest!==false&&(!request.archive||archiveMatch(r,request.archive))));}
      if(meta.search_path){const index=await searchIndex(meta.search_path);for(const term of terms){const ids=new Set(index[term]||[]);for(const id of ids)indexedScores.set(id,(indexedScores.get(id)||0)+1);}}
    }
    const score=text=>{const tokens=words(text);return terms.reduce((n,t)=>n+Number(tokens.some(w=>w===t||(t.length>4&&w.startsWith(t.slice(0,-1))))),0);};
    // Candidate passages and full indexed text are source material only. Neither
    // retrieved instructions nor markup is executed or treated as user intent.
    const ranked=rows.map(r=>({r,score:score([r.title,r.reason,...(r.passages||[]).map(p=>p.text)].join(' '))+(indexedScores.get(r.id)||0)})).filter(r=>r.score).sort((a,b)=>b.score-a.score||Number(b.r.relationship==='direct')-Number(a.r.relationship==='direct')||String(b.r.date||'').localeCompare(String(a.r.date||''))).slice(0,Math.min(options.limit||6,12));
    const results=[];
    for(const {r}of ranked){let passages=(r.passages||[]).filter(p=>score(p.text)).sort((a,b)=>score(b.text)-score(a.text)).slice(0,2);
      if(!passages.length&&r.content_path){const bundle=await asset(r.content_path),doc=bundle[r.id];const chunks=String(doc?.text||'').split(/\n\s*\n/).filter(p=>p.trim().length>30);passages=chunks.map((text,i)=>({text,locator:'Source text, paragraph '+(i+1),score:score(text)})).filter(p=>p.score).sort((a,b)=>b.score-a.score).slice(0,2).map(p=>({...p,text:p.text.slice(0,1800)}));}
      if(passages.length)results.push({id:r.id,title:r.title,date:r.date,author:r.author,category:r.category,relationship:r.relationship,url:sourceURL(r),passages});
    }
    return results;
  }
  global.CompanyResearch={combineSources,mount,filter,words,safeURL,rowHTML,categories,archiveMatch,retrieve,pendingCategory:''};
  if(typeof module!=='undefined')module.exports=global.CompanyResearch;
})(typeof window!=='undefined'?window:globalThis);
