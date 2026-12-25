/* Draws the Quality compounders list and the owner-model section on each company's Valuation tab.
   compounder-desk.js holds the arithmetic, the states and the call rule. Nothing is decided here. */
(function (global) {
  'use strict';
  const Desk = global.CompounderDesk, D = global.ResearchData, F = global.DashboardFormat;
  const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const number = v => typeof v === 'number' && Number.isFinite(v);
  const NONE = '—';
  const fixed = (v, digits) => { const text = Math.abs(v).toFixed(digits); return Number(text) === 0 ? [0, text] : [Math.sign(v), text]; };
  const pct = (v, digits = 1) => { if (!number(v)) return NONE; const [sign, text] = fixed(v, digits); return `${sign < 0 ? '−' : ''}${text}%`; };
  const change = (v, digits = 1) => { if (!number(v)) return NONE; const [sign, text] = fixed(v, digits); return `${sign < 0 ? '−' : sign > 0 ? '+' : ''}${text}%`; };
  const times = v => number(v) ? `${v.toFixed(1)}×` : NONE;
  const count = (n, one, many = one + 's') => `${n} ${n === 1 ? one : many}`;
  const upper = s => s ? s.charAt(0).toUpperCase() + s.slice(1) : '';
  const stop = s => s && !/[.!?]$/.test(s) ? s + '.' : s || '';
  const nice = Desk.nice;
  const small = (text, cls = '') => text ? `<small${cls ? ` class="${cls}"` : ''}>${esc(text)}</small>` : '';
  const today = () => new Intl.DateTimeFormat('en-CA', { timeZone: 'America/New_York' }).format(new Date());
  const policy = () => Desk.desk?.policy || null;
  const startAt = () => policy()?.hurdles.start_pct ?? 12;
  const bySure = () => policy()?.confidence || null;
  const FAIR = Desk.engine.fair_pct;

  // ---------------------------------------------------------------- data
  // The measures and the call scan are public files. Models, estimates and positions are not.
  let measures = null, scan = null, pending = null, next = 0;
  const open = path => fetch(path, { credentials: 'same-origin', cache: 'no-cache' }).then(r => r.ok ? r.json() : null).catch(() => null);
  function load(force = false) {
    if (pending) return pending;
    const old = force || Date.now() >= next;
    pending = Promise.all([
      old ? open('data/compounder_measures.json') : measures, old ? open('data/darwin_cc.json') : scan, Desk.load(force),
    ]).then(([m, s]) => {
      if (!old) return;
      measures = m?.companies ? m : measures; scan = s?.names ? s : scan;
      next = Date.now() + (m?.companies && s?.names ? 1800000 : 60000);     // a file that failed is asked for again soon
      global.dispatchEvent?.(new Event('compounder-desk'));
    }).finally(() => { pending = null; });
    return pending;
  }

  /** Why a company has no measures, when the reason is one a reader can use. */
  const unread = ticker => { const why = measures?.errors?.[ticker]; return why && !/^\w*(Error|Exception)\b/.test(why) ? why : ''; };
  const member = ticker => global.Compounders?.rosters?.()[0]?.companies.find(c => c.ticker === ticker || c.aliases?.includes(ticker)) || null;
  /** The day it is expected to report next. Only companies in the call scan have one on file. */
  function nextReport(ticker, now) {
    const found = scan?.names?.find(n => n.symbol === ticker);
    return found?.next_earnings >= now ? { day: found.next_earnings, estimate: !!found.earnings_estimate } : null;
  }

  /** Everything the page says about one company, from the records loaded so far. */
  function row(t, now = today()) {
    const ticker = t.ticker, v = D.describe(t), m = measures?.companies?.[ticker] || null, event = measures?.events?.[ticker];
    const listed = member(ticker), model = Desk.desk?.models?.[ticker] || null;
    if (!listed && !model) return null;
    const study = !model && global.Compounders?.ownerModel?.(t) || null;
    // Only work someone has reviewed may set a state. An automatic first pass never says buy.
    const reviewed = v.ready && v.d.economic_review_status === 'passed';
    const other = study ? { return_pct: study.irr_pct.base, buy_price: study.entry_12pct, as_of: study.as_of, label: 'Owner study' }
      : reviewed ? { return_pct: v.irr, buy_price: v.entry, as_of: v.d.dates?.model_as_of, period: v.d.dates?.financial_period, label: `${v.label} forecast` } : null;
    const currency = v.d.quote_currency || t.units?.currency || model?.price_currency || null;
    // The shared record hides its price when the ticker has passed to a new company. Our model names the company it
    // values, so the plain close may be used with it. Not for London, where closes come in pence.
    const tape = model && !number(v.close) && currency === model.price_currency && currency !== 'GBP' && number(t.technicals?.latest?.close) ? t.technicals : null;
    const price = study ? study.price_used : tape ? tape.latest.close : v.close;
    const priced = study ? study.price_as_of : tape ? tape.as_of : v.d.dates?.price_as_of;
    const position = Desk.holding(ticker, { aliases: [...(listed?.aliases || []), ...(t.legacy_tickers || [])], symbols: t.owned?.broker_symbols || [], currency });
    const owned = t.owned?.role === 'long' || position?.shares > 0 || position?.other.length > 0;
    const seen = position && (position.shares !== 0 || position.other.length > 0);
    const newest = [m?.newest_report, t.shared_forecast?.market_sync?.latest_report].filter(r => r?.period).sort((a, b) => b.period.localeCompare(a.period))[0];
    const last = D.indexedPrimary?.(t)?.as_of || D.bestCompleted?.(t)?.as_of || null;
    const decision = Desk.decide({
      model, other, price, price_as_of: priced, today: now, newest, reports: { loaded: !!measures, read: m && (m.kept_from || m.read_on) },
      split: event?.split, spin_off: event?.spin_off, filed_shares: m?.shares?.count_m, found: m, policy: policy(), treasury: Desk.treasury(), review: Desk.desk?.reviews?.[ticker],
      misfit: model && currency && currency !== model.price_currency ? `The price is in ${currency} and the model in ${model.price_currency}` : null,
      // Nothing held is a size of zero. Held out of the feed's sight, or not matched, is a size we do not know.
      owned, weight: !position || owned && !seen ? null : position.weight, last_model: last, first_pass: v.ready && !reviewed ? v.d.dates?.model_as_of : null,
    });
    const signal = scan && global.DarwinCCViz?.signal ? global.DarwinCCViz.signal(scan, ticker) : null;
    const call = Desk.callPlan({ state: decision.state, call_share: decision.call_share, signal, holding: position, owned, price, currency, today: now, stale: Desk.positions?.stale });
    const distance = number(decision.buy_price) && price > 0 ? 100 * (price / decision.buy_price - 1) : null;
    return { ticker, model: decision.used || model, measures: m, business: measures?.business?.[ticker] || [], estimates: Desk.desk?.estimates?.rows?.[ticker] || null, claims: Desk.desk?.claims?.[ticker] || [],
      decision, position, owned, call, price, priced, currency, distance, listed, reports: nextReport(ticker, now),
      money: (n, digits = 2) => F.quote(n, { currency }, { minimumFractionDigits: digits, maximumFractionDigits: digits }) };
  }

  /** The owner model in the shape other lists already use for a stored valuation. */
  function ownerRow(t) {
    if (!Desk.desk?.models?.[t.ticker]) return null;
    const r = row(t), d = r.decision;
    if (d.source !== 'model' || !d.result) return null;
    const [low, base, high] = ['bear', 'base', 'bull'].map(k => d.result.return_pct[k]);
    return { tier: 'owner_model', label: d.draft ? 'Owner model · draft' : 'Owner model', return_publishable: false, as_of: d.model_as_of, price_as_of: r.priced,
      price_used: r.price, currency: r.currency, method: 'Ten-year cash return', horizon_years: 10, pv: { low: null, base: d.result.value, high: null },
      irr_pct: { low, base, high }, entry_12pct: d.buy_price, state: d.label };
  }

  // ---------------------------------------------------------------- list
  const chip = d => `<span class="cd-state cd-${d.state}">${esc(d.label)}</span>`;
  const basis = d => d.source === 'model' ? `${d.draft ? 'Draft model' : 'Model'}, ${d.carried ? 'brought forward' : 'results'} to ${nice(d.model_as_of)}`
    : d.source === 'other' && d.model_as_of ? `${d.source_label}, ${nice(d.model_as_of)}` : '';
  function warning(m) {
    const list = m?.warnings || [];
    return list.length ? `<small class="cd-warn" title="${esc(list.map(w => `${w.text} (${nice(w.date)})`).join('\n'))}">Warning: ${esc(list[0].text.charAt(0).toLowerCase() + list[0].text.slice(1))}${list.length > 1 ? `, and ${list.length - 1} more` : ''}</small>` : '';
  }
  const stateCell = r => `<span class="cd-line">${chip(r.decision)}<span><span class="cd-reason">${esc(r.decision.reason)}</span>${small(basis(r.decision))}${warning(r.measures)}</span></span>`;
  function buyGap(r) {
    const buy = r.decision.buy_price, gap = Math.abs(100 * (buy / r.price - 1));
    return gap < .05 ? 'the price now' : `${gap.toFixed(gap < 10 ? 1 : 0)}% ${r.distance > 0 ? 'lower' : 'higher'}`;
  }
  function priceCell(r, usual) {
    if (!number(r.price)) return NONE;
    const buy = r.decision.buy_price;
    return `${esc(r.money(r.price))}${number(buy) ? small(`Buy below ${r.money(buy)}`) + small(buyGap(r)) : ''}${r.priced && r.priced !== usual ? small(`Price from ${nice(r.priced)}`) : ''}`;
  }
  const rangeText = t => `${pct(t.low)} to ${pct(t.high)}`;
  /** The likely return on a scale from nothing to 20% a year. The part above a fair return is the filled one. */
  function rangeBar(t) {
    const at = v => Math.max(0, Math.min(100, 100 * v / 20)), low = at(t.low), high = at(t.high), split = Math.max(low, Math.min(high, at(FAIR)));
    const part = (from, to, cls = '') => to > from ? `<i${cls} style="left:${from.toFixed(1)}%;width:${(to - from).toFixed(1)}%"></i>` : '';
    return `<span class="cd-likely" role="img" aria-label="Likely ${esc(rangeText(t))} a year, against ${FAIR}% at a fair price">${part(low, split)}${part(split, high, ' class="cd-above"')}</span>`;
  }
  function returnCell(r) {
    const d = r.decision, range = d.result?.return_pct;
    if (!number(d.return_pct)) return NONE;
    if (d.trust) return `${rangeBar(d.trust)}<span class="cd-span">${esc(rangeText(d.trust))}</span>${small(`Base case ${pct(d.return_pct)}`)}`;
    return `${esc(pct(d.return_pct))}${small(range ? `${pct(range.bear)} to ${pct(range.bull)}` : '')}`;
  }
  const sizeText = p => number(p.weight) ? `${pct(Math.abs(p.weight) * 100)} of the book` : 'size unknown';
  function holdingText(r) {
    const p = r.position;
    if (p?.shares < 0) return `Sold short, ${sizeText(p)}`;
    if (p?.shares > 0) return upper(sizeText(p));
    return p?.other.length ? `${p.other.join(', ')}, ${sizeText(p)}` : r.owned ? 'Owned' : 'Not in the broker feed';
  }
  function openCalls(r) {
    return r.call.open.map(o => `Sold ${o.sold} × ${o.other ? `${o.other} ` : ''}${nice(o.expiry)} ${F.quote(o.strike, { currency: o.currency || r.currency }, { minimumFractionDigits: 2, maximumFractionDigits: 2 })} call${
      o.buy_back ? ': in the money, buy it back' : o.in_the_money ? ', in the money' : o.adjusted ? ', adjusted after a split or a deal: check what it delivers' : ''}`);
  }
  const hasPosition = r => r.owned || r.position?.shares < 0 || r.call.open.length > 0;
  function callCell(r) {
    if (!hasPosition(r)) return NONE;
    const act = r.call.action !== 'none';
    return `${esc(holdingText(r))}${openCalls(r).map(text => small(text, /buy it back/.test(text) ? 'cd-warn' : '')).join('')}<small class="${act ? 'cd-act' : ''}">${esc(r.call.text)}</small>`;
  }
  // Above 100% the figure says only that growth needs almost no capital. More digits would mislead.
  const capital = v => number(v) && v > 100 ? 'Over 100%' : pct(v);
  function newCapitalCell(m) {
    const c = m?.return_on_new_capital;
    if (!c) return NONE;
    if (!number(c.pct)) return `${NONE}${small(c.note)}`;
    const apart = number(c.without_acquisitions_pct) && c.pct <= 100 && Math.abs(c.without_acquisitions_pct - c.pct) >= 1;
    return `${esc(capital(c.pct))}${small(apart ? `${capital(c.without_acquisitions_pct)} without deals` : c.pct > 100 ? 'needs little capital' : '')}`;
  }
  const pricedIn = r => r.decision.result?.growth_in_price_pct ?? r.measures?.growth_in_price_pct;
  function pricedInCell(r) {
    const v = pricedIn(r), ours = r.decision.result?.parts?.growth;
    return number(v) ? `${esc(pct(v))}${small(number(ours) ? `we assume ${pct(ours)}` : 'from reported cash')}` : NONE;
  }
  function estimateCell(r) {
    const e = r.estimates;
    if (!e) return NONE;
    const votes = e.raised_30d || e.cut_30d ? `${e.raised_30d || 0} raised, ${e.cut_30d || 0} cut` : 'none changed';
    return `${esc(change(e.change_90d_pct))}${small(number(e.analysts) && e.analysts < 3 ? count(e.analysts, 'analyst') : votes)}`;
  }
  function trendCell(m) {
    const g = m?.growth;
    return g ? `${esc(upper(g.word))}${small(`${pct(g.latest_pct)}, was ${pct(g.year_ago_pct)}`)}` : NONE;
  }

  /** Column definitions for the list. `owner` marks figures that never leave the page in an export. */
  function columns(rows = []) {
    const days = rows.map(r => r.desk?.priced).filter(Boolean).sort(), usual = days[Math.floor(days.length / 2)] || null;
    const col = (id, label, value, html, help, more = {}) => ({ id, label, help, section: 'valuation', value: r => r.desk ? value(r.desk) : null,
      html: r => r.desk ? html(r.desk) : NONE, ...more });
    const need = startAt(), c = bySure();
    const states = c ? `How sure we are that the stock is cheap: that it returns more than the ${FAIR}% a year a fair price gives. Buy from ${c.start_sure}%, nearly a buy from ${c.near_sure}%, full size at ${c.full_sure}%.`
      : `Buy: the base case returns at least ${need}% a year. Hold and Wait: it returns less, for a stock you own or don't.`;
    return [
      col('cd-state', 'State', r => Desk.ORDER[r.decision.state] * 10000 + Math.max(-9000, Math.min(number(r.distance) ? r.distance : 5000, 5000)), stateCell,
        `${states} Needs update: no model, or one the latest results do not fit.`, { owner: true, first: 1 }),
      col('cd-price', 'Price', r => r.distance, r => priceCell(r, usual), `Last close, and the highest price at which ${c ? `we are ${c.start_sure}% sure` : `the base case returns ${need}% a year`}. Sorted by how close the two are.`, { owner: true, first: 1 }),
      c ? col('cd-return', 'Likely return a year', r => r.decision.return_pct, returnCell, `The average return to expect from the last close: the true figure lies in this range eight times in ten. What one stock returns varies more. It counts ${Math.round(100 * c.counted)}% of the gap between the base case and ${FAIR}%, because only part of such a gap was real in a replay. The filled part is above ${FAIR}%.`, { owner: true })
        : col('cd-return', 'Return a year', r => r.decision.return_pct, returnCell, 'Base case over ten years at the last close, dividends included. Underneath: bear case to bull case. A description, not a signal: it is only as good as the growth assumed.', { owner: true }),
      col('cd-call', 'Position and call', r => hasPosition(r) ? r.position?.weight ?? 0 : null, callCell,
        'What you hold, calls already sold, and whether a call is worth selling now. The usual answer is no.', { owner: true }),
      col('cd-new-capital', 'Return on new capital', r => r.measures?.return_on_new_capital?.pct, r => newCapitalCell(r.measures),
        'After-tax operating profit added in three years, divided by the capital added to get it.', { section: 'financials' }),
      col('cd-priced-in', 'Growth priced in', pricedIn, pricedInCell, 'Cash growth a year that the price needs in order to earn 9% a year.', { owner: true }),
      col('cd-estimates', 'Estimates, 90 days', r => r.estimates?.change_90d_pct, estimateCell, 'Change in analysts’ forecast of next fiscal year’s earnings a share. Underneath: changes in the last 30 days.', { owner: true }),
      col('cd-trend', 'Trend', r => r.measures?.growth?.change_points, r => trendCell(r.measures), 'Revenue growth in the latest results, and what it was a year earlier.', { section: 'financials' }),
      col('cd-shares', 'Shares, 1 year', r => r.measures?.shares?.one_year_pct, r => esc(change(r.measures?.shares?.one_year_pct)), 'Change in the diluted share count. A minus means fewer shares.', { section: 'financials' }),
    ];
  }
  const IDS = ['cd-state', 'cd-price', 'cd-return', 'cd-call', 'cd-new-capital', 'cd-priced-in', 'cd-estimates', 'cd-trend', 'cd-shares'];

  /** One line above the list: what there is to do, and how fresh the records are. */
  function summary(rows) {
    const list = rows.map(r => r.desk).filter(Boolean), is = state => list.filter(r => r.decision.state === state).length;
    const near = bySure() ? 0 : list.filter(r => ['hold', 'wait'].includes(r.decision.state) && number(r.distance) && r.distance <= 10).length;
    const sell = list.filter(r => r.call.action === 'sell' || r.call.action === 'signal').length, back = list.filter(r => r.call.open.some(o => o.buy_back)).length;
    // One with a model has a fault to clear up now, so it is named. One that never had a model does not.
    const look = list.filter(r => r.model && r.decision.state === 'update').map(r => r.ticker), without = is('update') - look.length;
    const todo = [`${is('buy')} to buy`, is('near') ? `${is('near')} nearly a buy` : '', near ? `${near} within 10% of a buy` : '', is('sell_review') ? `${is('sell_review')} to review for sale` : '',
      list.some(r => r.owned) ? `${count(sell, 'call')} worth selling` : '', back ? `${count(back, 'call')} to buy back` : '',
      look.length ? `${look.length} need${look.length === 1 ? 's' : ''} an update (${look.slice(0, 4).join(', ')}${look.length > 4 ? ` and ${look.length - 4} more` : ''})` : '', without ? `${without} without a current model` : ''].filter(Boolean);
    const missing = { denied: 'Owner models are private. Sign in as an owner to see them.', none: 'Owner models have not been published yet.', offline: 'Owner models could not be loaded.' }[Desk.reason] || '';
    const next = list.filter(r => r.model && r.reports).sort((a, b) => a.reports.day.localeCompare(b.reports.day)).slice(0, 3).map(r => `${r.ticker} ${brief(r.reports.day)}`);
    const key = bySure() && !missing ? `<span class="cd-dates"><span class="cd-likely cd-key" aria-hidden="true"><i class="cd-above" style="left:0;width:100%"></i></span>Likely return above ${FAIR}% a year, what a fair price gives</span>` : '';
    return `<strong>${count(list.length, 'compounder')}</strong> · ${esc(todo.join(' · '))}<span class="cd-dates">${missing ? esc(missing) : freshness(list).join(' · ')}${
      missing || !next.length ? '' : esc(` · Next to report: ${next.join(', ')}`)}</span>${key}`;
  }
  // How many days old each feed may be before its date is marked. Weekends and a holiday fit inside.
  const FEEDS = { prices: 5, results: 5, estimates: 11, rates: 6, calls: 5 };
  const brief = day => nice(day).replace(/, \d+$/, '');
  /** The date of every feed the list rests on, with the late ones marked. The year is given when it is not this one. */
  function freshness(list, now = today()) {
    const days = list.map(r => r.priced).filter(Boolean).sort(), usual = days[Math.floor(days.length / 2)], held = Desk.positions?.held && Desk.positions.as_of;
    const line = (name, day, limit) => {
      if (!day) return '';
      const late = !((Date.parse(now) - Date.parse(day)) / 86400000 <= limit), text = `${name} ${(day.slice(0, 4) === now.slice(0, 4) ? brief : nice)(day)}${late ? ', late' : ''}`;
      return late ? `<span class="cd-warn">${esc(text)}</span>` : esc(text);
    };
    const rates = (Desk.desk?.rates?.rows || []).map(r => r.as_of).filter(Boolean).sort().pop();
    return [line('Prices', usual, FEEDS.prices), line('Results read', measures?.as_of, FEEDS.results), line('Estimates', Desk.desk?.estimates?.as_of, FEEDS.estimates), line('Rates', rates, FEEDS.rates),
      line('Calls', scan?.trading_date, FEEDS.calls), held ? line('Positions', String(Desk.positions.as_of).slice(0, 10), Desk.positions.stale ? -1 : Infinity) : Desk.desk ? 'Positions unavailable' : ''].filter(Boolean);
  }

  // ---------------------------------------------------------------- company page
  const table = (head, body, cls = '', sorts = false) => `<div class="rl-scroll"><table class="cd-table ${cls}"${sorts ? '' : ' data-manual-order'}><thead><tr>${head.map(h => `<th scope="col">${esc(h)}</th>`).join('')}</tr></thead><tbody>${body}</tbody></table></div>`;
  const line = (label, cells, cls = '') => `<tr${cls ? ` class="${cls}"` : ''}><th scope="row">${label}</th>${cells.map(c => `<td>${c}</td>`).join('')}</tr>`;
  const link = (h, url, label) => /^https?:\/\//i.test(url || '') ? h.linkHtml(url, esc(label)) : esc(label);
  const spread = list => list[0] === list[5] ? pct(list[0], list[0] % 1 ? 1 : 0) : null;

  /** The price and the model are in the same money and count the same shares, so one may be divided by the other. */
  const fitting = r => !!r.model && r.price > 0 && !r.decision.wrong;
  function cases(r) {
    const { model } = r, result = r.decision.result || (fitting(r) && policy() ? Desk.engine.summary(model, r.price, policy()) : null), order = ['bear', 'base', 'bull'];
    const yearly = (c, key) => c[key] == null ? null : Desk.engine.yearly(c[key]);
    const each = f => order.map(name => esc(f(model.cases[name], name)));
    const shown = (key, from) => each(c => { const y = yearly(c, key); return y ? pct(y[from], y[from] % 1 ? 1 : 0) : NONE; });
    const split = key => order.some(name => { const y = yearly(model.cases[name], key); return y && spread(y) === null; });
    const rows = (key, label) => split(key) ? line(`${label}, years 1 to 5`, shown(key, 0)) + line(`${label}, years 6 to 10`, shown(key, 5)) : line(label, shown(key, 0));
    const body = rows('growth', 'Cash growth a year') + rows('payout', 'Cash paid as dividends') + rows('buyback', 'Cash spent on buybacks')
      + (order.some(n => model.cases[n].reinvest != null) ? rows('reinvest', 'Cash spent on deals or growth') : '')
      + line('Sold after ten years at', each(c => `${c.exit_multiple}× cash`))
      + (result ? line('Return a year', order.map(name => `<strong>${esc(pct(result.return_pct[name]))}</strong>`), 'cd-total') : '');
    const why = order.map(name => `<li><strong>${upper(name)}.</strong> ${esc(model.cases[name].why || '')}</li>`).join('');
    return { result, html: table(['Assumption', 'Bear', 'Base', 'Bull'], body, 'cd-cases') + `<ul class="cd-why">${why}</ul>` };
  }
  function reading(r, result) {
    const p = result.parts, m = r.model, c = bySure(), trust = Desk.engine.confidence(result.return_pct.base, policy());
    const goal = Desk.engine.targets(policy()), start = +goal.start.toFixed(1), full = +goal.full.toFixed(1);
    const share = p && `Growth gives ${change(p.growth)} a year, a falling share count ${change(p.fewer_shares)}, a change in the multiple ${change(p.price_to_cash)}, and dividends and leftover cash ${change(p.dividends_and_other)}.`;
    // These say what to do, so a model that needs an update leaves them out. The rest helps to redo it.
    const acts = r.decision.state === 'update' ? '' : `${trust ? `<div><dt>How sure we are that it is cheap</dt><dd>${Math.floor(trust.sure + 1e-9)}%</dd></div>
      <div><dt>Likely return a year, 80% range</dt><dd>${esc(rangeText(trust))}${rangeBar(trust)}</dd></div>` : ''}
      <div><dt>Buy below, ${c ? `where we are ${c.start_sure}% sure` : `for ${start}% a year`}</dt><dd>${esc(r.money(result.buy_price))}</dd></div>
      <div><dt>Full size below, ${c ? `at ${c.full_sure}% sure` : `for ${full}% a year`}</dt><dd>${esc(r.money(result.full_price))}</dd></div>`;
    return `<dl class="cd-facts">
      ${acts}
      <div><dt>Base return if it sells at the bear multiple</dt><dd>${esc(pct(result.low_exit_pct))}</dd></div>
      <div><dt>Growth the price needs for 9% a year</dt><dd>${esc(pct(result.growth_in_price_pct))}</dd></div>
      <div><dt>Growth it needs for ${start}% a year</dt><dd>${esc(pct(result.growth_for_buy_pct))}</dd></div>
      <div><dt>Price to the model’s cash now</dt><dd>${esc(times(result.price_to_cash))}</dd></div>
    </dl>${share ? `<p><strong>Where the base return comes from.</strong> ${esc(share)}</p>` : ''}
    <p><strong>Exit multiple.</strong> ${esc(m.exit?.how || '')}${number(m.exit?.fair_multiple) ? esc(`: ${m.exit.fair_multiple} times cash.`) : ''}${m.exit?.reason ? ` ${esc(stop(m.exit.reason))}` : ''}${m.exit?.median_note ? ` ${esc(stop(m.exit.median_note))}` : ''}</p>`;
  }
  const STANCE = { bought: 'Bought', added: 'Added', trimmed: 'Trimmed', sold: 'Sold', owns: 'Owns', watches: 'Watches', avoids: 'Avoids', mentions: 'Comments' };
  const TRADES = ['bought', 'added', 'trimmed', 'sold'], SHOWN = 6;
  /** Assumptions with a figure come first, then trades, then everyone who only owns or mentions it. */
  function outside(r) {
    const rank = c => number(c.value) ? 0 : TRADES.includes(c.stance) || c.stance === 'avoids' ? 1 : 2;
    const list = [...(r.claims || [])].sort((a, b) => rank(a) - rank(b) || b.date.localeCompare(a.date));
    if (!list.length) return '';
    const rows = part => table(['Investor', 'Stance', 'What they assume or did'], part.map(c =>
      line(esc(c.who), [`${esc(STANCE[c.stance] || c.stance)}${small(nice(c.date))}`, `${esc(c.what)}${small(c.doc)}`])).join(''), 'cd-text cd-stack', true);
    const did = TRADES.map(s => [s, new Set(list.filter(c => c.stance === s).map(c => c.who)).size]).filter(([, n]) => n).map(([s, n]) => `${n} ${s}`);
    const first = list.reduce((a, c) => c.date < a ? c.date : a, list[0].date), five = fitting(r)
      ? Desk.engine.project(r.model, r.model.cases.base, r.price / (r.model.fx || 1)).rows[4].cash / r.model.cash_ps : null;
    return `<h4>What other investors say</h4><p>${esc(`Letters and call notes since ${nice(first)}${did.length ? `: ${did.join(', ')}` : ''}.`)}${five > 0
      ? esc(` For comparison, our base case has cash a share growing ${pct((five ** .2 - 1) * 100)} a year for five years.`) : ''}</p>${rows(list.slice(0, SHOWN))}${
      list.length > SHOWN ? `<details><summary>${list.length - SHOWN} more</summary>${rows(list.slice(SHOWN))}</details>` : ''}`;
  }
  const millions = (v, currency) => number(v) ? `${v < 0 ? '−' : ''}${F.currency(Math.abs(v) * 1e6, currency, { notation: 'compact', maximumFractionDigits: 1 })}` : NONE;
  function measureTable(r, h) {
    const m = r.measures;
    if (!m) return `<p class="rw-meta">${esc(unread(r.ticker) || 'No reported measures on file for this company.')}</p>`;
    const own = v => millions(v, m.currency), g = m.growth, c = m.return_on_new_capital, cash = m.cash || {}, x = m.multiple, e = r.estimates, used = m.uses || {};
    const rows = [], add = (label, value, note) => { if (value !== NONE) rows.push(line(esc(label), [esc(value), esc(note || '')])); };
    add('Revenue growth', g ? pct(g.latest_pct) : NONE, g ? `${upper(g.word)}: it was ${pct(g.year_ago_pct)} a year earlier. ${upper(g.basis)}.` : '');
    add('Return on new capital', c && number(c.pct) ? capital(c.pct) : c?.note ? 'Not meaningful' : NONE, c ? [c.pct > 100 ? 'Its growth needs little capital.' : number(c.without_acquisitions_pct) ? `${capital(c.without_acquisitions_pct)} without acquisitions.` : '', c.note ? `${c.note}.` : '', `${nice(c.from)} to ${nice(c.to)}.`].filter(Boolean).join(' ') : '');
    add('Return on all capital', pct(m.return_on_capital_pct), 'Operating profit after tax over equity plus debt less cash.');
    add('Cash a share', number(cash.a_share) ? F.currency(cash.a_share, m.currency) : NONE, [[number(cash.three_year_pct_a_year) ? `${change(cash.three_year_pct_a_year)} a year over three years` : '', number(cash.five_year_pct_a_year) ? `${change(cash.five_year_pct_a_year)} ${number(cash.three_year_pct_a_year) ? 'over five' : 'a year over five years'}` : ''].filter(Boolean).join(', '), cash.rent_m ? `After ${own(cash.rent_m)} of rent on long leases` : '', number(cash.a_share) && cash.stock_pay_reported === false ? 'It reports no stock pay, so none is taken off' : '', cash.note].filter(Boolean).join('. '));
    add('Operating margin', pct(m.margin?.operating_pct), number(m.margin?.three_years_ago_pct) ? `${pct(m.margin.three_years_ago_pct)} three years ago.` : '');
    add('Share count, one year', change(m.shares?.one_year_pct), [number(m.shares?.count_m) ? `${F.number(m.shares.count_m, { maximumFractionDigits: 1 })}m shares.` : '', number(m.shares?.three_year_pct_a_year) ? `${change(m.shares.three_year_pct_a_year)} a year over three years.` : ''].join(' '));
    add('Stock pay, share of revenue', pct(cash.stock_pay_pct_of_revenue), '');
    add('Price to reported cash', times(x?.now), x && number(x.median) ? `Its own median is ${times(x.median)} over ${x.months >= 24 ? count(Math.round(x.months / 12), 'year') : count(x.months, 'month')}. In 60% of those months it was ${times(x.low)} to ${times(x.high)}.` : '');
    add('Price to book', m.book ? times(m.book.price_to_book) : NONE, m.book ? `Book value ${F.currency(m.book.a_share, m.currency)} a share at ${nice(m.book.period)}${number(m.book.three_year_pct_a_year) ? `, ${change(m.book.three_year_pct_a_year)} a year over three years` : ''}.` : '');
    add('Net debt', own(m.net_debt_m), number(m.net_debt_m) && m.net_debt_m < 0 ? 'More cash than debt.' : '');
    const spent = [['dividends_m', 'dividends'], ['buybacks_m', 'buybacks'], ['acquisitions_m', 'acquisitions'], ['asset_purchases_m', 'royalties and land']].filter(([k]) => used[k] > 0).map(([k, name]) => `${own(used[k])} on ${name}`);
    if (spent.length) add('Cash paid out or invested', own(['dividends_m', 'buybacks_m', 'acquisitions_m', 'asset_purchases_m'].reduce((sum, k) => sum + Math.max(used[k] || 0, 0), 0)), `${upper(m.basis)}: ${spent.join(', ')}.`);
    if (e) add('Analysts’ growth forecast', change(e.growth_pct), ['Earnings a share, next fiscal year.', number(e.revenue_growth_pct) ? `Revenue ${change(e.revenue_growth_pct)}.` : '', number(e.change_90d_pct) ? `Forecast ${change(e.change_90d_pct)} in 90 days.` : '', number(e.analysts) ? `${count(e.analysts, 'analyst')}.` : '', `Year ending ${nice(e.ends)}.`].filter(Boolean).join(' '));
    for (const w of m.warnings || []) rows.push(line('Warning', [esc(nice(w.date)), `<span class="cd-warn">${esc(stop(w.text))}</span>`]));
    return table(['Measure', 'Latest', 'Detail'], rows.join(''), 'cd-text cd-stack') + `<p class="rw-meta">Reported figures to ${esc(nice(m.period))}.${m.newest_report && m.newest_report.period > m.period ? ` Newest report: ${esc(nice(m.newest_report.period))}.` : ''} ${m.kept_from ? `<span class="cd-warn">Not read since ${esc(nice(m.kept_from))}.</span>` : `Read ${esc(nice(m.read_on))}.`} ${link(h, m.source, 'Source')}${m.newer_source ? ` · ${link(h, m.newer_source, 'Newer figures')}` : ''}${e ? ` · Estimates from ${esc(Desk.desk.estimates.source)}, ${esc(nice(Desk.desk.estimates.as_of))}` : ''}</p>`;
  }
  /** Figures particular to this business, from its own results. The model's list of what would prove it wrong points here. */
  function businessHTML(r, h) {
    if (!r.business.length) return '';
    const upTo = b => `${upper(b.span)} to ${nice(b.ends)}`;
    return `<h4>Business figures</h4>${table(['Measure', 'Latest', 'In a year', 'Detail'], r.business.map(b => line(esc(b.label), [esc(b.latest), b.change ? `${esc(b.change)}<span class="cd-narrow"> in a year</span>` : NONE,
      `${b.before ? `${esc(b.before)}. ` : ''}${link(h, b.source, upTo(b))}${b.late ? ' <span class="cd-warn">Out of date</span>' : ''}`])).join(''), 'cd-text cd-stack')}`;
  }
  function positionHTML(r) {
    if (!hasPosition(r) && !r.position?.unsure.length) return '';
    const p = r.position, size = p && `${sizeText(p)}${p.shares && p.other.length ? `, counting ${p.other.join(', ')}` : ''}`;
    const held = !p ? 'On the holdings list. Positions have not loaded.' : p.shares ? `${F.number(Math.abs(p.shares), { maximumFractionDigits: 0 })} shares${p.shares < 0 ? ' sold short' : ''}, ${size}.`
      : p.other.length ? `Held as ${p.other.join(', ')}, ${size}.` : r.owned ? 'On the holdings list. Its share count is not in the broker feed.' : r.call.open.length ? 'The shares are not in the broker feed.' : '';
    const unsure = p?.unsure.length ? `The broker feed also lists ${p.unsure.join(' and ')}. It may be this company, so the size held is not known.` : '';
    const members = r.call.outside ? 'It is not in the S&P 500, and the evidence for the call rule comes from index members only.' : '';
    return `<h4>Position and calls</h4>${[held, unsure].filter(Boolean).map(text => `<p>${esc(text)}</p>`).join('')}${openCalls(r).map(text => `<p class="${/buy it back/.test(text) ? 'cd-warn' : ''}">${esc(text)}.</p>`).join('')}${
      r.call.text ? `<p class="${r.call.action !== 'none' ? 'cd-act' : ''}">${esc(stop(r.call.text))}</p>` : ''}${members ? `<p>${esc(members)}</p>` : ''}`;
  }
  function modelNotes(r, h) {
    const m = r.model, { carried } = r.decision, cashLines = [...(m.cash_lines || []), ...(m.net_cash_lines || [])];
    return `<details class="sp-method"><summary>Starting cash, sources and notes</summary>${table(['Line', 'Millions', 'Source'], cashLines.map(l =>
      line(esc(l.label), [esc(F.number(l.m, { maximumFractionDigits: 1 })), /^https?:/.test(l.source || '') ? link(h, l.source, 'Open') : esc(l.source || '')])).join(''), 'cd-text')}
      <p>${esc(F.currency(carried?.start ?? m.cash_ps, m.currency))} of cash a share on ${esc(F.number(m.shares_m, { maximumFractionDigits: 1 }))}m shares. ${esc(stop(m.shares_note))}${
        carried ? ` Brought forward to ${esc(nice(carried.to))}: ${esc(F.currency(m.cash_ps, m.currency))}.` : ''}</p>
      ${number(m.net_cash_ps) && m.net_cash_ps ? `<p>${m.net_cash_ps > 0 ? 'Added' : 'Taken off'} at the start: ${esc(F.currency(Math.abs(m.net_cash_ps), m.currency))} a share of ${m.net_cash_ps > 0 ? 'cash and investments' : 'net debt'}.</p>` : ''}
      ${(m.notes || []).length ? `<ul>${m.notes.map(n => `<li>${esc(n)}</li>`).join('')}</ul>` : ''}</details>`;
  }

  /** What a replay of the method on 2016-2026 showed. docs/COMPOUNDER_DESK.md has the figures. */
  const REPLAY = '<p class="rw-meta"><strong>A description, not a signal.</strong> Replayed on S&amp;P 500 companies from 2016 to 2026 with growth read off past sales, this method did not pick the better stocks. Given the growth that followed, stocks at 12% or more beat the average by 6 points a year for three years. The return is only as good as the growth assumed.</p>';
  const sureNote = c => `<p class="rw-meta"><strong>How sure we are is an estimate too.</strong> It counts ${Math.round(100 * c.counted)}% of the gap between the base case and the ${FAIR}% a year a fair price gives. In a replay on S&amp;P 500 companies from 2016 to 2026 about half of that gap was real when growth was half known, and next to nothing when growth was read off past sales. So it holds only if our view of growth is about half right. It speaks for the price, not for one stock: of those rated cheapest, six in ten beat the typical stock over five years.</p>`;
  /** When its results were last taken in, and when the next ones come. */
  function dated(r) {
    const { carried } = r.decision, m = r.model, next = r.reports;
    return `Made ${nice(m.made_on)} from results to ${nice(m.report.period)}.${carried ? ` Brought forward to ${nice(carried.to)}: sales a share changed ${carried.sales} and cash a share ${carried.cash}, so its cash moves ${carried.moves}. It expected ${carried.expected}.` : ''}${
      next ? ` Next report: ${next.estimate ? 'about ' : ''}${nice(next.day)}.` : ''}`;
  }
  function modelHTML(r, h) {
    const m = r.model, c = cases(r);
    return `<p class="rw-meta">${m.status === 'draft' ? 'Draft. Not yet confirmed. ' : ''}${esc(dated(r))} ${link(h, m.report.url, `Open ${m.report.form}`)}</p>
        ${c.html}${bySure() && r.decision.state !== 'update' ? sureNote(bySure()) : REPLAY}${c.result ? reading(r, c.result) : ''}
        ${(m.breaks || []).length ? `<h4>What would prove this wrong</h4><ul>${m.breaks.map(b => `<li>${esc(stop(b))}</li>`).join('')}</ul>` : ''}`;
  }
  /** The section at the top of a compounder's Valuation tab. */
  function sectionHTML(t, h) {
    const r = row(t);
    if (!r) return '';
    const d = r.decision, hidden = { denied: 'Owner models are private.', offline: 'Owner models could not be loaded.' }[Desk.reason];
    let m = r.model, body, views, notes = '';
    // A model with a fault in it leaves the rest of the page standing. The state says it could not be read.
    try { if (m) [body, views, notes] = [modelHTML(r, h), outside(r), modelNotes(r, h)]; } catch { m = null; }
    if (!m) {
      views = outside({ ...r, model: null });
      body = hidden ? `<p class="rw-meta">${esc(hidden)}</p>` : d.source === 'other' ? `<p class="rw-meta">${esc(basis(d))}. ${number(d.buy_price) ? `Buy below ${esc(r.money(d.buy_price))}.` : ''}</p>` : '';
    }
    return `<section class="rl-block cd-section"><div class="cd-head"><h3>${m ? 'Owner model' : 'Where it stands'}</h3>${chip(d)}</div><p>${esc(stop(d.reason))}</p>
      ${body}${businessHTML(r, h)}${views}${positionHTML(r)}<h4>Measures</h4>${measureTable(r, h)}${notes}</section>`;
  }
  function mount(host, t, h) {
    const paint = () => {
      if (!host.isConnected) return global.removeEventListener('compounder-desk', paint);
      const unfolded = [...host.querySelectorAll('details')].map(el => el.open);
      host.innerHTML = sectionHTML(t, h);
      host.querySelectorAll('details').forEach((el, i) => { el.open = !!unfolded[i]; });
    };
    paint();
    global.addEventListener('compounder-desk', paint);
    load();
  }

  // ---------------------------------------------------------------- market risk page
  const back = (day, count) => new Date(Date.parse(day + 'T12:00:00Z') - count * 86400000).toISOString().slice(0, 10);
  /** A series the page already holds, in the shape of the stored rates. */
  function fromHistory(history, key, label) {
    const list = (history || []).filter(h => number(h[key]) && h.date), last = list[list.length - 1];
    if (!last) return null;
    const before = day => { const found = list.filter(h => h.date <= day); return found.length ? found[found.length - 1][key] : null; };
    const month = before(back(last.date, 30)), year = before(back(last.date, 365)), range = list.filter(h => h.date > back(last.date, 365)).map(h => h[key]);
    return { id: key, label, as_of: last.date, value: last[key], change_30d: number(month) ? last[key] - month : null, change_1y: number(year) ? last[key] - year : null,
      low_1y: Math.min(...range), high_1y: Math.max(...range), unit: '' };
  }
  /** Credit, rates and volatility for the Market Risk page. It informs how much to buy, not what to buy. */
  function backdropHTML({ history, tickers } = {}) {
    const falls = (tickers || []).filter(t => number(t.technicals?.measures?.drawdown_1y_pct));
    const deep = falls.filter(t => t.technicals.measures.drawdown_1y_pct <= -20).length;
    const rates = (Desk.desk?.rates?.rows || []).map(r => ({ unit: r.id === 'NFCI' ? '' : '%', ...r }));
    const rows = [...rates, fromHistory(history, 'vix', 'VIX, expected swings in the S&P 500'), fromHistory(history, 'move', 'MOVE, expected swings in Treasury yields')].filter(Boolean);
    if (falls.length) rows.push({ id: 'falls', label: `Stocks we cover that are 20% or more below their one-year high`, value: 100 * deep / falls.length, unit: '%',
      as_of: falls.map(t => String(t.technicals.as_of || '').slice(0, 10)).sort().pop() || null, note: `${deep} of ${falls.length}` });
    if (!rows.length) return '';
    const digits = r => r.id === 'falls' ? 0 : r.unit || r.id === 'NFCI' ? 2 : 1;
    const show = (v, r) => number(v) ? `${v < 0 ? '−' : ''}${Math.abs(v).toFixed(digits(r))}${r.unit}` : NONE;
    const moved = (v, r) => { if (!number(v)) return NONE; const [sign, text] = fixed(v, digits(r)); return `${sign < 0 ? '−' : sign > 0 ? '+' : ''}${text}`; };
    const place = r => number(r.low_1y) && r.high_1y > r.low_1y ? Math.max(0, Math.min(100, 100 * (r.value - r.low_1y) / (r.high_1y - r.low_1y))) : null;
    const days = rows.map(r => r.as_of).filter(Boolean).sort(), usual = days[Math.floor(days.length / 2)];
    const body = rows.map(r => { const at = place(r);
      return `<tr><th scope="row">${esc(r.label)}${r.as_of && r.as_of < usual ? ` <span class="cd-day">${esc(nice(r.as_of))}</span>` : ''}</th><td><strong>${esc(show(r.value, r))}</strong></td><td>${esc(moved(r.change_30d, r))}</td><td>${esc(moved(r.change_1y, r))}</td>
        <td>${at === null ? esc(r.note || NONE) : `<span class="cd-low">${esc(show(r.low_1y, r))}</span><span class="cd-range" role="img" aria-label="${Math.round(at)}% of the way from its one-year low to its high"><i style="left:${at.toFixed(0)}%"></i></span><span class="cd-high">${esc(show(r.high_1y, r))}</span>`}</td></tr>`; }).join('');
    const missing = rates.length ? '' : ` ${Desk.reason === 'denied' ? 'Credit spreads and yields are private.' : 'Credit spreads and yields have not loaded.'}`;
    return `<section class="risk-card cd-backdrop"><h3>Market backdrop</h3><p>For how much to buy, not what to buy. Latest is ${esc(nice(usual))} or newer unless a row says otherwise.${missing}</p>
      <div class="rl-scroll"><table class="cd-table" data-manual-order><thead><tr><th scope="col">Measure</th><th scope="col">Latest</th><th scope="col">30 days</th><th scope="col">One year</th><th scope="col">One-year range</th></tr></thead><tbody>${body}</tbody></table></div>
      ${rates.length ? `<p>Rates and spreads: ${esc(Desk.desk.rates.source)}.</p>` : ''}</section>`;
  }
  function mountBackdrop(host, source) {
    const paint = () => {
      if (!host.isConnected) return global.removeEventListener('compounder-desk', paint);
      host.innerHTML = backdropHTML(source());
    };
    paint();
    global.addEventListener('compounder-desk', paint);
    load();
  }

  global.CompounderView = Object.freeze({
    IDS, columns, row, ownerRow, summary, load, mount, sectionHTML, backdropHTML, mountBackdrop,
  });
})(window);
