// Source-specific exceptions for old research records. Never issue a general
// alias for an OTC symbol or substitute a filing for a different quarter.
import {plain} from './core.mjs';
import {buildFinancialProfile} from './financials-core.mjs';

const MAKO_EVENT='sec:0001062993-26-006154';
const LIBERTY_EVENT='news:bea0ed9cfde4b89a4a503c6062a23e01a2a274832d5c7a4f901aae1b77aec400';
const MAKO_URL='https://www.sec.gov/Archives/edgar/data/1784930/000106299326005948/exhibit99-1.htm';
const LIBERTY_URL='https://www.sec.gov/Archives/edgar/data/2107904/000162828026077370/libertystream-sx1a1.htm';
const LIBERTY_HASH='0abf7fc1180e5f4acbe5da8c2599caa35ceede9c9b05b3e19df873212e3cabf2';
const RALLYBIO_EVENT='news:e80f90eff98ba5147559b861a20e376395fd82161a38306483e4686d45c57c8b';
const INMED_EVENT='news:09c5bcad0019704b718b0233702474d0693515c00c65e1f1dbd7dc2ca507e21a';
// Each entry is evidence for one wire. A symbol by itself is never an alias.
const MERGERS=new Map([
  [RALLYBIO_EVENT,{
    issuer:'Rallybio',cik:'1739410',original:'RLYB',current:'AVZO',name:/^Avenzo Therapeutics, Inc\.?$/i,
    published:'2026-11-10T22:15:00.000Z',representation:'primary_publisher_rss_excerpt',
    wire:'https://www.businesswire.com/news/home/20261108364985/en/Rallybio-Announces-Reverse-Stock-Split-of-Common-Stock-in-Connection-with-the-Proposed-Merger-with-Avenzo/',
    wireHash:'c7b0aff9e77159966816170276a7ec17863773f02ea64213fa041bad25226451',
    filing:'https://www.sec.gov/Archives/edgar/data/1739410/000119312526478423/d128039d8k.htm',filed:'2026-11-25T21:02:16.000Z',
    digests:['45c3dc0021a76eb49ae45709083eead2b3adb675eab7abdb767bf49c8939a855'],
    clauses:[/Rallybio.{1,50}common stock were historically listed on The Nasdaq Capital Market under the symbol .RLYB. through the close of trading on November 20, 2026\./i,
      /commenced trading on The Nasdaq Capital Market on November 23, 2026 under the symbol .AVZO\./i],
  }],
  [INMED_EVENT,{
    issuer:'InMed',cik:'1728328',original:'INM',current:'MTRI',name:/^Mentari Therapeutics, Inc\.?$/i,
    published:'2026-11-06T21:05:00.000Z',representation:'original_release',
    wire:'https://www.prnewswire.com/news-releases/inmed-pharmaceuticals-completes-closing-of-merger-with-mentari-therapeutics-302932393.html',
    wireHash:'2ff5c10963b99d441ce54073ed2fa4e26c0810fac99a0e5bf70f463c172652fe',
    filing:'https://www.sec.gov/Archives/edgar/data/1728328/000119312526455640/d539218d8k.htm',filed:'2026-11-10T21:45:24.000Z',
    digests:['622edfec15f770e7f87cbe76846b4f2a44e35817279e50adaa086d0736017b65',
      '7a6dffdd2a3273fad89490d6147133fe24683a953b077beaed11602fc64f50d7'],
    clauses:[/InMed Common Shares were historically listed on The Nasdaq Capital Market under the symbol .INM\../i,
      /On November 9, 2026, shares of Company Common Stock began trading on The Nasdaq Capital Market under the symbol .MTRI\../i],
  }],
]);
const compact=doc=>plain(doc.text).replace(/\s+/g,' ');

export function repairedAnalysis(row){
  let id;
  try{id=JSON.parse(row.payload)?.id;}catch{return false;}
  return (row.kind==='rescore' && row.error==='Source returned HTTP 404' && id===MAKO_EVENT) ||
    (row.kind==='enrich' && row.id==='wire-identity:'+LIBERTY_EVENT &&
     row.error==='Wire ticker has no unique SEC issuer' && id===LIBERTY_EVENT);
}

