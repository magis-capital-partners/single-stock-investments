(function (global) {
  'use strict';

  const statusLabels = {
    searching: 'Searching', announced: 'Agreement signed', vote_set: 'Vote set', approved: 'Vote approved',
    closed: 'De-SPAC', terminated: 'Agreement terminated', liquidated: 'Liquidated', unknown: 'Unknown',
  };
  const evidenceLabels = {
    status: 'Status', terms: 'Prospectus', trust: 'Trust', deadline: 'Deadline', rights: 'Rights terms',
    rights_agreement: 'Rights agreement', warrants: 'Warrant terms', warrant_agreement: 'Warrant agreement',
    sponsor: 'Sponsor', ipo: 'IPO close', deadline_terms: 'Initial deadline terms',
    listing: 'Listing notice', financial_condition: 'Financial condition',
  };
  const et = new Intl.DateTimeFormat('en-US', {
    timeZone: 'America/New_York', month: 'short', day: 'numeric', year: 'numeric',
    hour: 'numeric', minute: '2-digit', timeZoneName: 'short',
  });
  const money = new Intl.NumberFormat('en-US', {style: 'currency', currency: 'USD'});
  const whole = new Intl.NumberFormat('en-US');
  const dayFormat = new Intl.DateTimeFormat('en-US', {timeZone: 'UTC', month: 'short', day: 'numeric', year: 'numeric'});
  const lenses = [['all', 'All'], ['rights', 'Rights'], ['warrants', 'Warrants'], ['closed', 'De-SPACs']];
  const pageSize = 25;
  let pending;

  const escape = value => String(value ?? '').replace(/[&<>"']/g, char => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[char]);
  const numeric = value => typeof value === 'number' && Number.isFinite(value);
  const usd = value => numeric(value) ? money.format(value) : '—';
  const pct = value => numeric(value) ? `${(value * 100).toFixed(1)}%` : '—';
  const date = value => /^\d{4}-\d{2}-\d{2}$/.test(value || '') ? dayFormat.format(new Date(value)) : '—';
  const datetime = value => value && Number.isFinite(Date.parse(value)) ? et.format(new Date(value)) : 'Unknown';
  const count = value => numeric(value) ? whole.format(value) : '—';

  function secLink(value, label) {
    try {
      const url = new URL(value);
      if (url.protocol === 'https:' && url.hostname === 'www.sec.gov' && url.pathname.startsWith('/Archives/edgar/data/')) {
        return `<a href="${escape(url.href)}" target="_blank" rel="noopener noreferrer">${escape(label)}</a>`;
      }
    } catch { /* Missing source. */ }
    return '<span>—</span>';
  }

  function metric(label, value) {
    return `<div><dt>${escape(label)}</dt><dd>${value}</dd></div>`;
  }

  function alertRail(alerts) {
    const latest = alerts.slice().sort((a, b) => b.date.localeCompare(a.date) ||
      Number(b.severity === 'high') - Number(a.severity === 'high'));
    if (!latest.length) return '<p class="spac-muted">No new material changes in this refresh.</p>';
    return `<ol class="spac-alerts">${latest.slice(0, 6).map(item => `
      <li><time datetime="${escape(item.date)}">${date(item.date)}</time>
        <p><strong>${escape(item.ticker)}</strong> ${escape(item.headline)}</p>
        <p class="spac-muted">${escape(item.fact)}</p>
        ${item.inference ? `<p class="spac-muted">Inference · ${escape(item.inference)}</p>` : ''}
        ${secLink(item.source_url, item.accession)}
      </li>`).join('')}</ol>${latest.length > 6 ? `<details class="spac-more"><summary>${count(latest.length - 6)} more changes</summary>
        <ul>${latest.slice(6).map(item => `<li>${escape(item.ticker)} · ${escape(item.headline)} · ${secLink(item.source_url, item.accession)}</li>`).join('')}</ul>
      </details>` : ''}`;
  }

  function deadline(row) {
    if (['closed', 'liquidated'].includes(row.status)) return '—';
    const days = row.deadline?.days_left;
    if (!numeric(days)) return '<span class="spac-muted">Unknown</span>';
    if (days < 0) return `<span class="spac-expired">Passed</span><small>${date(row.deadline.date)}</small>`;
    const marker = days < 60 ? `<meter min="0" max="60" value="${60 - days}" aria-label="${days} calendar days until deadline"></meter>` : '';
    return `<span>${count(days)}d</span><small>${date(row.deadline.date)}</small>${marker}`;
  }

  function rowDetails(row) {
    const right = row.right || {};
    const hedge = row.hedge || {};
    const warrant = row.warrant || {};
    const borrow = row.borrow || {};
    const sponsor = row.sponsor_record || {};
    const scenarios = row.unhedged?.scenarios || [];
    return `<div class="spac-detail-grid">
      <section><h3>Security terms</h3><dl>${metric('Shares per right', numeric(right.ratio) ? escape(right.ratio.toFixed(4).replace(/0+$/, '').replace(/\.$/, '')) : '—')}
        ${metric('Common close', usd(row.common?.quote?.price))}
        ${metric('Common quote session', date(row.common?.quote?.last_trade_date))}
        ${metric('Warrant strike', usd(warrant.strike))}
        ${metric('Warrant intrinsic', usd(warrant.intrinsic))}
        ${metric('Trust basis', escape(row.trust?.basis ?? 'Unknown'))}
        ${metric('Sponsor', escape(row.sponsor ?? 'Unknown'))}
        ${metric('Prior sponsor closes', sponsor.finished_count ? `${count(sponsor.closed_count)} of ${count(sponsor.finished_count)}` : 'Unknown')}
        ${metric('Borrow indication', borrow.as_of ? `${count(borrow.shortable_qty)} shares · ${escape(borrow.fee_rate_annual_pct)}%/yr · ${date(borrow.as_of)}` : 'Unknown')}
      </dl>${(warrant.redemption_triggers || []).map(trigger => `<p class="spac-muted">
        ${usd(trigger.price)} warrant trigger · ${count(trigger.n_days)}/${count(trigger.of_days)} closes · ${pct(trigger.trigger_distance_pct)} from common
        ${numeric(trigger.trigger_days_met) ? ` · ${count(trigger.trigger_days_met)} closes met` : ''}
      </p>`).join('')}</section>
      <section><h3>Rights scenarios</h3><dl>${metric('Cost for one share', usd(hedge.cost))}
        ${metric('Hedged if deal closes', usd(hedge.lock_in_if_closes))}
        ${metric('Hedged if deal fails', usd(hedge.pnl_if_fails))}
        ${metric('Break-even close probability', pct(hedge.breakeven_close_prob))}
        ${metric('Common premium to trust', pct(row.premium_to_trust))}
      </dl>${scenarios.length ? `<p class="spac-muted">Value multiples at assumed closing share values</p>
        <p class="spac-mono">${scenarios.map(scenario => `${usd(scenario.V)} → ${escape(scenario.multiple_at_V.toFixed(2))}×`).join(' · ')}</p>` : ''}
      </section>
      <section><h3>SEC evidence</h3><p class="spac-muted"><a href="#/research/coverage/${encodeURIComponent(row.ticker)}">Open ${escape(row.ticker)} in Stock Research →</a></p><ul class="spac-evidence">${Object.entries(row.fact_sources || {}).map(([key, source]) =>
        `<li><span>${escape(evidenceLabels[key] || key.replaceAll('_', ' '))}</span>${secLink(source.source_url, source.accession)}</li>`).join('')}</ul>
        ${row.data_gaps?.length ? `<p class="spac-muted">${escape(row.data_gaps.join(' · '))}</p>` : ''}
      </section>
    </div>`;
  }

  function rowMarkup(row) {
    const id = `spac-detail-${escape(row.spac_id)}`;
    const status = statusLabels[row.status] || statusLabels.unknown;
    return `<tr>
      <th scope="row"><button class="spac-row-button" aria-expanded="false" aria-controls="${id}" type="button">
        <span class="spac-mono">${escape(row.ticker)}</span><span class="spac-chevron" aria-hidden="true">›</span>
      </button><small>${escape(row.company)}</small></th>
      <td><span class="spac-status" data-status="${escape(row.status)}">${escape(status)}</span>${row.deal?.target ? `<small>${escape(row.deal.target)}</small>` : ''}</td>
      <td class="spac-deadline spac-mono">${deadline(row)}</td>
      <td class="spac-amount spac-mono">${usd(row.trust_per_share)}</td>
      <td class="spac-amount spac-mono">${usd(row.right?.price)}<small>${escape(row.tickers.right ?? '')}</small></td>
      <td class="spac-amount spac-mono">${usd(row.warrant?.price)}<small>${escape(row.tickers.warrant ?? '')}</small></td>
      <td class="spac-amount spac-mono">${pct(row.hedge?.breakeven_close_prob)}</td>
    </tr><tr class="spac-detail" id="${id}" hidden><td colspan="7"></td></tr>`;
  }

  function mount(host, payload) {
    const stats = payload.summary;
    const health = payload.health;
    const vintage = payload.revision ? ' · Corrected' : health.mode === 'preview' ? ' · Preview' : '';
    host.innerHTML = `<header class="spac-header">
      <div><h1 id="spac-heading">SPAC tracker</h1>
      <p class="spac-muted">Rights, warrants and deal deadlines · Research only · Delayed quotes</p></div>
      <p class="spac-feed-state"><span>Updated ${escape(datetime(payload.generated_at))}${vintage}</span>
        <span>Quote session ${date(health.prices?.session)}</span>
        <span>Borrow ${health.borrow_file?.stale ? 'unknown' : 'from manual CSV'}</span></p>
    </header>
    <dl class="spac-overview">${metric('SPACs', count(stats.spacs))}
      ${metric('SPAC warrants', count(stats.spac_warrants_listed))}
      ${metric('De-SPAC warrants', count(stats.despac_warrants_listed))}
      ${metric('With listed rights', count(stats.spac_rights_listed))}
      ${metric('Signed agreements', count(stats.signed_deals))}
      ${metric('Deadlines within 60 days', count(stats.deadline_lt_60))}
    </dl>
    ${health.prices?.errors || health.prices?.options_errors ? `<p class="spac-muted">Missing observations · ${count(health.prices.errors)} price requests and ${count(health.prices.options_errors)} option chains unavailable. Blank values are unknown.</p>` : ''}
    ${health.edgar_errors ? `<p class="spac-feed-warning">Some SEC records were unavailable during this refresh. Check the filing evidence for individual rows.</p>` : ''}
    <div class="spac-grid"><section class="spac-universe" aria-labelledby="spac-universe">
      <h2 id="spac-universe">Universe</h2>
      <div class="spac-controls">
        <div class="spac-lenses" role="group" aria-label="Security filter">${lenses.map(([key, label]) =>
          `<button type="button" data-spac-lens="${key}" aria-pressed="${key === 'all'}">${label}</button>`).join('')}</div>
        <label class="spac-search"><span class="sr-only">Search the tracker</span><input type="search" placeholder="Ticker, sponsor or target"></label>
        <label><span class="sr-only">Sort SPAC rows</span><select>
          <option value="deadline">Deadline</option><option value="ticker">Ticker</option><option value="breakeven">Break-even</option>
        </select></label>
      </div>
      <p class="spac-result-count spac-muted" role="status"></p>
      <div class="spac-scroll" tabindex="0" role="region" aria-label="SPAC research results">
        <table><thead><tr><th scope="col">SPAC</th><th scope="col">Deal status</th><th scope="col">Deadline</th>
          <th scope="col">Trust/share</th><th scope="col">Right</th><th scope="col">Warrant</th><th scope="col">Hedge B/E</th>
        </tr></thead><tbody></tbody></table>
      </div>
      <div class="spac-page"><button type="button" data-spac-page="-1">Previous</button><span></span><button type="button" data-spac-page="1">Next</button></div>
    </section><aside class="spac-filings" aria-labelledby="spac-filings"><h2 id="spac-filings">Filing changes</h2>
      ${alertRail(payload.alerts)}</aside></div>`;
    const body = host.querySelector('tbody');
    const search = host.querySelector('input');
    const sort = host.querySelector('select');
    const rowsById = new Map(payload.rows.map(row => [`spac-detail-${row.spac_id}`, row]));
    let lens = 'all';
    let page = 0;

    function renderResults(reset) {
      if (reset) page = 0;
      const query = search.value.trim().toLowerCase();
      const rows = payload.rows.filter(row => {
        if ((lens === 'rights' && !row.tickers.right) || (lens === 'warrants' && !row.tickers.warrant) ||
            (lens === 'closed' && row.status !== 'closed')) return false;
        const searchable = [row.ticker, row.company, row.sponsor, row.deal?.target, ...Object.values(row.tickers)].join(' ').toLowerCase();
        return !query || searchable.includes(query);
      });
      rows.sort((a, b) => {
        const order = sort.value === 'breakeven'
          ? (a.hedge?.breakeven_raw ?? Infinity) - (b.hedge?.breakeven_raw ?? Infinity)
          : sort.value === 'deadline'
            ? (a.deadline?.date || '9999').localeCompare(b.deadline?.date || '9999') : 0;
        return order || a.ticker.localeCompare(b.ticker);
      });
      const start = page * pageSize;
      const end = Math.min(rows.length, start + pageSize);
      host.querySelector('.spac-result-count').textContent = rows.length ? `${count(start + 1)}–${count(end)} of ${count(rows.length)}` : 'No matching rows';
      body.innerHTML = rows.length ? rows.slice(start, end).map(rowMarkup).join('') :
        '<tr><td colspan="7" class="spac-muted">No SPACs match these filters.</td></tr>';
      const pagination = host.querySelector('.spac-page');
      pagination.hidden = rows.length <= pageSize;
      pagination.querySelector('span').textContent = `Page ${page + 1} of ${Math.max(1, Math.ceil(rows.length / pageSize))}`;
      pagination.querySelector('[data-spac-page="-1"]').disabled = page === 0;
      pagination.querySelector('[data-spac-page="1"]').disabled = end === rows.length;
    }

    search.addEventListener('input', () => renderResults(true));
    sort.addEventListener('change', () => renderResults(true));
    host.addEventListener('click', event => {
      const button = event.target.closest('button');
      if (!button) return;
      if (button.dataset.spacLens) {
        lens = button.dataset.spacLens;
        host.querySelectorAll('[data-spac-lens]').forEach(item => item.setAttribute('aria-pressed', item === button));
        renderResults(true);
      } else if (button.dataset.spacPage) {
        page += Number(button.dataset.spacPage);
        renderResults(false);
        if (button.disabled) host.querySelector('button[data-spac-page]:enabled')?.focus();
      } else if (button.classList.contains('spac-row-button')) {
        const target = document.getElementById(button.getAttribute('aria-controls'));
        const expanded = button.getAttribute('aria-expanded') === 'true';
        if (!target) return;
        if (!expanded && !target.querySelector('.spac-detail-grid')) {
          target.firstElementChild.innerHTML = rowDetails(rowsById.get(target.id));
        }
        button.setAttribute('aria-expanded', String(!expanded));
        target.hidden = expanded;
      }
    });
    renderResults(true);
  }

  function open(host) {
    if (host.dataset.loaded === 'true' || pending) return;
    pending = fetch('data/spac_tracker.json', {cache: 'no-cache'}).then(response => {
      if (!response.ok) throw new Error(`Tracker HTTP ${response.status}`);
      return response.json();
    }).then(payload => {
      if (payload.schema_version !== 'spac_tracker.v1' || !Array.isArray(payload.rows) ||
          !Array.isArray(payload.alerts) || !payload.health || !payload.summary) throw new Error('Tracker format');
      mount(host, payload);
      host.dataset.loaded = 'true';
    }).catch(() => {
      host.innerHTML = '<h1 id="spac-heading">SPAC tracker</h1><p role="status">The tracker feed is unavailable. Try again after the next refresh.</p>';
    }).finally(() => { pending = null; });
  }

  global.SpacTracker = {open};
})(window);
