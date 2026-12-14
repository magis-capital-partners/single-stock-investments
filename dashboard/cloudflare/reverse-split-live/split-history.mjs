// Primary-source completion evidence and narrow reviewed action aliases.
// Original history rows are never edited. Reviews apply to new decisions only.
export const HISTORY_REVIEW_VERSION='completed_split_history.2026-11-10.v1';
const MONTH='(?:January|February|March|April|May|June|July|August|September|October|November|December)',DATE=MONTH+'\\s+\\d{1,2},?\\s+20\\d{2}',SPLIT='(?:reverse(?:[ -]+(?:stock|share))?[ -]+split|share[ -]+consolidation)';
const RATIO_TERM = String.raw`(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|[0-9]+(?:\.[0-9]+)?)`;
// Inline filing tags can leave spaces around the ratio's hyphens.
const RATIO = RATIO_TERM + String.raw`\s*(?:-\s*(?:for|to)\s*-|:)\s*` + RATIO_TERM;

export function canonicalCik(value) {
 const cik=String(value??'');
 return /^\d{1,10}$/.test(cik)&&Number(cik)>0 ? String(Number(cik)) : null;
}

export function issuerHistoryQuery(cik, beforeDay) {
 const id=canonicalCik(cik);
 return {
  sql:'SELECT payload FROM rs_history WHERE cik IN (?,?) AND effective_date<? ORDER BY effective_date,id',
  args:[id,id?.padStart(10,'0')??null,beforeDay],
 };
}

