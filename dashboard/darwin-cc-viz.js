// Darwin Covered Call: which calls on S&P 500 stocks are worth selling against a long position.
// Renders dashboard/data/darwin_cc.json (build_darwin_covered_call.py). Pure string rendering plus
// one bind() for the screener filters; index.html owns loading, routing and the stale badge.
(function () {
  'use strict';

  const CONDITION_LABELS = {
    low_beta: 'Low beta',
    rich_call_skew: 'Rich call skew',
    iv_above_forecast: 'IV above forecast',
    near_52w_high: 'Near 52w high',
  };
  const TENOR_ORDER = ['7d', '14d', '21d', '35d', '42d'];
  const state = { search: '', minScore: 0, tenor: 'all', maxDelta: 0.5, positiveOnly: true };

  const pct = (v, digits = 2) => (v == null || !Number.isFinite(Number(v)) ? '—' : `${Number(v).toFixed(digits)}%`);
  const signedPct = (v, digits = 2) => {
    if (v == null || !Number.isFinite(Number(v))) return '—';
    const n = Number(v);
    return `${n > 0 ? '+' : n < 0 ? '−' : ''}${Math.abs(n).toFixed(digits)}%`;
  };
  const evClass = (v) => (v == null ? '' : v > 0 ? 'dcc-pos' : v < 0 ? 'dcc-neg' : '');
  const valued = (doc) => doc?.schema === 'darwin_cc.v2';

  // Why this call, or this stock's best call, is not worth selling. Null when it is.
  function whyNot(call, name) {
    const code = call ? call.blocked : name?.blocked;
    if (code === 'score') return `${call?.score ?? name?.score ?? 0} of 4 conditions`;
    if (code === 'earnings') return name?.next_earnings ? `Reports ${name.next_earnings}, before expiry` : name?.earnings_unknown ? 'Its report date did not load' : 'Reports before expiry';
    if (code === 'evidence') return 'No proven edge at this expiry and delta';
    if (code === 'thin') return 'Quote too thin';
    if (code === 'value') return 'Bid too low';
    return null;
  }

  // One stock's answer, for other pages: the call to consider, how much to cover, and the reason if none.
  function signal(doc, symbol) {
    const name = (doc?.names || []).find((n) => n.symbol === symbol);
    if (!name) return { state: 'unscored', reason: 'Not scanned' };
    if (name.status !== 'ok' || !valued(doc)) return { state: 'unscored', reason: name.status === 'no_chain' ? 'No option quotes in this scan' : name.status === 'no_liquid_calls' ? 'No usable call quotes' : 'Not scored in this scan', name };
    const best = (name.calls || [])[0] || null;
    const base = { name, call: best, as_of: doc.trading_date, outside: !!name.outside_index };
    if (best && best.cover_pct > 0) return { state: 'sell', cover: best.cover_pct, ...base };
    return { state: 'none', cover: 0, reason: name.blocked === 'earnings' ? whyNot(null, name) : whyNot(best, name) || whyNot(null, name) || 'No call to sell', ...base };
  }

  function chips(conditions, esc) {
    const list = Array.isArray(conditions)
      ? conditions
      : Object.keys(conditions || {}).filter((k) => conditions[k]);
    if (!list.length) return '<span class="dcc-muted">none</span>';
    return list.map((k) => `<span class="dcc-chip">${esc(CONDITION_LABELS[k] || k)}</span>`).join('');
  }

  function confidence(t) {
    if (t == null) return '<span class="dcc-muted">—</span>';
    const cls = t >= 2 ? 'badge-ok' : t >= 1 ? 'badge-warn' : 'badge-bad';
    return `<span class="badge ${cls}" title="t-statistic of this cell's 2016–2026 average, one observation per month">t ${Number(t).toFixed(1)}</span>`;
  }

  const VALUE_HEADS = `<th title="The bid, less what calls like this went on to owe at expiry and a $0.65 commission">Value at the bid</th>
        <th title="Set the limit order at the midpoint and never below this price a share">Lowest price</th>
        <th title="Share of the position the signal supports covering">Cover up to</th>`;

  function valueCells(c, name, esc) {
    const why = whyNot(c, name);
    return `<td class="mono ${evClass(c.value_bp)}">${c.value_bp == null ? '—' : signedPct(c.value_bp / 100)}${c.value_mid_bp == null ? '' : ` <span class="dcc-muted">mid ${signedPct(c.value_mid_bp / 100)}</span>`}</td>
      <td class="mono">${c.floor_price == null ? '—' : `$${Number(c.floor_price).toFixed(2)}`}</td>
      <td class="mono">${c.cover_pct == null ? '—' : why ? `0% <span class="dcc-muted">${esc(why)}</span>` : `<strong>${c.cover_pct}%</strong>`}</td>`;
  }

  function callCells(c, name, esc) {
    return `<td class="mono">${esc(c.expiry)} <span class="dcc-muted">${c.dte}d</span></td>
      <td class="mono">${esc(String(c.strike))} <span class="dcc-muted">${c.otm_pct >= 0 ? '+' : ''}${Number(c.otm_pct).toFixed(1)}%</span></td>
      <td class="mono" title="A call's delta is roughly its chance of finishing in the money and calling the stock away">${Math.round(c.delta * 100)}Δ <span class="dcc-muted">~${Math.round(c.delta * 100)}% called</span></td>
      <td class="mono">${pct(c.premium_pct)}</td>
      ${valueCells(c, name, esc)}
      <td>${confidence(c.cell_t)}</td>`;
  }

  function valuationCheckCell(symbol, strike, esc) {
    const D = typeof window !== 'undefined' ? window.ResearchData : null;
    if (!D) return '<td class="dcc-muted">—</td>';
    D.loadCompletedIndex?.();
    const best = D.bestCompleted?.({ ticker: symbol });
    const standing = D.standing ? D.standing(best) : { usable: true };
    if (best && !standing.usable) {
      return `<td><a href="#/research/coverage/${encodeURIComponent(symbol)}?section=valuation" class="dcc-muted">${esc(standing.label)}${best.as_of ? ' · ' + esc(best.as_of) : ''}</a></td>`;
    }
    const pv = best?.pv?.base;
    if (pv == null || !Number.isFinite(pv) || pv <= 0) {
      return `<td><a href="#/research/coverage/${encodeURIComponent(symbol)}?section=valuation" class="dcc-muted">Model →</a></td>`;
    }
    const s = Number(strike);
    const gap = Number.isFinite(s) && s > 0 ? ((s / pv) - 1) * 100 : null;
    const risk = gap != null && gap < 0;
    const badge = gap == null ? '' : ` <span class="badge ${risk ? 'badge-bad' : 'badge-ok'}" title="${risk ? 'Strike sits below modeled Base PV (call-away risk)' : 'Strike clears modeled Base PV'}">${risk ? 'Below PV' : 'Above PV'} ${gap >= 0 ? '+' : ''}${gap.toFixed(0)}%</span>`;
    return `<td class="mono"><a href="#/research/coverage/${encodeURIComponent(symbol)}?section=valuation">$${pv.toFixed(2)}</a>${badge}</td>`;
  }

  function topTable(doc, esc) {
    // Scans made before the bid-based rule also ranked three-of-four calls, which lost money after the spread.
    const rows = (doc.top || []).filter((r) => r.score === 4);
    if (!rows.length) {
      return `<div class="operator-empty"><strong>No call is worth selling in this scan</strong>
        <span>Every candidate missed a condition, spans a report, is too thinly quoted, or bids too little for the risk.</span></div>`;
    }
    return `<div class="dcc-scroll"><table class="darwin-table">
      <thead><tr><th>Stock</th><th>Expiry</th><th>Strike · vs spot</th><th>Base PV · call-away</th><th>Delta</th><th>Premium</th>
        ${VALUE_HEADS}<th title="How reliably calls like this one paid when sold at the bid">Evidence</th></tr></thead>
      <tbody>${rows.map((r) => `<tr>
        <td class="mono"><a href="#/research/coverage/${encodeURIComponent(r.symbol)}"><strong>${esc(r.symbol)}</strong></a>${r.quote_provider === 'Yahoo Finance monthly' ? ' <span class="badge" title="Yahoo Finance monthly options with trailing dividend yield">Monthly</span>' : ''}</td>
        <td class="mono">${esc(r.expiry)} <span class="dcc-muted">${r.dte}d</span></td>
        <td class="mono">${esc(String(r.strike))} <span class="dcc-muted">${r.otm_pct >= 0 ? '+' : ''}${Number(r.otm_pct).toFixed(1)}%</span></td>
        ${valuationCheckCell(r.symbol, r.strike, esc)}
        <td class="mono" title="A call's delta is roughly its chance of finishing in the money and calling the stock away">${Math.round(r.delta * 100)}Δ <span class="dcc-muted">~${Math.round(r.delta * 100)}% called</span></td>
        <td class="mono">${pct(r.premium_pct)}</td>
        ${valueCells(r, null, esc)}
        <td>${confidence(r.cell_t)}</td></tr>`).join('')}</tbody>
    </table></div>`;
  }

  function screenerRows(doc) {
    const q = state.search.trim().toUpperCase();
    return (doc.names || [])
      .filter((n) => n.status === 'ok')
      .filter((n) => !q || n.symbol.includes(q))
      .filter((n) => (n.score || 0) >= state.minScore)
      .map((n) => {
        const calls = (n.calls || []).filter((c) => (state.tenor === 'all' || c.tenor === state.tenor) && c.delta <= state.maxDelta + 1e-9);
        return { n, best: calls[0] || null };
      })
      .filter(({ best }) => !state.positiveOnly || (best && best.cover_pct > 0))
      .sort((a, b) => ((b.best && b.best.cover_pct) ?? -1) - ((a.best && a.best.cover_pct) ?? -1)
        || ((b.best && b.best.value_bp) ?? -1e9) - ((a.best && a.best.value_bp) ?? -1e9));
  }

  function screener(doc, esc) {
    const rows = screenerRows(doc);
    const shown = rows.slice(0, 150);
    return `<div class="dcc-filters" role="group" aria-label="Screener filters">
        <label>Ticker <input id="dcc-search" type="search" value="${esc(state.search)}" placeholder="e.g. KO" autocomplete="off"></label>
        <label>Minimum score <select id="dcc-min-score">${[0, 1, 2, 3, 4].map((s) => `<option value="${s}"${state.minScore === s ? ' selected' : ''}>${s}</option>`).join('')}</select></label>
        <label>Tenor <select id="dcc-tenor"><option value="all"${state.tenor === 'all' ? ' selected' : ''}>Any</option>${TENOR_ORDER.map((t) => `<option value="${t}"${state.tenor === t ? ' selected' : ''}>${t}</option>`).join('')}</select></label>
        <label>Max delta <select id="dcc-max-delta">${[0.1, 0.2, 0.3, 0.4, 0.5].map((d) => `<option value="${d}"${Math.abs(state.maxDelta - d) < 1e-9 ? ' selected' : ''}>${Math.round(d * 100)}Δ</option>`).join('')}</select></label>
        <label class="dcc-check"><input id="dcc-positive" type="checkbox"${state.positiveOnly ? ' checked' : ''}> Worth selling only</label>
        <span class="dcc-muted">${rows.length} stock${rows.length === 1 ? '' : 's'}${rows.length > shown.length ? ` · showing ${shown.length}` : ''}</span>
      </div>
      ${shown.length ? `<div class="dcc-scroll"><table class="darwin-table">
        <thead><tr><th>Stock</th><th>Score</th><th>Conditions</th><th>Next earnings</th><th>Best call: expiry</th><th>Strike</th><th>Delta</th><th>Premium</th>${VALUE_HEADS}<th>Evidence</th><th>Base PV</th></tr></thead>
        <tbody>${shown.map(({ n, best }) => `<tr>
          <td class="mono"><a href="#/research/coverage/${encodeURIComponent(n.symbol)}"><strong>${esc(n.symbol)}</strong></a>${n.quote_provider === 'Yahoo Finance monthly' ? ' <span class="badge" title="Yahoo Finance monthly options with trailing dividend yield">Monthly</span>' : ''}${n.outside_index ? ' <span class="badge" title="Outside the S&amp;P 500. The evidence comes from index members only.">Not in index</span>' : ''}</td>
          <td class="mono">${n.score}/4</td>
          <td>${chips(n.conditions, esc)}</td>
          <td class="mono">${esc(n.next_earnings || (n.earnings_unknown ? 'Not loaded' : '—'))}${n.earnings_estimate ? ' est.' : ''}${n.vetoed_calls ? ` <span class="badge badge-warn" title="${n.earnings_unknown ? 'Its report date did not load. Calls that might run past it were removed' : 'Calls expiring after this date were removed'}">veto ${n.vetoed_calls}</span>` : ''}</td>
          ${best ? callCells(best, n, esc) + valuationCheckCell(n.symbol, best.strike, esc) : `<td colspan="9" class="dcc-muted">${esc(n.blocked === 'earnings' ? whyNot(null, n) : 'No call at this tenor and delta')}</td>`}
        </tr>`).join('')}</tbody></table></div>`
        : '<div class="operator-empty"><strong>No stocks match these filters</strong><span>Widen the tenor or delta, or untick “Worth selling only” to see why each stock has no call.</span></div>'}`;
  }

  function evidence(doc, esc) {
    const m = doc.method || {};
    const v = m.validation || {};
    const exp = v.deciles_expected_bp || [];
    const real = v.deciles_realized_bp || [];
    const s4 = v.score4_weekly_2week_20_30d || {};
    const s3 = v.score3_weekly_2week_20_30d || {};
    return `<div class="dcc-two">
      <div>
        <h3>How the score works</h3>
        <p class="dcc-text">Selling a call against stock you hold adds the premium and gives up any rise above the strike.
          Over 2016–2026 that cost the holder money on monthly calls (a 30Δ call 35 days out averaged
          ${signedPct((v.unconditional_35d_30d_bp ?? -26.4) / 100)} per call) and was about break-even on weeklies.
          The calls were fairly priced; the loss was upside handed away. Four conditions, each with the same sign
          in 2016–20 and 2021–26, separated the calls that paid. A call has to meet all four:</p>
        <ul class="dcc-list">${Object.entries(m.conditions || {}).map(([k, text]) => `<li><strong>${esc(CONDITION_LABELS[k] || k)}</strong>: ${esc(text)}</li>`).join('')}</ul>
        <p class="dcc-text">Calls spanning a known or estimated earnings date are excluded. Earnings were the largest single drag
          (−0.44% vs −0.09% per 35-day call). Each call is valued at its own bid: what a seller is paid now, less the share of
          the midpoint that calls with the same tenor, delta and score went on to owe at expiry, less $0.65 a contract.
          Cover rises from 0% to 100% of the position with that value, reaching 100% at
          ${signedPct((doc.rule?.full_cover_bp_per_30d ?? 35) / 100)} of the stock price for each 30 days.</p>
        ${bidByScore(m)}
        <p class="dcc-text dcc-muted">${esc(v.note || '')}</p>
      </div>
      <div>
        <h3>Did the score hold up on unseen years?</h3>
        <p class="dcc-text">Walk-forward 2019–2026: each year scored with cell averages from earlier years only.
          Weekly and two-week 20–30Δ calls on score-4 stocks earned ${signedPct((s4.realized_bp ?? 0) / 100)} per call
          (t ${Number(s4.t ?? 0).toFixed(1)}); score 3, ${signedPct((s3.realized_bp ?? 0) / 100)} (t ${Number(s3.t ?? 0).toFixed(1)}).
          These and the table below sell a quarter of the spread under the midpoint, not at the bid.</p>
        ${exp.length ? `<div class="dcc-scroll"><table class="darwin-table">
          <thead><tr><th>Decile of expected value</th>${exp.map((_, i) => `<th>${i + 1}</th>`).join('')}</tr></thead>
          <tbody>
            <tr><td>Expected</td>${exp.map((x) => `<td class="mono ${evClass(x)}">${signedPct(x / 100)}</td>`).join('')}</tr>
            <tr><td>Realized</td>${real.map((x) => `<td class="mono ${evClass(x)}">${signedPct(x / 100)}</td>`).join('')}</tr>
          </tbody></table></div>` : ''}
        <p class="dcc-text dcc-muted">This is income, not protection: covered calls helped in 2018 and 2022 and did nothing in
          March 2020. An assigned call sells the stock, which can realize a large taxable gain. Early assignment ahead of an
          ex-dividend date is not modelled.</p>
      </div>
    </div>`;
  }

  function bidByScore(m) {
    const rows = m.at_bid_35d_20d || [];
    if (!rows.length) return '';
    return `<div class="dcc-scroll"><table class="darwin-table">
      <thead><tr><th>Conditions met</th>${rows.map((r) => `<th>${r.score} of 4</th>`).join('')}</tr></thead>
      <tbody><tr><td>35-day, 20Δ call sold at the bid</td>${rows.map((r) => `<td class="mono ${evClass(r.bp)}">${signedPct(r.bp / 100)}</td>`).join('')}</tr></tbody>
    </table></div>`;
  }

  /** The rule's record on paper (covered_call_paper.py): what it sold against what it turned down. */
  function paper(log, esc) {
    const months = [...(log?.months || [])].reverse(), score = log?.record || {}, next = log?.next;
    const share = (bp) => bp == null ? '—' : signedPct(bp / 100), cell = (bp) => `<td class="mono ${bp == null ? '' : evClass(bp)}">${share(bp)}</td>`;
    const total = (rows) => rows.reduce((n, r) => n + r.calls, 0);
    const line = (m) => {
      if (m.status !== 'settled') {
        const index = m.rows.filter((r) => r.index), sold = new Set(index.filter((r) => !r.why).map((r) => r.symbol));
        return `<tr><td class="mono">${esc(m.expiry)}</td><td class="mono">${esc(m.entered)}</td><td>${sold.size}</td><td colspan="4" class="dcc-muted">Open. Settles at the close on ${esc(m.expiry)}</td></tr>`;
      }
      return `<tr><td class="mono">${esc(m.expiry)}</td><td class="mono">${esc(m.entered)}</td><td>${m.suggested.calls}</td>${cell(m.suggested.per_share_covered_bp)}
        <td>${m.suggested.called_pct == null ? '—' : m.suggested.called_pct + '%'}</td><td>${total(Object.values(m.by_delta).map((d) => d.turned_down))}</td>${cell(m.gap_bp)}</tr>`;
    };
    const mine = (months.find((m) => m.status === 'settled')?.rows || []).filter((r) => r.followed);
    return `<h3>The rule on paper</h3>
      <p class="dcc-text dcc-muted">Once a month, five weeks before the monthly expiry, every 10Δ and 20Δ call is written down as the rule saw it: sold at its bid, or turned down.
        It settles at the stock's close on expiry day. Every sold call looks good when stocks fall, so the gap to the calls it turned down is what counts.
        A year of this can show the rule failing. It cannot prove the rule works.</p>
      ${score.gap?.months ? `<p class="dcc-text">After ${score.months} month${score.months === 1 ? '' : 's'}: ${share(score.suggested.mean_bp)} for each share covered, and ${share(score.gap.mean_bp)} a call against the ones it turned down${score.gap.t == null ? '' : ` (t ${score.gap.t.toFixed(1)})`}.</p>` : ''}
      ${months.length ? `<div class="dcc-scroll"><table class="darwin-table"><thead><tr><th>Expiry</th><th>Written down</th><th>Stocks with a call sold</th><th>Result for each share covered</th><th>Called away</th><th>Calls turned down</th><th>Gap</th></tr></thead>
        <tbody>${months.slice(0, 12).map(line).join('')}</tbody></table></div>`
        : `<p class="dcc-text">No month yet.${next ? ` The first is written down on ${esc(next.opens)}, for the ${esc(next.expiry)} expiry.` : ''}</p>`}
      ${mine.length ? `<details><summary>Followed names, last settled month · ${new Set(mine.map((r) => r.symbol)).size}</summary><div class="dcc-scroll"><table class="darwin-table"><thead><tr><th>Stock</th><th>Call</th><th>The rule</th><th>Result at the bid</th></tr></thead>
        <tbody>${mine.map((r) => `<tr><td>${esc(r.symbol)}</td><td class="mono">${esc(String(r.strike))} · ${Math.round(r.delta * 100)}Δ</td><td>${r.why ? `Turned down: ${esc((whyNot({ blocked: r.why, score: r.score }) || r.why).toLowerCase())}` : `Sold, covering ${r.cover_pct}%`}</td>${cell(r.result_bp)}</tr>`).join('')}</tbody></table></div></details>` : ''}`;
  }

  function render(doc, h) {
    const esc = h.escapeHtml;
    const u = doc.universe || {};
    const hist = doc.score_histogram || {};
    const horizon = new Date(Date.parse(`${doc.trading_date || ''}T00:00:00Z`) + 14 * 86400000).toISOString().slice(0, 10);
    const reportingSoon = (doc.names || []).filter((n) => n.next_earnings && n.next_earnings >= (doc.trading_date || '') && n.next_earnings <= horizon).length;
    return `<h2>Darwin Covered Call</h2>
      <p class="subhead">Which calls on S&amp;P 500 stocks are worth selling against shares you hold ·
        quotes ${esc(doc.trading_date || '—')} · ${esc(doc.quote_source || "Source unavailable")} ·
        ${doc.technical_inputs?.as_of ? 'technical inputs ' + esc(doc.technical_inputs.as_of) + ' · ' : ''}
        ${u.as_of ? 'index ' + esc(u.as_of) + ' · ' : ''}
        built ${esc(doc.generated_at || '—')}${h.staleBadge(doc.generated_at)}</p>
      ${doc.earnings?.source === 'yahoo_earnings_windows'
        ? '<p class="dcc-text dcc-muted">Earnings from Yahoo Finance. Estimated windows use the earliest date. Stocks without a dated window are excluded.</p>' : ''}
      ${valued(doc) ? '' : '<p class="dcc-text dcc-muted">This scan was made before calls were valued at their own bid. The value columns fill in with the next weekday scan.</p>'}
      <div class="dcc-cards">
        <div class="summary-card"><div class="label">Stocks scored</div><div class="value">${u.scored ?? '—'}</div><div class="sub">of ${u.count ?? '—'} S&amp;P 500 members</div></div>
        <div class="summary-card"><div class="label">Pass all four conditions</div><div class="value">${hist['4'] ?? 0}</div><div class="sub">3 of 4: ${hist['3'] ?? 0} · 2: ${hist['2'] ?? 0}</div></div>
        <div class="summary-card"><div class="label">Stocks with a call worth selling</div><div class="value">${(doc.top || []).filter((r) => r.score === 4).length}</div><div class="sub">all four conditions, liquid, paid at the bid</div></div>
        <div class="summary-card"><div class="label">Reporting within 2 weeks</div><div class="value">${reportingSoon}</div><div class="sub">calls spanning a report are never shown</div></div>
      </div>
      <section class="detail-section">
        <h3>Best call per stock, ranked</h3>
        <p class="dcc-text dcc-muted">One call per stock that meets all four conditions, has no report before expiry, is liquid (open interest ≥ 500,
          spread ≤ 25% of mid), and still has value when sold at its own bid. It must also be a kind of call that clearly paid at the bid
          in 2016–2026 (t ≥ 2), which leaves 10–20Δ calls. Put the order in at the midpoint and never below the lowest price shown.
          On a stock you want to keep, first check that it is not at a price where you would buy more.</p>
        ${topTable(doc, esc)}
      </section>
      <section class="detail-section">
        <h3>Screener</h3>
        <div id="dcc-screener">${screener(doc, esc)}</div>
      </section>
      <section class="detail-section" data-paper>${paper(null, esc)}</section>
      <section class="detail-section">${evidence(doc, esc)}</section>
      ${(u.missing || []).length ? `<p class="dcc-text dcc-muted">Missing a chain, current technicals, earnings evidence or a qualifying call · ${u.missing.map(esc).join(', ')}.</p>` : ''}`;
  }

  function bind(root, doc, h) {
    const record = root.querySelector('[data-paper]');
    if (record) fetch('data/covered_call_paper.json', { cache: 'no-cache' }).then((r) => r.ok ? r.json() : null)
      .then((log) => { if (log?.schema === 'covered_call_paper.v1') record.innerHTML = paper(log, h.escapeHtml); }).catch(() => {});
    const host = root.querySelector('#dcc-screener');
    if (!host) return;
    const rerender = () => {
      host.innerHTML = screener(doc, h.escapeHtml);
      wire();
    };
    function wire() {
      const search = host.querySelector('#dcc-search');
      search?.addEventListener('input', (e) => {
        state.search = e.target.value;
        const caret = e.target.selectionStart;
        rerender();
        const next = host.querySelector('#dcc-search');
        next.focus();
        next.setSelectionRange(caret, caret);
      });
      host.querySelector('#dcc-min-score')?.addEventListener('change', (e) => { state.minScore = Number(e.target.value); rerender(); });
      host.querySelector('#dcc-tenor')?.addEventListener('change', (e) => { state.tenor = e.target.value; rerender(); });
      host.querySelector('#dcc-max-delta')?.addEventListener('change', (e) => { state.maxDelta = Number(e.target.value); rerender(); });
      host.querySelector('#dcc-positive')?.addEventListener('change', (e) => { state.positiveOnly = e.target.checked; rerender(); });
    }
    wire();
  }

  window.DarwinCCViz = Object.freeze({ render, bind, signal, paper, CONDITION_LABELS });
})();