const BLUE_MOON='0001554855-26-002351';
const BLUE_MOON_BASE='https://www.sec.gov/Archives/edgar/data/1732379/000155485526002351/';
const BLUE_MOON_SHA='e6b2fc8c37989a0791bb2e3cd0fee0aa6395eb6c2ad8098151b8a213c39def1d';
const BLUE_MOON_PUBLISHED='2026-11-12T21:33:56.000Z';

export function retryMissingExhibit(row){
  if(!['rescore','enrich'].includes(row.kind)||row.error!=='Source returned HTTP 404')return false;
  try{return JSON.parse(row.payload)?.id==='sec:'+BLUE_MOON;}catch{return false;}
}

function statementCells(doc,issuer){
  // These exhibits split digits across inline spans. Keep cell boundaries
  // and the comparative columns while removing whitespace inside each cell.
  const tables=[...doc.text.matchAll(/<table\b[^>]*>([^]*?)<\/table>/gi)].slice(0,7).map(t=>
    [...t[1].matchAll(/<tr\b[^>]*>([^]*?)<\/tr>/gi)].map(r=>
      [...r[1].matchAll(/<td\b[^>]*>([^]*?)<\/td>/gi)].map(c=>plain(c[1]).replace(/\s+/g,'')).filter(Boolean)));
  const row=(table,label,count,occurrences=1)=>{
    const hits=(tables[table]||[]).filter(c=>c[0]===label&&c.length===count);
    if(hits.length!==occurrences||hits.some(r=>r.join('|')!==hits[0].join('|')))
      throw new Error(issuer+' row unavailable or ambiguous: '+label);
    return hits[0];
  };
  const amount=s=>{
    if(!/^(?:\d{1,3}(?:,\d{3})*|\(\d{1,3}(?:,\d{3})*\))$/.test(s))throw new Error(issuer+' amount invalid');
    return Number(s.replace(/[,()]/g,''))*(s.startsWith('(')?-1:1);
  };
  // The closing parenthesis occupies a separate cell. Require every sign
  // and both comparative periods before using the nine-month column.
  const negative=(cells,index)=>{
    if(cells[index+1]!==')'||!cells[index].startsWith('('))throw new Error(issuer+' amount sign missing');
    return amount(cells[index]+')');
  };
  return {row,amount,negative};
}

// The reviewed exhibits report the same nine-month CAD period. Keep the
// filing and capture clocks separate and never fill the missing quarter.
function interimCadProfile(event,doc,accession,inputs,published=event.published_at){
  const url=doc.url;
  const facts=inputs.map(([metric,cells,value])=>({
    cik:event.cik,accession,metric,scope:'consolidated',confidence:'verified',
    value,currency:'CAD',end:'2026-09-30',...(['net_income','operating_income','cfo'].includes(metric)?{start:'2026-01-01'}:{}),
    filed:published.slice(0,10),published_at:published,observed_at:doc.captured_at,
    source_url:url,source_sha256:doc.hash,locator:cells.join(' | '),kind:'html_table'
  }));
  const profile=buildFinancialProfile({cik:event.cik,ticker:event.ticker,company:event.company,
    facts,as_of:doc.captured_at,sources:[{form:'6-K',accession,url,sha256:doc.hash}]});
  if(profile.facts.length!==facts.length)throw new Error('CAD exhibit evidence reconciliation failed');
  return {...profile.policy_financials,source_sha256:doc.hash,source_url:url,
    issuer_financials:profile.issuer_financials,filing_inputs:profile.facts};
}

const GOLD_X2='0001104659-26-126904';
const GOLD_BASE='https://www.sec.gov/Archives/edgar/data/1961592/000110465926126904/';

export function retryGoldExhibit(row){
  if(!['rescore','enrich'].includes(row.kind)||row.error!=='Source returned HTTP 404')return false;
  try{return JSON.parse(row.payload)?.id==='sec:'+GOLD_X2;}catch{return false;}
}

