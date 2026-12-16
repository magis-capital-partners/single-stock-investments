// A validated publisher page can contain split releases outside the gap for
// which it was fetched. A headline is evidence of discovery, never of terms.
import {readPrnPage} from './prn-sitemap.mjs';
import {publisherInventory} from './publisher-inventory.mjs';
import {publisherArchiveURL,datedArchiveURL} from './publisher-recovery.mjs';
import {recordDiscovery} from './discovery-clock.mjs';

const split = /\breverse[\s-]+(?:(?:stock|share)[\s-]+)?split\b|\bshare[\s-]+(?:consolidation|combination)\b|\bconsolidation of.{0,30}shares\b/i;
export const isSplitHeadline=title=>split.test(title)||/\bstock[\s-]+consolidation\b/i.test(title);
const marker = 'publisher_headlines:v1:';

// Preserve a second-source report even if its linked article is blocked.
// Keep its body job distinct from the RSS job that can supply an excerpt.
export async function recordMarketLead(env,item,{hash,recordEvent,enqueue,sourceURL,now}) {
  const url=item.article_url;
  if(!/^https:\/\//i.test(url||'')||!split.test(item.title)||!(Date.parse(item.published_utc)<=Date.parse(now)))return;
  const published_at=new Date(item.published_utc).toISOString();
  let allowed=true;
  try{sourceURL(url);}catch{allowed=false;}
  const digest=await hash(url),id=allowed?'news:'+digest:'market-news:'+(item.id||digest);
  const known=await env.DB.prepare('SELECT payload FROM rs_events WHERE id=?').bind(id).first();
  if(known&&JSON.parse(known.payload).primary_content_complete!==false)return;
  if(allowed)await enqueue(env,'news',{url,title:item.title,published_at,first_seen_at:now},15,'publisher-article:v2:'+digest);
  if(known)return;
  const bytes=new TextEncoder().encode(JSON.stringify(item)),sha256=await hash(bytes);
  await env.EVIDENCE.put('documents/'+sha256,bytes,{httpMetadata:{contentType:'application/json'}});
  await recordEvent(env,{id,status:'needs_review',reason:'Provider summary requires primary-source and issuer verification',
    discovery_path:'market_news_inventory',primary_content_complete:false,company:item.title,
    first_seen_at:now,published_at,publication_clock:'timestamp',
    ticker:item.tickers?.length===1?item.tickers[0]:null,
    sources:[{url,sha256,representation:'market_news_summary',captured_at:now}]});
}

function validArchiveURL(source,page,date) {
  if(page.url === publisherArchiveURL(source,page.page,date))return true;
  if(source !== 'prnewswire' || !/^[a-f0-9]{64}$/.test(page.recovery_bundle_sha256||''))return false;
  const params = new URL(page.url).searchParams;
  const anchor = {hour:params.get('hour'),date:['year','month','day'].map(k=>params.get(k)).join('-')};
  return page.url === datedArchiveURL(anchor,page.page);
}

export async function scanPublisherPage(env, source, page, {hash, enqueue, recordEvent, now}) {
  const key = 'documents/' + page.sha256;
  const date=source==='globenewswire'
    ? /\[(\d{4}-\d{2}-\d{2}) TO /.exec(decodeURIComponent(page.url))?.[1] : page.oldest.slice(0,10);
  if (!/^[a-f0-9]{64}$/.test(page.sha256) || page.object_key !== key ||
      !validArchiveURL(source,page,date) ||
      !(Date.parse(page.observed_at) <= Date.parse(now))) throw new Error('Invalid publisher page receipt');
  const object = await env.EVIDENCE.get(key);
  if (!object) throw new Error('Missing publisher inventory');
  const bytes = new Uint8Array(await object.arrayBuffer());
  if (bytes.length > 5*1024*1024 || await hash(bytes) !== page.sha256) throw new Error('Publisher inventory checksum mismatch');
  const items = publisherInventory(new TextDecoder().decode(bytes), source, page.url);
  if (items.length !== page.count || items[0].published_at !== page.newest ||
      items.at(-1).published_at !== page.oldest || Date.parse(page.newest) > Date.parse(page.observed_at)+2000)
    throw new Error('Publisher page clock or count mismatch');
  return recordInventoryLeads(env,source,items,page,{hash,enqueue,recordEvent,now});
}

export async function pollPrnSitemap(env,handlers,now) {
  return readPrnPage(env,handlers,(items,page)=>
    recordInventoryLeads(env,'prnewswire',items,page,{...handlers,now:page.observed_at}),now);
}

async function recordInventoryLeads(env,source,items,page,{hash,enqueue,recordEvent,now}) {
  let leads = 0;
  for (const item of items) {
    if (!isSplitHeadline(item.title)&&!/\bstock splits?\b/i.test(item.keywords||'')) continue;
    const digest = await hash(item.url), id = 'news:' + digest;
    const known = await env.DB.prepare('SELECT payload FROM rs_events WHERE id=?').bind(id).first();
    const inventory = {url:page.url, sha256:page.sha256, observed_at:page.observed_at};
    await recordDiscovery(env, {source:'wire:'+source, ...item, received_at:now, inventory, baseline:false});
    if (known && JSON.parse(known.payload).primary_content_complete !== false) continue;
    // A complete article may arrive later. Give it the original clock, not
    // the fetch time, and leave coverage recovery to the full inventory check.
    await enqueue(env, 'news', {...item, first_seen_at:now, discovery_path:'publisher_archive_catchup',
      inventory}, 14, 'publisher-article:v2:'+digest);
    if (known) continue;
    await recordEvent(env, {
      id, status:'needs_review', company:item.title, reason:'Publisher inventory only. Complete article and issuer verification required',
      first_seen_at:now, published_at:item.published_at, publication_clock:'timestamp',
      publication_precision:item.publication_precision, primary_content_complete:false,
      discovery_path:'publisher_inventory', sources:[{url:item.url, representation:'publisher_inventory_headline',
        sha256:page.sha256, inventory_url:page.url, captured_at:page.observed_at}],
    });
    leads++;
  }
  return leads;
}

export async function scanPublisherReceipts(env, handlers, now = new Date().toISOString()) {
  // Include resolved intervals. Their pages can overlap gaps still open for
  // another time of day. Never change a recovery cursor or close a gap here.
  const lower = new Date(Date.parse(now)-30*86400000).toISOString();
  const pages = new Map();
  for (const source of ['prnewswire','globenewswire']) {
    const prefix = 'publisher_recovery:'+source+':';
    const rows = (await env.DB.prepare("SELECT json_extract(value,'$.pages') AS pages,json_extract(value,'$.recovery_bundle_sha256') AS bundle FROM rs_state WHERE key>=? AND key<? ORDER BY key DESC LIMIT 500")
      .bind(prefix+lower,prefix+now).all()).results;
    for (const row of rows) for (const page of JSON.parse(row.pages||'[]')) {
      if (!pages.has(page.sha256)) pages.set(page.sha256,{source,page:{...page,recovery_bundle_sha256:row.bundle}});
    }
  }
  let checked=0, leads=0;
  for (const {source,page} of pages.values()) {
    if (checked>=4) break;
    const key=marker+page.sha256;
    const prior=await env.DB.prepare('SELECT value FROM rs_state WHERE key=?').bind(key).first();
    if (prior) {
      const saved=JSON.parse(prior.value);
      if (saved.complete || Date.parse(saved.retry_at)>Date.parse(now)) continue;
    }
    env.assertCollectorLease?.();
    let receipt;
    checked++;
    try {
      const count=await scanPublisherPage(env,source,page,{...handlers,now});
      leads+=count;
      receipt={complete:true,at:now,leads:count};
    } catch(error) {
      receipt={complete:false,at:now,error:error.message,retry_at:new Date(Date.parse(now)+900000).toISOString()};
      console.error(JSON.stringify({event:'publisher_inventory_review_deferred',source,sha256:page.sha256,...receipt}));
    }
    await env.DB.prepare('INSERT INTO rs_state VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at')
      .bind(key,JSON.stringify(receipt),now).run();
  }
  return {checked,leads};
}
