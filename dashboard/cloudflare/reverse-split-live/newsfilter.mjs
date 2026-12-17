// Supplementary leads only. Never reuse an aggregator story as a primary source,
// clear a publisher gap, or derive an execution clock from a search response.
import {isSplitHeadline} from './publisher-leads.mjs';

const ENDPOINT='https://api.newsfilter.io/search';
const KEY='split_discovery:newsfilter';
const minute=60_000;
// Conservative Starter defaults. Save capacity for pagination and incident searches.
// Count requests before sending, across restarts and UTC date boundaries.
const POLL=20*minute,DELAY=65*minute,DAILY=90,PAGE=5;
const stamp=ms=>new Date(ms).toISOString();
const publishers='(source.id:prnewswire OR source.id:globenewswire OR source.name:"Business Wire")';
const terms='("reverse split" OR "reverse stock split" OR "reverse share split" OR "share consolidation" OR "stock consolidation" OR "share combination" OR "consolidation of shares")';

export function publisherLink(value) {
  let u;
  try {u=new URL(value);} catch {return null;}
  if(u.protocol!=='https:' || u.username || u.password || u.port || u.pathname.length>1000) return null;
  const valid = u.hostname==='www.prnewswire.com' && /^\/news-releases\/[\w.-]+-\d{8,12}\.html$/i.test(u.pathname)
    || u.hostname==='www.globenewswire.com' && /^\/news-release\/\d{4}\/\d\d\/\d\d\/\d+\/\d+\/[a-z-]+\/[\w.-]+\.html$/i.test(u.pathname)
    || ['www.businesswire.com','businesswire.com'].includes(u.hostname) && /^\/news\/home\/\d{12,20}\/[a-z-]+\/[\w.-]+\/?$/i.test(u.pathname);
  return valid ? u.origin+u.pathname : null;
}

export async function queuePublisher(env,url,{enqueue,hash,now,via,reportedAt=null}) {
  const safe=publisherLink(url);
  if(!safe)return false;
  const id=await hash(safe);
  const old=await env.DB.prepare('SELECT payload FROM rs_events WHERE id=?').bind('news:'+id).first();
  if(old&&JSON.parse(old.payload).primary_content_complete!==false)return false;
  // One durable work item per original. All providers share the same URL key.
  const job='publisher-article:v2:'+id;
  if(await env.DB.prepare('SELECT id FROM rs_jobs WHERE id=?').bind(job).first())return false;
  await enqueue(env,'news',{url:safe,first_seen_at:now,discovery_path:via,lead_published_at:reportedAt,
    title:'Split disclosure awaiting publisher verification'},15,job);
  return true;
}

async function search(options,from,to) {
  const {apiKey,request,readBody}=options,seen=new Set(),leads=new Map();
  let unsupported=0,outside_window=0;
  for(let offset=0;offset<PAGE*12;offset+=PAGE) {
    if(offset)await new Promise(resolve=>setTimeout(resolve,550));
    await options.reserve();
    // The provider rejected unquoted ISO timestamps and returned newer
    // articles with epoch bounds. Recompute the documented relative range
    // for each page. Pad by a minute, then enforce the exact UTC interval.
    const at=Date.parse(options.now());
    const oldest=Math.ceil((at-from+minute)/1000),newest=Math.floor((at-to-minute)/1000);
    if(!(oldest>newest&&newest>=0))throw Error('Invalid Newsfilter range');
    const response=await request(ENDPOINT,{method:'POST',redirect:'error',signal:AbortSignal.timeout(9000),
      headers:{'Content-Type':'application/json',Authorization:apiKey},
      body:JSON.stringify({query:publishers+' AND (title:'+terms+' OR description:'+terms+') AND publishedAt:[now-'+oldest+'s TO now-'+newest+'s]',
        from:offset,size:PAGE,sort:{publishedAt:{order:'desc'}}})});
    if(!response.ok) {
      const error=new Error('Newsfilter search unavailable');
      error.http=response.status;
      const retry=response.headers.get('retry-after');
      error.retry=retry&&/^\d+$/.test(retry)?Number(retry)*1000:Date.parse(retry)-Date.now();
      throw error;
    }
    const body=JSON.parse(new TextDecoder().decode(await readBody(response,2*1024*1024)));
    if(!Array.isArray(body.articles)||body.articles.length>PAGE||body.from!==offset||body.size!==PAGE)throw Error('Unexpected Newsfilter page');
    for(const a of body.articles) {
      const when=Date.parse(a?.publishedAt);
      if(!/^[0-9a-f]{32}$/i.test(a?.id)||seen.has(a.id)||typeof a.title!=='string'||
         !Number.isFinite(when)||when<from-2*minute||when>to+2*minute)throw Error('Unreliable Newsfilter page');
      seen.add(a.id);
      if(when<from||when>to){outside_window++;continue;}
      if(!isSplitHeadline(a.title+' '+(a.description||'')))continue;
      const url=publisherLink(a.sourceUrl);
      if(!url){unsupported++;continue;}
      if(!leads.has(url))leads.set(url,stamp(when));
    }
    if(body.articles.length<PAGE)return {leads,unsupported,rows:seen.size-outside_window,outside_window};
  }
  throw Error('Incomplete Newsfilter range');
}

