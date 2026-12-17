// Bounded discovery from public publisher archives. Partial search never closes a gap.
import {plain} from './core.mjs';
import {publisherInventory} from './publisher-inventory.mjs';
import {putDocument} from './document-archive.mjs';
export const PUBLISHER_RECOVERY_JOB='publisher-recovery:v4';
const ARCHIVE_DENIAL_DELAY_MS = 60 * 60_000;

export function archiveRetryAt(error, at) {
 const retryAfter = error.retryAfter?.trim();
 const requested = /^\d+$/.test(retryAfter || '') ? at + Number(retryAfter) * 1000 : Date.parse(retryAfter);
 return Math.max(at + ARCHIVE_DENIAL_DELAY_MS, Number.isFinite(requested) ? Math.min(requested, 8.64e15) : 0);
}
export async function schedulePublisherRecovery(env,enqueue,at=Date.now()){
 if(!await env.DB.prepare("SELECT id FROM rs_source_gaps WHERE resolved_at IS NULL AND source_id NOT LIKE 'sec-%' LIMIT 1").first())return false;
 const job=await env.DB.prepare('SELECT state FROM rs_jobs WHERE id=?').bind(PUBLISHER_RECOVERY_JOB).first();
 if(!job)await enqueue('publisher_recovery',{},9,PUBLISHER_RECOVERY_JOB);
 else if(['complete','failed'].includes(job.state))await env.DB.prepare(`UPDATE rs_jobs
  SET state='pending',attempts=0,token=NULL,error=NULL,lease_until=0,available_at=0,updated_at=?
  WHERE id=? AND state IN ('complete','failed') AND updated_at<=?`)
  .bind(new Date(at).toISOString(),PUBLISHER_RECOVERY_JOB,new Date(at-60_000).toISOString()).run();
 return true;
}
export function datedArchiveURL(anchor,page){
 const date=anchor?.date,hour=anchor?.hour;
 if(typeof date!=='string'||!/^20\d{2}-\d{2}-\d{2}$/.test(date)||typeof hour!=='string'||!/^([01]\d|2[0-3])$/.test(hour))throw new Error('Invalid publisher archive anchor');
 const timestamp=new Date(`${date}T${hour}:00:00Z`);
 if(!Number.isFinite(timestamp.getTime())||timestamp.toISOString().slice(0,10)!==date)throw new Error('Invalid publisher archive anchor');
 const [year,month,day]=date.split('-');
 return `https://www.prnewswire.com/news-releases/news-releases-list/?hour=${hour}&month=${month}&day=${day}&year=${year}&page=${page}&pagesize=100`;
}

