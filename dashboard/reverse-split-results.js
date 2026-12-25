(function (global) {
  'use strict';

  const money = new Intl.NumberFormat('en-US', {style:'currency', currency:'USD', maximumFractionDigits:2});
  const dollars = n => Number.isFinite(n) ? money.format(n) : '—';
  const pct = n => Number.isFinite(n) ? (n * 100).toFixed(2) + '%' : '—';
  const text = v => global.ReverseSplitStrategyViz.esc(v ?? '—');
  const states = {
    invalid:'Invalid report', missing:'Journal missing', unreconciled:'Reconcile fills',
    no_fill:'No fills', fees_pending:'Fees pending', closed:'Closed', absent:'Report missing',
    holding:'Short held', overdue:'Overdue short', bought_back:'Bought back'
  };
  const windows = [5, 20, 60, 120, 252];
  const sum = (rows, key) => rows.reduce((n, row) => n + row[key], 0);

  // Only matched round trips enter either column. Return is weighted by sale proceeds.
  function stats(rows) {
    const trades = rows.filter(r => r.state === 'closed' && Number.isFinite(r.pnl) && r.notional > 0);
    if (!trades.length) return {count:0};
    const pnl = sum(trades, 'pnl');
    return {count:trades.length, pnl, average:pnl / trades.length, gross:sum(trades, 'gross'),
      win:trades.filter(r => r.pnl > 0).length / trades.length, return:pnl / sum(trades, 'notional'),
      worst:Math.min(...trades.map(r => r.pnl))};
  }

  function coverage(rows, calendar) {
    const reports = new Map(rows.map(r => [r.day, r]));
    const result = [];
    let date = calendar.completed();
    const oldest = rows.at(-1)?.day;
    if (!date || !oldest) return rows;
    // Calendar holes are gaps, never zero-return observations. Limit even a very stale feed.
    for (let i = 0; i < 400 && date >= oldest && result.length < 252; i++) {
      if (calendar.session(date)) result.push(reports.get(date) || {day:date, state:'absent'});
      const prior = new Date(date + 'T12:00:00Z');
      prior.setUTCDate(prior.getUTCDate() - 1);
      date = prior.toISOString().slice(0,10);
    }
    return result;
  }

  function closedTrade(t) {
    // Use the reconciled ledger status. Split adjustments leave floating point dust.
    return {state:t.exit_date && t.status === 'modeled_closed' ? 'closed' : 'open',
      pnl:t.net_pnl, notional:t.entry_notional, gross:t.gross_pnl};
  }

  function comparison(model, live) {
    const a = model && stats(model.trades.map(closedTrade));
    const b = live && stats(live);
    const rows = [
      ['Trades with costs', 'count', text], ['Gross P&L','gross', dollars], ['P&L after costs¹','pnl',dollars],
      ['Win rate','win',pct], ['P&L / entry value','return',pct], ['Mean trade','average',dollars],
      ['Worst trade','worst',dollars]
    ];
    return `<table class="rs-pair"><caption>Closed trades · cost basis below</caption>
      <thead><tr><th scope="col">Metric</th><th scope="col">Backtest</th><th scope="col">Live pilot</th></tr></thead>
      <tbody>${rows.map(([label, key, format]) => {
        const cell = s => `<td>${s ? format(s[key]) : '—'}</td>`;
        return `<tr><th scope="row">${label}</th>${cell(a)}${cell(b)}</tr>`;
      }).join('')}</tbody></table>
      <p class="rs-note">¹ Backtest includes simulated execution, fees and borrow. Live uses broker fills and commissions before borrow. Returns use total entry value. Neither column represents account returns.</p>`;
  }

  function historyTable(rows) {
    const count = n => Number.isSafeInteger(n) ? String(n) : '—';
    return `<div class="rss-scroll"><table><caption>Post-close reports · latest first</caption><thead>
      <tr>${['Session (ET)','Journal','Armed','Notices','Passed','Review','Expired','Blocked','Late sources','Orders','Fills','Symbol','Shares','Short','Cover','Fees','P&L¹'].map(h=>`<th scope="col">${h}</th>`).join('')}</tr>
      </thead><tbody>${rows.map(r=>`<tr><th scope="row">${text(r.day)}</th>
        <td>${text(states[r.state])}</td><td>${r.armed == null ? '—' : r.armed ? 'Yes' : 'No'}</td>
        <td>${count(r.notices)}${r.partial ? '+' : ''}</td>
        ${['passed','review','expired','blocked','sourcesBehind','orders','fills'].map(k=>`<td>${count(r[k])}</td>`).join('')}
        <td>${text(r.symbol)}</td><td>${count(r.shares)}</td>
        ${['entry','cover','fees','pnl'].map(k=>`<td>${dollars(r[k])}</td>`).join('')}</tr>`).join('')}</tbody></table></div>
      <p class="rs-note">Notices can recur across days. A + indicates partial coverage. Screening results and expiry can overlap. Blank figures lack verified evidence. No fills means a current journal recorded none. Live status &amp; fills has the result of a short held for several sessions.</p>`;
  }

  function rolling(model, sessions) {
    const periods = windows.map(n => {
      const days = model.daily.slice(-n);
      const live = sessions?.slice(0, n) || [];
      const complete = live.filter(r => ['no_fill','closed'].includes(r.state)).length;
      const ready = complete === n;
      const fills = live.filter(r => r.state === 'closed');
      return `<tr><th scope="row">${n} sessions</th>
        <td>${days.length === n ? dollars(sum(days,'change')) : '—'}</td>
        <td>${ready && fills.length ? dollars(sum(fills,'pnl')) : '—'}</td>
        <td>${!sessions ? 'Unavailable' : ready && !fills.length ? 'No trades' : complete + ' / ' + n + ' verified'}</td></tr>`;
    });
    return `<details class="rs-fold"><summary>Rolling results · 5 to 252 sessions</summary>
      <div class="rss-scroll"><table><caption>Each series ends on its own date. Incomplete pilot windows stay blank.</caption>
      <thead><tr><th>Window</th><th>Backtest marked P&L</th><th>Live P&L¹</th><th>Live coverage</th></tr></thead>
      <tbody>${periods.join('')}</tbody></table></div></details>`;
  }

  function render() {
    return '<section data-rs-results aria-busy="true"><p role="status">Checking the backtest and dated pilot reports…</p></section>';
  }

  async function history(signal, before) {
    const query = before ? '&before=' + encodeURIComponent(before) : '';
    const res = await fetch('/api/v2/portfolio/rs-pilot?history=1' + query, {cache:'no-store', signal});
    if ([401,403].includes(res.status)) throw Error('Sign in as an owner for pilot history.');
    if (!res.ok) throw Error('Pilot reports are unavailable.');
    const data = await res.json();
    if (data.mode !== 'live_history' || !Array.isArray(data.sessions)) throw Error('Invalid pilot history.');
    return data;
  }

  function attach(host, getBacktest) {
    let model, doc, sessions, last, modelIssue, liveIssue;
    let series = 'pnl', reports = [], more = false, extending = false, extensionIssue = '';
    function paint() {
      if (!host.isConnected) return;
      const s = model?.summary;
      const lookup = id=>doc?.models.find(m=>m.id===id)?.summary;
      const sameDay = lookup('split_day_h1_single_stress');
      const stress = lookup('split_day_h5_single_stress');
      const stop = lookup('split_day_h5_range_base');
      const comparisonRows = [1,4,5,7].map(h=>[h,lookup('split_day_h'+h+'_single_base'),lookup('split_day_h'+h+'_single_stress')]);
      const verified = sessions?.filter(r=>['no_fill','closed','fees_pending'].includes(r.state)) || [];
      const live = verified.some(r=>r.state !== 'fees_pending') ? verified : null;
      const current = last ? 'Last report ' + text(last.day) : '';
      const status = liveIssue || (!sessions ? 'Reading post-close reports…' : !last ? 'No post-close reports available.' :
        current + ' · ' + verified.length + ' of ' + sessions.length + ' sessions reconciled');
      const curve = model ? global.ReverseSplitStrategyViz.chart(model.daily, series,
        series === 'pnl' ? 'Cumulative marked P&L' : 'Closing drawdown') : '';
      host.innerHTML = `<section class="rss-method" aria-label="Five-session method">
          <div class="rss-method-title"><div><p class="rss-kicker">Earlier comparison · one name · $10,000 maximum</p>
          <h2>Split-day open → fifth session close</h2></div><strong>Historical model</strong></div>
          <ol><li><b>Before 9:25 ET</b><span>Confirm a repeat split and a valid financial score. Include all scores from 0 to 100.</span></li>
          <li><b>Session 1 · open</b><span>Short at the split-adjusted open. Scores of 50, 60 and 70 raise the 1× size to 1.25×, 1.5× and 2×.</span></li>
          <li><b>Session 5 · close</b><span>Target a full cover. Skip holidays and weekends. Partial fills keep the slot occupied. No price stop in this replay.</span></li></ol>
        </section><div class="rs-split">
        <section class="rs-curve"><div class="rs-inline"><h3>Historical backtest</h3>
          <div class="rs-switch">${['pnl','drawdown'].map(key=>`<button type="button" data-series="${key}" aria-pressed="${series===key}">${key==='pnl'?'P&L':'Drawdown'}</button>`).join('')}</div></div>
          ${model ? `<p class="rs-asof">${text(model.daily[0].date)} – ${text(doc.as_of)} · ${s.issuers} issuers · ${s.entry_days} entry days</p>
          <div class="rs-value">${dollars(series === 'pnl' ? s.net_pnl : -Math.abs(s.max_drawdown_dollars))}</div>
          ${curve}<p class="rs-note">Base costs · ${s.entered} entries. ${s.overdue_positions} late or open, ${s.open_positions} unresolved. Historical locates are unverified.</p>
          <p class="rs-note">Worst closing drawdown ${dollars(-Math.abs(s.max_drawdown_dollars))} · Net without the best five issuers ${dollars(s.pnl_without_best5_issuers)}</p>` :
          `<p role="status">${text(modelIssue || 'Verifying the scenario ledger…')}</p>`}
        </section><section class="rs-live"><h3>Backtest &amp; live results</h3>
          <p class="rs-asof" role="status">${text(status)}</p>${comparison(model,live)}
        </section></div>
        ${stress&&stop&&comparisonRows.every(([,b,s])=>b&&s)?`<section class="rss-holds"><h3>How the holding period changes results</h3>
          <div class="rss-hold-grid">${comparisonRows.map(([h,b,s])=>`<div${h===5?' class="rss-chosen"':''}><b>${h} session${h>1?'s':''}</b><span>${b.entered} trades · ${b.overdue_positions} late</span><strong>${dollars(b.net_pnl)}</strong><span>${dollars(s.net_pnl)} stress</span></div>`).join('')}</div>
          <p>Each run uses one slot and can admit different trades. Four and seven sessions earned more in this sample. Five had the smallest closing drawdown of these four runs. The 20% stop estimate returned ${dollars(stop.net_pnl)} on ${stop.entered} trades. Daily highs cannot confirm stop fills.</p></section>`:''}
        <div class="rs-bridge"><strong>NY4 operating agreement</strong><span>The five-session policy sells with a limit order at the open and buys back by the close of session five. Liquidity, borrow and margin can reduce live size. Check Live status &amp; fills for the installed method and permission. ${sameDay ? `The one-session split-day proxy ${sameDay.net_pnl<0?'lost':'earned'} ${dollars(Math.abs(sameDay.net_pnl))} under stress, with ${sameDay.overdue_positions} late covers. It cannot reproduce live quotes or arrival times.` : ''}</span>
          <button type="button" data-rss-section="backtest">Explore backtest</button></div>
        <div class="rs-inline"><h3>Live session log</h3>
          <button type="button" data-rss-section="execution">Live status &amp; fills</button></div>
        ${sessions?.length ? historyTable(sessions.slice(0,20)) : `<p>${text(status)}</p>`}
        ${sessions?.length > 20 ? `<details class="rs-fold"><summary>Earlier sessions (${sessions.length - 20})</summary>${historyTable(sessions.slice(20))}</details>` : ''}
        ${more && sessions?.length < 252 ? `<button type="button" data-more ${extending ? 'disabled' : ''}>${extending ? 'Reading…' : 'Load earlier reports for rolling results'}</button> ${text(extensionIssue)}` : ''}
        ${modelIssue || liveIssue ? '<button type="button" data-refresh>Retry results</button>' : ''}
        ${model ? rolling(model,sessions) : ''}
        <details class="rs-fold"><summary>How to compare the strategies</summary>
          <ol><li>Freeze each announcement with its first receipt, review time and eligibility decision. Reconcile missed notices separately.</li>
          <li>Compare each live ticket with the method authorized that day. Keep the five-session baseline fixed.</li>
          <li>Match each eligible case to orders and fills. Separate missed trades, price slippage, commissions and actual borrow. Review missing records before scoring.</li></ol></details>`;
    }
    async function earlier() {
      if (extending || !more || !reports.length) return;
      extending = true;
      extensionIssue = '';
      paint();
      const request = new AbortController();
      const timer = setTimeout(()=>request.abort(),15000);
      try {
        const before = reports.at(-1).day;
        const page = await history(request.signal, before);
        if (page.sessions.some(r=>r.day >= before)) throw Error('Invalid dates');
        reports = reports.concat(page.sessions);
        sessions = coverage(reports, global.MarketSessions);
        more = page.more && page.sessions.length;
      } catch {
        extensionIssue = 'Earlier reports unavailable. The displayed period is unchanged.';
      } finally {
        clearTimeout(timer);
        extending = false;
        paint();
      }
    }
    async function refresh() {
      host.setAttribute('aria-busy','true');
      more = false;
      sessions = last = undefined;
      modelIssue = liveIssue = null;
      const request = new AbortController();
      const timer = setTimeout(()=>request.abort(),15000);
      await Promise.all([
        getBacktest().then(result=>{({model,doc}=result);}).catch(()=>{ modelIssue='Backtest verification failed. Check the published ledger.'; }).finally(paint),
        history(request.signal).then(page=>{
          reports = page.sessions;
          more = page.more === true;
          last = reports[0];
          sessions = coverage(reports, global.MarketSessions);
        }).catch(e=>{ liveIssue=e.name==='AbortError'?'Pilot report request timed out.':e.message; }).finally(()=>{clearTimeout(timer);paint();})
      ]);
      host.removeAttribute('aria-busy');
    }
    host.addEventListener('click', e => {
      if (e.target.dataset.series) {
        series = e.target.dataset.series;
        paint();
        host.querySelector('[aria-pressed="true"]')?.focus();
      }
      if (e.target.hasAttribute('data-refresh')) refresh();
      if (e.target.hasAttribute('data-more')) earlier();
    });
    return refresh();
  }
  global.ReverseSplitResults = {render, attach, stats, coverage, closedTrade};
})(typeof window === 'undefined' ? globalThis : window);