export function completedSplitEvidence(text,{published_at,filed_on,now=new Date().toISOString()}={}){
 const s=String(text).replace(/\s+/g,' '),found=[];
 // Use the SEC filing's own calendar date. Date-only availability can be the next day.
 const charterSplit=String.raw`\bfiled (?:an amendment to|a certificate of amendment to) (?:its|the Company's|the Company’s|the) (?:Amended and Restated )?(?:Certificate|Articles) of Incorporation(?:, as amended,)?(?: with the (?:[A-Za-z]+ )?Secretary of State(?: of the State of [A-Za-z]+(?: [A-Za-z]+){0,4})?)?,? to effect (?:a|the) (?:[\w.-]+-(?:for|to)-[\w.-]+ )?`+
  SPLIT+String.raw`(?: of (?:its|the Company['’]s) (?:issued and outstanding )?common stock(?: and treasury stock)?)?, effective (?:as of|on) (?:\d{1,2}:\d{2} (?:[ap]\.m\.|[AP]M)(?: Eastern Time)? on )?(`+DATE+String.raw`)(?=\s*(?:\([^()]{0,100}\))?\s*(?:[.;]|$))`;
 const patterns=[
  [charterSplit,1],
  // Count a combination only when the completed issuer action explicitly
  // combines multiple existing shares into one. Trading day is not a second action.
  [String.raw`On (`+DATE+String.raw`), the Company effected a share combination of its shares at a ratio of (?:[a-z-]+ )?\(?([1-9]\d*)\)? shares into (?:one(?: \(1\))?|1)\b`,1],
  ['(?:^|[.;] )On ('+DATE+'), the '+SPLIT+' became effective and (?:that )?trading in its common stock[^.;]{0,100}?on a split-adjusted basis began',1],
  // The completion verb must describe the split, not a shareholder meeting.
  [SPLIT+'(?:,?\\s+(?:that|which))?\\s+(?:was\\s+(?:effected|implemented|completed|effective)|effected|implemented|completed|became effective|took effect)[^.;]{0,75}?('+DATE+')',1],
  ['(?:effected|implemented|completed)\\s+(?:(?:a|an|the|its)\\s+)?(?:'+RATIO+'\\s+)?'+SPLIT+'[^.;]{0,100}?('+DATE+')',1],
  ['('+DATE+')[, ]{0,5}(?:the\\s+)?(?:company|we|[A-Z][A-Za-z]+)\\s+(?:had\\s+)?(?:effected|implemented|completed)\\s+(?:(?:a|an|the|its)\\s+)?(?:'+RATIO+'\\s+)?'+SPLIT,1],
  ['(?:began|commenced|started)\\s+trading[^.;]{0,110}?(?:'+SPLIT+'[ -]+adjusted\\s+basis|adjusted\\s+basis[^.;]{0,65}?'+SPLIT+')[^.;]{0,45}?('+DATE+')',1],
 ];
 for(const [pattern,group]of patterns)for(const m of s.matchAll(new RegExp(pattern,'gi'))){
  if(m[2]!==undefined&&Number(m[2])<=1)continue;
  const ms=Date.parse(m[group]);if(Number.isFinite(ms)&&new Date(ms).getUTCDate()!==Number(/\s(\d{1,2})/.exec(m[group])?.[1]))continue;const day=Number.isFinite(ms)?new Date(ms).toISOString().slice(0,10):null;
  if(!day||!published_at||day>published_at.slice(0,10)||day>=now.slice(0,10))continue;
  if(pattern===charterSplit&&(!/^\d{4}-\d{2}-\d{2}$/.test(filed_on||'')||day>=filed_on))continue;
  const prefix=s.slice(Math.max(0,m.index-45),m.index);if(/(?:not|never|may|might|will|would|could|should|plans? to|planned to|intends? to|expects? to|expected to)\s*(?:(?:have|be|have been)\s+)?$/i.test(prefix))continue;
  if(!found.some(r=>r.date===day&&r.clause===m[0]))found.push({date:day,clause:m[0],basis:'completed_split_bound_clause'});
 }
 return found;
}
export const REVIEWED_SPLIT_HISTORY=Object.freeze({
 schema:'primary_split_history_review.v1',version:HISTORY_REVIEW_VERSION,reviewed_at:'2026-11-10T17:24:06Z',reviewer:'Codex review of checksum-verified original primary submissions',cik:'2022416',complete_history:false,documented_count_is_lower_bound:true,
 actions:[
  {effective_date:'2024-11-27',trading_date:'2024-11-29',ratio:9,source_sha256:['05ff43bed5e62e81323ae33d71e504de998063ec6323105b636e392b31fc654b','54d5fcc746e9f98c053a8d291a858054276b722fd556a27c7e9dcb199d466707'],basis:'One 1-for-9 action: effective after November 27 close, reflected at November 29 trading.'},
  {effective_date:'2025-07-28',trading_date:'2025-07-29',ratio:15,source_sha256:['6016664840dd9386e28df61cfa6941a4ff7f1c053a8998a58d9f323193179e0e','0c7a9eb85bdf660743a7a508bb878a4e8a5bd6c355f8b698b580830632c5dacb'],basis:'One 1-for-15 action: effective after July 28 close, adjusted trading July 29.'},
 ],
 excluded:[{effective_date:'2025-07-14',source_sha256:'59be7bb859f5f049620c89a8882cb5378c4cd99fe4c4e38e5eec9ea98285d521',basis:'July 14 is the completed shareholder meeting; this July 22 source says the split will be effective July 28.'}],
 preserved_completed:[{effective_date:'2026-05-28',ratio:10,source_sha256:'e572b762e0b67107bc280d8b916b34788aebc7182a4ad41928508824d3a470ac'}],
 scope:'Only the named issuer, dates and exact primary-source hashes. No date-window heuristic; no original history row, decision or fill is rewritten.'
});
export function reviewedPriorHistory(rows,now=new Date().toISOString()){
 const review=REVIEWED_SPLIT_HISTORY;if(Date.parse(now)<Date.parse(review.reviewed_at))return rows;
 return rows.map(r=>{
  if(canonicalCik(r.cik)!==review.cik)return r;
  const rejected=review.excluded.find(x=>x.effective_date===r.effective_date&&x.source_sha256===r.source_sha256);
  if(rejected)return {...r,verified:false,original_verified:r.verified,history_review:{version:review.version,reviewed_at:review.reviewed_at,disposition:'not_a_completed_split',reason:rejected.basis}};
  const action=review.actions.find(x=>[x.effective_date,x.trading_date].includes(r.effective_date)&&x.source_sha256.includes(r.source_sha256));
  return action?{...r,source_effective_date:r.effective_date,effective_date:action.effective_date,first_adjusted_trading_date:action.trading_date,ratio:action.ratio,history_review:{version:review.version,reviewed_at:review.reviewed_at,disposition:'same_split_action',reason:action.basis}}:r;
 });
}
export async function queueReviewedHistoryRepair(env,{hash,enqueue}){
 const marker='repair:'+HISTORY_REVIEW_VERSION;if(await env.DB.prepare('SELECT value FROM rs_state WHERE key=?').bind(marker).first())return;
 const original=(await env.DB.prepare('SELECT * FROM rs_history WHERE cik=? ORDER BY effective_date').bind(REVIEWED_SPLIT_HISTORY.cik).all()).results;
 const raw=JSON.stringify({schema:'split_history_repair_receipt.v1',review:REVIEWED_SPLIT_HISTORY,recorded_at:new Date().toISOString(),original_history_rows:original,original_rows_unchanged:true,not_original_clock_fills:true}),key='review/repairs/'+await hash(raw)+'.json';
 await env.EVIDENCE.put(key,new TextEncoder().encode(raw),{httpMetadata:{contentType:'application/json'}});
 const accession='0001185185-26-001520',payload={cik:'1876766',accession,published_at:'2026-04-29T04:00:00.000Z',url:'https://www.sec.gov/Archives/edgar/data/1876766/000118518526001520/0001185185-26-001520.txt',expected_sha256:'b9bab50f402ebdb3e8bee8f8fa16b6a3df6f9af6e438469c11e5f34e6490618e',repair_version:HISTORY_REVIEW_VERSION};
 await enqueue('history_filing',payload,14,'history-filing-review:'+HISTORY_REVIEW_VERSION+':'+accession);
 for(const r of (await env.DB.prepare('SELECT id FROM rs_events WHERE cik=?').bind(REVIEWED_SPLIT_HISTORY.cik).all()).results)await enqueue('rescore',{id:r.id},14,'history-review-rescore:'+HISTORY_REVIEW_VERSION+':'+r.id);
 await env.DB.prepare('INSERT OR IGNORE INTO rs_state VALUES(?,?,?)').bind(marker,JSON.stringify({at:new Date().toISOString(),original_object_key:key,target_cik:'1876766',history_view_cik:REVIEWED_SPLIT_HISTORY.cik,historical_decisions_unchanged:true}),new Date().toISOString()).run();
}

