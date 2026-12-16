// Source-specific exceptions for old research records. Never issue a general
// alias for an OTC symbol or substitute a filing for a different quarter.
import {plain} from './core.mjs';
import {buildFinancialProfile} from './financials-core.mjs';

const MAKO_EVENT='sec:0001062993-26-006154';
const LIBERTY_EVENT='news:bea0ed9cfde4b89a4a503c6062a23e01a2a274832d5c7a4f901aae1b77aec400';
const MAKO_URL='https://www.sec.gov/Archives/edgar/data/1784930/000106299326005948/exhibit99-1.htm';
const LIBERTY_URL='https://www.sec.gov/Archives/edgar/data/2107904/000162828026077370/libertystream-sx1a1.htm';
const LIBERTY_HASH='0abf7fc1180e5f4acbe5da8c2599caa35ceede9c9b05b3e19df873212e3cabf2';
const compact=doc=>plain(doc.text).replace(/\s+/g,' ');

export function repairedAnalysis(row){
  let id;
  try{id=JSON.parse(row.payload)?.id;}catch{return false;}
  return (row.kind==='rescore' && row.error==='Source returned HTTP 404' && id===MAKO_EVENT) ||
    (row.kind==='enrich' && row.id==='wire-identity:'+LIBERTY_EVENT &&
     row.error==='Wire ticker has no unique SEC issuer' && id===LIBERTY_EVENT);
}

export async function filingFallback(event,read){
  if(event?.id!==MAKO_EVENT || event.cik!=='1784930' || event.ticker!=='MAKO' ||
     !event.sources?.some(s=>s.accession==='0001062993-26-006154' &&
       s.sha256==='09da303e27bdbee10104cf23440b8123bae43a9383e081bc91e35577494102c3'))return null;
  const doc=await read(MAKO_URL);
  if(doc.url!==MAKO_URL || doc.hash!=='8ac0f7031f3e8f1fbf14d34b47ef9cd4f4b1cb8c01d28446d31db522d00f91cb')
    throw new Error('Mako filing checksum mismatch');
  const text=compact(doc);
  if(!/Mako Mining Corp\./i.test(text)||!text.includes('Expressed in thousands of United States dollars')||
     !text.includes('As at September 30, 2026 As at December 31, 2025')||
     !text.includes('Three months ended Nine months ended Note September 30, 2026 September 30, 2025 September 30, 2026 September 30, 2025'))
    throw new Error('Mako statement scope changed');
  const accession='0001062993-26-005948', published_at='2026-11-13T01:24:32.000Z';
  if(!(Date.parse(doc.captured_at)>=Date.parse(published_at)))throw new Error('Mako observation clock invalid');
  // Check both the row label and comparative columns against the exact table.
  // The revenue subtotal includes production services. No annualization.
  const rows=[
    ['cash','Cash and cash equivalents $ 50,291 $ 77,277',50291],
    ['total_assets','TOTAL ASSETS $ 318,006 $ 208,445',318006],
    ['stockholders_equity',"Total shareholders' equity $ 207,899 $ 150,733",207899],
    ['revenues','Production services revenue 25 22 33 41 $ 50,747 $ 27,575 $ 181,939 $ 98,078',181939],
    ['net_income','Income for the period $ 16,441 $ 1,196 $ 53,454 $ 19,438',53454],
    ['cfo','Net cash provided by operating activities $ 11,116 $ 4,595 $ 55,994 $ 31,027',55994],
  ];
  const facts=rows.map(([metric,locator,thousands])=>{
    // The income statement and the cash flow reconciliation report the same net income.
    if(text.split(locator).length!==(metric==='net_income'?3:2))throw new Error('Mako statement row missing or ambiguous');
    return {cik:event.cik,accession,metric,scope:'consolidated',confidence:'verified',
      value:thousands*1000,currency:'USD',end:'2026-09-30',
      ...(['revenues','net_income','cfo'].includes(metric)?{start:'2026-01-01'}:{}),
      filed:'2026-11-13',published_at,observed_at:doc.captured_at,source_url:doc.url,
      source_sha256:doc.hash,locator,kind:'html_table'};
  });
  const profile=buildFinancialProfile({cik:event.cik,ticker:event.ticker,company:event.company,
    facts,as_of:doc.captured_at,sources:[{form:'6-K',accession,url:doc.url,sha256:doc.hash}]});
  if(profile.facts.length!==rows.length)throw new Error('Mako filing evidence reconciliation failed');
  return {...profile.policy_financials,source_sha256:doc.hash,source_url:doc.url,
    issuer_financials:profile.issuer_financials,filing_inputs:profile.facts};
}

export function historicWire(event){
  return event.id===LIBERTY_EVENT && event.ticker==='VLTLF' &&
    event.published_at==='2026-11-30T23:42:00.000Z' &&
    event.sources?.some(s=>s.sha256==='2bf4eed96a047825a1a0398be2e10085d84a0924c251d28ad92fb695417ff045' &&
      s.representation==='primary_publisher_rss_excerpt');
}

export async function verifyWireTransition(event,resolve,read){
  if(!historicWire(event))return null;
  const mapping=await resolve('LSTM');
  if(mapping?.cik!=='2107904'||mapping.ticker!=='LSTM')return null;
  const doc=await read(LIBERTY_URL);
  if(doc.url!==LIBERTY_URL || doc.hash!==LIBERTY_HASH)throw new Error('LibertyStream filing checksum mismatch');
  const text=compact(doc);
  if(!/LibertyStream Infrastructure Partners Inc\./i.test(text) ||
     !/Nasdaq Stock Market.{1,35}under the symbol .LSTM.{1,180}OTCQB under the symbol .VLTLF/i.test(text))
    throw new Error('LibertyStream symbols not verified');
  return {...mapping,ticker:event.ticker,current_ticker:'LSTM',historical_only:true,
    transition_source:doc.url,transition_sha256:doc.hash,transition_observed_at:doc.captured_at};
}

export function verifiedTransition(event,submissions){
  const m=event.issuer_mapping;
  return historicWire(event) && event.cik==='2107904' && Number(submissions.cik)===2107904 &&
    m?.historical_only===true && m.transition_sha256===LIBERTY_HASH && m.transition_source===LIBERTY_URL &&
    m.current_ticker==='LSTM' && /^LIBERTYSTREAM INFRASTRUCTURE PARTNERS INC\.?$/i.test(submissions.name) &&
    submissions.tickers?.length===1 && submissions.tickers[0]==='LSTM';
}
