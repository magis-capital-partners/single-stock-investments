(function(global){
  'use strict';
  // Every company-specific model must declare an explicit issuer scope here.
  const registry = [{id:'respiratory',tickers:['QDEL'],file:'respiratory_model',render:(doc,h)=>global.InsightsViz.renderRespiratoryPanel(doc,h.escapeHtml)}];
  const relevant = ticker => registry.filter(m=>m.tickers.includes(ticker));
  const screenCache = new Map();

  function loadJsonOnce(path) {
    if (typeof global.fetch !== 'function') return Promise.resolve(null);
    if (!screenCache.has(path)) {
      screenCache.set(path, global.fetch(path, {credentials:'same-origin', cache:'no-cache'})
        .then(r => r.ok ? r.json() : null)
        .then(doc => (doc && !doc.private_snapshot) ? doc : null)
        .catch(() => null));
    }
    return screenCache.get(path);
  }

  async function mount(host,ticker,load,data,helpers) {
    const models=relevant(ticker);
    if(!host || !models.length)return;
    host.innerHTML='<p class="desk-caption">Loading company models…</p>';
    try {
      await Promise.all(models.map(m=>load(m.file)));
      if(!host.isConnected)return;
      host.innerHTML=models.map(m=>m.render(data[m.file],helpers)).join('');
    } catch (_) {if(host.isConnected)host.innerHTML='<p class="desk-caption">Company model unavailable. Reopen the company page to retry.</p>';}
  }

  async function mountConnectedScreens(host, ticker, helpers) {
    if (!host || !ticker || typeof global.fetch !== 'function') return;
    const esc = helpers?.escapeHtml || (v => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])));
    const fmtNum = (v, d=1) => (typeof v === 'number' && Number.isFinite(v)) ? v.toFixed(d) : '—';
    const [rock, banks, nol, sits, warrants, spacs, fico] = await Promise.all([
      loadJsonOnce('data/rock_aggregates_screener.json'),
      loadJsonOnce('data/advantaged_banks_screener.json'),
      loadJsonOnce('data/nol_screener.json'),
      loadJsonOnce('data/special_situations.json'),
      loadJsonOnce('data/warrants.json'),
      loadJsonOnce('data/spac_tracker.json'),
      ticker === 'FICO' ? loadJsonOnce('data/fico_watch.json') : Promise.resolve(null),
    ]);
    if (!host.isConnected) return;
    const cards = [];

    const rockRow = (rock?.rows || []).find(r => r.ticker === ticker);
    if (rockRow) {
      cards.push(`<article class="rl-block"><h4>Connected screen · Aggregates</h4><p class="rw-meta">EV/EBITDA: <strong>${esc(fmtNum(rockRow.ev_ebitda, 1))}×</strong> · FCF yield: <strong>${esc(fmtNum(rockRow.fcf_yield_pct, 1))}%</strong> · Net debt/EBITDA: <strong>${esc(fmtNum(rockRow.net_debt_ebitda, 1))}×</strong> · <a href="#/ideas/rock">Open Aggregates screen →</a></p></article>`);
    }

    const bankRow = (banks?.rows || []).find(r => r.ticker === ticker);
    if (bankRow) {
      cards.push(`<article class="rl-block"><h4>Connected screen · Advantaged Banks</h4><p class="rw-meta">Deposit cost: <strong>${esc(fmtNum(bankRow.deposit_cost_pct, 2))}%</strong> · Noninterest DDA: <strong>${esc(fmtNum(bankRow.dda_share_pct, 1))}%</strong> · ROE: <strong>${esc(fmtNum(bankRow.roe_pct, 1))}%</strong> · P/TBV: <strong>${esc(fmtNum(bankRow.p_tbv, 2))}×</strong> · <a href="#/ideas/banks">Open Banks screen →</a></p></article>`);
    }

    const nolRow = (nol?.rows || []).find(r => r.ticker === ticker);
    if (nolRow) {
      const shield = typeof nolRow.throttled_pv_pct_mcap === 'number' ? `${nolRow.throttled_pv_pct_mcap.toFixed(1)}% of mcap` : (nolRow.status || 'See screen');
      cards.push(`<article class="rl-block"><h4>Connected screen · NOL &amp; Section 382</h4><p class="rw-meta">Section 382 tax-shield check: <strong>${esc(shield)}</strong> · <a href="#/ideas/nol">Open NOL screen →</a></p></article>`);
    }

    const sitRows = (sits?.rows || []).filter(r => r.ticker === ticker || (r.tickers || []).includes(ticker));
    if (sitRows.length) {
      const s = sitRows[0];
      cards.push(`<article class="rl-block"><h4>Connected Special Situation · ${esc(String(s.lane || 'event').replaceAll('_', ' '))}</h4><p class="rw-meta">${esc(s.what || s.terms_summary || '')}${s.ends_label ? ` · Ends: ${esc(s.ends_label)}` : ''} · <a href="#/ideas/situations">Open Special Situations →</a></p></article>`);
    }

    const wRows = (warrants?.rows || []).filter(r => r.common_ticker === ticker || r.warrant_ticker === ticker);
    if (wRows.length) {
      const w = wRows[0];
      cards.push(`<article class="rl-block"><h4>Connected Warrant Contract · ${esc(w.warrant_ticker)}</h4><p class="rw-meta">Strike: <strong>$${esc(fmtNum(w.terms?.strike, 2))}</strong> · Expiry: <strong>${esc(w.terms?.expiry || '—')}</strong> · Breakeven common: <strong>$${esc(fmtNum(w.diagnostics?.breakeven_common, 2))}</strong> · <a href="#/ideas/warrant-contracts">Open Warrant Contracts →</a></p></article>`);
    }

    const spacRow = (spacs?.rows || []).find(r => r.ticker === ticker || Object.values(r.tickers || {}).includes(ticker));
    if (spacRow) {
      cards.push(`<article class="rl-block"><h4>Connected SPAC Tracker · ${esc(spacRow.ticker)}</h4><p class="rw-meta">Status: <strong>${esc(spacRow.status || '—')}</strong> · Trust/share: <strong>$${esc(fmtNum(spacRow.trust_per_share, 2))}</strong> · Deadline: <strong>${esc(spacRow.deadline?.date || '—')}</strong> · <a href="#/ideas/spac-tracker">Open SPAC Tracker →</a></p></article>`);
    }

    if (fico && global.FicoWatchViz?.render) {
      cards.push(global.FicoWatchViz.render(fico, esc));
    }

    if (cards.length) host.innerHTML = cards.join('');
  }

  global.CompanyModels={registry,relevant,mount,mountConnectedScreens};
})(window);
