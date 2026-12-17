// Discovery only. News sitemaps roll, overlap and sometimes omit a release.
// A page can supply a review lead, never a body or an archive clearance.
import {decode} from './core.mjs';
import {archiveIndexedDocument} from './document-archive.mjs';
import {archiveRetryAt} from './publisher-recovery.mjs';

const indexURL='https://www.prnewswire.com/sitemap-news.xml';
const pageURL=n=>indexURL+'?page='+n;
const key='prn_sitemap:v1',minute=60_000,maxBytes=1024*1024;
const dateTime=/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[-+]\d{2}:\d{2})$/;
const release=/^https:\/\/www\.prnewswire\.com\/news-releases\/[a-zA-Z0-9._-]+-\d{9}\.html$/;

function field(block,name,optional=false){
  const parts=block.split('<'+name+'>');
  if(optional&&parts.length===1)return '';
  const values=parts[1]?.split('</'+name+'>');
  if(parts.length!==2||values?.length!==2||values[0].includes('<'))throw new Error('Invalid PR Newswire sitemap field '+name);
  return decode(values[0]).trim();
}

function inventory(xml,at){
  if(!/<urlset\b[^>]*xmlns:news="http:\/\/www.google.com\/schemas\/sitemap-news\/0.9"[^>]*>/.test(xml)||
    !/<\/urlset>\s*$/.test(xml))throw new Error('Invalid PR Newswire news sitemap');
  const rows=[],seen=new Set();
  const blocks=xml.split('<url>');
  if(blocks.length<2||blocks.length>101||blocks.length!==xml.split('</url>').length)throw new Error('Unexpected PR Newswire sitemap size');
  for(const part of blocks.slice(1)){
    const block=part.split('</url>')[0];
    const url=field(block,'loc'),title=field(block,'news:title'),clock=field(block,'news:publication_date');
    const t=Date.parse(clock);
    if(!release.test(url)||!title||title.length>4096||field(block,'news:name')!=='PR Newswire'||
       !dateTime.test(clock)||!Number.isFinite(t)||t>at+2000||seen.has(url))
      throw new Error('Invalid PR Newswire sitemap release');
    seen.add(url);
    rows.push({url,title,published_at:new Date(t).toISOString(),publication_precision:'minute',
      keywords:field(block,'news:keywords',true)});
  }
  return rows;
}

async function readXML(fetchDocument,url){
  const doc=await fetchDocument(url,{maximum:maxBytes,timeoutMs:12000});
  if(doc.url!==url||doc.bytes.length>maxBytes||!/^(application|text)\/xml\b/i.test(doc.content_type))
    throw new Error('Unexpected PR Newswire sitemap response');
  const xml=new TextDecoder('utf-8',{fatal:true}).decode(doc.bytes);
  if(/<!DOCTYPE|<!ENTITY/i.test(xml))throw new Error('Unexpected sitemap declaration');
  return {xml,bytes:doc.bytes};
}

async function pageCount(fetchDocument){
  const {xml}=await readXML(fetchDocument,indexURL);
  const pages=xml.split('<sitemap>').slice(1);
  if(!/<sitemapindex\b/.test(xml)||!/<\/sitemapindex>\s*$/.test(xml)||pages.length<1||pages.length>64||
    pages.some((block,i)=>field(block,'loc')!==pageURL(i+1)))throw new Error('Unexpected PR Newswire sitemap index');
  return pages.length;
}

// At most one news page per tick. Revisit the head every five minutes even
// during a long catch-up. Rotate through the entire index once an hour.
export async function readPrnPage(env,{fetchDocument,hash},processPage,now){
  const time=()=>now??new Date().toISOString(),at=Date.parse(time());
  const saved=await env.DB.prepare('SELECT value FROM rs_state WHERE key=?').bind(key).first();
  const state=JSON.parse(saved?.value||'{}');
  if(at<state.retry_at)return;
  const head=!(at<state.next_head);
  if(!head&&!state.catch_up&&(!state.cursor||state.cursor>state.count))return;
  const save=()=>env.DB.prepare('INSERT INTO rs_state VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at')
    .bind(key,JSON.stringify(state),time()).run();
  try{
    env.assertCollectorLease?.();
    if(!(at<state.next_sweep)){
      state.count=await pageCount(fetchDocument);
      state.cursor=2;
      delete state.catch_up;
      state.next_sweep=at+60*minute;
    }
    const n=head?1:state.catch_up?.page??state.cursor,url=pageURL(n);
    const {xml,bytes}=await readXML(fetchDocument,url);
    const observed_at=time(),rows=inventory(xml,Date.parse(observed_at)),sha256=await hash(bytes);
    const page={url,sha256,observed_at,count:rows.length,newest:rows[0].published_at,oldest:rows.at(-1).published_at};
    env.assertCollectorLease?.();
    state.pages||={};
    let leads=0;
    if(state.pages[n]?.sha256!==sha256){
      await archiveIndexedDocument(env,{hash:sha256,url,bytes,capturedAt:observed_at,contentType:'application/xml'});
      leads=await processPage(rows,page);
    }
    const previous=state.pages[1];
    state.pages[n]=page;
    if(head){
      state.next_head=at+5*minute;
      // A full, changed head can have lost even the previous newest minute.
      // Catch up through that boundary without abandoning the hourly sweep.
      if(previous&&previous.sha256!==sha256&&state.count>1&&rows.length===100&&page.oldest>=previous.newest)
        state.catch_up={page:2,through:state.catch_up?.through??previous.newest};
    }else{
      if(n===state.cursor)state.cursor=n+1;
      if(state.catch_up){
        if(page.oldest<state.catch_up.through||n>=state.count)delete state.catch_up;
        else state.catch_up.page=n+1;
      }
    }
    Object.assign(state,{last_success:observed_at,failures:0,retry_at:0,error:null});
    await save();
    return {page:n,count:rows.length,leads};
  }catch(error){
    state.error=error.message;state.failures=(state.failures||0)+1;
    state.retry_at=[403,429].includes(error.status)?archiveRetryAt(error,at):at+Math.min(60*minute,minute*2**Math.min(6,state.failures-1));
    await save();
    throw error;
  }
}