async function goldX2Filing(event,read){
  if(event.cik!=='1961592'||event.ticker!=='AUXX'||event.published_at!=='2026-11-13T19:29:17.000Z'||
     !event.sources?.some(s=>s.form==='6-K'&&s.accession===GOLD_X2&&s.representation==='complete_submission'&&
       s.url===GOLD_BASE+GOLD_X2+'.txt'&&
       s.sha256==='02da02c170e8408546489cbee204201e74cd212ac09d834819c30af32a81002e'))return null;
  const url=GOLD_BASE+'tm2629346d1_ex99-1.htm',doc=await read(url,['19ed2b4bb19539c4d5ba871bdf9fb926f9c3a8fab6e1d25a5dbfab54a572cb21']);
  if(doc.url!==url||doc.hash!=='19ed2b4bb19539c4d5ba871bdf9fb926f9c3a8fab6e1d25a5dbfab54a572cb21')
    throw new Error('Gold X2 exhibit checksum mismatch');
  if(!(Date.parse(doc.captured_at)>=Date.parse(event.published_at))||
     !compact(doc).includes('GOLD X2 MINING INC. Condensed Consolidated Interim Financial Statements For the three and nine months ended September 30, 2026 and 2025 Expressed in Canadian Dollars'))
    throw new Error('Gold X2 statement scope changed');
  const {row,amount,negative}=statementCells(doc,'Gold X2');
  const cash=row(0,'Cashandcashequivalents(Note10)',3),assets=row(0,'TotalAssets',3),equity=row(0,'Totalequity',3);
  const loss=row(4,'Lossfortheperiod',5),operating=row(2,'Lossfromoperatingactivities',9);
  const used=row(4,'Cashandcashequivalentsusedinoperatingactivities',5);
  row(4,'NinemonthsendedSeptember30,',1);
  if(row(0,'September30,2026$',2)[1]!=='December31,2025$'||
     row(2,'ThreemonthsendedSeptember30,',2)[1]!=='NinemonthsendedSeptember30,'||
     row(2,'2026$',4).join('|')!=='2026$|2025$|2026$|2025$'||row(4,'2026$',2)[1]!=='2025$'||
     amount(assets[1])!==amount(row(0,'Totalliabilities',3)[1])+amount(equity[1])||
     assets[1]!==row(0,'TotalLiabilitiesandEquity',3)[1]||
     cash[1]!==row(4,'Cashandcashequivalents,endofperiod(Note10)',3)[1]||
     amount(cash[1])!==amount(cash[2])+amount(row(4,'Changeincashandcashequivalents',3)[1])||
     negative(loss,1)!==negative(row(2,'Lossandcomprehensivelossfortheperiod',9),5))
    throw new Error('Gold X2 statement reconciliation failed');
  return interimCadProfile(event,doc,GOLD_X2,[
    ['cash',cash,amount(cash[1])],['total_assets',assets,amount(assets[1])],
    ['stockholders_equity',equity,amount(equity[1])],['net_income',loss,negative(loss,1)],
    ['operating_income',operating,negative(operating,5)],['cfo',used,negative(used,1)]]);
}

async function blueMoonFiling(event,read){
  if(event.cik!=='1732379'||event.ticker!=='BMM'||event.published_at!==BLUE_MOON_PUBLISHED||
     !event.sources?.some(s=>s.form==='6-K'&&s.accession===BLUE_MOON&&s.representation==='complete_submission'&&
       s.url===BLUE_MOON_BASE+BLUE_MOON+'.txt'&&
       s.sha256==='0d4a23fcc208be33d0c8eab55c9df21acf89449e8fd05758f7ae9c1724f4278c'))return null;
  const url=BLUE_MOON_BASE+'ex991_1.htm',doc=await read(url,[BLUE_MOON_SHA]);
  if(doc.url!==url||doc.hash!==BLUE_MOON_SHA)throw new Error('Blue Moon exhibit checksum mismatch');
  if(!(Date.parse(doc.captured_at)>=Date.parse(BLUE_MOON_PUBLISHED))||
     !compact(doc).includes('Blue Moon Metals Inc. Unaudited Condensed Interim Consolidated Financial Statements For the three and nine months ended September 30, 2026 and 2025 (Expressed in Canadian dollars)'))
    throw new Error('Blue Moon statement scope changed');
  const {row,amount}=statementCells(doc,'Blue Moon');
  const cash=row(1,'Cashandcashequivalents',4),assets=row(1,'ASSETS',3);
  const loss=row(4,'NETLOSS',5,2),operating=row(6,'CASHUSEDINOPERATINGACTIVITIES',3);
  row(6,'FortheninemonthsendedSeptember30,',1);
  if(row(1,'September30,2026',2)[1]!=='December31,2025'||
     row(4,'ThreemonthsendedSeptember30,',2)[1]!=='NinemonthsendedSeptember30,'||
     amount(assets[1])!==amount(row(1,'CURRENTASSETS',3)[1])+amount(row(1,'NON-CURRENTASSETS',3)[1])||
     cash[2]!==row(6,'CASHANDCASHEQUIVALENTS-ENDING',3)[1]||
     amount(loss[3])!==-amount(row(6,'Netloss',3)[1])||amount(operating[1])>=0)
    throw new Error('Blue Moon statement reconciliation failed');
  // Use the as-filed consolidated loss. Debt is combined with leases and
  // total equity includes non-controlling interests. Leave both unresolved.
  const inputs=[['cash',cash,amount(cash[2])],['total_assets',assets,amount(assets[1])],
    ['net_income',loss,-amount(loss[3])],['cfo',operating,amount(operating[1])]];
  return interimCadProfile(event,doc,BLUE_MOON,inputs);
}