const PREVIOUS_WATCHLIST_HISTORY_VERSION='watchlist_completed_history.2026-12-04.v1';
export const WATCHLIST_HISTORY_VERSION='watchlist_completed_history.2026-12-07.v2';
export const WATCHLIST=Object.freeze([
 {ticker:'APRE',cik:'1781983'}, {ticker:'CIGL',cik:'2001794'}, {ticker:'OPNW',cik:'1104038'},
 {ticker:'MDXH',cik:'1872529'}, {ticker:'YMAT',cik:'1875016'}, {ticker:'CETX',cik:'1435064'},
 {ticker:'BOLD',cik:'1782303'},
]);
const WATCHLIST_CIKS=WATCHLIST.map(row=>row.cik);
const BOLD_HISTORY_FILING = Object.freeze({
 ticker:'BOLD',cik:'1782303',accession:'0000950170-24-058188',filed_on:'2024-05-13',
 effective_date:'2024-03-19',ratio:19.5,
 expected_sha256:'7f6cc16742e6b968c02e17f47de6bf8b081f2b5480da3cbbbf94e9dd03610d69',
});
export const WATCHLIST_HISTORY_FILINGS=Object.freeze([
 BOLD_HISTORY_FILING,
 {ticker:'APRE',cik:'1781983',accession:'0001104659-23-019906',filed_on:'2023-02-13',effective_date:'2023-02-10',ratio:20,expected_sha256:'2a9e826fc15eac3c69a88561217d553d033c2baaa363acf361460f9b2175a303'},
 {ticker:'OPNW',cik:'1104038',accession:'0001214659-22-003917',filed_on:'2022-03-14',effective_date:'2020-06-18',ratio:50,expected_sha256:'7319d9a13921409ec79d5a018778bce3a173d157aaa60161c910da50cdf88a58'},
 {ticker:'CETX',cik:'1435064',accession:'0001493152-19-013047',filed_on:'2019-08-19',effective_date:'2019-06-13',ratio:8,expected_sha256:'de81d5f566506d3dc270eac916635f38161a40f986939d4d4b1c0af19b1a0b40'},
]);

export async function queueWatchlistHistoryBackfill(env,{hash,enqueue,dateOnlyAvailable}){
 const marker='repair:'+WATCHLIST_HISTORY_VERSION;
 if(await env.DB.prepare('SELECT value FROM rs_state WHERE key=?').bind(marker).first())return;
 const previous=await env.DB.prepare('SELECT value FROM rs_state WHERE key=?').bind('repair:'+PREVIOUS_WATCHLIST_HISTORY_VERSION).first();
 const filings=previous?[BOLD_HISTORY_FILING]:WATCHLIST_HISTORY_FILINGS;
 const placeholders=WATCHLIST_CIKS.map(()=>'?').join(',');
 const originals=(await env.DB.prepare('SELECT * FROM rs_history WHERE cik IN ('+placeholders+') ORDER BY cik,effective_date').bind(...WATCHLIST_CIKS).all()).results;
 const at=new Date().toISOString();
 const raw=JSON.stringify({version:WATCHLIST_HISTORY_VERSION,recorded_at:at,watchlist_ciks:WATCHLIST_CIKS,original_history_rows:originals,planned_filings:filings,complete_history:false});
 const key='review/repairs/'+await hash(raw)+'.json';
 await env.EVIDENCE.put(key,new TextEncoder().encode(raw),{httpMetadata:{contentType:'application/json'}});
 for(const {ticker,cik,accession,filed_on,effective_date,ratio,expected_sha256} of filings){
  const url='https://www.sec.gov/Archives/edgar/data/'+cik+'/'+accession.replaceAll('-','')+'/'+accession+'.txt';
  const payload={cik,accession,filed_on,published_at:dateOnlyAvailable(filed_on),url,expected_sha256,expected_effective_date:effective_date,reviewed_ratio:ratio,repair_version:WATCHLIST_HISTORY_VERSION};
  await enqueue('history_filing',payload,['APRE','BOLD'].includes(ticker)?14:5,'history-filing-review:'+WATCHLIST_HISTORY_VERSION+':'+accession);
 }
 const receipt=JSON.stringify({at,original_object_key:key,queued:filings.length,complete_history:false});
 await env.DB.prepare('INSERT OR IGNORE INTO rs_state VALUES(?,?,?)').bind(marker,receipt,at).run();
}
