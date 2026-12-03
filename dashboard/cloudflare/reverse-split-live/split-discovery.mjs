import {decode, iso, parseFeed} from './core.mjs';
import {nasdaqNoticeTerms, reviewSplitTerms} from './split-review.mjs';

const NASDAQ_HOST = 'www.nasdaqtrader.com';
export const NASDAQ_ECA_URL = 'https://www.nasdaqtrader.com/rss.aspx?feed=currentheadlines&categorylist=105';
export const NYSE_ACTION_URL = 'https://www.nyse.com/api/nyseservice/v1/corpax/?page_size=100';
const SYMBOL = /^[A-Z][A-Z0-9.-]{0,11}$/;
const SPLIT = /reverse[\s-]+(?:stock[\s-]+|share[\s-]+)?split|share consolidation/i;
const LIFECYCLE = /cancel(?:led|ed|lation)|postpon|reschedul|ratio change|correction|update/i;
const decoder = new TextDecoder();

export function permittedExchangeURL(url) {
  return url.href === NASDAQ_ECA_URL || url.href === NYSE_ACTION_URL ||
    (url.hostname === NASDAQ_HOST && url.pathname === '/TraderNews.aspx' && /^\?id=ECA\d{4}-\d{1,4}$/.test(url.search) && !url.hash);
}

export function parseNasdaqAlerts(xml) {
  if (!/\bNASDAQTrader\.com\b/.test(xml) || !/<ndaq:numItems>\d+<\/ndaq:numItems>/i.test(xml)) throw new Error('Unexpected Nasdaq alerts feed');
  // Nasdaq's official RSS still emits http links. Only canonical ECA notice
  // links on the expected hostname are upgraded; no other URLs are followed.
  const normalized = xml.replace(/<link>http:\/\/www\.nasdaqtrader\.com\/TraderNews\.aspx\?id=(ECA\d{4}-\d{1,4})<\/link>/gi,
    '<link>https://www.nasdaqtrader.com/TraderNews.aspx?id=$1</link>');
  const items = parseFeed(normalized, 'nasdaq_eca');
  const expected = Number(/<ndaq:numItems>(\d+)<\/ndaq:numItems>/i.exec(xml)[1]);
  if (items.length !== expected) throw new Error('Nasdaq alert feed is incomplete or its format changed');
  return items.filter(item => permittedExchangeURL(new URL(item.url)) && (SPLIT.test(item.title) || LIFECYCLE.test(item.title)))
    .map(item => ({
      id: new URL(item.url).searchParams.get('id'), url: item.url,
      title: decode(item.title), ticker: /\(([A-Z][A-Z0-9.-]{0,11})\)\s*$/.exec(item.title)?.[1] ?? null,
      published_at: item.published_at, source: 'nasdaq_eca',
    }));
}

export function parseNyseAlerts(json) {
  if (!Array.isArray(json.results) || !Number.isSafeInteger(json.count) ||
      json.count < json.results.length || json.results.length > 100 ||
      (json.count > 0 && json.results.length === 0)) throw new Error('Unexpected NYSE corporate-action listing');
  return json.results.filter(row => row.action_type === 'Reverse Stock Split').map(row => {
    if (typeof row.market_event !== 'string' || !/^[a-z0-9-]{36}$/i.test(row.market_event) ||
        !SYMBOL.test(row.issue_symbol ?? '') || !/^\d{4}-\d{2}-\d{2}$/.test(row.action_date ?? '') || !iso(row.updated_at)) {
      throw new Error('Incomplete NYSE reverse-split listing row');
    }
    return {
      id: row.market_event, ticker: row.issue_symbol, issuer: row.issuer_name ?? null, action_day: row.action_date,
      listing_status: row.action_status, source_updated_at: iso(row.updated_at), source: 'nyse_corporate_actions',
      url: NYSE_ACTION_URL, terms: null,
    };
  });
}

const sources = [
  {key: 'nasdaq_eca', url: NASDAQ_ECA_URL, read: text => parseNasdaqAlerts(text)},
  {key: 'nyse_corporate_actions', url: NYSE_ACTION_URL, read: text => parseNyseAlerts(JSON.parse(text))},
];

