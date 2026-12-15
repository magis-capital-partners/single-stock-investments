/* Private browser-only research. Never write into company records, storage or the network. */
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
  function render(book,index=0,key='base',now=today()) {
    if (book.schema!=='compounder-book/1' || !Array.isArray(book.studies)) throw Error('Unknown file');
    const s=book.studies[index], current=check(s,now);
    const selector=`<label>Company<select data-study-issuer>${book.studies.map((x,i)=>
      `<option value="${i}" ${i===index?'selected':''}>${esc(x.ticker)}</option>`).join('')}</select></label>`;
    if (!current) return `${selector}<p>Annual review due · ${esc(s.review_due)}. Update the evidence and rerun this study.</p>`;
    const r=s.cases[key];
    const live = book.studies.filter(x=>check(x,now));
    const overview = live.flatMap(x=>{
      const rows=[[x.ticker,fmt(x.quote.price),...summary(x.cases.base)]];
      const k=x.exit_review?.metrics?.case;
      if(x.cases.base.status==='funding_gap' && x.exit_review?.metrics?.ticker===x.ticker &&
          Object.hasOwn(x.cases,k) && x.cases[k].status==='draft'){
        rows.push([x.ticker+' · '+label(k),fmt(x.quote.price),...summary(x.cases[k])]);
      }
      return rows;
    });
    const metrics=['DCF / share','7Y IRR','EPS CAGR','DCF exit P/E','P/E for 10%','IRR at 25×','Safety margin'];
    const detail = r.status==='funding_gap'
      ? `<p class="cs-alert"><b>Funding gap of ${esc(s.currency)} ${amount(r.gap)}m</b> in year ${esc(r.period)}
        at ${esc(r.phase)}. Need ${amount(r.need)}m with ${amount(r.funding)}m available. Valuation withheld.</p>`
      : `<div class="cs-metrics">${summary(r).map((x,i)=>`<div><span>${metrics[i]}</span><strong>${esc(x)}</strong></div>`).join('')}</div>
         <p>${esc(r.years)} explicit years · ${pct(r.full_irr_pct)} full-period IRR · ${pct(r.tail_pct)} of value from mature cash flows.
         Mature growth of ${pct(100*r.terminal_growth)} requires ${pct(100*r.terminal_roe)} on incremental equity in this case.</p>
         ${table('Earnings multiples',['Exit P/E','PV at 10%','7Y IRR','EPS needed for 10%'],r.multiples.map(x=>
          [pe(x.pe),fmt(x.pv),pct(x.irr_pct),fmt(x.required_eps)]))}`;
    return `<p class="desk-caption">Private drafts · dated prices · no independent approval. The watchlist excludes these results.</p>
      ${table('Base scenarios',['Company','Quote',...metrics],overview)}
      ${durationComparison(live)}
      <div class="cs-controls">${selector}<label>Scenario<select data-study-case>${Object.keys(s.cases).map(name=>
        `<option value="${esc(name)}" ${key===name?'selected':''}>${esc(label(name))}</option>`).join('')}</select></label>
        <span>${esc(s.ticker)} · ${esc(s.currency)} ${fmt(s.quote.price)} on ${esc(s.as_of)} · review by ${esc(s.review_due)}</span></div>
      <h3>${esc(s.ticker)} · ${esc(label(key))}</h3><p>${esc(s.advantage)}</p><p>${esc(r.reason)}</p>${detail}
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
  function mount(host, initial=null) {
    let book=initial, index=0, key='base', seq=0;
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
        content.innerHTML=render(book,index,key);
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
  global.CompounderStudy={mount,render};
})(window);
