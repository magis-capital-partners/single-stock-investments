import {classifyAnnouncement,decode,etDay,parseFeed,plain} from './core.mjs';
import {recordDiscovery} from './discovery-clock.mjs';

export const ISSUER_NEWSROOMS = Object.freeze([
  {ticker:'CIGL', cik:'2001794', url:'https://investors.concordesecurity.com/pressreleases', article:/^https:\/\/investors\.concordesecurity\.com\/pressreleases\/detail\//},
  {ticker:'OPNW', cik:'1104038', url:'https://www.openworld.dev/investors', article:/^https:\/\/www\.globenewswire\.com\/news-release\//},
  {ticker:'YMAT', cik:'1875016', url:'https://ir.j-starholding.com/press-releases-events', article:/^https:\/\/ir\.j-starholding\.com\/pressreleases\/detail\//},
  {ticker:'MDXH', cik:'1872529', url:'https://investors.mdxhealth.com/press-releases-events/', article:/^https:\/\/investors\.mdxhealth\.com\/press_release\/[^/?]+\/$/},
  {ticker:'CETX', cik:'1435064', url:'https://ir.cemtrex.com/news-events/press-releases/rss', article:/^https:\/\/ir\.cemtrex\.com\/news-events\/press-releases\/detail\//, rss:true},
]);

const SPLIT = /reverse[\s-]+(?:stock[\s-]+|share[\s-]+)?split|share consolidation/i;
const DATE = /\b(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2},\s+20\d{2}\b|\b20\d{2}-\d{2}-\d{2}\b/gi;
const noticeKey = item => item.url + ' ' + item.title;

function headline(url, label) {
  const name = url.pathname.split('/').filter(Boolean).at(-1) ?? '';
  return SPLIT.test(label) ? label : name.replace(/\.html?$/i,'').replaceAll('-',' ');
}

export function parseIssuerNewsroom(source, text) {
  const all = source.rss ? parseFeed(text, 'issuer_newsroom') :
    [...text.matchAll(/<a\b[^>]*\bhref=["']([^"']+)["'][^>]*>([\s\S]*?)<\/a>/gi)].map(match => ({
      url: decode(match[1]), title: plain(match[2]), published_at: null,
    }));
  const rows = new Map();
  for (const item of all) {
    let url;
    try { url = new URL(item.url,source.url); } catch { continue; }
    url.hash = '';
    if (url.username || url.password || !source.article.test(url.href)) continue;
    const label = headline(url,item.title).slice(0,400);
    if (!rows.has(url.href) || SPLIT.test(label)) rows.set(url.href, {...item,url:url.href,title:label});
  }
  if (!rows.size) throw new Error('Issuer newsroom has no recognized release links');
  return {link_count:rows.size, notices:[...rows.values()].filter(item=>SPLIT.test(item.title)).slice(0,12)};
}

function headlineTerms(title) {
  const ratio = /\b1\s*[- ]for[- ]\s*(\d+(?:\.\d+)?)\b/i.exec(title);
  // A newsroom headline may omit its action date. Avoid conflating it with
  // another split unless the original release link matches.
  const match = /(?:effective|trading on)\s+((?:[A-Za-z]+ )?\d{1,2},?\s+20\d{2}|20\d{2}-\d{2}-\d{2})/i.exec(title);
  const date = match && [...match[1].matchAll(DATE)][0]?.[0];
  return {ratio:ratio ? Number(ratio[1]) : null, action_day:date && Number.isFinite(Date.parse(date)) ? new Date(date).toISOString().slice(0,10) : null};
}

export async function observeIssuerNewsrooms(env,{fetchDocument,archiveDocument,now=()=>new Date().toISOString(),newsrooms=ISSUER_NEWSROOMS}) {
  return Promise.all(newsrooms.map(async source => {
    const key = 'split_newsroom:' + source.ticker;
    const saved = await env.DB.prepare('SELECT value FROM rs_state WHERE key=?').bind(key).first();
    const previous = saved ? JSON.parse(saved.value) : {};
    if (Date.parse(previous.retry_at) > Date.parse(now())) return previous;
    const write = result => env.DB.prepare('INSERT INTO rs_state VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at')
      .bind(key,JSON.stringify(result),result.checked_at).run();
    try {
      const doc = await fetchDocument(source.url,{maximum:1024*1024});
      if (doc.url !== source.url) throw new Error('Issuer newsroom moved');
      const received = doc.received_at ?? now();
      const parsed = parseIssuerNewsroom(source,new TextDecoder().decode(doc.bytes));
      const known = new Set(previous.seen ?? []);
      const newNotices = parsed.notices.filter(item => !known.has(noticeKey(item)));
      const proof = newNotices.length ? await archiveDocument(doc) : null;
      for (const [index,item] of newNotices.entries()) {
        let terms=headlineTerms(item.title),body_sha256=null;
        if (!terms.action_day && index<2) {
          try {
            const body=await fetchDocument(item.url,{maximum:1024*1024});
            if (body.url!==item.url) throw new Error('Issuer release link moved');
            const stored=await archiveDocument(body);
            const selected=classifyAnnouncement(stored.text,{published_at:item.published_at??received});
            if (selected?.status==='scheduled' &&
                (terms.ratio===null||selected.ratio===terms.ratio)) {
              terms={ratio:selected.ratio,action_day:selected.trading_date??selected.effective_date};
              body_sha256=stored.hash;
            }
          } catch {
            // The dated receipt of the headline is still valid when its body is unavailable.
          }
        }
        await recordDiscovery(env,{
          source:'newsroom:' + source.ticker, url:item.url, source_url:source.url, title:item.title,
          ticker:source.ticker,cik:source.cik,received_at:received,published_at:item.published_at,
          ...terms,source_sha256:proof.hash,body_sha256,
          // Initial observations and pre-existing releases remain visible but
          // cannot win a prospective race on the day we install the monitor.
          baseline:!previous.last_success || Boolean(item.published_at && etDay(item.published_at)<etDay(received)),
        });
      }
      const result = {ticker:source.ticker,url:source.url,status:'ok',checked_at:now(),last_success:received,
        links:parsed.link_count,seen:[...new Set([...parsed.notices.map(noticeKey),...known])].slice(0,80)};
      await write(result);
      return result;
    } catch(error) {
      const checked_at=now(), failures=(previous.failures??0)+1;
      const retry_at=new Date(Date.parse(checked_at)+Math.min(15*60_000,60_000*2**(failures-1))).toISOString();
      const result={...previous,ticker:source.ticker,url:source.url,status:'degraded',checked_at,retry_at,failures,error:error.message};
      await write(result);
      return result;
    }
  }));
}