export function publisherArchiveURL(source,page,day){
 if(!Number.isInteger(page)||page<1||page>120||!/^\d{4}-\d{2}-\d{2}$/.test(day))throw new Error('Invalid bounded archive request');
 if(source==='prnewswire')return `https://www.prnewswire.com/news-releases/news-releases-list/?page=${page}&pagesize=100`;
 if(source==='globenewswire')return `https://rss.globenewswire.com/en/search/date/${encodeURIComponent('['+day+' TO '+day+']')}/load/more?page=${page}&pageSize=50`;
 return null;
}
export function archiveCandidates(html,base){
 const origin=new URL(base).origin,rows=new Map();
 for(const m of html.matchAll(/<a\b[^>]*href=["']([^"']+)["'][^>]*>([\s\S]{0,5000}?)<\/a>/gi)){
  let url;try{url=new URL(m[1].replaceAll('&amp;','&'),base);if(url.origin!==origin||url.search||!/(?:news-releases\/|news-release\/)/.test(url.pathname))continue;}catch{continue;}
  const title=plain(m[2]);if(/reverse.{0,30}split|share consolidation/i.test(title))rows.set(url.href,{url:url.href,title});
 }
 return [...rows.values()];
}
// Older adjacent gaps often share an unfiltered inventory that was already
// archived successfully. Reuse only consecutive pages from ONE completed scan.
// Metadata selects candidates. The archived bytes establish actual coverage.
export async function archivedInventory(env,gap,hash,now){
 const start=Date.parse(gap.start_at)-60_000,end=Date.parse(gap.end_at)+60_000;
 if(gap.source_id!=='prnewswire'||!(start<=end&&end<=Date.parse(now)))return null;
 const rows=(await env.DB.prepare(
  "SELECT json_extract(value,'$.pages') AS pages FROM rs_state "+
  "WHERE key LIKE 'publisher_recovery:prnewswire:%' AND json_extract(value,'$.coverage_complete')=1 "+
  "AND json_extract(value,'$.version')='public_inventory.v2' AND json_extract(value,'$.proof.sha256') IS NOT NULL "+
  "AND json_extract(value,'$.pages[0].newest')>=? AND json_extract(value,'$.pages[#-1].oldest')<? "+
  "ORDER BY updated_at DESC LIMIT 2").bind(new Date(end).toISOString(),new Date(start).toISOString()).all()).results;
 for(const row of rows){
  const pages=JSON.parse(row.pages);
  if(!Array.isArray(pages)||pages.length>120)continue;
  const first=pages.findLastIndex(p=>Date.parse(p.newest)>=end),last=pages.findIndex(p=>Date.parse(p.oldest)<start);
  if(first<0||last<first||last-first>=5)continue;
  const span=pages.slice(first,last+1),items=new Map();
  let previous=null,valid=true;
  for(const p of span){
   if(!Number.isInteger(p.page)||p.page<1||p.page>120||p.url!==publisherArchiveURL('prnewswire',p.page,gap.start_at.slice(0,10))||
      !/^[a-f0-9]{64}$/.test(p.sha256)||p.object_key!=='documents/'+p.sha256||
      !(Date.parse(p.observed_at)>=end&&Date.parse(p.observed_at)<=Date.parse(now))||
      (previous&&(previous.page+1!==p.page||previous.count!==100||previous.oldest<p.newest||
        previous.sha256===p.sha256||Math.abs(Date.parse(p.observed_at)-Date.parse(previous.observed_at))>300_000))){
    valid=false;break;
   }
   const original=await env.EVIDENCE.get(p.object_key);
   if(!original||original.size>5*1024*1024){valid=false;break;}
   const bytes=new Uint8Array(await original.arrayBuffer());
   if(await hash(bytes)!==p.sha256)throw new Error('Archived publisher inventory checksum mismatch');
   const inventory=publisherInventory(new TextDecoder().decode(bytes),gap.source_id,p.url);
   if(inventory.length!==p.count||inventory[0].published_at!==p.newest||inventory.at(-1).published_at!==p.oldest||
      Date.parse(p.newest)>Date.parse(p.observed_at)+2000){valid=false;break;}
   for(const item of inventory){
    const at=Date.parse(item.published_at);
    if(start<=at&&at<=end)items.set(item.url,item);
   }
   previous=p;
  }
  if(valid)return {pages:span,items:[...items.values()]};
 }
 return null;
}