const BTQ_EVENT='0001062993-26-006528';
const BTQ_BASE='https://www.sec.gov/Archives/edgar/data/1821866/';
const BTQ_FILING='0001062993-26-006141';
const BTQ_PUBLISHED='2026-11-17T02:45:15.000Z';

export function retryBtqExhibit(row){
  if(!['rescore','enrich'].includes(row.kind)||row.error!=='Source returned HTTP 404')return false;
  try{return JSON.parse(row.payload)?.id==='sec:'+BTQ_EVENT;}catch{return false;}
}

// The December 6-K contains offering documents. Only use September financials
// from the earlier filing and retain its own publication clock and accession.
async function btqFiling(event,read){
  if(event.cik!=='1821866'||event.ticker!=='BTQ'||event.published_at!=='2026-12-15T01:04:18.000Z'||
     !event.sources?.some(s=>s.form==='6-K'&&s.accession===BTQ_EVENT&&s.representation==='complete_submission'&&
       s.url===BTQ_BASE+'000106299326006528/'+BTQ_EVENT+'.txt'&&
       s.sha256==='95c99e45be473794a79ab1eed2f1408df53887c3333846c3677fa43b830a6b2b'))return null;
  const url=BTQ_BASE+'000106299326006141/exhibit99-1.htm';
  const digests=['853e0c59a701e5dfce55281f477df46f91adf6fac45f50b39228bc115c677996',
    '678d09a27c5b46f50712e56e204b8545557f03a54bb540253aaaf38f8c326386'];
  const doc=await read(url,digests);
  if(doc.url!==url||!digests.includes(doc.hash))
    throw new Error('BTQ exhibit checksum mismatch');
  if(!(Date.parse(doc.captured_at)>=Date.parse(event.published_at))||
     !compact(doc).includes('BTQ TECHNOLOGIES CORP. Condensed Interim Consolidated Financial Statements Three and Nine Months Ended September 30, 2026 and 2025 (Expressed in Canadian dollars)'))
    throw new Error('BTQ statement scope changed');
  const {row,amount,negative}=statementCells(doc,'BTQ');
  const cash=row(0,'Cash',3),assets=row(0,'Totalassets',3),equity=row(0,"Totalshareholders'equity",3);
  const loss=row(2,'Netlossandcomprehensivelossfortheperiod',9),used=row(5,'Netcashusedinoperatingactivities',5);
  const investing=row(5,'Netcashusedininvestingactivities',5),financing=row(5,'Netcashprovidedbyfinancingactivities',3);
  const change=amount(row(5,'Changeincash',3)[1]);
  if(row(0,'September30,2026$',2)[1]!=='December31,2025$'||
     row(2,'ThreemonthsendedSeptember30,',2)[1]!=='NinemonthsendedSeptember30,'||
     row(2,'2026',4).join('|')!=='2026|2025|2026|2025'||
     row(5,'NinemonthsendedSeptember30,2026$',2)[1]!=='NinemonthsendedSeptember30,2025$'||
     amount(assets[1])!==amount(row(0,'Totalliabilities',3)[1])+amount(equity[1])||
     assets[1]!==row(0,"Totalliabilitiesandshareholders'equity",3)[1]||
     negative(loss,5)!==negative(row(5,'Netlossfortheperiod',5),1)||
     cash[2]!==row(5,'Cash,beginningofperiod',3)[1]||cash[1]!==row(5,'Cash,endofperiod',3)[1]||
     amount(cash[1])!==amount(cash[2])+change||
     change!==negative(used,1)+negative(investing,1)+amount(financing[1]))
    throw new Error('BTQ statement reconciliation failed');
  return interimCadProfile(event,doc,BTQ_FILING,[
    ['cash',cash,amount(cash[1])],['total_assets',assets,amount(assets[1])],
    ['stockholders_equity',equity,amount(equity[1])],['net_income',loss,negative(loss,5)],
    ['cfo',used,negative(used,1)]],BTQ_PUBLISHED);
}

