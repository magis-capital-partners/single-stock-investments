(function (global) {
  'use strict';

  const CLUSTERS = ['idiosyncratic', 'ai_infra', 'biotech', 'croupier', 'real_assets', 'rates', 'oil'];
  const DUST_USD = 500;

  function esc(value) {
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }
  function money(value) {
    const n = Number(value);
    if (!Number.isFinite(n)) return '—';
    return new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD', maximumFractionDigits: 0 }).format(n);
  }
  function pct(value, digits) {
    const n = Number(value);
    if (!Number.isFinite(n)) return '—';
    const d = digits != null ? digits : (Math.abs(n) >= 1 ? 0 : 1);
    const signed = n > 0 ? '+' : '';
    return `${signed}${(n * 100).toFixed(d)}%`;
  }
  function shares(value) {
    const n = Number(value);
    if (!Number.isFinite(n)) return '—';
    return new Intl.NumberFormat('en-US', { maximumFractionDigits: n % 1 ? 2 : 0 }).format(n);
  }
  function num(value, digits) {
    const n = Number(value);
    return Number.isFinite(n) ? n.toFixed(digits ?? 2) : '—';
  }
  function pnlClass(value) {
    const n = Number(value);
    if (!Number.isFinite(n) || n === 0) return '';
    return n > 0 ? 'sleeve-pnl-up' : 'sleeve-pnl-down';
  }
  function reasonLabel(reason) {
    return {
      residual: 'Long-term residual',
      blacklist_family: 'Hand-traded',
      michael_new: 'Michael fill',
      drew_new: 'Drew fill',
      sleeve_tag: 'Sleeve fill',
      cash: 'Cash',
      ls_algo_option_overlay: 'Overlay on LS book',
    }[reason] || '';
  }
  // An overlay is a dated trade, so how long it has left is part of reading the
  // row. Expired and same-day are called out rather than shown as "0d".
  function dteLabel(p) {
    const raw = String(p && p.expiry || '');
    if (!/^\d{8}$/.test(raw)) return '';
    const expiry = Date.UTC(+raw.slice(0, 4), +raw.slice(4, 6) - 1, +raw.slice(6, 8));
    const now = new Date();
    const today = Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate());
    const days = Math.round((expiry - today) / 86400000);
    if (days < 0) return 'expired';
    if (days === 0) return 'expires today';
    return days + 'd to expiry';
  }
  function clusterLabel(cluster) {
    return String(cluster || 'idiosyncratic').split('_').join(' ');
  }
  function sourceLabel(source) {
    if (!source) return 'Not synced yet';
    if (source === 'ib_live') return 'Live TWS snapshot, configured account';
    if (String(source).startsWith('flex:')) return 'IBKR Flex snapshot, configured account';
    if (source === 'd1') return 'Saved dashboard book';
    if (source === 'desk_export' || source === 'static_fallback') return 'Last saved book on this site';
    return source;
  }
  function simpleReturn(p) {
    const cost = Math.abs(Number(p.cost_usd) || 0);
    const pnl = Number(p.pnl_usd);
    if (!cost || !Number.isFinite(pnl)) return null;
    return pnl / cost;
  }
  function notePreview(p) {
    const notes = p.notes || [];
    const latest = notes[notes.length - 1] || {};
    const text = String(latest.body || latest.plc_thesis || p.plc_thesis || '').replace(/\s+/g, ' ').trim();
    if (!text) return '';
    return text.length > 90 ? `${text.slice(0, 87)}…` : text;
  }

  function render(owner, book, opts) {
    const header = book.header || {};
    const metrics = book.metrics || {};
    const independence = metrics.independence || {};
    const allPositions = book.positions || [];
    const ideas = book.ideas || [];
    const prefill = (opts && opts.prefillTicker) || '';
    const excluded = header.excluded || {};
    const showDust = Boolean(opts && opts.showDust);
    const dust = allPositions.filter((p) => Math.abs(Number(p.market_value) || 0) < DUST_USD);
    const positions = allPositions.filter((p) => showDust || Math.abs(Number(p.market_value) || 0) >= DUST_USD);
    const isDrew = owner === 'drew';
    const title = isDrew ? "Drew's sleeve" : "Michael's long-term book";
    const kicker = isDrew ? '$100,000 equity · $100,000 extra margin' : 'Magis taxable account · configured account';
    const nav = Number(header.nav_usd) || allPositions.reduce((s, p) => s + Math.abs(Number(p.market_value) || 0), 0);
    const costSum = allPositions.reduce((s, p) => s + Math.abs(Number(p.cost_usd) || 0), 0);
    const pnlSum = allPositions.reduce((s, p) => s + (Number.isFinite(Number(p.pnl_usd)) ? Number(p.pnl_usd) : 0), 0);
    const bookReturn = costSum ? pnlSum / costSum : null;
    const noted = allPositions.filter((p) => !p.needs_thesis).length;
    const needNotes = allPositions.length - noted;
    const top = allPositions[0];
    const topWeight = top && nav ? Math.abs(Number(top.market_value) || 0) / nav : 0;
    const maxWeight = Math.max(...positions.map((p) => nav ? Math.abs(Number(p.market_value) || 0) / nav : 0), 0.01);
    const clusters = independence.cluster_weights || {};
    const clusterKeys = Object.keys(clusters);
    const allIdio = clusterKeys.length <= 1 && (clusterKeys[0] || 'idiosyncratic') === 'idiosyncratic';
    const xirr = metrics.sleeve_xirr;
    const returnHint = xirr == null
      ? (bookReturn == null ? 'Needs dated buys and sells from notes or fills.' : 'Simple return vs cost. Money-weighted IRR appears after dated cashflows.')
      : 'Money-weighted IRR on recorded cashflows.';
    const independenceHint = allIdio
      ? 'Every name is still in one cluster. Assign clusters in a note so this score means something.'
      : '1.00 means each name is in a different cluster.';

    const rows = positions.map((p) => {
      const irr = (metrics.name_irrs || {})[p.ticker];
      const simple = simpleReturn(p);
      const shownReturn = irr != null ? irr : simple;
      const returnKind = irr != null ? 'XIRR' : (simple != null ? 'vs cost' : '');
      const pnl = p.pnl_usd;
      const weight = nav ? Math.abs(Number(p.market_value) || 0) / nav : 0;
      const preview = notePreview(p);
      const reason = reasonLabel(p.classifier_reason);
      const fx = p.currency && p.currency !== 'USD' ? ` ${p.currency}` : '';
      return `<div class="sleeve-book-row">
        <div>
          <div class="sleeve-ticker mono"><a class="sleeve-ticker" href="#/research/coverage/${encodeURIComponent(p.ticker)}">${esc(p.contract_label || p.ticker)}</a></div>
          <div class="sleeve-name">${esc(p.name || p.ticker)}</div>
          <div class="sleeve-tags">
            ${reason ? `<span class="sleeve-mini">${esc(reason)}</span>` : ''}
            ${dteLabel(p) ? `<span class="sleeve-mini">${esc(dteLabel(p))}</span>` : ''}
            ${p.cluster && p.cluster !== 'idiosyncratic' ? `<span class="sleeve-mini">${esc(clusterLabel(p.cluster))}</span>` : ''}
          </div>
        </div>
        <div class="sleeve-num">
          <div class="mono">${pct(weight, 1).replace('+', '')}</div>
          <span class="sleeve-weight-bar" title="${esc(pct(weight, 1).replace('+', ''))} of book"><i style="width:${Math.max(4, (weight / maxWeight) * 100)}%"></i></span>
        </div>
        <div class="mono sleeve-num">${shares(p.qty)}</div>
        <div class="mono sleeve-num">${num(p.mark)}${esc(fx)}</div>
        <div class="mono sleeve-num">${money(p.market_value)}</div>
        <div class="mono sleeve-num ${pnlClass(pnl)}">${pnl == null ? '—' : money(pnl)}</div>
        <div class="sleeve-num">
          <div class="mono ${pnlClass(shownReturn)}">${shownReturn == null ? '—' : pct(shownReturn)}</div>
          ${returnKind ? `<div class="sleeve-sub">${esc(returnKind)}</div>` : ''}
        </div>
        <div class="sleeve-note-col">
          ${p.needs_thesis
            ? `<button type="button" class="linkish" data-sleeve-note="${esc(p.ticker)}">Add thesis</button>`
            : `<div class="sleeve-preview">${esc(preview || 'Noted')}</div>
               <button type="button" class="linkish sleeve-note-edit" data-sleeve-note="${esc(p.ticker)}">Edit</button>`}
        </div>
      </div>`;
    }).join('');

    const ideaRows = ideas.filter((i) => !['filled', 'closed'].includes(i.status) && !allPositions.some((p) => p.ticker === i.ticker)).map((i) => `
      <div class="sleeve-book-row sleeve-idea-row">
        <div>
          <div class="sleeve-ticker mono"><a class="sleeve-ticker" href="#/research/coverage/${encodeURIComponent(i.ticker)}">${esc(i.ticker)}</a></div>
          <div class="sleeve-name">Watching · not in the IB book yet</div>
        </div>
        <div class="sleeve-num">—</div>
        <div class="sleeve-num">—</div>
        <div class="sleeve-num">—</div>
        <div class="sleeve-num">—</div>
        <div class="sleeve-num">—</div>
        <div class="sleeve-name">${esc(clusterLabel(i.cluster))}</div>
        <div class="sleeve-note-col"><button type="button" class="linkish" data-sleeve-note="${esc(i.ticker)}">Add thesis</button></div>
      </div>`).join('');

    const empty = (!rows && !ideaRows) ? (
      isDrew
        ? `<div class="sleeve-book-row"><div class="sleeve-empty">
            <strong>No positions yet.</strong>
            This sleeve stays empty until a fill is tagged <span class="mono">DREW_SLEEVE</span> on the local order desk.
            It does not pick up names from Michael's book.
          </div></div>`
        : `<div class="sleeve-book-row"><div class="sleeve-empty">
            <strong>No long-term names in the last IB snapshot.</strong>
            Sync from TWS on the machine logged into Magis, or pass the Flex positions file to the desk.
          </div></div>`
    ) : '';

    const cal = (metrics.conviction_calibration || []).map((row) => `
      <tr><td>${row.conviction}</td><td>${row.count}</td><td>${row.avg_irr == null ? '—' : pct(row.avg_irr)}</td>
      <td>${row.plc_rate == null ? '—' : pct(row.plc_rate)}</td><td>${row.median_years_held ?? '—'}</td></tr>`).join('');

    const warnHold = owner === 'michael' && metrics.median_holding_years != null && metrics.median_holding_years < 1
      ? '<p class="sleeve-callout">Median holding period of noted names is under one year. This book is meant to be long-term.</p>' : '';
    const warnConc = !isDrew && top && topWeight >= 0.25
      ? `<p class="sleeve-callout">${esc(top.ticker)} is ${pct(topWeight, 1).replace('+', '')} of the book. Size is a process choice, not a score.</p>` : '';

    const process = isDrew
      ? `<ol class="sleeve-process">
          <li><strong>Separate book.</strong> Drew does not inherit Michael's names. New buys are tagged <span class="mono">DREW_SLEEVE</span> on the local desk.</li>
          <li><strong>Write the thesis first.</strong> Why we own it, and what would make it a permanent loss of capital.</li>
          <li><strong>Hold for years.</strong> Mark-to-market is not the score.</li>
          <li><strong>Keep names independent.</strong> Assign a cluster in the note so one theme cannot swallow the sleeve.</li>
          <li><strong>Orders stay local.</strong> This page cannot talk to Interactive Brokers.</li>
        </ol>`
      : `<ol class="sleeve-process">
          <li><strong>Own residual businesses.</strong> ls-algo names drop out unless they are blacklist names Michael trades by hand. SPX / XSP stay off this tab.</li>
          <li><strong>Write why we own it.</strong> Every line needs a thesis and a permanent-loss sentence. Notes save here after GitHub sign-in.</li>
          <li><strong>Hold for years.</strong> The gain column is a fact. It is not permission to trade.</li>
          <li><strong>Watch concentration.</strong> Independence is 0 while every name sits in one cluster. Assign clusters in the note.</li>
          <li><strong>Orders stay on the local desk.</strong> Draft, retype the ticker, then send a DAY limit through Gateway. This page does not place orders.</li>
        </ol>`;

    const dustNote = dust.length
      ? `${dust.length} names under ${money(DUST_USD)} are ${showDust ? 'shown' : 'hidden'}.`
      : 'Sorted by size.';

    return `
      <header class="sleeve-hero">
        <p class="sleeve-kicker">${esc(kicker)}</p>
        <h2>${esc(title)}</h2>
        <p class="sleeve-lede">${esc(header.blurb || '')}</p>
        <p class="sleeve-source">${esc(sourceLabel(book.source))} · as of ${esc(book.as_of || '—')}</p>
        ${isDrew ? '' : `<div class="sleeve-chips">
          <span class="sleeve-chip sleeve-chip-in">${header.open_names ?? 0} names in this book</span>
          <span class="sleeve-chip">${excluded.etf_ls || 0} omitted (ls-algo universe)</span>
          <span class="sleeve-chip">${excluded.spx_0dte || 0} SPX 0DTE lines omitted</span>
          <span class="sleeve-chip">${excluded.index_put_hedge || 0} XSP index put hedges omitted</span>
        </div>`}
      </header>

      <section class="sleeve-process-box">
        <h3>How this book is run</h3>
        ${process}
      </section>

      <div class="sleeve-stats">
        <div class="sleeve-stat">
          <div class="k">${isDrew ? 'Capital' : 'Book value'}</div>
          <div class="v mono">${money(isDrew ? header.equity_usd : header.nav_usd)}</div>
        </div>
        <div class="sleeve-stat">
          <div class="k">${isDrew ? 'Room to add' : 'Cash in this book'}</div>
          <div class="v mono">${money(isDrew ? header.buying_power_usd : header.cash_usd)}</div>
        </div>
        <div class="sleeve-stat">
          <div class="k">Names</div>
          <div class="v mono">${header.open_names ?? 0}</div>
          <div class="hint">${positions.length} shown${dust.length ? ` · ${dust.length} under ${money(DUST_USD)}` : ''}</div>
        </div>
        <div class="sleeve-stat">
          <div class="k">Independence</div>
          <div class="v mono">${num(independence.score, 2)}</div>
          <div class="hint">${esc(independenceHint)}</div>
        </div>
        <div class="sleeve-stat">
          <div class="k">${xirr == null ? 'Simple return vs cost' : 'Money-weighted return'}</div>
          <div class="v mono ${pnlClass(xirr == null ? bookReturn : xirr)}">${xirr == null ? (bookReturn == null ? '—' : pct(bookReturn)) : pct(xirr)}</div>
          <div class="hint">${esc(returnHint)}</div>
        </div>
        <div class="sleeve-stat">
          <div class="k">Theses written</div>
          <div class="v mono">${noted}/${allPositions.length || 0}</div>
          <div class="hint">${needNotes ? `${needNotes} still need a why-we-own-it note.` : 'Every name has a note.'}</div>
        </div>
      </div>
      ${warnConc}${warnHold}

      <section class="sleeve-section">
        <div class="sleeve-section-head">
          <h3>Holdings</h3>
          <p>
            ${esc(dustNote)}
            ${dust.length ? `<button type="button" class="linkish" data-sleeve-dust>${showDust ? 'Hide small names' : 'Show small names'}</button>` : ''}
          </p>
        </div>
        <div class="sleeve-table-wrap">
          <div class="sleeve-book">
            <div class="sleeve-book-head">
              <div>Name</div>
              <div class="sleeve-num">Weight</div>
              <div class="sleeve-num">Shares</div>
              <div class="sleeve-num">Last</div>
              <div class="sleeve-num">Value</div>
              <div class="sleeve-num">Gain / loss</div>
              <div class="sleeve-num">Return</div>
              <div class="sleeve-note-col">Thesis</div>
            </div>
            ${rows}${ideaRows}${empty}
          </div>
        </div>
      </section>

      <details class="sleeve-note-box" ${prefill ? 'open' : ''}>
        <summary>${prefill ? `Note for ${esc(prefill)}` : 'Write a note on a name'}</summary>
        <p class="sleeve-quality-copy">A note is the investment process on one name: why we own it, what would make it a permanent loss, intended years, conviction, and cluster. It does not send an order.</p>
        <form class="sleeve-note-form" data-sleeve-note-form>
          <input type="hidden" name="owner" value="${esc(owner)}" />
          <label>Date<input name="note_date" type="date" required value="${new Date().toISOString().slice(0, 10)}"></label>
          <label>Ticker<input name="ticker" required maxlength="14" value="${esc(prefill)}" placeholder="GTX"></label>
          <label>Side<select name="side"><option>BUY</option><option>SELL</option></select></label>
          <label>Shares<input name="shares" type="number" step="any"></label>
          <label>Entry price<input name="entry_price" type="number" step="any"></label>
          <label>Cost in dollars<input name="cost_usd" type="number" step="any"></label>
          <label>Conviction 1–5<input name="conviction" type="number" min="1" max="5" required value="3"></label>
          <label>Permanent-loss risk 1–5<input name="plc_score" type="number" min="1" max="5" value="3"></label>
          <label>Intended years held<input name="holding_period_years" type="number" min="0.25" step="0.25" required value="3"></label>
          <label>Cluster<select name="cluster">${CLUSTERS.map((c) => `<option value="${c}">${clusterLabel(c)}</option>`).join('')}</select></label>
          <label class="full">Why we own this<textarea name="body" required rows="3" placeholder="What the market is missing, and how we get paid over years."></textarea></label>
          <label class="full">What would make this a permanent loss of capital?<textarea name="plc_thesis" required rows="2"></textarea></label>
          <div class="full"><button type="submit">Save note</button> <span class="form-hint" data-sleeve-save-status>Sign in with GitHub in the top bar. Notes save to the dashboard database, not to Interactive Brokers.</span></div>
        </form>
      </details>

      ${global.SleeveRealized ? global.SleeveRealized.shell() : ''}
      <details class="sleeve-quality">
        <summary>Quality over time</summary>
        <p class="sleeve-quality-copy">Four levers, after notes exist: how independent the names are, money-weighted return, risk of permanent loss of capital (not a mark-to-market drawdown), and whether high conviction actually earned more.</p>
        <table class="sleeve-table">
          <thead><tr><th>Conviction</th><th class="sleeve-num">Count</th><th class="sleeve-num">Average return</th><th class="sleeve-num">Permanent-loss rate</th><th class="sleeve-num">Median years held</th></tr></thead>
          <tbody>${cal || '<tr><td colspan="5" class="sleeve-empty">No notes yet, so there is nothing to calibrate.</td></tr>'}</tbody>
        </table>
      </details>
    `;
  }

  function attach(container, owner, reload) {
    if (global.SleeveRealized) global.SleeveRealized.attach(container, owner);
    container.querySelectorAll('[data-sleeve-note]').forEach((btn) => {
      btn.addEventListener('click', (event) => {
        event.preventDefault();
        const ticker = btn.getAttribute('data-sleeve-note');
        const input = container.querySelector('[name="ticker"]');
        if (input) input.value = ticker;
        const box = container.querySelector('.sleeve-note-box');
        box?.setAttribute('open', 'open');
        box?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
        input?.focus();
      });
    });
    container.querySelectorAll('[data-sleeve-dust]').forEach((btn) => {
      btn.addEventListener('click', (event) => {
        event.preventDefault();
        const next = btn.textContent.indexOf('Show') !== -1;
        if (typeof reload === 'function') reload(null, { showDust: next });
      });
    });
    const form = container.querySelector('[data-sleeve-note-form]');
    if (!form) return;
    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      const status = container.querySelector('[data-sleeve-save-status]');
      const token = global.MarvinOAuth && MarvinOAuth.getToken();
      if (!token) {
        if (status) status.textContent = 'Sign in with GitHub in the top bar before saving.';
        return;
      }
      const data = Object.fromEntries(new FormData(form).entries());
      data.owner = owner;
      data.conviction = Number(data.conviction);
      data.plc_score = Number(data.plc_score);
      data.holding_period_years = Number(data.holding_period_years);
      ['shares', 'entry_price', 'cost_usd'].forEach((key) => {
        if (data[key] === '') delete data[key];
        else data[key] = Number(data[key]);
      });
      try {
        const res = await fetch('/api/v1/sleeves/notes', {
          method: 'POST',
          headers: {
            'content-type': 'application/json',
            authorization: `Bearer ${token}`,
          },
          body: JSON.stringify(data),
        });
        const payload = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(payload.error || res.statusText);
        if (status) status.textContent = `Saved as @${payload.author || 'you'}.`;
        if (typeof reload === 'function') reload(payload.book);
      } catch (err) {
        if (status) status.textContent = String(err.message || err);
      }
    });
  }

  async function load(owner) {
    const res = await fetch(`/api/v1/sleeves/book?owner=${encodeURIComponent(owner)}`, {
      cache: 'no-store',
      credentials: 'same-origin',
    });
    const payload = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(payload.error || `Could not load private sleeve book (${res.status})`);
    return payload;
  }

  function reasonSentence(reason, head) {
    return {
      hedged: 'The book is hedged, so there is no single scale.',
      low_coverage: 'Eligible stocks are under half of NAV.',
      short_window: head && head.sessions ? `The shared window is ${head.sessions} sessions, short of a full year.` : 'The shared window is short of a full year.',
      long_characteristic_time: 'The characteristic time is longer than three years.',
      zero_growth: 'Growth of the fully invested mix is about zero.',
      straddles: "The drift band straddles today's scale.",
      noah_concentration: 'Five sessions hold more than half of the squared daily moves.',
    }[reason] || reason;
  }
  function capFirst(text) { return text ? text[0].toUpperCase() + text.slice(1) : ''; }
  function points(value) {
    const n = Number(value);
    return Number.isFinite(n) ? (n * 100).toFixed(1) : '—';
  }
  function barCell(share, max, cls) {
    const n = Number(share);
    if (!Number.isFinite(n) || !(max > 0)) return '<span class="tag-bar"></span>';
    const width = Math.max(1, Math.min(100, (Math.abs(n) / max) * 100));
    return `<span class="tag-bar${n < 0 ? ' tag-bar-neg' : ''}${cls ? ` ${cls}` : ''}"><i style="width:${width.toFixed(1)}%"></i></span>`;
  }
  function omittedText(panel) {
    return (panel.omitted || []).slice(0, 14).map((row) => `${esc(row.ticker)} (${esc(String(row.reason).replace(/_/g, ' '))})`).join(', ');
  }

  // One number: the Itô drag. One clause under it: the name doing the work.
  // One comparison line. The reason the scale is withheld is the subtitle.
  // Everything else lives in the closed lineage disclosure.
  function renderTimeAverage(panel) {
    if (!panel) return '';
    const kicker = `<p class="tag-kicker">Time-average growth · Michael's sleeve · research</p>`;
    if (panel.error) {
      return `<section class="tag-growth">${kicker}<p class="tag-note">${esc(panel.error)}</p></section>`;
    }
    const head = panel.headline;
    const note = panel.annotation || {};
    const status = note.status === 'past_peak' ? 'past the peak' : (note.status === 'room' ? 'room' : 'unidentified');
    const why = (note.reasons || []).map((reason) => reasonSentence(reason, head)).join(' ');
    const subtitle = note.show_scale && note.l_opt != null
      ? `${capFirst(status)}. Peak scale ${Number(note.l_opt).toFixed(2)}×${note.upper_bound ? ', an upper bound' : ''}.`
      : `${capFirst(status)}. ${why}`;
    if (!head) {
      return `<section class="tag-growth">${kicker}<h3>Itô drag</h3><p class="tag-note">${esc(subtitle)} No shared window yet.</p></section>`;
    }
    const names = panel.names || [];
    const top = names.find((row) => row.drag_points != null);
    const lead = top ? `${esc(top.ticker)} is ${points(top.drag_points)} of those ${points(head.ito_drag)} points.` : '';
    const gap = head.empirical_gap;
    const drag = head.ito_drag;
    const disagree = Number.isFinite(gap) && Number.isFinite(drag) && Math.abs(gap - drag) > Math.max(0.005, Math.abs(drag) * 0.25);
    const compare = `Empirical growth ${pctPlain(head.empirical_growth)} · average of many paths ${pctPlain(head.empirical_ensemble)}.${disagree ? ` The gap between them, ${pctPlain(gap)}, is not the drag. Both are shown.` : ''}`;
    const line = panel.lineage || {};
    const maxShare = Math.max(...names.map((row) => Math.abs(Number(row.drag_share) || 0)), 0.01);
    const rows = names.map((row) => {
      const label = row.show_scale && row.l_opt != null
        ? `${row.status === 'past_peak' ? 'past the peak' : 'room'} · ${Number(row.l_opt).toFixed(2)}×${row.upper_bound ? ' upper bound' : ''}`
        : 'unidentified';
      return `<tr><td>${esc(row.ticker)}</td><td class="num">${pct(row.weight, 1).replace('+', '')}</td><td class="tag-bar-cell">${barCell(row.drag_share, maxShare)}</td><td class="num">${row.drag_points == null ? '—' : points(row.drag_points)}</td>${note.show_scale ? `<td>${esc(label)}</td>` : ''}</tr>`;
    }).join('');
    return `<section class="tag-growth">
      ${kicker}
      <div class="tag-headline">
        <div class="tag-big"><strong>${pctPlain(head.ito_drag)}</strong><span>Itô drag</span></div>
        <div><p class="tag-lead">${lead}</p><p class="tag-compare">${compare}</p></div>
      </div>
      <p class="tag-note">${esc(subtitle)}</p>
      <div class="tag-table-wrap"><table><thead><tr><th>Name</th><th class="num">Weight</th><th>Share of the drag</th><th class="num">Points</th>${note.show_scale ? '<th>Status</th>' : ''}</tr></thead><tbody>${rows}</tbody></table></div>
      <details>
        <summary>Lineage</summary>
        <p class="tag-note">${esc(line.paper || '')}. Equations ${esc((line.equations || []).join(', '))}. A daily-rebalanced hypothetical of today's stock weights, not the account value above it. ${esc(line.riskless_series || 'DGS3MO')} as of ${esc(line.riskless_as_of || '—')}. Window ${esc(line.window_start || '—')} to ${esc(line.window_end || '—')} (${line.sessions || 0} sessions). Net stock weight ${pctPlain(head.l_now, 1)}, gross ${pctPlain(head.gross, 1)}, eligible coverage ${pctPlain(head.coverage, 1)}. ${esc(line.cash_earns || '')}${omittedText(panel) ? ` Left out: ${omittedText(panel)}.` : ''}</p>
      </details>
    </section>`;
  }

  function pctPlain(value, digits) {
    const n = Number(value);
    if (!Number.isFinite(n)) return '—';
    return `${(n * 100).toFixed(digits == null ? 1 : digits)}%`;
  }

  // Fat tails on the same mix. The headline is the year in twenty when the
  // book's own days are replayed; the Gaussian and a fitted Student t sit
  // beside it so the reader sees what the bell curve would have said.
  function renderTailRisk(panel) {
    if (!panel) return '';
    const kicker = `<p class="tag-kicker">Tail risk · same mix · research</p>`;
    if (panel.error) {
      return `<section class="tag-growth tag-tail">${kicker}<p class="tag-note">${esc(panel.error)}</p></section>`;
    }
    const book = panel.book;
    const sim = panel.simulation;
    const win = panel.window || {};
    if (!book || !sim) {
      const reason = panel.reason === 'short_window'
        ? `The shared window is ${win.sessions || 0} sessions. Sixty is the floor.`
        : 'No eligible stock has a full year of history in the parameter file.';
      return `<section class="tag-growth tag-tail">${kicker}<h3>Fat tails</h3><p class="tag-note">${esc(reason)}${omittedText(panel) ? ` Left out: ${omittedText(panel)}.` : ''}</p></section>`;
    }
    const boot = sim.models.bootstrap;
    const gauss = sim.models.gaussian;
    const stud = sim.models.student;
    const hill = book.hill_left;
    const conc = panel.concentration || {};
    const names = panel.names || [];
    const maxHit = Math.max(...names.map((row) => Math.abs(Number(row.book_hit_worst_day) || 0)), 0.001);
    const rows = names.map((row) => `<tr>
      <td>${esc(row.ticker)}</td>
      <td class="num">${pct(row.weight, 1).replace('+', '')}</td>
      <td class="num">${pctPlain(row.worst_day && row.worst_day.r)}</td>
      <td class="tag-bar-cell">${barCell(row.book_hit_worst_day, maxHit, 'tag-bar-tail')}</td>
      <td class="num">${pctPlain(row.book_hit_worst_day)}</td>
      <td class="num">${row.hill_left ? `${Number(row.hill_left.alpha).toFixed(1)}` : '—'}</td>
      <td class="num">${row.excess_kurtosis == null ? '—' : Number(row.excess_kurtosis).toFixed(1)}</td>
    </tr>`).join('');
    const lead = `Replaying the book's own days in blocks, one year in twenty ends ${pctPlain(boot.terminal.p05)} or worse. A Gaussian with the same volatility says ${pctPlain(gauss.terminal.p05)}; a Student t with tail ${Number(sim.student_nu).toFixed(1)} says ${pctPlain(stud.terminal.p05)}.`;
    const dd = (model, level) => pctPlain(model.drawdown_probability && model.drawdown_probability[String(level)], 0);
    const line = panel.lineage || {};
    return `<section class="tag-growth tag-tail">
      ${kicker}
      <div class="tag-headline">
        <div class="tag-big"><strong>${pctPlain(boot.terminal.p05)}</strong><span>Worst year in twenty · replayed days</span></div>
        <div><p class="tag-lead">${lead}</p>
        <p class="tag-compare">Median year ${pctPlain(boot.terminal.p50)} at the bill. Mean of the worst 5% of years ${pctPlain(boot.terminal.expected_shortfall_05)}.</p></div>
      </div>
      <div class="tag-grid tag-facts">
        <div><span>Tail exponent</span><strong>${hill ? `${Number(hill.alpha).toFixed(1)} ± ${Number(hill.se).toFixed(1)}` : '—'}</strong><small>${hill ? `${hill.k} loss days. ${esc(hill.reading || '')}` : 'Too few loss days.'}</small></div>
        <div><span>Noah share</span><strong>${pctPlain(book.noah_share, 0)}</strong><small>${book.noah_days} days hold this much of the squared moves. The largest single day holds ${pctPlain(book.max_to_sum, 0)}.</small></div>
        <div><span>Excess kurtosis</span><strong>${book.excess_kurtosis == null ? '—' : Number(book.excess_kurtosis).toFixed(1)}</strong><small>Daily log returns. A Gaussian sits at 0.</small></div>
        <div><span>30% drawdown within a year</span><strong>${dd(boot, 0.3)}</strong><small>Replayed days. Gaussian ${dd(gauss, 0.3)}, Student t ${dd(stud, 0.3)}.</small></div>
      </div>
      <p class="tag-note">${conc.ticker ? `${esc(conc.ticker)} is ${pctPlain(conc.weight, 1)} of the book. Halved, it takes ${pctPlain(conc.book_hit_if_halved, 1)} of NAV. Its worst day in the window, ${pctPlain(conc.worst_day && conc.worst_day.r)} on ${esc((conc.worst_day && conc.worst_day.date) || '—')}, is ${pctPlain(conc.book_hit_worst_day)} of the book. ` : ''}Worst day of the mix ${pctPlain(book.worst_day && book.worst_day.r)} on ${esc((book.worst_day && book.worst_day.date) || '—')}; deepest drawdown ${pctPlain(book.max_drawdown)}; realized volatility ${pctPlain(book.annual_sigma)} over ${win.sessions || 0} sessions.</p>
      <div class="tag-table-wrap"><table><thead><tr><th>Name</th><th class="num">Weight</th><th class="num">Worst day</th><th>Hit to the book</th><th class="num">Hit</th><th class="num">Tail α</th><th class="num">Kurtosis</th></tr></thead><tbody>${rows}</tbody></table></div>
      <details>
        <summary>Lineage</summary>
        <p class="tag-note">${(line.sources || []).map((source) => esc(source)).join(' ')} ${esc(line.drift || '')} ${esc(line.hedged_note || '')} ${sim.paths} paths of ${sim.horizon} sessions, stationary block bootstrap with mean block ${sim.block_mean_length}, seed ${sim.seed}. Student t degrees of freedom ${Number(sim.student_nu).toFixed(2)} from ${esc(String(sim.student_nu_source).replace(/_/g, ' '))}. Window ${esc(win.start || '—')} to ${esc(win.end || '—')} (${win.sessions || 0} sessions), eligible coverage ${pctPlain(win.coverage, 1)}.${omittedText(panel) ? ` Left out: ${omittedText(panel)}.` : ''}</p>
      </details>
    </section>`;
  }

  global.SleeveViz = { render, attach, load, renderTimeAverage, renderTailRisk };
})(window);