export async function recoverPublisherGaps(env,{fetchDocument,enqueue,hash,now=new Date().toISOString()}={}){
 const gaps=(await env.DB.prepare(`SELECT g.* FROM rs_source_gaps g LEFT JOIN rs_state s ON s.key='publisher_recovery:'||g.id
  WHERE g.resolved_at IS NULL AND g.source_id NOT LIKE 'sec-%'
  ORDER BY coalesce(json_extract(s.value,'$.inventory_complete'),0) DESC,g.start_at DESC`).all()).results;
 const pages=new Map(),archivePauses=new Map(),at=Date.parse(now);
 for(const gap of gaps){
  const key='publisher_recovery:'+gap.id,old=await env.DB.prepare('SELECT value FROM rs_state WHERE key=?').bind(key).first(),previous=old?JSON.parse(old.value):null,state=previous?.version==='public_inventory.v2'?previous:{version:'public_inventory.v2',page:1,attempts:0,pages:[],items:[],previous_recovery:previous};
  const persist=()=>env.DB.prepare(`INSERT INTO rs_state VALUES(?,?,?) ON CONFLICT(key) DO UPDATE
   SET value=excluded.value,updated_at=excluded.updated_at WHERE rs_state.value=?`)
   .bind(key,JSON.stringify(state),now,old?.value??null).run();
  if(Date.parse(state.next_attempt)>Date.parse(now))continue;
  if(state.inventory_complete){
   const pending=[];
   for(const item of state.items){
    const row=await env.DB.prepare('SELECT state,error,updated_at FROM rs_jobs WHERE id=?').bind(item.job_id).first();
    const document=await env.DB.prepare('SELECT sha256,object_key FROM rs_documents WHERE url=? ORDER BY captured_at DESC LIMIT 1').bind(item.url).first();
    if(row?.state==='complete' && document){
     Object.assign(item,{body_sha256:document.sha256,body_object_key:document.object_key});
     continue;
    }
    // Native retries handle publisher backoff. Reopen a terminal transport failure
    // only twice per article, after a cooling-off period, without replaying discovery.
    const attempts=item.body_retries||0;
    if(row?.state==='failed' && attempts<2 && item.job_id.startsWith('publisher-article:v2:') &&
       /HTTP 5[0-9]{2}\b|fetch failed|ECONNRESET|EAI_AGAIN/i.test(row.error||'') &&
       Date.parse(now)-Date.parse(row.updated_at)>=(attempts?21600000:3600000)){
     const reset=await env.DB.prepare("UPDATE rs_jobs SET state='pending',attempts=0,token=NULL,error=NULL,lease_until=0,available_at=?,updated_at=? WHERE id=? AND kind='news' AND state='failed' AND updated_at=?")
       .bind(Date.parse(now),now,item.job_id,row.updated_at).run();
     if(reset.meta?.changes){
      item.body_retries=attempts+1;
      item.body_retry_at=now;
      item.last_failure_at=row.updated_at;
     }
    }
    pending.push(item.url);
   }
   state.pending_bodies=pending.length;state.status=pending.length?'awaiting_archived_article_analysis':'late_inventory_recovered';
   if(!pending.length){const proof={version:state.version,gap,observed_at:now,pages:state.pages,items:state.items,coverage_basis:'Unfiltered publisher inventory crossed both interval bounds; every interval article body job completed after archival.',limitations:['Minute publication clocks include a one-minute boundary overlap.','Public pagination cannot prove a deleted or unpublished article never existed.','Late recovery does not reconstruct original-clock fills or news-to-fill latency.']},bytes=new TextEncoder().encode(JSON.stringify(proof)),sha256=await hash(bytes),object_key='review/source-recovery/'+sha256+'.json';await env.EVIDENCE.put(object_key,bytes,{httpMetadata:{contentType:'application/json'}});state.coverage_complete=true;state.proof={sha256,object_key};await env.DB.prepare('UPDATE rs_source_gaps SET resolved_at=? WHERE id=? AND resolved_at IS NULL').bind(now,gap.id).run();}
   state.observed_at=now;state.next_attempt=new Date(Date.parse(now)+30_000).toISOString();await persist();continue;
  }
  if(env.COLLECTOR_MODE==='external_collector'&&gap.source_id==='prnewswire'&&state.page===1&&
     !state.pages.length&&!(Date.parse(state.check_archive_after)>at)){
   state.check_archive_after=new Date(at+3600_000).toISOString();
   let recovered;
   try{recovered=await archivedInventory(env,gap,hash,now);}
   catch(error){state.archive_read_error=error.message;}
   if(recovered){
    for(const item of recovered.items){
     const job_id='publisher-article:v2:'+await hash(item.url);
     await enqueue('news',{...item,first_seen_at:now,discovery_path:'publisher_archive_catchup',
       publication_clock:'timestamp',recovery_gap_id:gap.id},4,job_id);
     if(!state.items.some(r=>r.url===item.url))state.items.push({...item,job_id});
    }
    Object.assign(state,{pages:recovered.pages,page:recovered.pages.at(-1).page+1,
      inventory_complete:true,upper_bound_observed:true,coverage_complete:false,archived_inventory:true,
      status:'awaiting_archived_article_analysis',pending_bodies:state.items.length,discovered:state.items.length,
      observed_at:now,next_attempt:now,error:null,archive_read_error:null});
    await persist();continue;
   }
   // Remember the local lookup even during a publisher-wide network pause.
   await persist();continue;
  }
  if(state.page>120){state.status='bounded_archive_exhausted';state.coverage_complete=false;state.observed_at=now;await persist();continue;}
  const url=publisherArchiveURL(gap.source_id,state.page,gap.start_at.slice(0,10));if(!url)continue;
  const pauseKey = 'publisher_archive_pause:' + gap.source_id;
  if (!archivePauses.has(pauseKey)) {
   const saved = await env.DB.prepare('SELECT value FROM rs_state WHERE key=?').bind(pauseKey).first();
   archivePauses.set(pauseKey, Number(saved?.value) || 0);
  }
  if (archivePauses.get(pauseKey) > at) continue;
  try{if(!pages.has(url))pages.set(url,fetchDocument(url,{maximum:5*1024*1024}));
   const doc=await pages.get(url),raw=new TextDecoder().decode(doc.bytes),sha256=await hash(doc.bytes),object_key='documents/'+sha256;
   const repeated=state.pages.some(p=>p.sha256===sha256);
   await putDocument(env.EVIDENCE,object_key,doc.bytes,{httpMetadata:{contentType:doc.content_type}},{known:repeated});
   let items;try{items=publisherInventory(raw,gap.source_id,url);}catch(error){for(const item of archiveCandidates(raw,url))await enqueue('news',{...item,first_seen_at:now,discovery_path:'publisher_archive_catchup',publication_clock:'unverified_archive',recovery_gap_id:gap.id},4,'news:'+await hash(item.url));throw error;}
   if(Date.parse(items[0].published_at)>Date.parse(now)+2000)throw new Error('Future publisher inventory');
   if(state.page===1){state.upper_bound_observed=Date.parse(items[0].published_at)>=Date.parse(gap.end_at)-60000;if(!state.upper_bound_observed)throw new Error('Publisher inventory does not reach interval end');}
   if(repeated)throw new Error('Publisher pagination repeated the same page');
   for(const item of items.filter(r=>Date.parse(r.published_at)>=Date.parse(gap.start_at)-60000&&Date.parse(r.published_at)<=Date.parse(gap.end_at)+60000)){
    const job_id='publisher-article:v2:'+await hash(item.url);await enqueue('news',{...item,first_seen_at:now,discovery_path:'publisher_archive_catchup',publication_clock:'timestamp',recovery_gap_id:gap.id},4,job_id);if(!state.items.some(r=>r.url===item.url))state.items.push({...item,job_id});
   }
   state.pages.push({page:state.page,url,sha256,object_key,newest:items[0].published_at,oldest:items.at(-1).published_at,count:items.length,observed_at:now});
   Object.assign(state,{page:state.page+1,attempts:0,status:'inventory_discovery',source_url:url,source_sha256:sha256,object_key,discovered:state.items.length,next_attempt:new Date(Date.parse(now)+1000).toISOString(),inventory_complete:state.upper_bound_observed&&Date.parse(items.at(-1).published_at)<Date.parse(gap.start_at)-60000,coverage_complete:false,error:null});
  }catch(error){
   state.attempts++;
   let retryAt = at + Math.min(3600000, 30000 * 2 ** Math.min(state.attempts, 6));
   if ([403,429].includes(error.status)) {
    retryAt = archiveRetryAt(error, at);
    await env.DB.prepare(`INSERT INTO rs_state VALUES(?,?,?) ON CONFLICT(key) DO UPDATE
     SET value=excluded.value,updated_at=excluded.updated_at
     WHERE CAST(rs_state.value AS INTEGER)<CAST(excluded.value AS INTEGER)`)
     .bind(pauseKey,String(retryAt),now).run();
    archivePauses.set(pauseKey, retryAt);
   }
   Object.assign(state,{status:'archive_unavailable',error:error.message,next_attempt:new Date(retryAt).toISOString(),coverage_complete:false});
  }
  state.observed_at=now;await persist();
  if(env.deadline&&Date.now()+3000>=env.deadline)break;
 }
}
