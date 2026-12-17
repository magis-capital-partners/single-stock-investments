import {easternTime, etDay} from './core.mjs';

const kind = 'split_source_receipt';
const parse = row => JSON.parse(row.payload);
const ms = value => Date.parse(value ?? '');
const splitHeadline=/reverse[\s-]+(?:stock[\s-]+|share[\s-]+)?split|share[\s-]+consolidation/i;

export async function recordDiscovery(env,row) {
  const id = [kind,row.source,row.url,row.source === 'nyse_corporate_actions' ? row.notice_id : row.action_day ?? ''].join(':');
  await env.DB.prepare('INSERT OR IGNORE INTO rs_alerts(id,event_id,created_at,kind,payload) VALUES(?,?,?,?,?)')
    .bind(id,row.notice_id ?? id,row.received_at,kind,JSON.stringify(row)).run();
}

function canonicalURL(url) {
  try {
    const parsed=new URL(url);
    if (parsed.hostname==='rss.globenewswire.com') parsed.hostname='www.globenewswire.com';
    return parsed.origin+parsed.pathname+(parsed.hostname==='www.nasdaqtrader.com'?parsed.search:'');
  } catch { return null; }
}

function discoveryObservations(db, lower, limit) {
  return db.prepare("SELECT kind,payload FROM rs_alerts WHERE kind IN ('split_source_receipt','sec_split_discovery') AND created_at>=? ORDER BY created_at DESC LIMIT ?")
    .all(lower, limit).map(row => {
      const payload=parse(row);
      return row.kind==='sec_split_discovery' ? {
        ...payload,source:'sec',url:payload.source.url,action_day:payload.trading_date ?? payload.legal_effective_date,
        received_at:payload.received_at, baseline:false,
      } : payload;
    }).filter(row=>row.source!=='nasdaq_eca'||row.terms||
      (Number.isFinite(row.ratio)&&row.ratio>1&&row.action_day)||splitHeadline.test(row.title??''));
}

function sameAction(event, row) {
  if (row.ticker && event.ticker && row.ticker !== event.ticker) return false;
  if (row.cik && event.cik && String(row.cik) !== String(event.cik)) return false;
  const link = canonicalURL(row.url);
  if (link && (event.sources ?? []).some(source => canonicalURL(source.url) === link)) return true;
  return Boolean(row.ticker && row.ticker === event.ticker && row.action_day &&
    [event.trading_date, event.legal_effective_date, event.effective_date].includes(row.action_day) &&
    (row.source === 'nyse_corporate_actions' || row.ratio === event.ratio));
}

export function discoveryRaces(db, events, at, exchange) {
  const lower = new Date(ms(at) - 2 * 86_400_000).toISOString();
  const observations = discoveryObservations(db, lower, 600);
  for (const snapshot of Object.values(exchange)) {
    for (const alert of snapshot?.alerts ?? []) {
      observations.push({
        source:alert.source,ticker:alert.ticker,url:alert.url,published_at:alert.published_at,
        received_at:alert.observed_at,action_day:alert.action_day ?? alert.terms?.trading_date,
        ratio:alert.terms?.ratio ?? null,baseline:alert.baseline ?? true,
      });
    }
  }
  return events.filter(e => e.status==='scheduled' && e.ticker && Number.isFinite(ms(e.first_seen_at)) && etDay(e.first_seen_at)===etDay(at)).map(e => {
    const matches = observations.filter(o => ms(o.received_at) <= ms(at) && sameAction(e,o))
      .sort((a,b)=>ms(a.received_at)-ms(b.received_at));
    const earliest=new Map();
    for (const row of matches) if (!earliest.has(row.source)) earliest.set(row.source,row);
    const sources=[...earliest.values()];
    const prospective = sources.filter(row=>!row.baseline);
    return {
      candidate_id:e.id,ticker:e.ticker,observations:sources.map(r=>({
        source:r.source,received_at:r.received_at,published_at:r.published_at ?? null,url:r.url,baseline:r.baseline===true,
      })),
      first_source:prospective.length>=2&&ms(prospective[0].received_at)<ms(prospective[1].received_at) ? prospective[0].source : null,
      margin_seconds:prospective.length>=2 ? (ms(prospective[1].received_at)-ms(prospective[0].received_at))/1000 : null,
    };
  });
}

export function reconcileDiscovery(db, events, days, at) {
  if (!days.length) return [];
  const limit = 1500;
  const observations = discoveryObservations(db, easternTime(days[0]), limit + 1);
  return days.map(day => {
    const notices = observations.filter(row => ms(row.received_at) <= ms(at) &&
      !row.baseline && etDay(row.received_at) === day);
    const seen_by = {issuer: 0, sec: 0, exchange: 0};
    const unmatched = [], matched = new Set();
    for (const row of notices) {
      const channel = row.source === 'sec' ? 'sec' :
        ['nasdaq_eca', 'nyse_corporate_actions'].includes(row.source) ? 'exchange' : 'issuer';
      seen_by[channel]++;
      const found = events.filter(event => sameAction(event, row));
      if (found.length === 1) matched.add(found[0].id);
      else unmatched.push({ticker: row.ticker ?? null, source: row.source, url: row.url,
        title: row.title ?? null, received_at: row.received_at, action_day: row.action_day ?? null,
        reason: found.length ? 'ambiguous_candidate' : 'candidate_missing'});
    }
    const sec = db.prepare('SELECT value FROM rs_state WHERE key=?').get('reconcile:' + day);
    return {day, seen_by, matched_candidates: matched.size, unmatched,
      sec_index_status: sec ? 'archived' : 'awaiting_index', receipt_scope_truncated: observations.length > limit};
  });
}
