// A filing can supply the issuer's release without asserting that the
// publisher's website, pagination or coverage interval was recovered.
import {etDay,plain,DAY} from './core.mjs';

const normalize=text=>text.normalize('NFKC').replace(/[\u2010-\u2015]/g,'-')
  .replace(/[\u2018\u2019]/g,"'").replace(/\s+/g,' ').trim().toLowerCase();
const months=['jan','feb','mar','apr','may','jun','jul','aug','sep','oct','nov','dec'];
const datePattern=/\b(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?\s+(\d{1,2})\s*,?\s+(20\d{2})\b/i;
const tickerPattern=/\b(?:NASDAQ|NYSE(?:\s+AMERICAN)?|OTCQ[BX])\s*[:：]\s*([A-Z][A-Z0-9.-]{0,11})\b/i;

// Match the actual press release at the beginning of a single HTML exhibit.
// A reference to a release in the report, a proxy or an amendment is insufficient.
function extract(raw,filing,{headline,date,ticker}){
  const header=raw.split('</SEC-HEADER>',1)[0];
  const filers=[...header.matchAll(/CENTRAL INDEX KEY:\s*(\d{1,10})/gi)];
  if(!raw.includes('</SEC-HEADER>')||filers.length!==1||String(Number(filers[0][1]))!==filing.cik||
     /ACCESSION NUMBER:\s*([\d-]+)/i.exec(header)?.[1]!==filing.accession||
     /CONFORMED SUBMISSION TYPE:\s*(\S+)/i.exec(header)?.[1]!==filing.form)return [];
  const matches=[];
  for(const part of raw.matchAll(/<DOCUMENT>([\s\S]*?)<\/DOCUMENT>/gi)){
    const block=part[1],kind=/<TYPE>([^\r\n]+)/i.exec(block)?.[1]?.trim();
    const file=/<FILENAME>([^\r\n]+)/i.exec(block)?.[1]?.trim();
    if(!/^EX-99(?:\.\d+)?$/.test(kind)||!file||!/^[a-z0-9][a-z0-9._-]*\.html?$/i.test(file))continue;
    const body=/<TEXT>([\s\S]*?)<\/TEXT>/i.exec(block)?.[1];
    if(!body||body.length>2_000_000)continue;
    const text=plain(body),lead=normalize(text).replace(/^exhibit\s+99(?:\.\d+)?\s+/,'');
    if(!lead.startsWith(headline+' ')||lead.length<headline.length+200)continue;
    const dateline=datePattern.exec(lead.slice(headline.length,headline.length+165));
    if(!dateline)continue;
    const month=months.indexOf(dateline[1].slice(0,3).toLowerCase())+1;
    const day=dateline[3]+'-'+String(month).padStart(2,'0')+'-'+dateline[2].padStart(2,'0');
    if(day!==date||tickerPattern.exec(text.slice(0,650))?.[1]?.toUpperCase()!==ticker)continue;
    // The filing can announce implementation while the attached release
    // describes only authority to choose a ratio later. Never reuse that clock.
    const authorization_only=/\bup to 1-for-\d+\b.{0,80}\bfinal ratio and timing\b.{0,60}\bto be determined\b/.test(lead)&&
      /\bwill announce the final reverse stock split ratio\b/.test(lead);
    matches.push({text:body,hash:filing.source_sha256,url:filing.source_url,authorization_only,
      accession:filing.accession,form:filing.form,exhibit_url:new URL(file,filing.source_url).href,
      filed_at:filing.published_at,issuer_cik:filing.cik,ticker});
  }
  return matches;
}

const businessFeed='https://feed.businesswire.com/rss/home/?rss=G1QFDERJXkJcFVJYWQ==';
const businessArticle=/^https:\/\/www\.businesswire\.com\/news\/home\/\d{14}\/en\/[a-z0-9-]+\/$/i;

export async function filedRelease(env,job,hash,now=Date.now()){
  const business=job.source==='businesswire'&&businessArticle.test(job.url);
  if(env.COLLECTOR_MODE!=='external_collector'||job.discovery_path!=='publisher_archive_catchup'||
     job.primary_publisher||job.reviewed_replay||job.recovery_bundle_sha256||job.recovery_gap_id||
     (!business&&!/^https:\/\/www\.prnewswire\.com\/news-releases\/[a-z0-9-]+-\d{9,10}\.html$/i.test(job.url))||
     typeof job.title!=='string'||job.title.length<24||job.title.length>600||
     !/reverse.{0,20}split|share consolidation|share combination/i.test(job.title))return null;
  const at=Date.parse(job.published_at);
  if(!(at<=Date.parse(job.first_seen_at)&&Date.parse(job.first_seen_at)<=now))return null;
  const row=await env.DB.prepare('SELECT payload FROM rs_events WHERE id=?').bind('news:'+await hash(job.url)).first();
  if(!row)return null;
  const prev=JSON.parse(row.payload),{cik,ticker}=prev;
  if(prev.status!=='needs_review'||typeof ticker!=='string'||typeof cik!=='string'||
     !/^[1-9]\d{0,9}$/.test(cik)||!/^[A-Z][A-Z0-9.-]{0,11}$/.test(ticker)||
     prev.primary_content_complete!==false||prev.published_at!==job.published_at||prev.company!==job.title||
     !prev.sources?.some(s=>s.url===job.url&&s.representation==='primary_publisher_rss_excerpt'))return null;
  if(business&&(prev.discovery_path!=='businesswire'||prev.publication_clock!=='timestamp'||
      prev.first_seen_at!==job.first_seen_at||!prev.sources.some(s=>s.url===job.url&&
        s.representation==='primary_publisher_rss_excerpt'&&s.feed_url===businessFeed&&/^[a-f0-9]{64}$/.test(s.sha256))))return null;
  const rows=(await env.DB.prepare(
    "SELECT accession,cik,form,published_at,source_url,source_sha256 FROM rs_filings "+
    "WHERE cik=? AND state='complete' AND form IN ('8-K','6-K') AND published_at BETWEEN ? AND ? "+
    "ORDER BY published_at,accession LIMIT 7"
  ).bind(cik,new Date(at).toISOString(),new Date(Math.min(now,at+7*DAY)).toISOString()).all()).results;
  if(rows.length>6)return null;
  const found=[];
  for(const f of rows){
    const accession=f.accession;
    if(!/^\d{10}-\d{2}-\d{6}$/.test(accession)||!/^[a-f0-9]{64}$/.test(f.source_sha256)||
       f.source_url!=='https://www.sec.gov/Archives/edgar/data/'+cik+'/'+accession.replaceAll('-','')+'/'+accession+'.txt')continue;
    const doc=await env.EVIDENCE.get('documents/'+f.source_sha256);
    if(!doc||doc.size>5*1024*1024)continue;
    const bytes=new Uint8Array(await doc.arrayBuffer());
    if(bytes.length>5*1024*1024)continue;
    if(await hash(bytes)!==f.source_sha256)throw new Error('Filed release checksum mismatch');
    found.push(...extract(new TextDecoder().decode(bytes),f,{headline:normalize(job.title),date:etDay(at),ticker}));
    if(found.length>1)return null;
  }
  return found[0]||null;
}
