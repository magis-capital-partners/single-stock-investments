/* The Compounders page's own numbers: what each owner model returns at today's price, the state that
   follows from it, and whether a call may be sold.

   The arithmetic is the same as _system/scripts/compounder_desk.py, line for line.
   _system/scripts/tests/test_compounder_desk.py runs both on the same models and fails if they differ.

   Models, limits, estimates and positions belong to the owner. They arrive through owner-only
   endpoints, stay in memory, and are never written to the page's storage. */
(function (global) {
  'use strict';
  const YEARS = 10, CASES = ['bear', 'base', 'bull'], IDLE_RATE = 3, END_GROWTH = 3.25, FADE_YEARS = 15;
  const BUYER_RETURN = 9, LOWEST_MULTIPLE = 4;
  const number = v => typeof v === 'number' && Number.isFinite(v);

  // ---------------------------------------------------------------- arithmetic
  function yearly(value) {
    if (number(value)) return Array(YEARS).fill(value);
    if (!Array.isArray(value) || !value.every(number)) throw Error('Give one figure, two figures or ten');
    if (value.length === 2) return [...Array(5).fill(value[0]), ...Array(5).fill(value[1])];
    if (value.length !== YEARS) throw Error('Give one figure, two figures or ten');
    return value;
  }
  function project(model, c, price) {
    if (!(number(model.cash_ps) && model.cash_ps > 0 && number(c.exit_multiple) && number(model.net_cash_ps ?? 0))) throw Error('The model is incomplete');
    const growth = yearly(c.growth), payout = yearly(c.payout), buyback = yearly(c.buyback);
    const spent = c.reinvest == null ? null : yearly(c.reinvest);
    let extra = model.net_cash_ps || 0, cash = model.cash_ps, shares = 1;
    const today = (price - extra) / cash, dividends = [], rows = [];
    for (let t = 0; t < YEARS; t++) {
      cash *= 1 + growth[t] / 100;
      const multiple = Math.max(today + (c.exit_multiple - today) * (t + .5) / YEARS, LOWEST_MULTIPLE);
      shares *= 1 - buyback[t] / 100 / multiple;
      const idle = spent ? cash * (100 - payout[t] - buyback[t] - spent[t]) / 100 : 0;
      extra = extra * (1 + IDLE_RATE / 100) + idle;
      dividends.push(cash * payout[t] / 100 / shares);
      rows.push({ year: t + 1, cash: cash / shares, dividend: dividends[t], shares, extra: extra / shares });
    }
    return { dividends, value: c.exit_multiple * cash / shares + extra / shares, rows, shares, cash, multiple_today: today, multiple_exit: c.exit_multiple };
  }
  function irr(price, dividends, value) {
    if (!(price > 0)) return null;
    const worth = rate => dividends.reduce((sum, d, i) => sum + d / (1 + rate) ** (i + 1), 0) + value / (1 + rate) ** dividends.length;
    let low = -.95, high = 3;
    if (worth(low) < price || worth(high) > price) return null;
    for (let i = 0; i < 80; i++) {
      const middle = (low + high) / 2;
      if (worth(middle) > price) low = middle; else high = middle;
    }
    return (low + high) / 2 * 100;
  }
  function outcome(model, c, price) {
    const p = project(model, c, price);
    return irr(price, p.dividends, p.value);
  }
  function priceFor(model, c, wanted) {
    let low = 1e-6, high = 1000 * model.cash_ps + Math.max(model.net_cash_ps || 0, 0);
    const enough = price => {
      const result = outcome(model, c, price);
      return result === null ? price < high / 2 : result >= wanted;
    };
    if (!enough(low * 1e3)) return null;
    for (let i = 0; i < 90; i++) {
      const middle = (low + high) / 2;
      if (enough(middle)) low = middle; else high = middle;
    }
    return (low + high) / 2;
  }
  function growthNeeded(model, price, wanted) {
    const result = growth => outcome(model, { ...model.cases.base, growth }, price);
    let low = -20, high = 50;
    if ((result(high) || 0) < wanted || (result(low) || -100) > wanted) return null;
    for (let i = 0; i < 60; i++) {
      const middle = (low + high) / 2, found = result(middle);
      if (found === null || found < wanted) low = middle; else high = middle;
    }
    return (low + high) / 2;
  }
  function lowExit(model, price) {
    return outcome(model, { ...model.cases.base, exit_multiple: model.cases.bear.exit_multiple }, price);
  }
  function parts(model, c, price) {
    const p = project(model, c, price), total = irr(price, p.dividends, p.value);
    if (total === null) return null;
    const aYear = ratio => (Math.max(ratio, 1e-9) ** (1 / YEARS) - 1) * 100;
    const growth = aYear(p.cash / model.cash_ps), shares = aYear(1 / p.shares);
    const rerate = p.multiple_today > 0 ? aYear(p.multiple_exit / p.multiple_today) : 0;
    return { growth, fewer_shares: shares, price_to_cash: rerate, dividends_and_other: total - growth - shares - rerate };
  }

  // ---------------------------------------------------------------- how sure
  const EIGHT_IN_TEN = 1.2816;         // this many standard errors either side hold 80% of a normal curve
  /** The share of a normal curve below z. */
  function normal(z) {
    if (Math.abs(z) > 8) return z > 0 ? 1 : 0;
    let term = z, sum = z;
    for (let i = 3; Math.abs(term) > 1e-15; i += 2) sum += term *= z * z / i;
    return .5 + sum * Math.exp(-z * z / 2) / Math.sqrt(2 * Math.PI);
  }
  /**
   * What a base case of `pct` a year says about the price. A fair price returns BUYER_RETURN, and a higher return is
   * partly real and partly our own error. `counted` is the part of the gap taken as real, `error_pts` the error left
   * in it. Both come from a replay that docs/COMPOUNDER_DESK.md describes.
   * `sure` is the chance in percent that the stock is cheap. `low` to `high` holds the true figure eight times in ten.
   */
  function confidence(pct, policy) {
    const c = policy?.confidence;
    if (!c || !number(pct)) return null;
    const gap = c.counted * (pct - BUYER_RETURN), side = EIGHT_IN_TEN * c.error_pts;
    return { sure: 100 * normal(gap / c.error_pts), likely: BUYER_RETURN + gap, low: BUYER_RETURN + gap - side, high: BUYER_RETURN + gap + side };
  }
  /** The base case that makes us so sure. */
  function returnFor(sure, policy) {
    let low = BUYER_RETURN - 60, high = BUYER_RETURN + 60;
    for (let i = 0; i < 60; i++) {
      const middle = (low + high) / 2;
      if (confidence(middle, policy).sure < sure) low = middle; else high = middle;
    }
    return high;
  }
  /** What the base case has to return for a first purchase, and for the full size. */
  function targets(policy) {
    const c = policy.confidence;
    return c ? { start: returnFor(c.start_sure, policy), full: returnFor(c.full_sure, policy) } : { start: policy.hurdles.start_pct, full: policy.hurdles.full_pct };
  }
  function summary(model, price, policy) {
    if (model.price_currency !== model.currency && !(model.fx > 0)) throw Error('No exchange rate');
    const fx = model.fx || 1, own = price / fx, base = model.cases.base, extra = model.net_cash_ps || 0;
    const { start: buy, full } = targets(policy);
    const at = wanted => { const p = priceFor(model, base, wanted); return p && p * fx; };
    return {
      return_pct: Object.fromEntries(CASES.map(name => [name, outcome(model, model.cases[name], own)])),
      buy_price: at(buy), full_price: at(full), value: at(policy.sell_review.value_return_pct),
      price_to_cash: (own - extra) / model.cash_ps,
      growth_in_price_pct: growthNeeded(model, own, BUYER_RETURN), growth_for_buy_pct: growthNeeded(model, own, buy),
      low_exit_pct: lowExit(model, own),
      parts: parts(model, base, own),
    };
  }
  // A page repaints on every keystroke. One model at one price is worked out once.
  const known = new WeakMap();
  function summaryOf(model, price, policy) {
    const saved = known.get(model);
    if (saved && saved.price === price && saved.policy === policy) return saved.result;
    const result = summary(model, price, policy);
    known.set(model, { price, policy, result });
    return result;
  }

  // ---------------------------------------------------------------- newer results
  const SAME_END = 20, CARRY_DAYS = 200;             // days: one period end under two calendars, and two more quarters
  const FX_MOVE = [.85, 1.18];                       // a rate further from the model's is a slip in the feed, or needs a person
  const days = (from, to) => Math.round((Date.parse(to) - Date.parse(from)) / 86400000);
  const reportedAt = (trail, day) => (trail || []).filter(r => Math.abs(days(r.period, day)) <= SAME_END).sort((a, b) => Math.abs(days(a.period, day)) - Math.abs(days(b.period, day)))[0];
  /** Sales a share about a year before a day, from the nearest period end on file between six months and two years back. */
  function yearBefore(trail, day) {
    const back = r => days(r.period, day), found = trail.filter(r => r.sales_a_share > 0 && back(r) >= 180 && back(r) <= 740).sort((a, b) => Math.abs(back(a) - 365) - Math.abs(back(b) - 365))[0];
    return found && { sales: found.sales_a_share, years: back(found) / 365.25 };
  }
  const change = ratio => { const v = 100 * (ratio - 1), text = Math.abs(v).toFixed(1); return `${text === '0.0' ? '' : v < 0 ? '−' : '+'}${text}%`; };
  /**
   * The model with the latest exchange rate and results in it. Its starting cash moves halfway between reported sales a
   * share and reported cash a share, and every assumption stays as it was. Halfway, because all of a change in sales counts
   * and only about half of a change in the margin lasted in a test. A model that smoothed a bad year is then also less
   * likely to count the recovery twice.
   * This is only safe while the results are in line, so a report that lands too far from the base case, or sales too far
   * from their own trend, needs a person. Every report since the model counts: one that did not fit still waits for that
   * person after the next one does.
   *
   * `found` is the company's row in the measures file, `policy.models.carry` the distance allowed for each quarter gone by.
   * Gives { model }, with `carried` once it was brought forward or `refused` with the reason it was not.
   */
  function bringForward(model, found, policy, price) {
    const limit = policy?.models?.carry, from = model.report.period, to = found?.period, trail = found?.trail || [], rate = found?.fx;
    if (!limit) return { model };
    // A rate from a month before the model was made is older than the model's own.
    if (rate?.rate > 0 && rate.from === model.currency && rate.to === model.price_currency && rate.month >= (model.made_on || '').slice(0, 7)) {
      const ratio = rate.rate / model.fx;
      if (beyond(ratio, FX_MOVE)) return { model, refused: `The exchange rate has moved ${Math.round(100 * Math.abs(ratio - 1))}% since the model was made. Check it first` };
      model = { ...model, fx: rate.rate };
    }
    const gap = to > from ? days(from, to) : 0, was = reportedAt(trail, from), whole = r => r?.cash_a_share > 0 && r.sales_a_share > 0;
    if (!(gap > SAME_END) || gap > CARRY_DAYS || !whole(was) || !whole(reportedAt(trail, to))) return { model };
    // A company new to the market has no trend yet, so its sales are held against the model's growth.
    const growth = project(model, model.cases.base, price / (model.fx || 1)).rows[0].cash / model.cash_ps, before = yearBefore(trail, from);
    let cash, sales, expected;
    for (const end of [...trail.map(r => r.period).filter(p => days(from, p) > SAME_END && p < to).sort(), to]) {
      const now = reportedAt(trail, end), passed = days(from, end), years = passed / 365.25;
      if (!whole(now)) continue;
      const far = (ratio, usual, most) => 100 * Math.abs(ratio / usual - 1) > most * Math.max(1, Math.round(passed / 91));
      cash = now.cash_a_share / was.cash_a_share; sales = now.sales_a_share / was.sales_a_share; expected = growth ** years;
      if (far(cash, expected, limit.cash_pct)) return { model, refused: `Cash a share changed ${change(cash)} in the results to ${nice(end)}, against ${change(expected)} in the model` };
      const usual = before ? (was.sales_a_share / before.sales) ** (years / before.years) : expected;
      if (far(sales, usual, limit.sales_pct)) return { model, refused: `Sales a share changed ${change(sales)} in the results to ${nice(end)}, against ${before ? `a trend of ${change(usual)}` : `${change(usual)} in the model`}` };
    }
    const moves = Math.sqrt(cash * sales);
    return { model: { ...model, cash_ps: model.cash_ps * moves }, carried: { from, to, start: model.cash_ps, cash: change(cash), sales: change(sales), moves: change(moves), expected: change(expected) } };
  }
  const brought = new WeakMap();
  function current(model, found, policy, price) {
    const saved = brought.get(model);
    if (saved && saved.found === found && saved.price === price && saved.policy === policy) return saved.result;
    const result = bringForward(model, found, policy, price);
    brought.set(model, { found, price, policy, result });
    return result;
  }
  function egregious(result, price, treasury, policy) {
    const { bull } = result.return_pct;
    if (bull === null || !result.value || !number(treasury)) return false;
    return bull < treasury && price >= policy.sell_review.price_to_value * result.value;
  }

  // ---------------------------------------------------------------- state
  const LABELS = { update: 'Needs update', buy: 'Buy', near: 'Nearly a buy', hold: 'Hold', wait: 'Wait', sell_review: 'Sell review' };
  // Hold and Wait share a rank: what matters in the list is how far the price is from a buy, not who owns it.
  const ORDER = { buy: 0, sell_review: 1, near: 2, hold: 3, wait: 3, update: 4 };
  // Report dates read longer ago than READ_AGE days are not trusted. Without one, a company is taken to have
  // reported again once its last period is REPORT_DUE days old.
  const READ_AGE = 10, REPORT_DUE = 135;
  // Outside these, something other than the business has changed: a split, a wrong listing, or news the model has not heard.
  const PRICE_MOVE = [.67, 1.5], SHARE_GAP = [.75, 1.33];
  const SCAN_AGE = 4;                  // days a call scan stays good: a long weekend
  const ROOM = .25;                    // percent of the book: a smaller gap to the size allowed is not worth a trade
  const beyond = (ratio, [low, high]) => number(ratio) && (ratio < low || ratio > high);
  const pct = v => `${v.toFixed(1)}%`;
  const weightText = w => pct(w * 100);
  const nice = day => new Date(day + 'T12:00:00Z').toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric', timeZone: 'UTC' });

  /** The most to hold, in percent of the book. It grows with how sure we are, in half points and rounded down. */
  function sizeFor(policy, result) {
    const c = policy.confidence;
    if (!c) return (policy.sizes || []).filter(s => result >= s.return_pct).reduce((most, s) => Math.max(most, s.size_pct), 0);
    const { sure } = confidence(result, policy);
    return sure < c.start_sure ? 0 : Math.floor(2 * c.full_size_pct * Math.min(1, (sure - c.near_sure) / (c.full_sure - c.near_sure)) + 1e-9) / 2;
  }

  const splitText = ratio => ratio > 1 ? `${+ratio.toFixed(2)}-for-1 split` : `1-for-${+(1 / ratio).toFixed(2)} reverse split`;

  /**
   * One company's state. `model` is an owner model, `other` an older study or a reviewed forecast:
   * { return_pct, buy_price, as_of, period, label }.
   *
   * `newest` is the latest report on file, `reports` whether that file has `loaded` and when this company was
   * `read`. `split` is the last share split, `spin_off` the day another business was last handed to shareholders,
   * `filed_shares` the share count in millions and `found` the company's reported figures, all from the same file.
   * `misfit` is a reason the price and the model cannot be compared. `weight` is null when the size held is not known.
   * `last_model` and `first_pass` date an older model and an automatic one, so that a company without a current model says what it has.
   *
   * Every check fails closed: a date that cannot be read counts as too old.
   */
  function judge({ model, other, price, price_as_of: priced, today, newest, reports = {}, split, spin_off: spun, filed_shares: filed, found, misfit, policy, treasury, review, owned, weight, last_model: last, first_pass: pass }) {
    const old = (day, limit) => !(days(day, today) <= limit);
    const name = model ? 'model' : other?.label.toLowerCase(), made = model ? model.made_on : other?.as_of, stops = model ? model.report.period : other?.period;
    // Twelve months of cash still count a business handed out since, or part way through them, whatever day the model was made.
    // `adjusted_for` is the day of the last split or spin-off the model already allows for.
    const since = stops || made, allowed = model?.adjusted_for <= made ? model.adjusted_for : '';
    const wrong = misfit || (split && split.date > since && split.date > allowed ? `${splitText(split.ratio)} on ${nice(split.date)}, after ${stops ? `the results the ${name} starts from` : `the ${name} was made`}`
      : spun && spun > allowed && days(spun, since) < 365 ? `Shareholders were handed another business on ${nice(spun)}, and the ${name} does not say it leaves that out`
      : model && number(filed) && beyond(filed / model.shares_m, SHARE_GAP) ? `The model counts ${Math.round(model.shares_m)}m shares and the latest report ${Math.round(filed)}m` : null);
    // `wrong` also hides the returns on the company page: they would be figures a share that no longer fit the price.
    const update = reason => ({ state: 'update', label: LABELS.update, reason, wrong: !!wrong, model_as_of: stops || made || last || pass || null });
    if (review) return update(`Under review since ${nice(review.since)}: ${review.reason}`);
    if (!model && !other) return update(pass ? `Only an automatic first pass, from ${nice(pass)}. No one has reviewed it` : last ? `Last model is from ${nice(last)}` : 'No model yet');
    if (!number(price) || price <= 0 || !priced) return update('No price');
    if (old(priced, policy?.models.max_price_age_days ?? 7)) return update(`Last price is from ${nice(priced)}`);
    if (model && !policy) return update('Limits are not loaded');
    if (wrong) return update(wrong);
    if (!reports.loaded) return update('Report dates have not loaded');
    const { model: used, carried, refused } = model ? current(model, found, policy, price) : {}, reaches = carried?.to || stops;
    if (refused) return update(refused);
    if (newest && (reaches ? newest.period > reaches : (newest.filed || newest.period) > made)) return update(`New results to ${nice(newest.period)}. The ${name} ${reaches ? `stops at ${nice(reaches)}` : `is from ${nice(made)}`}`);
    if ((!newest || old(reports.read, READ_AGE)) && old(reaches || made, REPORT_DUE)) return update(`No later report date is on file. The ${name} stops at ${nice(reaches || made)}`);
    if (old(made, policy?.models.max_age_days ?? 200)) return update(`${name.charAt(0).toUpperCase()}${name.slice(1)} ${number(days(made, today)) ? `is ${days(made, today)} days old` : 'has no date'}`);
    // A year typed wrong would pass every check above.
    if (stops > made || days(made, today) < -1) return update(`The dates in the ${name} do not fit together`);
    const then = model?.price_when_made?.close;
    if (beyond(price / then, PRICE_MOVE)) return update(`The price has ${price < then ? 'fallen' : 'risen'} ${Math.round(Math.abs(price / then - 1) * 100)}% since the model was made. Look for news or a split first`);
    const result = model ? summaryOf(used, price, policy) : null;
    const base = model ? result.return_pct.base : other.return_pct, hurdle = policy?.hurdles.start_pct ?? 12, trust = confidence(base, policy);
    const out = { result, return_pct: base, buy_price: model ? result.buy_price : other.buy_price ?? null, draft: model?.status === 'draft', used, carried, trust,
      source: model ? 'model' : 'other', source_label: model ? null : other.label, model_as_of: model ? reaches : other.as_of };
    const finish = (state, reason, more = {}) => ({ ...out, state, label: LABELS[state], reason, ...more });
    if (!number(base)) return { ...update('The model gives no return at this price'), result };
    if (model && egregious(result, price, treasury, policy)) {
      const why = `Even the bull case returns ${pct(result.return_pct.bull)}, less than Treasuries at ${pct(treasury)}. The price is ${(price / result.value).toFixed(1)} times value`;
      return owned ? finish('sell_review', why) : finish('wait', why);
    }
    // Never round up to a line it did not reach.
    const says = trust ? `${Math.floor(trust.sure + 1e-9)}% sure it is cheap` : `Returns ${pct(base)}`, c = policy?.confidence;
    if (trust ? trust.sure >= c.start_sure : base >= hurdle) {
      const size = policy ? sizeFor(policy, base) : 0, have = number(weight) ? weight * 100 : null;
      if (owned && have !== null && size && have > size - (trust ? ROOM : 1e-9)) return finish('hold', `${says}, but you hold ${weightText(weight)} against a ${size}% limit`, { size, ...(trust && { call_share: 0 }) });
      const holds = have === null ? '; how much you hold is not known' : have > 0 ? `; you hold ${weightText(weight)}` : have < 0 ? '; the broker feed shows it sold short' : '';
      return finish('buy', `${trust ? says : `${says} a year, needs ${hurdle}%`}${size ? `. Size up to ${size}%${holds}` : ''}`, { size });
    }
    if (trust) {
      const why = `${says}. A buy needs ${c.start_sure}%`;
      // The closer to a buy, the less of the holding a call should cap.
      return trust.sure >= c.near_sure ? finish('near', why, { call_share: (c.start_sure - trust.sure) / (c.start_sure - c.near_sure) }) : finish(owned ? 'hold' : 'wait', why);
    }
    return finish(owned ? 'hold' : 'wait', `${says} a year, needs ${hurdle}%`);
  }
  /** One bad model marks its own row. It never takes the list down with it. */
  function decide(input) {
    try { return judge(input); } catch { return { state: 'update', label: LABELS.update, reason: 'The model could not be read', wrong: true, model_as_of: null }; }
  }

  // ---------------------------------------------------------------- calls
  /**
   * What to do about calls on one holding: `open` lists calls already sold, `text` the answer today.
   * `holding` is null when positions are unavailable. `owned` without shares means the stock sits in an
   * account the broker feed does not cover. `currency` is the currency of `price`. `call_share` is how much of the
   * signal's cover the state leaves: less as the stock comes closer to a buy, and none once it is cheap enough to buy,
   * even when the position is already at its size.
   */
  function callPlan({ state, signal, holding, owned, price, currency, today, stale, call_share: share = 1 }) {
    const open = (holding?.options || []).filter(o => o.right === 'C' && o.contracts < 0 && o.expiry >= today).map(o => {
      // The strike can be compared with this price only for the same share, in the same currency, on unchanged terms.
      const alike = !o.other && !o.adjusted && (!o.currency || !currency || o.currency === currency);
      const left = days(today, o.expiry), inside = alike && number(price) ? price > o.strike : null;
      return { ...o, sold: -o.contracts, days: left, in_the_money: inside, buy_back: inside === true && left <= 7 };
    }).sort((a, b) => a.expiry.localeCompare(b.expiry));
    const answer = (text, more = {}) => ({ action: 'none', text, open, ...more });
    const shares = holding?.shares || 0;
    if (shares < 0) return answer('No call: the broker feed shows a short position');
    if (!shares && !owned) return answer(open.length ? 'No new call: the shares are not in the broker feed' : '');
    if (state === 'buy') return answer('No call: this is a buy');
    if (state === 'update') return answer('No call until the model is current');
    if (!holding) return answer('No call: positions are unavailable');
    if (!shares && holding.other?.length) return answer(`No call: you hold ${holding.other.join(' and ')}, which the scan does not read`);
    if (shares && shares < 100) return answer('Fewer than 100 shares');
    if (!signal || signal.state === 'unscored') return answer(`No call: ${(signal?.reason || 'not scanned').toLowerCase()}`);
    if (signal.state !== 'sell') return answer(`No call: ${signal.reason.charAt(0).toLowerCase()}${signal.reason.slice(1)}`);
    // The scan names one contract at one moment. Tonight it may be old, expired or below the price.
    if (!(days(signal.as_of, today) <= SCAN_AGE)) return answer(signal.as_of ? `No call: the last scan is from ${nice(signal.as_of)}` : 'No call: the scan has no date');
    if (!(signal.call.expiry > today)) return answer('No call: the one in the last scan has expired');
    if (currency && currency !== 'USD') return answer('No call: only calls in dollars are scanned');
    if (!(number(price) && price < signal.call.strike)) return answer(number(price) ? `No call: the price has passed the $${signal.call.strike} strike` : 'No call: no price');
    const cover = Math.floor(signal.cover * share / 10 + 1e-9) * 10;
    if (!cover) return answer(state === 'near' ? 'No call: this is nearly a buy' : 'No call: the price is low enough to buy');
    const contract = `${nice(signal.call.expiry)} $${signal.call.strike} call`, more = { cover, call: signal.call, open, outside: !!signal.outside };
    if (stale) return answer('No call: positions are out of date');
    if (holding.options?.some(o => o.unread && !o.other)) return answer('No call: an option on this stock could not be read');
    if (!shares) return open.length ? answer('No new call: some are already sold, and the share count is not in the broker feed')
      : { action: 'signal', ...more, text: `Signal: ${contract} on up to ${cover}%. Share count is not in the broker feed` };
    const supported = shares * cover / 100 / 100;                // in contracts of 100 shares
    const already = open.filter(o => !o.other).reduce((sum, o) => sum + o.sold * (o.multiplier || 100) / 100, 0);
    const lots = Math.floor(supported - already + 1e-9);
    if (supported < 1) return answer(`No call: ${cover}% of your shares is less than one contract`);
    if (lots < 1) return answer(`Already covered: the signal supports ${Math.floor(supported + 1e-9)}`);
    return { action: 'sell', lots, ...more, text: `Sell ${lots} × ${contract}` };
  }

  // ---------------------------------------------------------------- owner data, in memory only
  let desk = null, positions = null, pending = null, next = 0;
  async function get(url) {
    const response = await fetch(url, { credentials: 'same-origin', mode: 'same-origin', cache: 'no-store', redirect: 'error' });
    if (!response.ok) throw Object.assign(Error('Unavailable'), { status: response.status });
    return response.json();
  }
  /** Loads the owner's file and positions. Anyone else gets neither, and the page says so. */
  function load(force = false) {
    if (pending) return pending;
    if (!force && Date.now() < next) return Promise.resolve(desk);
    pending = (async () => {
      const [file, held] = await Promise.all([
        get('/api/compounder-desk').then(d => d.schema === 'compounder-desk/1' ? d : null).catch(e => ({ failed: e.status || 'offline' })),
        global.PortfolioViz?.drewHoldings ? global.PortfolioViz.drewHoldings().catch(() => null) : null,
      ]);
      desk = file && !file.failed ? file : null;
      reason = file?.failed === 403 || file?.failed === 401 ? 'denied' : file?.failed === 404 ? 'none' : file?.failed ? 'offline' : null;
      positions = held;
      next = Date.now() + (reason === 'offline' || desk && !positions ? 60000 : 300000);
      global.dispatchEvent?.(new Event('compounder-desk'));
      return desk;
    })().finally(() => { pending = null; });
    return pending;
  }
  let reason = null;

  // The list names a stock as Yahoo does, "PSK.TO". The broker feed has PSK or PSK.TO, and says Canadian dollars.
  const EXCHANGE = { TO: 'CAD', V: 'CAD', ST: 'SEK', T: 'JPY', L: 'GBP', DE: 'EUR', MC: 'EUR', PA: 'EUR', AS: 'EUR', MI: 'EUR', SA: 'BRL', AX: 'AUD', US: 'USD' };
  // The same company as another share class or on another exchange. It counts toward the size held, never toward the shares a call covers.
  // ".US" is a foreign company's line in dollars over the counter. Each was checked against Yahoo's company name on Dec 24, 2026.
  const ALSO = { GOOGL: ['GOOG'], HEI: ['HEI.A'], 'BRK.B': ['BRK.A'], BN: ['BN.TO'], CP: ['CP.TO'], FNV: ['FNV.TO'], WPM: ['WPM.TO'],
    TFPM: ['TFPM.TO'], OR: ['OR.TO'], ASML: ['ASML.AS'], FER: ['FER.MC'], RACE: ['RACE.MI'], CSU: ['CNSWF.US'], 'TOI.V': ['TOITF.US'], LMN: ['LMGIF.US'],
    'PSK.TO': ['PREKF.US'], '8697.T': ['OSCUF.US', 'JPXGY.US'], 'RMS.PA': ['HESAF.US', 'HESAY.US'], 'DB1.DE': ['DBOEF.US', 'DBOEY.US'], LSEG: ['LDNXF.US', 'LSEGY.US'],
    'AENA.MC': ['ANNSF.US', 'ANYYY.US'], 'B3SA3.SA': ['BOLSY.US'], 'DRR.AX': ['DETRF.US'], 'LIFCO.ST': ['LIFCO-B.ST', 'LFABF.US'] };
  const plain = s => String(s ?? '').toUpperCase().replace(/[^A-Z0-9]/g, '');
  function listings(ticker, currency) {
    const [, name, exchange] = /^(.+)\.([A-Z]{1,2})$/.exec(String(ticker).toUpperCase()) || [], money = EXCHANGE[exchange];
    return (money ? [plain(name), plain(ticker)] : [plain(ticker)]).map(symbol => ({ symbol, currency: money || currency }));
  }
  /**
   * What the owner holds of one company, or null when positions are unavailable. `currency` is the currency of
   * its price, `symbols` the broker's own names for it. `other` lists other share classes held. `unsure` lists
   * holdings with the same symbol in a currency we do not expect: the size is then unknown, not zero.
   */
  function holding(ticker, { aliases = [], symbols = [], currency = null } = {}) {
    if (!positions?.held) return null;
    const own = [ticker, ...aliases].flatMap(t => listings(t, currency)), usual = own.map(want => want.symbol);
    own.push(...symbols.map(plain).filter(symbol => !usual.includes(symbol)).map(symbol => ({ symbol, currency: null })));
    const kin = (ALSO[ticker] || []).flatMap(t => listings(t, currency));
    const fits = (row, list) => list.some(want => want.symbol === row.symbol && (!want.currency || !row.currency || want.currency === row.currency));
    const out = { shares: 0, value: 0, weight: 0, options: [], other: [], unsure: [] };
    for (const row of positions.held) {
      const exact = fits(row, own), related = !exact && fits(row, kin);
      if (!exact && !related) {
        if (row.shares && own.some(want => want.symbol === row.symbol)) out.unsure.push(`${row.name} in ${row.currency}`);
        continue;
      }
      if (exact) out.shares += row.shares; else if (row.shares > 0) out.other.push(row.name);
      out.options.push(...row.options.map(o => ({ ...o, currency: row.currency, other: related ? row.name : null })));
      if (!row.shares || related && row.shares < 0) continue;       // a short in another class does not make the holding smaller
      out.value = row.value === null || out.value === null ? null : out.value + row.value;
      out.weight = row.weight === null || out.weight === null ? null : out.weight + row.weight;
    }
    if (out.unsure.length) out.weight = null;
    return out;
  }
  const treasury = () => desk?.rates?.rows?.find(r => r.id === 'DGS10')?.value ?? null;

  global.CompounderDesk = Object.freeze({
    engine: { fair_pct: BUYER_RETURN, yearly, project, irr, outcome, priceFor, growthNeeded, lowExit, parts, summary, egregious, confidence, returnFor, targets, bringForward },
    LABELS, ORDER, decide, callPlan, sizeFor, load, holding, treasury, nice,
    get desk() { return desk; }, get positions() { return positions; }, get reason() { return reason; },
    /** Tests and the local preview put a file in place of the two requests. */
    use(file, held) { desk = file; positions = held; next = Date.now() + 300000; reason = file ? null : 'none'; global.dispatchEvent?.(new Event('compounder-desk')); },
  });
})(window);
