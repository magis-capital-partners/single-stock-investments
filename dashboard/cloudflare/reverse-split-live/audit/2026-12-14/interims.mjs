// Backfill a copy of monitored issuers whose local period was missing or pre-June.
// Only content-addressed, archived files are read. No network, orders or state writes.
import {createHash} from 'node:crypto';
import {readFileSync, writeFileSync, existsSync, mkdirSync} from 'node:fs';
import {join} from 'node:path';
import {buildFinancialProfile} from '../../financials-core.mjs';
import {extractFiling} from '../../financials-io.mjs';

const [input,output]=process.argv.slice(2);
const end='2026-12-14T16:54:01.999Z';
const read=name=>readFileSync(join(input,name));
const sha=bytes=>createHash('sha256').update(bytes).digest('hex');
const saved=JSON.parse(read('monitor.json'));
const metadata=JSON.parse(readFileSync(new URL('../../fixtures/dec14/issuers.json',import.meta.url)));
const scores=new Map(saved.profiles.filter(r=>r.key.startsWith('financial_score_cache:'))
  .map(r=>[r.key.split(':')[1],JSON.parse(r.value).score]));
const receipts=new Map(read('retrieval.jsonl').toString().trim().split(/\r?\n/).map(s=>{
  const r=JSON.parse(s);return [r.accession,r];
}));
const asOf=new Date(Math.max(...[...receipts.values()].map(r=>Date.parse(r.recovered_at)))).toISOString();
function archived(key,cik){
  if(!key||!/^documents\/[a-f0-9]{64}$/.test(key)||!existsSync(join(input,'cached',key.slice(10))))return null;
  const b=read('cached/'+key.slice(10)),doc=JSON.parse(b);
  if(sha(b)!==key.slice(10)||String(Number(doc.cik))!==cik)throw Error('Issuer cache mismatch '+cik);
  return doc;
}
const outputRows=[];
for(const issuer of saved.universe){
  const cik=issuer.cik,before=scores.get(cik)?.period;
  if(before&&before>='2026-06-30')continue;
  const sub=archived(issuer.submissions_key,cik);
  const summary={cik,as_of:asOf,ticker:issuer.ticker,previous_period:before||null,submissions:issuer.submissions_key,
    refreshed_at:issuer.refreshed_at,api:null,filings:[],status:sub?'no_tagged_interim':'submissions_unavailable'};
  outputRows.push(summary);
  if(!sub)continue;
  const reports=sub.filings.recent;
  const facts=[];
  let companyfacts;
  for(const [i,form] of reports.form.entries()){
    const filed=reports.filingDate[i],published_at=reports.acceptanceDateTime[i],accession=reports.accessionNumber[i];
    if(!/^6-K(?:\/A)?$/.test(form)||filed<'2026-07-01'||!published_at||published_at>end||
       !(Number(reports.isInlineXBRL[i])||Number(reports.isXBRL[i])))continue;
    if(!/^\d{10}-\d{2}-\d{6}$/.test(accession))throw Error('Bad accession');
    const receipt=receipts.get(accession);
    const source_url='https://www.sec.gov/Archives/edgar/data/'+cik+'/'+accession.replaceAll('-','')+'/'+accession+'.txt';
    const row={accession,form,filed,published_at,source_url,status:'not_recovered'};
    summary.filings.push(row);
    if(!receipt)continue;
    const raw=read('sec/'+accession+'.txt'),source_sha256=sha(raw),header=raw.subarray(0,50000).toString();
    if(source_sha256!==receipt.sha256||!header.startsWith('<SEC-DOCUMENT>'+accession+'.txt')||
       ![...header.matchAll(/CENTRAL INDEX KEY:\s*(\d+)/gi)].some(m=>Number(m[1])===Number(cik)))
      throw Error('Unbound source '+accession);
    const known=metadata.find(r=>r.cik===cik&&r.meta.source_sha256===source_sha256);
    const observed_at=known?.meta.observed_at||receipt.recovered_at;
    Object.assign(row,{observed_at,source_sha256});
    companyfacts??=archived(issuer.cache_key,cik)||{cik,facts:{}};
    summary.api=companyfacts.entityName?issuer.cache_key:null;
    const {metrics}=buildFinancialProfile({cik,companyfacts,as_of:asOf}).coverage;
    try{
      const parsed=await extractFiling(raw,{...row,cik,company:sub.name,require_table_identity:true,
        issuer_names:(sub.formerNames||[]).map(n=>n.name).filter(Boolean),
        currency_hint:metrics.total_assets.currency||metrics.revenues.currency});
      facts.push(...parsed.facts);
      Object.assign(row,{facts:parsed.facts.length,status:parsed.facts.length?'extracted':'no_verified_facts',
        issues:[...new Set(parsed.issues.map(issue=>issue.reason))]});
    }catch(error){row.status=error.message;}
  }
  if(!summary.filings.length)continue;
  if(!companyfacts){summary.status='not_recovered';continue;}
  const {coverage,policy_financials:f}=buildFinancialProfile({cik,companyfacts,facts,as_of:asOf});
  Object.assign(summary,{status:f.status,period:f.period,score:f.score,signals:f.signal_count,
    conflicts:coverage.conflicts,evidence:f.evidence.map(r=>({source_sha256:r.source_sha256,accession:r.accn||r.accession,
      locator:r.locator,end:r.end,metric:r.metric}))});
  console.log(cik,summary.status,summary.period,facts.length);
}
mkdirSync(output,{recursive:true});
writeFileSync(join(output,'interims.json'),JSON.stringify(outputRows,null,2)+'\n');
