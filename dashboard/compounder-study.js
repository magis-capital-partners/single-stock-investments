/* Owner research and optional offline previews. Neither writes to company records or storage. */
(function (global) {
  'use strict';
  const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const fmt = (n, suffix='', places=2) => Number.isFinite(n)
    ? n.toLocaleString('en-US',{minimumFractionDigits:places, maximumFractionDigits:places}) + suffix : '—';
  const pct = n => fmt(n,'%',1), pe = n => fmt(n,'×',1), amount = n => fmt(n,'',1);
  const label = name => String(name).replaceAll('_',' ').replace(/^./, c=>c.toUpperCase());
  const today = () => new Intl.DateTimeFormat('sv-SE',{timeZone:'America/New_York'}).format(new Date());
  function table(name, headers, rows) {
    return `<div class="desk-table" tabindex="0" role="region" aria-label="${esc(name)}">
      <table><thead><tr>${headers.map(h=>`<th scope="col">${esc(h)}</th>`).join('')}</tr></thead>
      <tbody>${rows.map(r=>`<tr>${r.map(v=>`<td>${esc(v)}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
  }
  const fold = (title, content) => `<details><summary>${esc(title)}</summary>${content}</details>`;
  function check(s, now) {
    const validDate = d => /^\d{4}-\d\d-\d\d$/.test(d) && new Date(d).toISOString().slice(0,10) === d;
    if (s.schema!=='compounder-study/1' || s.return_publishable!==false ||
        !['draft','review_due'].includes(s.status) || s.hurdle_pct!==10 || s.holding_years!==7 ||
        !validDate(s.as_of) || !validDate(s.review_due) || s.as_of>now || s.review_due<=s.as_of ||
        new Date(s.review_due)-new Date(s.as_of)>366*86400000 || s.quote.ticker!==s.ticker ||
        s.quote.as_of!==s.as_of || !Number.isFinite(s.quote.price) || s.quote.price<=0 ||
        (s.quote.currency && s.quote.currency!==s.currency)) throw Error('Invalid study');
    return s.status==='draft' && now<s.review_due;
  }
  function summary(r) {
    if (r.status==='funding_gap') return [`Funding gap · Y${r.period} · ${amount(r.gap)}m`, ...Array(6).fill('—')];
    if (r.status!=='draft' || r.annual.length!==r.years || r.years<10 || r.years>20) throw Error('Incomplete study');
    return [fmt(r.pv),pct(r.irr_pct),pct(r.eps_growth_pct),pe(r.exit_pe),pe(r.required_pe),
      pct(r.multiples.find(m=>m.pe===25)?.irr_pct),pct(r.margin_of_safety_pct)];
  }
  function ledger(r) {
    const a=r.annual;
    if (!a.length) return '';
    const group = (name, heads, row) => fold(name, table(name,['Year',...heads],a.map(x=>[x.date,...row(x)])));
    let html=group('Annual earnings and investment',
      ['Sales','EBIT','Interest','Tax','Outside','Net profit','EPS','D&A','Maintenance','Expansion','Δ working capital','Funding assumption','3Y incremental ROIC','Free cash'],
      x=>[amount(x.revenue),amount(x.operating_profit),amount(x.interest),amount(x.tax),amount(x.outside),
        amount(x.earnings),fmt(x.eps),amount(x.depreciation),amount(x.maintenance),amount(x.expansion),
        amount(x.working_capital),pct(100*x.growth_return),pct(x.incremental_roic_3y_pct),amount(x.owner_cash)]);
    html+=fold('Revenue drivers by business', table('Revenue drivers',
      ['Year','Business','Volume','Price','Share','Sales','Margin','EBIT','Volume assumptions'],
      a.flatMap(x=>Object.entries(x.segments).map(([name,v])=>[x.date,name,pct(v.volume*100),pct(v.price*100),
        pct(v.share*100),amount(v.revenue),pct(v.margin*100),amount(v.profit),
        Object.entries(v.volume_factors || {}).map(([k,n])=>k+' '+pct(100*n)).join(' · ')]))));
    html+=group('Repurchases, dilution and distributions',
      ['Opening shares','Issued','Buyback spend','Price','Retired','Closing shares','Distributions','Per share'],
      x=>[amount(x.opening_shares),amount(x.issued),amount(x.buyback),fmt(x.buyback_price),amount(x.retired),
        amount(x.shares),amount(x.distributions),fmt(x.dividend_ps)]);
    html+=group('Cash, debt and outside claims',
      ['Opening cash','Release','Acquisition & claims','Free cash','Asset sale','Draw','Due','Rolled','Redeemed','Repaid','Payouts','Cash','Debt','Undrawn'],
      x=>[x.opening_cash,x.released,x.purchase,x.owner_cash,x.realization,x.drawn,x.maturity,x.rolled,
          x.redeemed,x.repayment,x.distributions+x.buyback,x.cash,x.debt,x.facility_left].map(amount));
    if (a.some(x=>x.loans || x.originations)) html+=group('Lending and collections',
      ['Originations','Collections','Losses','Closing book'],x=>[x.originations,x.collections,x.chargeoffs,x.loans].map(amount));
    if (a.some(x=>x.infrastructure)) html+=group('Infrastructure, asset lives and settlement',
      ['New capacity','Utilization','Sales','EBIT','Steady return','Replacement','All additions','All cash capex','Payable','New leases','Award shares'],
      x=>{const z=x.infrastructure;return [amount(z.growth),pct(100*z.utilization),amount(z.revenue),amount(z.operating_profit),
        pct(z.steady_return_pct),amount(z.replacement),amount(x.economic_additions),amount(x.cash_capex),
        amount(x.payable),amount(x.finance_lease),amount(x.sbc_shares)];});
    return html;
  }
  // The first seven distributions belong to the seller. Everything after the
  // sale, including the funded perpetuity, belongs to the next owner.
  function exitAnalysis(r, quote) {
    const a=r.annual, hold=a[6], last=a.at(-1), g=r.terminal_growth;
    if (r.status!=='draft' || !(hold?.eps>0) || !Number.isFinite(g) || g>=.10 ||
        !Number.isFinite(r.tail_ps) || r.tail_ps<0 || a.some((x,i)=>
          !Number.isFinite(x.year) || x.year<=(a[i-1]?.year ?? 0) ||
          !Number.isFinite(x.dividend_ps) || x.dividend_ps<0)) return null;
    const pv=(flows,rate,origin=0)=>flows.reduce((v,x)=>v+x.dividend_ps/(1+rate)**(x.year-origin),0);
    const interim=rate=>pv(a.slice(7),rate,hold.year);
    const mature=rate=>r.tail_ps*(.10-g)/(rate-g)/(1+rate)**(last.year-hold.year);
    const price=rate=>rate>g ? interim(rate)+mature(rate) : NaN;
    const matches=(x,y)=>Math.abs(x-y)<=1e-6*Math.max(1,Math.abs(y));
    if (!matches(price(.10)/hold.eps,r.exit_pe) ||
        !matches(pv(a.slice(0,7),.10)+price(.10)/1.10**hold.year,r.pv)) return null;
    function root(fn,target,lo,hi) {
      if (!(fn(lo)>=target && fn(hi)<=target)) return null;
      for(let i=0;i<60;i++){
        const mid=(lo+hi)/2;
        if(fn(mid)>target)lo=mid;else hi=mid;
      }
      return 100*hi;
    }
    return {
      interim:interim(.10)/hold.eps, mature:mature(.10)/hold.eps,
      multiple:rate=>price(rate)/hold.eps,
      seller:m=>root(rate=>pv(a.slice(0,7),rate)+m*hold.eps/(1+rate)**hold.year,quote,-.99,10),
      buyer:m=>root(price,m*hold.eps,Math.max(g+1e-8,-.99),10)
    };
  }
  function exitReview(s,r) {
    if (r.status!=='draft' || !(r.annual[6]?.eps>0)) return '';
    const review=s.exit_review?.metrics?.ticker===s.ticker ? s.exit_review : {};
    const x=exitAnalysis(r,s.quote.price);
    if (!x) return '<p>Unable to reconcile this exit with its cash flows. Check the study.</p>';
    const rates=[.08,.09,.10,.11,.12].filter(rate=>rate>r.terminal_growth);
    const comparisons=(review.comparisons || []).filter(c=>c.ticker===s.ticker &&
      Number.isFinite(c.original_pe) && c.original_pe>0 && ['exit','forward','two-year'].includes(c.basis));
    const history=comparisons.map(c=>{
      const [i,basis]={exit:[6,'Exit'],forward:[7,'1Y forward'],'two-year':[8,'2Y forward']}[c.basis];
      const m=c.original_pe*r.annual[i].eps/r.annual[6].eps;
      return [c.investor,c.vintage,basis,pe(c.original_pe),m>0?pe(m):'—',m>0?pct(x.seller(m)):'—',m>0?pct(x.buyer(m)):'—'];
    });
    return `<section class="cs-exit" aria-label="Exit underwriting">
      <h4>What can the next owner pay?</h4>
      <p>At a 10% buyer return, distributions after year seven contribute ${pe(x.interim)} and mature cash flows
      contribute ${pe(x.mature)} of the ${pe(r.exit_pe)} exit. A buyer paying 25× would earn ${pct(x.buyer(25))} annually.</p>
      ${table('Buyer sensitivity',['Buyer return','Exit P/E','Sale per share','Your 7Y IRR'],rates.map(rate=>{
        const m=x.multiple(rate);
        return [pct(100*rate),pe(m),fmt(m*r.annual[6].eps),pct(x.seller(m))];
      }))}
      ${history.length?`<h4>Historical investor comparisons</h4>
      ${table('Historical investor comparisons',['Investor','Letter','Basis','Reported','Year 7 P/E','Your 7Y IRR','Buyer return'],history)}
      <p class="desk-caption">Forward references use this scenario’s year eight or nine EPS divided by year seven EPS.
      We apply exit references directly. Accounting adjustments and business mix may differ. These historical views carry no current endorsement.</p>
      ${comparisons.map(c=>`<p><b>${esc(c.investor)} · ${esc(c.vintage)}</b> ${esc(c.context)}</p>`).join('')}` : ''}
      ${review.watch?`<p><b>Evidence to check</b> ${esc(review.watch)}</p>`:''}</section>`;
  }
  function durationComparison(studies) {
    const rows=[];
    for(const s of studies){
      const r=s.cases.durable;
      if (r?.status!=='draft' || r.annual.length!==r.years || r.years<10 || r.years>20) continue;
      const x=exitAnalysis(r,s.quote.price);
      if (!x || r.terminal_growth>=.08) continue;
      rows.push([s.ticker,fmt(r.annual[6].eps),pe(r.required_pe),...[.10,.09,.08].flatMap(rate=>{
        const m=x.multiple(rate);
        return [fmt(m,'×'),fmt(x.seller(m),'%')];
      })]);
    }
    return rows.length ? fold('Compare durable scenarios across companies',
      '<p>Each pair shows the exit multiple and the seller’s annual return at a different buyer return. Select Durable to inspect the operating assumptions.</p>'+
      table('Durable scenarios',['Company','Y7 EPS','P/E for 10%','10% buyer','7Y IRR','9% buyer','7Y IRR','8% buyer','7Y IRR'],rows)) : '';
  }
  const metrics=['DCF / share','7Y IRR','EPS CAGR','DCF exit P/E','P/E for 10%','IRR at 25×','Safety margin'];
  // A new closing price moves the discount date only. Dividends and the sale
  // stay on the dates in the published model, including fractional years.
  function closeFor(s,now) {
    const m=s.close || s.quote;
    if (!Number.isFinite(m.price) || m.price<=0 || m.as_of<s.as_of || m.as_of>now ||
        !/^\d{4}-\d\d-\d\d$/.test(m.as_of) || !Number.isFinite(Date.parse(m.as_of)) ||
        new Date(m.as_of).toISOString().slice(0,10)!==m.as_of ||
        new Date(now)-new Date(m.as_of)>7*86400000 ||
        (m.ticker && m.ticker!==s.ticker) || (m.currency && m.currency!==s.currency)) return null;
    return m;
  }
  function atClose(s,r,m) {
    if (!m || r.status!=='draft') return null;
    if (r.annual.length!==r.years || r.years<10 || r.years>20) throw Error('Incomplete study');
    const elapsed=(new Date(m.as_of)-new Date(s.as_of))/(365.25*86400000);
    const flows=r.annual.slice(0,7);
    if (!Number.isFinite(r.sale) || r.sale<0 ||
        flows.some((a,i)=>!Number.isFinite(a.year) || !Number.isFinite(a.dividend_ps) ||
          a.dividend_ps<0 || (i && a.year<=flows[i-1].year))) return null;
    if (elapsed>=flows[0].year) return null;
    const value=rate=>flows.reduce((v,a,i)=>v+(a.dividend_ps+(i===6?r.sale:0))/
      (1+rate)**(a.year-elapsed),0);
    const pv=value(.10);
    if (!Number.isFinite(pv) || pv<=0) return null;
    let lo=-.99, hi=10, irr=null;
    if (value(lo)>=m.price && value(hi)<=m.price) {
      for (let i=0;i<60;i++) {
        const mid=(lo+hi)/2;
        if (value(mid)>m.price) lo=mid; else hi=mid;
      }
      irr=100*hi;
    }
    return {pv,irr,entry:value(.12),margin:100*(1-m.price/pv)};
  }
  function scenarios(s) {
    const k=s.exit_review?.metrics?.case;
    return s.cases.base.status==='funding_gap' && s.exit_review?.metrics?.ticker===s.ticker &&
      Object.hasOwn(s.cases,k) && s.cases[k].status==='draft' ? ['base',k] : ['base'];
  }
  function latestPrices(live,now) {
    const rows=live.map((s,i)=>{
      const m=closeFor(s,now);
      return scenarios(s).map(key=>{
        const r=s.cases[key], p=atClose(s,r,m);
        const name=key==='base'?s.ticker:s.ticker+' · '+label(key);
        const amount=r.status==='funding_gap'?'Funding gap':fmt(p?.pv);
        return `<tr><td><button type="button" data-issuer="${i}" data-scenario="${esc(key)}">${esc(name)}</button></td>
          <td>${m?esc(s.currency)+' '+fmt(m.price):'Stale close'}</td><td><strong>${amount}</strong></td>
          <td>${pct(p?.irr)}</td><td>${pct(p?.margin)}</td><td>${p?pe(r.exit_pe):'—'}</td>
          <td>${esc(m?.as_of || '—')}</td><td>${esc(s.as_of)}</td></tr>`;
      }).join('');
    });
    return `<p class="desk-caption">Select a company for scenarios and evidence. The 10% price discounts dividends and the year-seven sale to the close date. A positive margin means the close is below that price. All amounts use the listing currency.</p>
      <div class="desk-table cs-prices" tabindex="0" role="region" aria-label="Valuations at the latest close">
        <table><thead><tr>${['Company','Close','10% price','IRR to sale','Safety margin','Exit P/E','Price date','Model date']
          .map(h=>`<th scope="col">${h}</th>`).join('')}</tr></thead><tbody>${rows.join('')}</tbody></table>
      </div>`;
  }
  function comparison(live,now) {
    if (!live.length) return '';
    const overview=live.flatMap(x=>scenarios(x).map(key=>[
      key==='base'?x.ticker:x.ticker+' · '+label(key),x.currency+' '+fmt(x.quote.price),...summary(x.cases[key]),x.as_of
    ]));
    const originals=table('Base scenarios',['Company','Quote',...metrics,'As of'],overview);
    return (now ? latestPrices(live,now)+fold('Original model dates and returns',originals)
      : '<p class="desk-caption">Research estimates · 10% hurdle · model-date prices.</p>'+originals)
      +durationComparison(live);
  }
  function render(book,index=0,key='base',now=today(),detailOnly=false) {
    if (book.schema!=='compounder-book/1' || !Array.isArray(book.studies)) throw Error('Unknown file');
    const s=book.studies[index], current=check(s,now);
    const selector=detailOnly?'':`<label>Company<select data-study-issuer>${book.studies.map((x,i)=>
      `<option value="${i}" ${i===index?'selected':''}>${esc(x.ticker)}</option>`).join('')}</select></label>`;
    if (!current) return `${selector}<p>Annual review due · ${esc(s.review_due)}. Update the evidence and rerun this study.</p>`;
    const r=s.cases[key];
    const detail = r.status==='funding_gap'
      ? `<p class="cs-alert"><b>Funding gap of ${esc(s.currency)} ${amount(r.gap)}m</b> in year ${esc(r.period)}
        at ${esc(r.phase)}. Need ${amount(r.need)}m with ${amount(r.funding)}m available. Valuation withheld.</p>`
      : `<div class="cs-metrics">${summary(r).map((x,i)=>`<div><span>${metrics[i]}</span><strong>${esc(x)}</strong></div>`).join('')}</div>
         <p>${esc(r.years)} explicit years · ${pct(r.full_irr_pct)} full-period IRR · ${pct(r.tail_pct)} of value from mature cash flows.
         Mature growth of ${pct(100*r.terminal_growth)} requires ${pct(100*r.terminal_roe)} on incremental equity in this case.</p>
         ${table('Earnings multiples',['Exit P/E','PV at 10%','7Y IRR','EPS needed for 10%'],r.multiples.map(x=>
          [pe(x.pe),fmt(x.pv),pct(x.irr_pct),fmt(x.required_eps)]))}`;
    const m=detailOnly && closeFor(s,now), p=atClose(s,r,m);
    const mark=p && m.as_of!==s.as_of ?
      `<p><strong>At the ${esc(m.as_of)} close of ${esc(s.currency)} ${fmt(m.price)}</strong> · 10% price ${fmt(p.pv)} · IRR to sale ${pct(p.irr)} · margin ${pct(p.margin)}</p>`:'';
    return `${detailOnly?'':comparison(book.studies.filter(x=>check(x,now)))}
      <div class="cs-controls">${selector}<label>Scenario<select data-study-case>${Object.keys(s.cases).map(name=>
        `<option value="${esc(name)}" ${key===name?'selected':''}>${esc(label(name))}</option>`).join('')}</select></label>
        <span>${esc(s.ticker)} · Model inputs · ${esc(s.currency)} ${fmt(s.quote.price)} on ${esc(s.as_of)} · review by ${esc(s.review_due)}</span></div>
      <h3>${esc(s.ticker)} · ${esc(label(key))}</h3>${mark}<p>${esc(s.advantage)}</p><p>${esc(r.reason)}</p>${detailOnly?'<h4>Model-date results</h4>':''}${detail}
      ${exitReview(s,r)}
      <p class="desk-caption">Amounts and shares in millions except per-share figures. EPS growth runs from year one to year seven.
      The safety margin is one minus price divided by DCF. Exit multiples are separate tests on normalized parent earnings.
      Three-year incremental ROIC divides the change in after-tax operating profit by net growth investment over the same period.</p>
      <p><b>Annual checks</b> · ${esc(s.monitor)}</p><p><b>Open evidence</b> · ${esc(s.review_gap)}</p>
      ${fold('Compare scenarios',table('Scenarios',['Case',...metrics],Object.entries(s.cases).map(([k,v])=>[label(k),...summary(v)])))}
      ${ledger(r)}
      ${fold('Assumptions and source record',s.notes.map(x=>`<p>${esc(x)}</p>`).join('')+
        s.sources.map(x=>`<p class="desk-caption">${esc(x.Name || '')} ${esc(x.Source || x)} ${esc(x.SHA256)}</p>`).join(''))}`;
  }
  function mount(host, initial=null, detailOnly=false, scenario='base') {
    let book=initial, index=0, key=scenario, seq=0;
    host.classList.add('cs-study');
    host.innerHTML = initial ? '<div data-study-content></div>' :
      `<p>Open a local study JSON file to compare funded growth, repurchases and downside scenarios. It stays in this tab.</p>
       <div class="cs-controls"><input type="file" aria-label="Local compounder studies" accept=".json"><button type="button">Clear</button></div>
       <div data-study-content></div>`;
    const content=host.querySelector('[data-study-content]');
    const reset = message => {
      seq++;book=null;index=0;key='base';content.textContent=message;
      const input=host.querySelector('input');
      if(input) input.value='';
    };
    function draw(focus) {
      try {
        content.innerHTML=render(book,index,key,today(),detailOnly);
        if (focus) content.querySelector(focus)?.focus();
      } catch { reset('Unable to open this study. Check the file type, dates and required fields.'); }
    }
    host.querySelector('button')?.addEventListener('click',()=>reset('Study cleared.'));
    host.querySelector('input')?.addEventListener('change',async e=>{
      const file=e.target.files[0];
      if (!file) return;
      const version=++seq;
      content.textContent='Reading local file…';
      try {
        const data=JSON.parse(await file.text());
        if (version!==seq) return;
        book=data;index=0;key='base';draw();
      } catch { if (version===seq) reset('Choose a valid study JSON file.'); }
    });
    content.addEventListener('change',e=>{
      if (e.target.matches('[data-study-issuer]')) {index=Number(e.target.value);key='base';draw('[data-study-issuer]');}
      if (e.target.matches('[data-study-case]')) {key=e.target.value;draw('[data-study-case]');}
    });
    if (book) draw();
  }
  function modelPlan(company) {
    const review=company.review, p=review?.plan;
    if (!p) return '';
    return `<section class="cs-plan"><h3>${esc(company.ticker)} · ${esc(p.question)}</h3>
      <p>${esc(p.method)}</p>
      <p><strong>Joint downside</strong> · ${esc(p.joint_stress)}</p>
      <p><strong>Next check</strong> · ${esc(review.next_check)}</p>
      <p class="desk-caption">Research brief · ${esc(p.as_of)} ·
        ${review.screen_status==='available'?'Screen available':'Screen unavailable'} as of ${esc(review.screen_as_of)} ·
        <a href="#/research/compounders/${encodeURIComponent(company.ticker)}?section=valuation">View forecast status</a></p></section>`;
  }
  function validateIndex(index, companies, now) {
    if (index.schema!=='compounder-index/1' || !Array.isArray(index.studies)) throw Error('Invalid index');
    const entries=new Map(), parts=new Set(), live=[];
    for(const row of index.studies) {
      if (!Number.isInteger(row.part) || row.part<1 || row.part>9999 || !/^[a-f0-9]{64}$/.test(row.sha256) ||
          parts.has(row.part) || entries.has(row.ticker)) throw Error('Invalid publication');
      parts.add(row.part);
      if (!companies.some(c=>c.ticker===row.ticker)) continue;
      entries.set(row.ticker,row);
      if (check(row,now)) live.push(row);
    }
    return {entries,live};
  }
  // Project only the funded base for display. No company record, decision or
  // historical index receives private inputs or a change in publication status.
  function valuationRows(index, companies, now=today()) {
    const rows=new Map();
    if (index.private_snapshot) return rows;
    const {live}=validateIndex(index,companies,now);
    for (const s of live) {
      const company=companies.find(c=>c.ticker===s.ticker);
      if (s.currency!==company.units?.currency || !s.currency) continue;
      const m=closeFor(s,now), v=atClose(s,s.cases.base,m);
      if (!v) continue;
      rows.set(s.ticker,{tier:'owner_study',label:'Owner study · 10% DCF',return_publishable:false,
        as_of:s.as_of,price_as_of:m.as_of,price_used:m.price,currency:s.currency,
        method:'Owner study · 10% DCF',horizon_years:s.holding_years,pv:{base:v.pv},
        irr_pct:{base:v.irr},entry_12pct:v.entry});
    }
    return rows;
  }
  function publication(index, companies, now=today()) {
    const {entries,live}=validateIndex(index,companies,now);
    const coverage=companies.map(c=>{
      const row=entries.get(c.ticker);
      const status=!row?'No study':live.includes(row)?'Published':'Review due';
      const q=c.review?.quarter;
      const reported=q?.status==='observed' && q.period>row?.as_of;
      return [c.ticker,status,row?.as_of || '—',row?.review_due || '—',
        reported?'New results · check assumptions':c.review?.next_check || 'Check latest filing'];
    });
    const plans=companies.filter(c=>c.review?.plan).sort((a,b)=>a.ticker.localeCompare(b.ticker));
    const planSelector=plans.length?`<div class="cs-controls"><label>Modeling plan<select data-plan-select>
      ${plans.map((c,i)=>`<option value="${i}">${esc(c.ticker)} · ${esc(c.name)}</option>`).join('')}
      </select></label></div><div data-plan-content>${modelPlan(plans[0])}</div>`:'';
    live.sort((a,b)=>a.ticker.localeCompare(b.ticker));
    const funded=live.filter(s=>s.cases.base.status==='draft').length;
    const count=live.length+' of '+companies.length+' companies with published valuations';
    const html=`<p><strong>${esc(count)}</strong> · ${funded} funded base cases · Research estimates</p>
      ${comparison(live,now)}
      ${fold('Coverage and modeling plans',planSelector+table('Study coverage',['Company','Study','Model date','Review by','Next check'],coverage))}`;
    return {live,html,plans};
  }
  async function mountPublished(host,companies,load) {
    host.classList.add('cs-study');
    host.innerHTML=`<div class="cs-controls"><button type="button" data-refresh>Refresh valuations</button>
      <span role="status" data-update></span></div><div data-study-list></div>
      <div data-study-detail></div><details><summary>Preview a local study</summary><div data-preview></div></details>`;
    mount(host.querySelector('[data-preview]'));
    const list=host.querySelector('[data-study-list]'), detail=host.querySelector('[data-study-detail]');
    const update=host.querySelector('[data-update]'), button=host.querySelector('[data-refresh]');
    let version=0, fingerprint='', ticker='', pending=false, lastCheck=0, showing=false;
    const shared=host.closest('.compounder-desk')?.querySelector('[data-shared]');
    function restricted() {
      version++;
      fingerprint='';ticker='';
      list.textContent='Sign in as the owner to see published valuations.';
      detail.textContent='';update.textContent='';
      if(shared)shared.open=true;
      showing=false;
    }
    async function refresh() {
      if (pending) return;
      pending=true;
      lastCheck=Date.now();
      button.disabled=true;
      update.textContent='Checking valuations…';
      try {
        const index=await load('index');
        if (!host.isConnected) return;
        if (index.private_snapshot===true) return restricted();
        const now=today(), stamp=now+JSON.stringify(index.studies.map(r=>[r.ticker,r.part,r.sha256,r.close,r.status,r.review_due]));
        if (stamp!==fingerprint) {
          const {live,html,plans}=publication(index,companies,now);
          const key=detail.querySelector('[data-study-case]')?.value || 'base';
          const prior=list.querySelector('.cs-prices');
          const scroll=[prior?.scrollLeft || 0,prior?.scrollTop || 0];
          version++;
          list.innerHTML=html;
          detail.textContent='';
          const plan=list.querySelector('[data-plan-select]');
          if (plan) plan.onchange=()=>{
            list.querySelector('[data-plan-content]').innerHTML=modelPlan(plans[Number(plan.value)]);
          };
          fingerprint=stamp;
          if (!live.length) {
            update.textContent='No current valuations.';
            return;
          }
          if (!showing&&shared)shared.open=false;
          showing=true;
          list.insertAdjacentHTML('beforeend',`<div class="cs-controls"><label>Company<select data-study-issuer>
            ${live.map((s,i)=>`<option value="${i}">${esc(s.ticker)}</option>`).join('')}</select></label></div>`);
          const select=list.querySelector('[data-study-issuer]');
          async function choose(scenario='base') {
            const ticket=++version, row=live[Number(select.value)];
            ticker=row.ticker;
            detail.textContent='Loading scenarios…';
            try {
              const study=await load(row.part,row.sha256);
              if (ticket!==version || !host.isConnected) return;
              if (['ticker','currency','as_of','review_due','input_hash'].some(k=>study[k]!==row[k]) ||
                  study.quote.price!==row.quote.price || !check(study,today())) throw Error('Revision changed');
              detail.innerHTML='<div></div>';
              mount(detail.firstElementChild,{schema:'compounder-book/1',studies:[{...study,close:row.close}]},true,
                Object.hasOwn(study.cases,scenario)?scenario:'base');
            } catch (error) {
              if (ticket!==version) return;
              if (error.denied) return restricted();
              fingerprint='';
              detail.textContent='Could not verify the scenarios. Refresh valuations to try again.';
            }
          }
          select.onchange=()=>choose();
          const prices=list.querySelector('.cs-prices');
          prices.scrollLeft=scroll[0];prices.scrollTop=scroll[1];
          prices.onclick=e=>{
            const cell=e.target.closest('button[data-issuer]');
            if (!cell) return;
            select.value=cell.dataset.issuer;
            select.focus({preventScroll:true});
            select.scrollIntoView({block:'center'});
            choose(cell.dataset.scenario);
          };
          const pos=live.findIndex(s=>s.ticker===ticker);
          select.value=String(Math.max(0,pos));
          await choose(pos>=0?key:'base');
        }
        if (fingerprint) update.textContent='Checked '+new Date().toLocaleTimeString([], {hour:'numeric',minute:'2-digit'});
        else update.textContent='';
      } catch (error) {
        if (error.denied) return restricted();
        update.textContent=fingerprint?'Update failed. Showing the previous dated estimates.':'Could not load valuations. Try refreshing.';
      } finally {
        pending=false;button.disabled=false;
      }
    }
    const doc=host.ownerDocument;
    function whenVisible() {
      if (!host.isConnected) {
        global.clearInterval(timer);
        doc.removeEventListener('visibilitychange',whenVisible);
        global.removeEventListener('focus',whenVisible);
      } else if (!doc.hidden && !host.closest('[hidden]') && Date.now()-lastCheck>=30000) refresh();
    }
    button.onclick=refresh;
    const timer=global.setInterval(whenVisible,5*60*1000);
    doc.addEventListener('visibilitychange',whenVisible);
    global.addEventListener('focus',whenVisible);
    await refresh();
  }
  global.CompounderStudy={mount,render,mountPublished,publication,valuationRows};
})(window);