export function splitDiscoveryEvidence(db, events, candidates, now) {
  const exchange = Object.fromEntries(sources.map(({key}) => {
    const row = db.prepare('SELECT value FROM rs_state WHERE key=?').get('split_discovery:' + key);
    return [key, row ? JSON.parse(row.value) : null];
  }));
  const nasdaq = exchange.nasdaq_eca;
  const age = Date.parse(now) - Date.parse(nasdaq?.checked_at);
  const current = nasdaq?.status === 'ok' && age >= 0 && age <= 150_000;
  const byId = new Map(candidates.map(candidate => [candidate.id, candidate]));
  for (const event of events) {
    const receivedAge = Date.parse(now) - Date.parse(event.first_seen_at);
    const disclosure = event.issuer_disclosure;
    if (!['scheduled','needs_review'].includes(event.status) || !(receivedAge >= 0 && receivedAge <= 3_600_000)) continue;
    const bound = disclosure && event.status === 'scheduled' && !event.multiple_securities &&
      event.cik === disclosure.cik && event.ticker === disclosure.ticker && event.ratio === disclosure.ratio &&
      event.sources?.some(source => source.sha256 === disclosure.source.sha256);
    const report = reviewSplitTerms(bound ? disclosure : null, current ? nasdaq.alerts : [], now, event.published_at);
    byId.get(event.id).split_review = report;
  }
  const sec = db.prepare("SELECT payload FROM rs_alerts WHERE kind='sec_split_discovery' AND created_at>=? ORDER BY created_at DESC LIMIT 20")
    .all(new Date(Date.parse(now) - 3_600_000).toISOString()).map(row => JSON.parse(row.payload));
  return {mode: 'review_only', sec_alerts: sec, exchange};
}

export async function observeExchangeAlerts(env, {fetchDocument, archiveDocument, now = () => new Date().toISOString()}) {
  const read = async key => {
    const row = await env.DB.prepare('SELECT value FROM rs_state WHERE key=?').bind(key).first();
    return row ? JSON.parse(row.value) : {};
  };
  const write = (key, value) => env.DB.prepare('INSERT INTO rs_state VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at')
    .bind(key, JSON.stringify(value), value.checked_at).run();

  return Promise.all(sources.map(async source => {
    const key = 'split_discovery:' + source.key;
    const previous = await read(key);
    if (Date.parse(previous.retry_at) > Date.parse(now())) return previous;
    try {
      const response = await fetchDocument(source.url, {maximum: 1024 * 1024});
      const feedReceived = now();
      const items = source.read(decoder.decode(response.bytes));
      const old = new Map((previous.alerts ?? []).map(item => [item.id, item]));
      let remaining = 4;
      const alerts = [];
      for (const item of items) {
        const existing = old.get(item.id);
        const unchanged = existing && existing.title === item.title && existing.published_at === item.published_at &&
          existing.source_updated_at === item.source_updated_at && existing.listing_status === item.listing_status &&
          existing.action_day === item.action_day && existing.ticker === item.ticker && existing.issuer === item.issuer;
        if (source.key === 'nyse_corporate_actions') {
          alerts.push(unchanged ? existing : {...item, observed_at: feedReceived});
          continue;
        }
        // Capture the actual notice as well as its RSS clock. Store checked
        // originals once. Failed or pending notice reads carry no terms.
        if (unchanged && existing.sha256) {
          alerts.push(existing);
          continue;
        }
        const observation = {...item, observed_at: unchanged ? existing.observed_at : feedReceived, terms: null};
        if (remaining > 0 && item.ticker) {
          remaining--;
          try {
            const document = await fetchDocument(item.url, {maximum: 1024 * 1024});
            if (document.url !== item.url) throw new Error('Nasdaq alert no longer resolves to the pinned notice');
            const receivedAt = now();
            const archive = await archiveDocument(document);
            observation.sha256 = archive.hash;
            observation.notice_received_at = receivedAt;
            observation.terms = nasdaqNoticeTerms(archive.text, item.ticker);
          } catch {
            observation.notice_pending = true;
          }
        }
        alerts.push(observation);
      }
      const result = {checked_at: now(), status: 'ok', coverage: source.key === 'nasdaq_eca' ? 'current_rss_items' : 'latest_100_public_listing_rows', alerts};
      await write(key, result);
      return result;
    } catch (error) {
      const checkedAt = now();
      const failures = (previous.failures ?? 0) + 1;
      const retryAt = new Date(Date.parse(checkedAt) + Math.min(300_000, 60_000 * 2 ** (failures - 1))).toISOString();
      const result = {...previous, checked_at: checkedAt, status: 'degraded', failures, retry_at: retryAt, error: error.message};
      await write(key, result);
      return result;
    }
  }));
}
