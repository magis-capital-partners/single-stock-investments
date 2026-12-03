import {etDay} from './core.mjs';

const kind = 'split_source_receipt';
const parse = row => JSON.parse(row.payload);
const ms = value => Date.parse(value ?? '');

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

export function discoveryRaces(db, events, at, exchange) {
  const lower = new Date(ms(at) - 2 * 86_400_000).toISOString();
  const observations = db.prepare("SELECT kind,payload FROM rs_alerts WHERE kind IN ('split_source_receipt','sec_split_discovery') AND created_at>=? ORDER BY created_at DESC LIMIT 600")
    .all(lower).map(row => {
      const payload=parse(row);
      return row.kind==='sec_split_discovery' ? {
        ...payload,source:'sec',url:payload.source.url,action_day:payload.trading_date ?? payload.legal_effective_date,
        received_at:payload.received_at, baseline:false,
      } : payload;
    });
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
    const days = new Set([e.trading_date,e.legal_effective_date,e.effective_date].filter(Boolean));
    const links = new Set((e.sources ?? []).map(s=>canonicalURL(s.url)).filter(Boolean));
    const matches = observations.filter(o => {
      if (!(ms(o.received_at) <= ms(at)) || o.ticker && o.ticker!==e.ticker || o.cik && String(o.cik)!==String(e.cik)) return false;
      if (links.has(canonicalURL(o.url))) return true;
      if (o.ticker!==e.ticker || !days.has(o.action_day)) return false;
      return o.source==='nyse_corporate_actions' || o.ratio===e.ratio;
    }).sort((a,b)=>ms(a.received_at)-ms(b.received_at));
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
