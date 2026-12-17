import {decode, easternTime, etDay, iso, parseFeed} from './core.mjs';
import {AUTO_TERMS_POLICY, nasdaqNoticeTerms, reviewSplitTerms, verifiedSecSplitTerms} from './split-review.mjs';
import {ISSUER_NEWSROOMS} from './issuer-newsrooms.mjs';
import {discoveryRaces, reconcileDiscovery, recordDiscovery} from './discovery-clock.mjs';
import {announcementSession, displayTiming, sessionEntryCutoff} from './decision-timing.mjs';
import {sessions} from './shadow-core.mjs';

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
  return items.filter(item => permittedExchangeURL(new URL(item.url)) && SPLIT.test(item.title))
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

function freshNasdaqAlerts(nasdaq,now) {
  const age=Date.parse(now)-Date.parse(nasdaq?.checked_at);
  return nasdaq?.status==='ok'&&age>=0&&age<=150_000 ? nasdaq.alerts : [];
}

function reviewCandidate(event,alerts,now,approvalPolicy) {
  const disclosure=event.issuer_disclosure;
  const bound=disclosure && event.status==='scheduled' && !event.multiple_securities &&
    event.cik===disclosure.cik && event.ticker===disclosure.ticker && event.ratio===disclosure.ratio &&
    event.sources?.some(source=>source.sha256===disclosure.source?.sha256);
  const timing=displayTiming(event);
  return reviewSplitTerms(bound?disclosure:null,alerts,now,event.published_at,
    {approvalPolicy, entryDeadline:timing.entry_session_day?timing.entry_deadline:undefined});
}

export async function archiveAutomaticApprovals(env,now) {
  const state=async key=>JSON.parse((await env.DB.prepare('SELECT value FROM rs_state WHERE key=?').bind(key).first())?.value||'null');
  const policy=await state('split_terms_approval_policy');
  if (policy!==AUTO_TERMS_POLICY) return;
  const alerts=freshNasdaqAlerts(await state('split_discovery:nasdaq_eca'),now);
  if (!alerts.length) return;
  const cutoff=new Date(Date.parse(now)-7*86_400_000).toISOString();
  const rows=(await env.DB.prepare("SELECT payload FROM rs_events WHERE first_seen_at>=? ORDER BY first_seen_at DESC LIMIT 60").bind(cutoff).all()).results;
  for (const row of rows) {
    const event=JSON.parse(row.payload), review=reviewCandidate(event,alerts,now,policy);
    if (review.approval_status!=='approved') continue;
    const id=['automatic-split-approval',event.id,review.disclosure.source.sha256,review.exchange_notice.sha256].join(':');
    await env.DB.prepare('INSERT OR IGNORE INTO rs_alerts(id,event_id,created_at,kind,payload) VALUES(?,?,?,?,?)')
      .bind(id,event.id,now,'automatic_split_terms_approval',JSON.stringify(review)).run();
  }
}