export async function filingFallback(event,read){
  if(event?.id==='sec:'+BTQ_EVENT)return btqFiling(event,read);
  if(event?.id==='sec:'+GOLD_X2)return goldX2Filing(event,read);
  if(event?.id==='sec:'+BLUE_MOON)return blueMoonFiling(event,read);
  if(event?.id!==MAKO_EVENT || event.cik!=='1784930' || event.ticker!=='MAKO' ||
     !event.sources?.some(s=>s.accession==='0001062993-26-006154' &&
       s.sha256==='09da303e27bdbee10104cf23440b8123bae43a9383e081bc91e35577494102c3'))return null;
  const doc=await read(MAKO_URL,['8ac0f7031f3e8f1fbf14d34b47ef9cd4f4b1cb8c01d28446d31db522d00f91cb']);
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

function retrySymbol(row,eventId){
  if(!['rescore','enrich'].includes(row.kind) || row.error!=='Wire ticker disagrees with SEC submissions')return false;
  try{return JSON.parse(row.payload)?.id===eventId;}catch{return false;}
}
export const retryHistoricalSymbol=row=>retrySymbol(row,RALLYBIO_EVENT);
export const retryInmedSymbol=row=>retrySymbol(row,INMED_EVENT);

export function retryArchivedFiling(row){
  if(retryInmedSymbol(row))return true;
  if(!['enrich','rescore'].includes(row.kind)||row.error!=='BTQ exhibit checksum mismatch')return false;
  try{return JSON.parse(row.payload)?.id==='sec:'+BTQ_EVENT;}catch{return false;}
}

function mergerWire(event){
  const m=MERGERS.get(event.id);
  return m && event.ticker===m.original && event.cik===m.cik && event.published_at===m.published &&
    event.sources?.some(s=>s.representation===m.representation && s.url===m.wire && s.sha256===m.wireHash)
    ? m : null;
}

async function mergerTransition(merger,resolve,read){
  const mapping=await resolve(merger.current);
  if(mapping?.cik!==merger.cik || mapping.ticker!==merger.current)return null;
  const doc=await read(merger.filing,merger.digests);
  if(doc.url!==merger.filing || !merger.digests.includes(doc.hash))throw new Error(merger.issuer+' filing checksum mismatch');
  const text=compact(doc);
  if(!(Date.parse(doc.captured_at)>=Date.parse(merger.filed)) ||
     !merger.clauses.every(clause=>clause.test(text)))
    throw new Error(merger.issuer+' symbol dates not verified');
  return {...mapping,ticker:merger.original,current_ticker:merger.current,historical_only:true,
    transition_source:doc.url,transition_sha256:doc.hash,transition_observed_at:doc.captured_at};
}

export function historicWire(event){
  if(mergerWire(event))return true;
  return event.id===LIBERTY_EVENT && event.ticker==='VLTLF' &&
    event.published_at==='2026-11-30T23:42:00.000Z' &&
    event.sources?.some(s=>s.sha256==='2bf4eed96a047825a1a0398be2e10085d84a0924c251d28ad92fb695417ff045' &&
      s.representation==='primary_publisher_rss_excerpt');
}

export async function verifyWireTransition(event,resolve,read){
  if(!historicWire(event))return null;
  const merger=mergerWire(event);
  if(merger)return mergerTransition(merger,resolve,read);
  const mapping=await resolve('LSTM');
  if(mapping?.cik!=='2107904'||mapping.ticker!=='LSTM')return null;
  const doc=await read(LIBERTY_URL,[LIBERTY_HASH]);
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
  const merger=mergerWire(event);
  if(merger){
    return String(Number(submissions.cik))===merger.cik && m?.historical_only===true &&
      m.cik===event.cik && m.ticker===event.ticker && m.current_ticker===merger.current &&
      merger.digests.includes(m.transition_sha256) && m.transition_source===merger.filing &&
      Date.parse(m.transition_observed_at)>=Date.parse(merger.filed) &&
      merger.name.test(submissions.name) &&
      submissions.tickers?.length===1 && submissions.tickers[0]===merger.current;
  }
  return historicWire(event) && event.cik==='2107904' && Number(submissions.cik)===2107904 &&
    m?.historical_only===true && m.transition_sha256===LIBERTY_HASH && m.transition_source===LIBERTY_URL &&
    m.current_ticker==='LSTM' && /^LIBERTYSTREAM INFRASTRUCTURE PARTNERS INC\.?$/i.test(submissions.name) &&
    submissions.tickers?.length===1 && submissions.tickers[0]==='LSTM';
}

// Some SEC company facts responses omit the top-level CIK. Never override a
// reported ID. Bind an omission only to a complete SEC submission and a
// second SEC resource confirming every accession, filing day and form.
export function missingCikEvidence(cik,raw,event,issuer){
  const s=issuer?.submissions, row=issuer?.row, recent=s?.filings?.recent;
  const digest=/^documents\/([a-f0-9]{64})$/.exec(row?.submissions_key||'')?.[1];
  if(!digest||!Number.isFinite(Date.parse(row.refreshed_at))||
     !/^[1-9]\d{0,9}$/.test(cik)||!raw||Object.hasOwn(raw,'cik')||
     typeof raw.entityName!=='string'||!raw.entityName.trim()||raw.entityName!==s?.name||String(s.cik).padStart(10,'0')!==cik.padStart(10,'0')||
     event?.cik!==cik||!Array.isArray(event.sources)||!event.ticker||!Array.isArray(s.tickers)||!s.tickers.includes(event.ticker)||
     !recent||!['accessionNumber','form','filingDate'].every(key=>Array.isArray(recent[key])&&
       recent[key].length===recent.accessionNumber.length))return null;
  const filings=new Map(recent.accessionNumber.map((a,i)=>[a,[recent.form[i],recent.filingDate[i]]]));
  if(filings.size!==recent.accessionNumber.length)return null;
  const matched=new Set();
  for(const ns of Object.values(raw.facts||{}))for(const concept of Object.values(ns||{})){
    if(!concept?.units)return null;
    for(const items of Object.values(concept.units)){
      if(!Array.isArray(items))return null;
      for(const item of items){
        const record=filings.get(item?.accn);
        if(!record||!/^\d{10}-\d{2}-\d{6}$/.test(item.accn)||!item.form||record[0]!==item.form||
           !/^\d{4}-\d{2}-\d{2}$/.test(item.filed)||record[1]!==item.filed)return null;
        if(/^(10-Q|10-K|20-F|40-F)$/.test(item.form))matched.add(item.accn);
      }
    }
  }
  if(matched.size<2)return null;
  const source=event.sources?.find(a=>matched.has(a.accession)&&event.id==='sec:'+a.accession&&
    a.representation==='complete_submission'&&/^[a-f0-9]{64}$/.test(a.sha256)&&
    a.url==='https://www.sec.gov/Archives/edgar/data/'+cik+'/'+a.accession.replaceAll('-','')+'/'+a.accession+'.txt');
  if(!source)return null;
  return {method:'sec_submissions_full_accession_match',cik,entity_name:s.name,
    submissions_url:'https://data.sec.gov/submissions/CIK'+cik.padStart(10,'0')+'.json',
    submissions_sha256:digest,submissions_at:row.refreshed_at,
    accession:source.accession,primary_sha256:source.sha256,filing_count:matched.size};
}

export function retryMissingIssuer(row){
  if(row.kind!=='rescore'||row.error!=='Companyfacts issuer identity mismatch')return false;
  try{return JSON.parse(row.payload)?.id==='sec:0001062993-26-006221';}catch{return false;}
}
