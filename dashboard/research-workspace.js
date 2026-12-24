/* Stock research workspace. Presentation only: published economics and authority stay upstream. */
(function (global) {
  'use strict';
  const tabs = [['overview', 'Overview'], ['sources', 'Sources'], ['models', 'Models & KPIs']];
  const states = new Map();
  let current = null;
  global.addEventListener?.('owner-valuations',()=>current?.refreshHeadline?.());
  const number = value => value == null || value === '' || typeof value === 'boolean' || typeof value === 'object' ? null : Number.isFinite(Number(value)) ? Number(value) : null;
  const text = value => String(value ?? '').replace(/_/g, ' ');
  const validTab = value => (global.ResearchReader || current?.pilot) && global.StockOnePager ? global.StockOnePager.validTab(value) : tabs.some(([key]) => key === value) ? value : ['valuation','business','buyback'].includes(value) ? 'models' : value === 'evidence' ? 'sources' : 'overview';
  const pct = value => global.DashboardFormat.percentValue(value);
  const date = value => global.DashboardFormat.date(value,{timeZone:'UTC'});
  const yearLabel = value => number(value)==null?'Unspecified':new Intl.NumberFormat(undefined,{maximumFractionDigits:1}).format(Number(value));
  const gapLabel = value => global.ValuationViz?.forecastGapLabel(value) || text(value);
  function decision(t) { return global.ValuationViz?.decisionOf(t) || t.valuation_decision || {}; }
  function metrics(t, limit = Infinity) {
    const rows = (t.kpi_trends?.metrics || []).filter(m => m.display === true && !m.artifact && !m.stale && !m.composite && m.tier !== 'excluded' && (m.points || []).filter(p => number(p.value) != null).length >= 2);
    const rank = m => (/revenue|fcf|operating_income|volume|contracts|subscription|organic/.test(m.metric || '') ? 0 : 1);
    return rows.slice().sort((a, b) => rank(a) - rank(b)).slice(0, limit);
  }
  function metricValue(m, value) {
    if (number(value) == null) return 'Unavailable';
    // The unit decides. Only a series without one is taken for a fraction by its name.
    if (/^(%|pct|share_pct)$/.test(m.unit || '')) return pct(Number(value));
    if (!m.unit && /margin|yield|roe|roic|ratio/.test(m.metric || '')) return pct(Number(value) * 100);
    const money = /^([a-z]{3})_m$/.exec(m.unit || '');
    if (money) return new Intl.NumberFormat(undefined, { style: 'currency', currency: money[1].toUpperCase(), notation: 'compact', maximumFractionDigits: 2 }).format(value * 1e6);
    return new Intl.NumberFormat(undefined, { notation: Math.abs(value) >= 10000 ? 'compact' : 'standard', maximumFractionDigits: 2 }).format(value) + (m.unit ? ` ${m.unit}` : '');
  }
  const changeText = m => m.yoy_basis === 'percentage_points' ? `${Number(m.growth_latest) > 0 ? '+' : ''}${Number(m.growth_latest).toFixed(1)} points` : pct(Number(m.growth_latest) * 100);
  function sparkline(m, h) {
    const points = (m.points || []).filter(p => number(p.value) != null);
    if (points.length < 2) return '';
    const dates = points.map(p => Date.parse(p.period));
    const dated = dates.every(Number.isFinite) && Math.max(...dates) > Math.min(...dates);
    const lo = Math.min(...points.map(p => Number(p.value))), hi = Math.max(...points.map(p => Number(p.value)));
    const coords = points.map((p, i) => `${8 + (dated ? (dates[i] - Math.min(...dates)) / (Math.max(...dates) - Math.min(...dates)) : i / (points.length - 1)) * 204},${50 - (hi === lo ? 0.5 : (Number(p.value) - lo) / (hi - lo)) * 40}`).join(' ');
    const desc = points.map(p => `${p.period}: ${metricValue(m, p.value)}`).join('; ');
    return `<svg class="rw-spark" viewBox="0 0 220 60" role="img" aria-label="${h.escapeHtml(`${m.label || m.metric}: ${desc}`)}"><title>${h.escapeHtml(desc)}</title><polyline points="${coords}" /></svg>`;
  }
  function sourceLink(ref, h) {
    if (!ref) return '';
    if (global.SourceLinks) return h.linkHtml(global.SourceLinks.reference(ref), 'Source');
    const [path, fragment] = String(ref).split('#', 2);
    const url = /^https?:\/\//i.test(ref) ? ref : `https://github.com/${h.ghRepo || 'magis-capital-partners/single-stock-investments'}/blob/main/${path.split('/').map(encodeURIComponent).join('/')}${fragment ? '#' + encodeURIComponent(fragment) : ''}`;
    return h.linkHtml(url, 'Source');
  }
  function kpis(t, h, limit = Infinity, historical = false) {
    const cleared = new Set(metrics(t));
    const rows = historical ? (t.kpi_trends?.metrics || []).filter(m => !cleared.has(m) && !m.composite && !m.artifact && (m.points || []).filter(p => number(p.value) != null).length >= 2).slice(0,limit) : [...cleared].slice(0,limit);
    if (!rows.length) {
      if (historical) return '<p class="rw-empty">No additional historical KPI series. Cleared series are shown above.</p>';
      const observations = (t.compounder_monitor?.kpi_coverage || []).filter(m => m.status === 'current' && number(m.value) != null).slice(0,limit);
      if (observations.length) return `<div class="rw-kpis">${observations.map(m => `<article class="rw-kpi"><h4>${h.escapeHtml(text(m.kpi_id))}</h4><div class="rw-kpi-number">${new Intl.NumberFormat(undefined,{notation:'compact',maximumFractionDigits:2}).format(Number(m.value))}</div><p>${h.escapeHtml(text(m.unit || 'unit unspecified'))}</p><p class="rw-meta">${h.escapeHtml(date(m.period))} · ${sourceLink(m.source?.ref,h)}</p><p class="rw-meta">Latest observation · trend unavailable</p></article>`).join('')}</div>`;
      return '<p class="rw-empty">No current, comparable KPI series is cleared for display. Operating-driver observations and gaps are retained in Business &amp; KPIs.</p>';
    }
    return `<div class="rw-kpis">${rows.map(m => `<article class="rw-kpi"><h4>${h.escapeHtml(m.label || m.metric)}</h4><div class="rw-kpi-number">${h.escapeHtml(metricValue(m, m.level_latest))}</div>${sparkline(m, h)}<p>${historical ? 'Historical series · not a current signal' : h.escapeHtml(text(m.direction || 'trend unavailable'))}${historical || number(m.growth_latest) == null ? '' : ` · ${changeText(m)} ${h.escapeHtml(m.basis || 'change')}`}</p><p class="rw-meta">${h.escapeHtml(date(m.latest_period))} · ${sourceLink(m.evidence_ref, h)}</p><p class="rw-meta">${h.escapeHtml(m.unit || 'Units not published; see source')}${historical ? (m.stale ? ' · stale' : ' · signal not cleared') : ''}</p><p class="rw-meta">${h.escapeHtml(m.human_summary || '')}</p></article>`).join('')}</div>`;
  }
  function range(t, h) {
    const d = decision(t), values = d.present_value_today_per_share || d.value_per_share || {};
    const price = number(d.price_per_share), low = number(values.low), base = number(values.base), high = number(values.high);
    const quote = v => h.fmtQuote(v, h.quoteUnitsOf(t));
    const zones = t.pricing_analysis?.buy_zones;
    const entries = (!d.calculation_status || d.research_return_available) && zones?.status === 'available' ? (zones.zones || []).filter(z => number(z.price) != null) : [];
    let graphic = '<p class="rw-empty">Value range unavailable. Complete the ownership map and dated economics before using entry thresholds.</p>';
    if (low != null && base != null && high != null && low <= base && base <= high) {
      const nums = [low, base, high, price, ...entries.map(z => Number(z.price))].filter(v => v != null);
      const min = Math.min(...nums), max = Math.max(...nums), span = max - min || Math.abs(max) * .1 || 1;
      const pos = v => min === max ? 50 : 5 + 90 * (v - min) / span;
      graphic = `<div class="rw-ruler" role="img" aria-label="${h.escapeHtml(`Value low ${quote(low)}, base ${quote(base)}, high ${quote(high)}. Price ${quote(price)}.`)}"><div class="rw-ruler-line" style="left:${pos(low)}%;width:${pos(high) - pos(low)}%"></div>${[['low', low], ['base', base], ['high', high]].map(([label, value]) => `<span class="rw-ruler-dot ${label}" style="left:${pos(value)}%"></span>`).join('')}${price == null ? '' : `<span class="rw-ruler-price" style="left:${pos(price)}%" aria-hidden="true"></span>`}${entries.map(z => `<span class="rw-ruler-entry" style="left:${pos(Number(z.price))}%" aria-hidden="true"></span>`).join('')}</div><dl class="rw-range-labels">${[['Low', low], ['Base', base], ['High', high]].map(([label, value]) => `<div><dt>${label}</dt><dd>${quote(value)}</dd></div>`).join('')}</dl>`;
    }
    const ret = global.ValuationViz?.displayReturn(t) || { pct: null, label: 'Forward return', sub: d.forward_return_reason || 'Dated cash flows required' };
    if (ret.source === 'autonomous_research_estimate') {
      const a=t.autonomous_irr;
      ret.sub = `${ret.sub}. Calculated at ${new Intl.NumberFormat(undefined,{maximumFractionDigits:2}).format(a.quote?.value)} ${a.quote?.currency || ''}, observed ${date(a.quote?.as_of)}. The value comparison uses the separate issuer-model price shown above.`;
    }
    return `<section class="rw-value"><div class="rw-value-heading"><h3>Price versus value</h3><span class="rw-meta">${h.escapeHtml(text(d.output_basis || 'basis unavailable'))}${d.provisional ? ' · provisional' : ''}</span></div><div class="rw-price"><span>Price <strong>${quote(price)}</strong></span><span class="rw-meta">${h.escapeHtml(d.dates?.price_as_of ? date(d.dates.price_as_of) : 'Price date missing')} · listing currency</span></div>${graphic}<div class="rw-return"><span>Margin of safety <strong>${pct(d.margin_of_safety_pct?.base)}</strong></span><span>${h.escapeHtml(ret.label || 'Forward return')} <strong>${ret.pct == null ? 'Unavailable' : pct(ret.pct)}</strong>${ret.pct == null ? '' : ` · ${h.escapeHtml(yearLabel(d.horizon_years))}-year horizon`}</span></div><p class="rw-meta">${h.escapeHtml((ret.sub || '').includes('present_value_today') ? 'A present value is not a dated future cash flow; forward return is unavailable.' : ret.sub || '')}</p><p class="rw-meta">Model ${h.escapeHtml(date(d.dates?.model_as_of))} · Facts ${h.escapeHtml(date(d.dates?.latest_fact_as_of))} · Price ${h.escapeHtml(date(d.dates?.price_as_of))}</p>${entries.length ? `<p class="rw-meta">Research entry thresholds · owner review required: ${entries.map(z => `${h.escapeHtml(z.label)} ≤ ${quote(z.price)}`).join(' · ')}</p>` : ''}</section>`;
  }
  function scenarios(t, h) {
    const d = decision(t), bridge = d.calculation_status ? null : t.compounder_monitor?.tci_return_bridge;
    const published = (d.research_return_available ?? d.return_publishable) ? d.forward_return_at_price_pct : null;
    const automatic = !d.calculation_status && t.autonomous_irr?.status === 'available' ? t.autonomous_irr : null;
    const rows = [['Bear', 'low', 'bear'], ['Base', 'base', 'base'], ['Bull', 'high', 'bull']].map(([label, key, research]) => ({label, value: number(published?.[key] ?? automatic?.forward_irr_pct?.[key] ?? (!published ? bridge?.scenarios?.[research]?.exact_irr_pct : null))}));
    if (!rows.some(r => r.value != null)) return '<p class="rw-empty">Scenario returns are unavailable until dated forward economics are supplied.</p>';
    const research = !published, horizon = research ? (automatic?.horizon_years || bridge?.horizon_years) : d.horizon_years;
    const min = Math.min(0, ...rows.filter(r => r.value != null).map(r => r.value)), max = Math.max(0, ...rows.filter(r => r.value != null).map(r => r.value));
    const span = max - min || 1, zero = 100 * (0 - min) / span;
    return `<section class="rw-scenarios"><h3>${automatic && !published ? 'Automatic research IRR scenarios' : research ? 'Research scenario diagnostic' : 'Forward-return scenarios'}</h3><p class="rw-meta">${h.escapeHtml(yearLabel(horizon))}-year horizon · percent per year${research ? ' · research only; capital action blocked' : ''} · ${h.escapeHtml(date(research ? (automatic?.as_of || bridge?.model_as_of) : d.dates?.model_as_of))}</p>${rows.map(r => `<div class="rw-scenario"><span>${r.label}</span><div class="rw-scenario-track">${r.value == null ? '' : `<span style="left:${Math.min(zero, 100 * (r.value - min) / span)}%;width:${100 * Math.abs(r.value) / span}%"></span>`}</div><strong>${pct(r.value)}</strong></div>`).join('')}</section>`;
  }
  function status(t,h) {
    const d = decision(t), committee = t.valuation_workbench?.committee || {}, e = h.escapeHtml;
    const meta = global.ValuationViz?.modelLevelMeta(d.model_level,d.status) || {label:text(d.model_level || d.status || 'unmodeled'),cls:'badge-warn'};
    const owner = committee.owner_status || 'pending';
    const held = t.owned?.role === 'long'
      ? `<span>Held <strong>${e((t.owned.accounts || []).map(a => a.label).filter(Boolean).join('; ') || 'owned')}</strong></span>`
      : '';
    const shortOption = (t.owned?.short_options || []).length
      ? `<span>Short option <strong>${e(t.owned.short_options.map(o => `${o.side} ${o.right} strike ${o.strike} exp ${o.expiry}`).join('; '))}</strong></span>`
      : '';
    return `<div class="rw-status"><span>Stance <strong>${e(t.classification?.stance || 'unassigned')}</strong></span>${held}${shortOption}${t.human_review?.approved_stance ? `<span>Owner stance <strong>${e(t.human_review.approved_stance)}</strong></span>` : ''}<span>Model <strong class="badge ${meta.cls}">${e(meta.label)}</strong></span><span>IRR <strong>${d.calculation_status ? (d.research_return_available ? 'Same model as PV' : 'Withheld') : t.autonomous_irr?.status === 'available' ? 'Automatic estimate available' : t.autonomous_irr ? 'Automatic data retry' : t.irr_readiness?.status === 'ready' ? 'Ready' : 'Inputs or review missing'}</strong></span><span>Owner <strong>${e(text(owner))}</strong></span></div>`;
  }
  function automaticIRR(t,h) {
    const a=t.autonomous_irr,e=h.escapeHtml;
    if (!a) return '';
    if (a.status!=='available') return `<section class="rw-value"><h3>Automatic research IRR · collecting inputs</h3><p>${e((a.blockers||[]).join('; '))}</p><p class="rw-meta">Retries on the next scheduled run. No human approval is required.</p></section>`;
    const assumptions=Object.entries(a.assumptions||{}).map(([k,v])=>`<li><strong>${e(text(k))}</strong>: ${e(typeof v==='object'?Object.entries(v).map(([c,n])=>`${c}: ${n}`).join(' · '):String(v))}</li>`).join('');
    const refs=[...new Set((a.source_refs||[]).map(p=>p.source_url).filter(Boolean))];
    const flows=a.forward_cashflow_schedule||{};
    const rows=(flows.base||[]).map((p,i)=>`<tr><td>${e(p.date)}</td>${['low','base','high'].map(k=>`<td>${new Intl.NumberFormat(undefined,{maximumFractionDigits:2}).format(flows[k]?.[i]?.amount_per_share)}</td>`).join('')}</tr>`).join('');
    return `<section class="rw-value"><div class="rw-value-heading"><h3>Automatic research IRR</h3><span class="rw-meta">${e(text(a.model_route))} · ${e(a.method_version)}</span></div>${(a.warnings||[]).length?`<p class="rw-meta">${e(a.warnings.join(' '))}</p>`:''}<p>Bear <strong>${pct(a.forward_irr_pct?.low)}</strong> · Base <strong>${pct(a.forward_irr_pct?.base)}</strong> · Bull <strong>${pct(a.forward_irr_pct?.high)}</strong></p><p class="rw-meta">7-year scenarios · research estimates from versioned rules · no human approval queue</p><p>Purchase price ${new Intl.NumberFormat(undefined,{maximumFractionDigits:2}).format(a.quote?.value)} ${e(a.quote?.currency||'')} · ${e(date(a.quote?.as_of))} · ${sourceLink(a.quote?.source_url,h)}</p><p class="rw-meta">Financial period ${e(date(a.latest_fact_as_of))}. Automatic refresh ${e(date(a.as_of))}.</p><details class="rw-section"><summary>Assumptions, cash flows, sources &amp; entry prices</summary><ul>${assumptions}</ul><div style="overflow-x:auto"><table class="component-table"><thead><tr><th>Date</th><th>Bear</th><th>Base</th><th>Bull</th></tr></thead><tbody>${rows}</tbody></table></div><p class="rw-meta">Per share in ${e(a.quote?.currency||'listing currency')}; final cash flow includes terminal sale proceeds.</p><p>${(a.buy_prices||[]).map(z=>`${e(z.hurdle_pct)}% hurdle: ${new Intl.NumberFormat(undefined,{maximumFractionDigits:2}).format(z.price)}`).join(' · ')}</p><p>${refs.map(ref=>sourceLink(ref,h)).join(' · ')}${a.fx?.source_url?' · FX '+sourceLink(a.fx.source_url,h):''}</p></details></section>`;
  }
  function sharedForecast(t,h) {
    return sharedForecastBody(t,h)+(global.ValuationViz?.renderEconomicDiagnostics?.(t,h)||'');
  }
  function sharedForecastBody(t,h) {
    let f=t.shared_forecast; const e=h.escapeHtml, d=decision(t);
    if (!f) return '';
    if (f.status==='available' && d.calculation_status && !d.research_return_available) f={...f,status:'sync_gap',
      forward_irr_pct:{low:null,base:null,high:null},buy_prices:[],gaps:[{code:d.calculation_reason||'completed_session_quote_missing'}]};
    const fmt=v=>number(v)==null?'Unavailable':new Intl.NumberFormat(undefined,{maximumFractionDigits:2}).format(Number(v));
    const gaps=[...new Set((f.gaps||[]).map(g=>`${g.component_id ? g.component_id+': ' : ''}${gapLabel(g.code)}`))];
    const flows=f.forward_cashflow_schedule||{};
    const dates=[...new Set(Object.values(flows).flat().map(p=>p.date))].sort();
    const rows=dates.map(d=>`<tr><td>${e(d)}</td>${['low','base','high'].map(c=>`<td>${fmt((flows[c]||[]).filter(p=>p.date===d).reduce((a,p)=>a+Number(p.amount_per_share),0))}</td>`).join('')}</tr>`).join('');
    const refs=[...new Set((f.source_refs||[]).map(p=>p.ref||p.source_url).filter(Boolean))];
    return `<section class="rw-value"><div class="rw-value-heading"><h3>${f.model_basis==='automatic_operating_first_pass'?'Automatic first-pass valuation':'One valuation forecast'}</h3><span class="rw-meta">${e(f.method_version)}</span></div><p>${f.status==='available'?'PV, forward IRR and entry prices reconcile to the same forecast.':e(gaps.join('; ')||'Forecast inputs unavailable.')}</p>${(f.warnings||[]).length?`<p class="rw-meta">${e(f.warnings.join(' '))}</p>`:''}<p>Bear <strong>${pct(f.forward_irr_pct?.low)}</strong> · Base <strong>${pct(f.forward_irr_pct?.base)}</strong> · Bull <strong>${pct(f.forward_irr_pct?.high)}</strong></p><p class="rw-meta">Forecast ${e(date(f.model_as_of))} · purchase price ${fmt(f.quote?.value)} ${e(f.quote?.currency||'')} on ${e(date(f.quote?.as_of))} · calculated ${e(date(f.as_of))}</p><p class="rw-meta">Financial inputs ${e(date(f.financial_period))} · share basis ${e(date(f.market_sync?.share_basis_as_of))} · ${f.market_sync?.status==='verified'?'Listing, currency and split history verified':'Source consistency checks incomplete'}</p><p class="rw-meta">Incomplete models stay withheld. Publication and owner approval are separate.</p><details class="rw-section"><summary>Cash flows, assumptions, sources and buy prices</summary><p>${e(f.settlement_policy||'')}</p><ul>${(f.model_assumptions||[]).map(a=>`<li>${e(text(a.id))}: ${e(a.values?JSON.stringify(a.values):String(a.value))} · ${e(a.rationale||'')}</li>`).join('')}</ul><p class="rw-meta">Required return by case: ${['low','base','high'].map(c=>`${c} ${pct(f.required_return_pct?.[c])}`).join(' · ')}. Different component rates remain in the component schedules.</p><div style="overflow-x:auto"><table class="component-table"><thead><tr><th>Cash-flow date</th><th>Bear</th><th>Base</th><th>Bull</th></tr></thead><tbody>${rows}</tbody></table></div><p>${(f.buy_prices||[]).map(z=>`${e(z.hurdle_pct)}% hurdle: ${fmt(z.prices?.base)}`).join(' · ')}</p><p>${refs.map(ref=>sourceLink(ref,h)).join(' · ')} · ${sourceLink(f.source_model_ref,h)}</p><p class="rw-meta">Forecast reference ${e(f.forecast_hash||'unavailable')} · ${f.reconciliation?.passed?'Calculation reconciled':'Incomplete calculation'}</p></details></section>`;
  }
  function irrReadiness(t,h) {
    if (t.shared_forecast) return sharedForecast(t,h);
    const readiness = t.irr_readiness, e = h.escapeHtml;
    if (t.autonomous_irr) return automaticIRR(t,h) + (readiness?.requirements ? `<details class="rw-section"><summary>Separate issuer-valuation checklist · ${readiness.blocked_count||0} open checks</summary>${irrReadiness({...t,autonomous_irr:null},h)}</details>` : '');
    if (!readiness?.requirements) return '<p class="rw-empty">IRR checklist unavailable. A model label alone does not establish return readiness.</p>';
    const requirements = readiness.requirements, completed = requirements.filter(r=>r.status === 'ready').length;
    const gaps = requirements.filter(r=>r.status !== 'ready');
    return `<section class="rw-irr-checklist"><div class="rw-value-heading"><h3>What is missing for an IRR?</h3><span class="rw-meta">${completed} of ${requirements.length} checks complete · ${e(date(readiness.as_of))}</span></div><div class="rw-irr-progress" role="img" aria-label="${completed} of ${requirements.length} IRR checks complete">${requirements.map(r=>`<span class="${r.status==='ready'?'complete':'missing'}" title="${e(r.label)}: ${r.status==='ready'?'complete':'missing'}"></span>`).join('')}</div><p>${e(readiness.next_action || '')}</p><p class="rw-meta">${readiness.diagnostic_math_complete ? 'A numerical scenario sensitivity exists; underwriting and publication checks still apply.' : 'No complete numerical scenario sensitivity is available.'}</p><details class="rw-section"><summary>${gaps.length ? `${gaps.length} missing checks` : 'All checks complete'} · view evidence and next steps</summary><ol class="rw-irr-steps">${requirements.map(r=>`<li><strong>${r.status==='ready'?'Complete':'Missing'} · ${e(r.label)}</strong>${r.status==='ready'?'':`<p>${e(r.next_action)}</p>`}<span class="rw-meta">${sourceLink(r.source_ref,h)}</span></li>`).join('')}</ol></details>${t.return_claim_audit ? `<details class="rw-section"><summary>Earlier return claim · audit only</summary><p class="rw-meta">${e(t.return_claim_audit.reason)}</p><p>${e(t.return_claim_audit.original_thesis)}</p></details>` : ''}</section>`;
  }
  function classificationAudit(t,h) {
    const audit = t.classification_audit, e = h.escapeHtml;
    if (!audit || !(audit.confirmed_count || audit.review_count)) return '';
    const rows = [...(audit.confirmed || []).map(r=>({...r,label:'Confirmed · corrected'})), ...(audit.needs_review || []).map(r=>({...r,label:'Needs source review'}))];
    return `<p class="rw-meta">${Number(audit.confirmed_count) || 0} confirmed corrections · ${Number(audit.review_count) || 0} review candidates. Review candidates are not established errors. Wrong-issuer attributions are excluded from ownership signals.</p><ol class="rw-irr-steps">${rows.map(r=>`<li><strong>${e(r.label)} · ${e(text(r.fund_id))} · ${e(r.quarter)}</strong><p>${e(r.reason)}</p>${r.source_url ? sourceLink(r.source_url,h) : ''}</li>`).join('')}</ol>`;
  }
  function friendlyAction(value) {
    const raw = String(value || 'Review primary evidence and establish a dated valuation.');
    if (/Replace stale or unbound|Refresh.*isolated/i.test(raw)) return 'Update the independent review with the latest evidence.';
    if (/Complete.*hash-bound|isolated outputs/i.test(raw)) return 'Complete the independent review documents.';
    if (/Freeze the evidence packet/i.test(raw)) return 'Prepare the evidence and assign independent reviewers.';
    if (/Gather.*primary evidence|proof-complete component/i.test(raw)) return 'Collect the primary sources and complete the valuation model.';
    return raw;
  }
  function overview(t, h) {
    const d = decision(t), committee = t.valuation_workbench?.committee || {}, e = h.escapeHtml;
    const meta = global.ValuationViz?.modelLevelMeta(d.model_level, d.status) || {label: text(d.model_level || d.status || 'unmodeled'), cls:'badge-warn'};
    const owner = committee.owner_status || 'pending';
    const falsifiers = t.valuation_workbench?.valuation?.monitoring?.falsifiers || [];
    const risk = falsifiers[0];
    const riskText = typeof risk === 'string' ? risk : risk?.falsifier || risk?.metric || t.investment_committee?.strongest_dissent || 'No falsifier recorded. Review the thesis and evidence gaps.';
    const changes = (h.developments || []).slice(0, 3);
    const blockers = [...new Set([d.decision_eligibility?.reason || d.model_level_reason, ...(t.pricing_analysis?.buy_zones?.blockers || []).slice(0,1)].filter(Boolean))];
    if (t.shared_forecast) {
      const f=t.shared_forecast;
      return `<section class="rw-next"><div><h3>Automatic valuation refresh</h3><p>${e(d.research_return_available?'The shared forecast is published. Quotes and calculations refresh automatically.':gapLabel(d.calculation_reason)||'Complete the dated issuer forecast.')}</p></div><button type="button" data-rw-go="valuation">View calculation</button></section>${range(t,h)}${sharedForecast(t,h)}<section><h3>Operating pulse</h3>${kpis(t,h,3)}</section>`;
    }
    if (t.autonomous_irr) {
      const a=t.autonomous_irr;
      return `<section class="rw-next"><div><h3>Automatic research refresh</h3><p>${e(a.status==='available'?'Estimate published. Next collection and calculation run automatically.':(a.blockers||[]).join('; '))}</p><p class="rw-meta">No human approval queue · ${e(date(a.as_of))}</p></div><button type="button" data-rw-go="valuation">IRR calculation</button></section>${automaticIRR(t,h)}<details class="rw-section"><summary>Separate issuer valuation and capital workflow</summary>${overview({...t,autonomous_irr:null},h)}</details>`;
    }
    return `<section class="rw-next"><div><h3>Next action</h3><p>${e(friendlyAction(d.next_action || d.next_gap_question))}</p>${blockers.length ? `<p class="rw-meta">${e(blockers.join(' '))}</p>` : ''}</div><button type="button" data-rw-go="evidence">Review evidence${Number(d.critical_gap_count) > 0 ? ` · ${Number(d.critical_gap_count)} critical` : ''}</button></section>${t.human_review?.override_reason ? `<p class="rw-review"><strong>Owner review:</strong> ${e(t.human_review.override_reason)}</p>` : ''}${range(t,h)}<div class="rw-overview-bottom"><section><div class="rw-value-heading"><h3>Operating pulse</h3><button type="button" class="rw-text-button" data-rw-go="business">All KPIs</button></div>${kpis(t,h,3)}</section><section class="rw-brief"><h3>What breaks the case</h3><p>${e(riskText)}</p><h3>Recent changes</h3>${changes.length ? `<ol class="rw-timeline">${changes.map(row => `<li><time>${e(row.date || 'Undated')}</time><span>${row.url ? h.linkHtml(row.url,row.label) : e(row.label || '')}</span></li>`).join('')}</ol>` : '<p class="rw-empty">No dated developments recorded.</p>'}</section></div>`;
  }
  function section(label, html, open = false) { return html ? `<details class="rw-section"${open ? ' open' : ''}><summary>${label}</summary><div class="rw-section-body">${html}</div></details>` : ''; }
  function compactOverview(t, h) {
    const e=h.escapeHtml;
    const risks=t.valuation_workbench?.valuation?.monitoring?.falsifiers || [];
    const risk=risks[0];
    const riskText=typeof risk==='string'?risk:risk?.falsifier||risk?.metric||t.investment_committee?.strongest_dissent;
    const changes=(h.developments||[]).filter(r=>r.label && !/unverified issuer|automatic repair|pending refresh/i.test(r.label)).slice(0,2);
    return `${global.BuybackViz?.renderSummary?.(t)||''}<div class="rw-overview-bottom"><section><h3>Key operating metrics</h3>${kpis(t,h,3)}<button type="button" class="rw-text-button" data-rw-go="models">All models &amp; KPIs</button></section><section class="rw-brief"><h3>Recent developments</h3>${changes.length?`<ul>${changes.map(r=>`<li>${r.url?h.linkHtml(r.url,r.label):e(r.label)} <span class="rw-meta">${e(r.date||'Undated')}</span></li>`).join('')}</ul>`:'<p class="rw-empty">No verified recent development recorded.</p>'}<h3>Main open question</h3><p>${e(riskText||'Review the company sources to establish the key thesis risk.')}</p></section></div><section data-company-library="summary"></section>`;
  }
  function normalize(panel) {
    if (panel.dataset?.onePager === 'true') return;
    panel.querySelectorAll('details[data-buyback-detail]').forEach(el => { if (!el.dataset.rwInitialized) { el.open = false; el.dataset.rwInitialized = 'true'; } });
    // Workbench's nested tab system becomes a single, fully retained audit document.
    panel.querySelectorAll('.workbench-tabs').forEach(el => el.remove());
    panel.querySelectorAll('[data-workbench-page]').forEach(el => {
      el.classList.remove('workbench-page'); el.classList.add('rw-audit-page');
      el.removeAttribute('role'); el.removeAttribute('aria-labelledby');
      const title = document.createElement('h4'); title.textContent = text(el.dataset.workbenchPage); el.removeAttribute('data-workbench-page'); el.prepend(title);
    });
    // Only the tab's section disclosures remain collapsible; evidence inside is readable in one layer.
    [...panel.querySelectorAll('details')].reverse().forEach(el => {
      if (el.closest('[data-company-library]')) return;
      if (!el.parentElement.closest('details')) return;
      const replacement = document.createElement('section');
      [...el.attributes].forEach(a => { if (a.name !== 'open') replacement.setAttribute(a.name,a.value); });
      const summary = el.querySelector(':scope > summary');
      if (summary) { const heading = document.createElement('h4'); heading.textContent = summary.textContent; summary.replaceWith(heading); }
      replacement.append(...el.childNodes); el.replaceWith(replacement);
    });
    panel.querySelectorAll('img').forEach(img => { img.loading = 'lazy'; });
  }
  function scrollToTarget(root, target) {
    for(let parent=target.parentElement;parent&&parent!==root;parent=parent.parentElement) if(parent.tagName==='DETAILS') parent.open=true;
    if (matchMedia('(max-width:720px)').matches) { target.scrollIntoView({block:'start'}); return; }
    const header = root.querySelector('.rw-header');
    root.scrollTo({top:Math.max(0,target.getBoundingClientRect().top - root.getBoundingClientRect().top + root.scrollTop - (header?.offsetHeight || 0)),behavior:'instant'});
  }
  function mount(root, t, h, renderers, options = {}) {
    global.StockOnePager?.destroy(root);
    global.StockPerformance?.destroy(root);
    global.StockSummary?.destroy(root);
    const pilot = !!global.StockOnePager?.isPilot(t);
    const reader = global.ResearchReader;
    const tabList = reader ? reader.orderedTabs(global.StockOnePager.tabs) : pilot ? global.StockOnePager.tabs : tabs;
    const resolveTab = reader || pilot ? global.StockOnePager.validTab : value => tabs.some(([key]) => key === value) ? value : ['valuation','business','buyback'].includes(value) ? 'models' : value === 'evidence' ? 'sources' : 'overview';
    root._rwObserver?.disconnect();
    const previous = current?.ticker === t.ticker ? current : null;
    const saved = states.get(t.ticker) || {tab:'overview', scroll:{}};
    const requested = options.tab || previous?.tab || saved.tab;
    const initial = resolveTab(requested);
    current = {ticker:t.ticker, tab:initial, root, activate:null, pilot};
    root.classList.add('research-workspace');
    root.classList.toggle('rw-pilot', !!reader || pilot);
    root.innerHTML = `<header class="rw-header">${reader ? reader.header(t,h) : h.escapeHtml(t.company)}<nav class="rw-tabs" role="tablist" aria-label="Stock research">${tabList.map(([id,label]) => `<button type="button" id="rw-tab-${id}" role="tab" data-rw-tab="${id}" aria-controls="rw-panel-${id}" aria-selected="false" tabindex="-1">${label}</button>`).join('')}</nav></header>${tabList.map(([id]) => `<section class="rw-panel" id="rw-panel-${id}" role="tabpanel" aria-labelledby="rw-tab-${id}" hidden></section>`).join('')}<p class="rw-sr" aria-live="polite" data-rw-announcement></p>`;
    // A refreshed private study should not reset the selected scenario, tab or scroll.
    if (reader) current.refreshHeadline=()=>{
      const headline=root.querySelector('.rl-headline');
      if (!headline?.isConnected) return;
      const template=root.ownerDocument.createElement('template');
      template.innerHTML=reader.header(t,h);
      headline.replaceWith(template.content.querySelector('.rl-headline'));
    };
    const rendered = new Set();
    const activate = (value, focus = false, route = true) => {
      const id = resolveTab(value), state = states.get(t.ticker) || saved;
      if (current.tab && rendered.has(current.tab)) state.scroll[current.tab] = root.scrollTop;
      current.tab = id; state.tab = id; states.set(t.ticker,state);
      root.querySelectorAll('[data-rw-tab]').forEach(btn => { const selected = btn.dataset.rwTab === id; btn.setAttribute('aria-selected',String(selected)); btn.tabIndex = selected ? 0 : -1; if (selected && focus) btn.focus(); });
      root.querySelectorAll('.rw-panel').forEach(panel => { panel.hidden = panel.id !== `rw-panel-${id}`; });
      const panel = root.querySelector(`#rw-panel-${id}`);
      if (!rendered.has(id)) {
        panel.dataset.onePager = String(!!reader || pilot);
        panel.innerHTML = pilot ? global.StockOnePager.render(id,t,h,renderers) : reader ? reader.partial(id,t,h,renderers) : id === 'overview' ? compactOverview(t,h) : id === 'sources' ? '<section data-company-library="sources"></section>' : `<section class="company-models" data-company-models></section><section data-company-commodities></section>${section('Company valuation & assumptions',renderers.valuation?.() || '')}${section('Operating KPI history',renderers.business?.() || '')}<h3>Models &amp; supporting data</h3><section data-company-library="models"></section>${section('Research and decision history',renderers.evidence?.() || '')}`;
        normalize(panel);
        if (state.open?.[id]) panel.querySelectorAll(':scope > details').forEach(el => { el.open = state.open[id].includes(el.querySelector(':scope > summary')?.textContent); });
        rendered.add(id); options.afterRender?.(id,panel);
        panel.querySelectorAll('[data-company-library]').forEach(host=>global.CompanyResearch?.mount(host,host.dataset.companyTicker||t.ticker,{events:host.dataset.companyLibrary==='sources'?reader?.events(t,h):null,summary:host.dataset.companyLibrary==='summary',models:host.dataset.companyLibrary==='models',brief:pilot&&host.dataset.companyLibrary==='summary',archive:host.dataset.archiveCutoff?{cutoff:host.dataset.archiveCutoff,cik:host.dataset.archiveCik,excludedCik:host.dataset.archiveExcludedCik}:null}));
        panel._afterResearchRender=()=>options.afterRender?.(id,panel);
        if(pilot)global.StockOnePager.hydrate(panel,t,h,renderers,id);
        else reader?.hydrate(panel,t,h,id);
        global.StockPerformance?.mount(panel,t,h);
      }
      if (id === 'overview' && global.StockSummary) {
        let overview = panel.querySelector('[data-stock-summary]');
        if (!overview) {
          overview = document.createElement('section');
          overview.className = 'stock-summary';
          overview.dataset.stockSummary = '';
          panel.prepend(overview);
        }
        global.StockSummary.mount(overview,t,h);
      }
      root.scrollTop = state.scroll[id] || 0;
      root.querySelector('[data-rw-announcement]').textContent = `${t.display_ticker || t.ticker}: ${tabList.find(([key]) => key === id)[1]}`;
      if (route) options.onTab?.(id);
    };
    current.activate = activate;
    reader?.bind(root,tabList,activate);
    root.addEventListener('click', handleClick);
    root.addEventListener('keydown', handleKeys);
    function handleClick(event) {
      const control = event.target.closest('[data-rw-tab], [data-rw-go], [data-open-two-phase]');
      if (control && root.contains(control)) {
        activate(control.hasAttribute('data-open-two-phase') ? 'business' : control.dataset.rwTab || control.dataset.rwGo, false);
        if(control.dataset.rlMetric){
          const panel=root.querySelector('#rw-panel-financials');
          reader?.focusMetric(panel,t,control.dataset.rlMetric,'quarter');
          panel.querySelector('[data-stock-research-tools]')?.dispatchEvent(new CustomEvent('research-metric',{detail:control.dataset.rlMetric}));
          root.scrollTop=0;
        }
        if (control.hasAttribute('data-open-two-phase')) { const target = root.querySelector('#two-phase-watch'); if (target) { for(let el=target;el;el=el.parentElement)if(el.tagName==='DETAILS')el.open=true; scrollToTarget(root,target); } }
      }
    }
    function handleKeys(event) {
      const tab = event.target.closest('[data-rw-tab]'); if (!tab) return;
      const index = tabList.findIndex(([id]) => id === tab.dataset.rwTab);
      const next = event.key === 'ArrowRight' ? (index+1)%tabList.length : event.key === 'ArrowLeft' ? (index+tabList.length-1)%tabList.length : event.key === 'Home' ? 0 : event.key === 'End' ? tabList.length-1 : null;
      if (next != null) { event.preventDefault(); activate(tabList[next][0],true); }
    }
    // Root is reused across selections; remove old delegated listeners before attaching a new mount.
    if (root._rwCleanup) root._rwCleanup();
    root._rwCleanup = () => { root.removeEventListener('click',handleClick); root.removeEventListener('keydown',handleKeys); };
    activate(initial,false,false);
    let pending = false;
    root._rwObserver = new MutationObserver(() => {
      if (pending) return;
      pending = true;
      queueMicrotask(() => { root.querySelectorAll('.rw-panel').forEach(normalize); pending = false; });
    });
    root._rwObserver.observe(root, { childList: true, subtree: true });
    return current;
  }
  global.ResearchWorkspace = {number, status, metrics, metricValue, friendlyAction, scrollToTarget, range, scenarios, kpis, section, overview, normalize, mount, validTab, activeTab:()=>current?.tab || 'overview', activate:(tab)=>current?.activate(tab), rememberScroll:()=>{ if(current?.root.querySelector('.rw-panel:not([hidden])')){ const state=states.get(current.ticker); if(state) { state.scroll[current.tab]=current.root.scrollTop; state.open ||= {}; state.open[current.tab]=[...current.root.querySelectorAll('.rw-panel:not([hidden]) > details[open] > summary')].map(el=>el.textContent); } } }};
  global.ResearchWorkspace.irrReadiness = irrReadiness;
  global.ResearchWorkspace.classificationAudit = classificationAudit;
  if (typeof module !== 'undefined') module.exports = global.ResearchWorkspace;
})(typeof window !== 'undefined' ? window : globalThis);