export function splitDiscoveryEvidence(db, events, candidates, now) {
  const state = key => {
    const row = db.prepare('SELECT value FROM rs_state WHERE key=?').get(key);
    return row ? JSON.parse(row.value) : null;
  };
  const exchange = Object.fromEntries(sources.map(({key}) => {
    return [key,state('split_discovery:' + key)];
  }));
  const approvalPolicy=state('split_terms_approval_policy');
  const approvalEnabled=approvalPolicy===AUTO_TERMS_POLICY;
  const alerts=freshNasdaqAlerts(exchange.nasdaq_eca,now);
  const archivedNotices=db.prepare(`SELECT payload FROM rs_alerts
    WHERE kind='split_source_receipt' AND created_at>=?
      AND json_extract(payload,'$.source') IN ('nasdaq_eca','nyse_corporate_actions')
    ORDER BY created_at DESC LIMIT 600`).all(new Date(Date.parse(now)-7*86_400_000).toISOString());
  const observedNotices=[...Object.values(exchange).flatMap(source=>source?.alerts??[]),
    ...archivedNotices.map(row=>JSON.parse(row.payload))]
    .filter(notice=>notice.source!=='nasdaq_eca'||notice.terms||SPLIT.test(notice.title??''));
  const byId = new Map(candidates.map(candidate => [candidate.id, candidate]));
  const reportTime = Date.parse(now), dayStart = Date.parse(easternTime(etDay(now)));
  for (const event of events) {
    const received = Date.parse(event.first_seen_at), receivedAge = reportTime - received;
    const candidate=byId.get(event.id);
    const target=candidate?announcementSession(event.published_at):null;
    const carried=target?.kind==='next_session'&&reportTime<sessionEntryCutoff(target.session);
    // A split-day receipt is independent of the original announcement ticket.
    // Recompute it against any corrections, even for releases many days old.
    if (candidate && event.trading_date===etDay(now)) {
      candidate.split_open_sec_terms=receivedAge>=0 && !candidate.duplicate_of
        ? verifiedSecSplitTerms(event,observedNotices,now,{splitOpen:true}) : null;
    }
    if (candidate && event.status==='scheduled' && receivedAge>=0 && (received>=dayStart||carried)) {
      candidate.sec_split_terms=verifiedSecSplitTerms(event,observedNotices,now);
    }
    if (!['scheduled','needs_review'].includes(event.status) || !(receivedAge>=0&&(receivedAge<=3_600_000||carried))) continue;
    if (candidate) candidate.split_review=reviewCandidate(event,alerts,now,approvalPolicy);
  }
  const sec = db.prepare("SELECT payload FROM rs_alerts WHERE kind='sec_split_discovery' AND created_at>=? ORDER BY created_at DESC LIMIT 20")
    .all(new Date(Date.parse(now) - 3_600_000).toISOString()).map(row => JSON.parse(row.payload));
  const newsrooms=ISSUER_NEWSROOMS.map(site=>state('split_newsroom:' + site.ticker) ??
    {ticker:site.ticker,url:site.url,status:'awaiting_first_check'});
  const latest=new Date(Date.parse(now)-86_400_000).toISOString();
  const newsroomAlerts=db.prepare("SELECT payload FROM rs_alerts WHERE kind='split_source_receipt' AND created_at>=? AND json_extract(payload,'$.source') LIKE 'newsroom:%' ORDER BY created_at DESC LIMIT 20")
    .all(latest).map(row=>JSON.parse(row.payload));
  const approvals=db.prepare("SELECT event_id,created_at,payload FROM rs_alerts WHERE kind='automatic_split_terms_approval' AND created_at>=? ORDER BY created_at DESC LIMIT 20")
    .all(latest).map(row=>({...row,payload:JSON.parse(row.payload)}));
  const days=sessions.filter(session=>session.day<=etDay(now)).slice(-2).map(session=>session.day);
  return {mode:approvalEnabled?'automatic_terms_approval':'review_only',approval_enabled:approvalEnabled,
    sec_alerts:sec,exchange,newsfilter:state('split_discovery:newsfilter'),newsrooms,newsroom_alerts:newsroomAlerts,races:discoveryRaces(db,events,now,exchange),
    recent_approvals:approvals,reconciliation:reconcileDiscovery(db,events,days,now)};
}

export function nasdaqPublisherLinks(html) {
  const body=/<div\b[^>]*\bclass=["']newscontentbox2["'][^>]*>([\s\S]*?)<\/div>/i.exec(html)?.[1]||'';
  // Nasdaq also puts the original release in the Resources cell before the body.
  const resources=/<h3\b[^>]*>\s*Resources\s*<\/h3>\s*<ul\b[^>]*>([\s\S]*?)<\/ul>/i.exec(html)?.[1]||'';
  const urls=new Set();
  for(const m of (body+' '+resources).matchAll(/<a\b[^>]*\shref=["'](https:\/\/[^"'\s]+)["'][^>]*>([\s\S]*?)<\/a>/gi)) {
    if(/\bpress release\b/i.test(m[2].replace(/<[^>]*>/g,' ')))urls.add(decode(m[1]));
  }
  return [...urls].slice(0,3);
}

export async function observeExchangeAlerts(env, {fetchDocument, archiveDocument, publisherLead, now = () => new Date().toISOString()}) {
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
          const observation=unchanged ? existing : {...item,observed_at:feedReceived,baseline:!previous.last_success};
          if (!unchanged) await recordDiscovery(env,{...observation,received_at:observation.observed_at,notice_id:item.id});
          alerts.push(observation);
          continue;
        }
        // Capture the actual notice as well as its RSS clock. Store checked
        // originals once. Failed or pending notice reads carry no terms.
        // Revisit unparsed legacy notices once, including notices with a par value change.
        if (unchanged && existing.sha256 && ((existing.terms || existing.terms_parser === 2) && !existing.notice_pending)) {
          alerts.push(existing);
          continue;
        }
        const observation = {...item, observed_at: unchanged ? existing.observed_at : feedReceived, terms: null,
          baseline:unchanged ? existing.baseline : !previous.last_success};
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
            observation.terms_parser = 2;
            if (publisherLead && observation.terms) {
              for (const url of nasdaqPublisherLinks(archive.text)) await publisherLead(url,receivedAt);
            }
            if (observation.terms || LIFECYCLE.test(item.title)) {
              await recordDiscovery(env,{...observation,received_at:observation.observed_at,
                ratio:observation.terms?.ratio,action_day:observation.terms?.trading_date,notice_id:item.id});
            }
          } catch {
            observation.notice_pending = true;
          }
        }
        alerts.push(observation);
      }
      const checked_at=now();
      const result = {checked_at,last_success:checked_at,status:'ok',coverage:source.key === 'nasdaq_eca' ? 'current_rss_items' : 'latest_100_public_listing_rows',alerts};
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