export async function pollNewsfilter(env,options) {
  const {apiKey,now=()=>new Date().toISOString()}=options;
  const get=async key=>JSON.parse((await env.DB.prepare('SELECT value FROM rs_state WHERE key=?').bind(key).first())?.value||'{}');
  const put=(key,value)=>env.DB.prepare('INSERT INTO rs_state(key,value,updated_at) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at')
    .bind(key,JSON.stringify(value),now()).run();
  const last=await get(KEY),time=Date.parse(now());
  if(!apiKey?.trim()){
    if(last.status!=='not_configured')await put(KEY,{status:'not_configured',checked_at:now()});
    return;
  }
  if(Date.parse(last.retry_at)>time)return;
  const quotaKey='newsfilter:request_times';
  const quota=(await get(quotaKey)).times?.filter(t=>t>time-24*60*minute)||[];
  const reserve=async()=>{
    env.assertCollectorLease?.();
    if(quota.length>=DAILY) {
      const error=new Error('Search budget exhausted');
      error.retry=quota[0]+24*60*minute-time+minute;
      throw error;
    }
    quota.push(Date.parse(now()));
    await put(quotaKey,{times:quota});
  };
  // Prioritize recent articles, then search one completed gap per idle tick.
  const overdue=!last.watermark||time-DELAY-Date.parse(last.watermark)>=POLL;
  const gap=overdue?null:await env.DB.prepare(
    "SELECT g.id,g.start_at,g.end_at FROM rs_source_gaps g LEFT JOIN rs_state s ON s.key='newsfilter:searched:'||g.id WHERE g.resolved_at IS NULL AND g.source_id IN ('prnewswire','globenewswire','businesswire') AND g.end_at IS NOT NULL AND g.end_at<=? AND g.start_at>=? AND s.key IS NULL ORDER BY g.end_at DESC LIMIT 1").bind(stamp(time-DELAY-minute),stamp(time-28*24*60*minute)).first();
  if(!gap&&!overdue)return;
  const from=gap?Date.parse(gap.start_at)-minute:last.watermark?Math.max(time-28*24*60*minute,Date.parse(last.watermark)-20*minute):time-72*60*minute;
  const to=gap?Date.parse(gap.end_at)+minute:time-DELAY;
  try {
    const {leads,unsupported,rows,outside_window}=await search({...options,apiKey:apiKey.trim(),reserve,now},from,to);
    env.assertCollectorLease?.();
    let queued=0;
    for(const [url,reportedAt] of leads)if(await queuePublisher(env,url,{...options,reportedAt,now:now(),via:'newsfilter'}))queued++;
    const receipt={from:stamp(from),to:stamp(to),checked_at:now(),rows,queued,unsupported,outside_window,originals:leads.size};
    if(gap)await put('newsfilter:searched:'+gap.id,receipt);
    await put(KEY,{...receipt,status:'ok',mode:gap?'gap':'recent',requests_24h:quota.length,delay_minutes:65,watermark:gap?last.watermark:stamp(to),
      gap_windows:(last.gap_windows||0)+Number(!!gap),queued_total:(last.queued_total||0)+queued});
  } catch(error) {
    // Keep provider responses, request headers and untrusted errors out of all reports.
    const failures=(last.failures||0)+1;
    const delay=Math.max(Number.isFinite(error.retry)?error.retry:0,Math.min(60*minute,([401,403,429].includes(error.http)?60*minute:minute*2**Math.min(6,failures))));
    await put(KEY,{...last,requests_24h:quota.length,status:'degraded',http:Number.isInteger(error.http)?error.http:null,
      failures,checked_at:now(),retry_at:stamp(time+delay)});
  }
}
