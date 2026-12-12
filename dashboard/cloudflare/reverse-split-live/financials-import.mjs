// External collector only. Verified scores survive handoffs; urgent lookups bypass batch warming.
import {buildFinancialProfile,FINANCIAL_VERSION} from './financials-core.mjs';
import {usableFinancialScore,unincorporatedFinancialFiling} from './financial-cache.mjs';
import {enqueue,sha} from './worker.mjs';
import {loadPreparedFinancial} from './prepared-universe.mjs';
import {financialDisclosureGap} from './disclosure-gaps.mjs';
import {WATCHLIST} from './split-history.mjs';
const read=async(env,key,signal,urgent=false)=>{const o=await env.EVIDENCE.get(key,{signal,urgent});return o?o.json():null;};
const validCik=cik=>/^\d{1,10}$/.test(String(cik));
const cacheKey=cik=>'financial_score_cache:'+cik;
const filingKey=cik=>'financial_material_filing:'+cik;
export const FINANCIAL_EVIDENCE_REVISION='primary_source_reconciliation.2026-12-11.v1';
const cacheOptions={schema:FINANCIAL_VERSION,revision:FINANCIAL_EVIDENCE_REVISION};
const usableCache=(env,cik,saved,cutoff)=>usableFinancialScore(saved,cutoff,env.financialMaterialFilings.get(cik),cacheOptions);
const accessionFromURL=url=>/\/(\d{10}-\d{2}-\d{6})\.(?:txt|html?)$/.exec(url||'')?.[1]||
  /\/edgar\/data\/\d+\/(\d{10})(\d{2})(\d{6})\//.exec(url||'')?.slice(1).join('-');
export const MAX_RETAINED_FINANCIAL_PROFILES=24;
export function retainFinancialProfile(env,cik,saved){
  env.financialProfiles.delete(cik);env.financialProfiles.set(cik,saved);
  while(env.financialProfiles.size>MAX_RETAINED_FINANCIAL_PROFILES)env.financialProfiles.delete(env.financialProfiles.keys().next().value);
}
async function rememberScore(env,cik,score,computed_at,source_checked_at=score.prepared_at||computed_at){
  const accessions=[...new Set([...(score.financial_input_accessions||[]),...(score.evidence||[]).map(row=>row.accn||row.accession||accessionFromURL(row.source_url)).filter(Boolean)])];
  const saved={schema:FINANCIAL_VERSION,calculation_revision:FINANCIAL_EVIDENCE_REVISION,cik,computed_at,source_checked_at,accessions,score};
  if(Date.parse(env.financialScoreCache.get(cik)?.computed_at)>Date.parse(computed_at))return saved;
  env.financialScoreCache.set(cik,saved);
  await env.DB.prepare('INSERT INTO rs_state VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at WHERE excluded.updated_at>=rs_state.updated_at').bind(cacheKey(cik),JSON.stringify(saved),computed_at).run();
  return saved;
}
function bestAvailableSourceClock(profile,at){
  const clocks=profile.sources.map(source=>source.form==='SEC_COMPANYFACTS'?source.published_at:source.observed_at)
    .filter(value=>Number.isFinite(Date.parse(value))&&Date.parse(value)<=Date.parse(at)).sort();
  return clocks.at(-1)||profile.observed_at||at;
}
function calculate(saved,cik,cutoff){
  const p=buildFinancialProfile({cik,companyfacts:saved.raw,facts:saved.facts,sources:saved.profile.sources,as_of:cutoff,instrument:saved.profile.coverage.instrument,financial_context:saved.profile.financial_context});
  return {...p.policy_financials,disclosure_gaps:[...(saved.profile.disclosure_gaps||[]),...(saved.reviewed_disclosure_gaps||[])].filter(g=>Date.parse(g.observed_at)<=Date.parse(cutoff)&&Date.parse(g.published_at)<=Date.parse(cutoff)),evidence_revision:FINANCIAL_EVIDENCE_REVISION,issuer_financials:p.issuer_financials,source_profile_version:saved.profile.version,coverage_status:p.coverage.status,source_url:saved.profile.sources[0]?.url,source_sha256:saved.profile.collection.api_source_sha256||saved.profile.sources[0]?.sha256};
}
async function loadEnhanced(env,cik,{version,signal,rescore=false,urgent=false}={}){
  const profile=await read(env,`financials/profiles/${cik}/${version||'latest'}.json`,signal,urgent);if(!profile)return false;
  if(profile.cik!==cik||profile.schema!==FINANCIAL_VERSION||!/^[a-f0-9]{64}$/.test(profile.version||'')||(version&&profile.version!==version))throw new Error('Financial profile identity mismatch');
  const retained=env.financialProfiles.get(cik);
  if(retained?.profile.version===profile.version){
    const at=new Date().toISOString();
    if(urgent&&!env.scoreFinancialProfile(cik,at)){
      const score=calculate(retained,cik,at);
      await rememberScore(env,cik,score,at,bestAvailableSourceClock(profile,at));
    }
    return true;
  }
  if(profile.facts_object_key!==`financials/facts/${cik}/${profile.version}.json`)throw new Error('Unexpected financial ledger path');
  const [ledger,rawDoc]=await Promise.all([read(env,profile.facts_object_key,signal,urgent),profile.collection.api_source_sha256?read(env,'documents/'+profile.collection.api_source_sha256,signal,urgent):null]);
  if(!ledger||ledger.schema!==FINANCIAL_VERSION||ledger.cik!==cik||ledger.source_profile_version!==profile.version||!Array.isArray(ledger.facts)||ledger.facts.length>15000||!profile.facts_sha256||await sha(JSON.stringify(ledger))!==profile.facts_sha256)throw new Error('Financial fact ledger integrity check failed');
  const raw=rawDoc||{cik,facts:{}};if(String(Number(raw.cik))!==cik||(profile.collection.api_source_sha256&&!rawDoc))throw new Error('Financial API cache identity mismatch');
  if(signal?.aborted)throw signal.reason;
  const saved={profile,raw,facts:ledger.facts};
  const at=new Date().toISOString();
  const request=(await (env.controlDB||env.DB).prepare('SELECT value FROM rs_state WHERE key=?').bind('reviewed_disclosure_source:'+cik).first())?.value;
  if(request){const s=JSON.parse(request),u=new URL(s.url);if(s.cik!==cik||u.origin!=='https://www.sec.gov'||!u.pathname.startsWith('/Archives/edgar/data/'+cik+'/')||!Number.isFinite(Date.parse(s.published_at))||!/^[a-f0-9]{64}$/.test(s.sha256||''))throw new Error('Reviewed financial disclosure binding is invalid');const o=await env.EVIDENCE.get('documents/'+s.sha256);if(!o)throw new Error('Reviewed financial disclosure is missing');const bytes=new Uint8Array(await o.arrayBuffer());if(bytes.length>5*1024*1024||await sha(bytes)!==s.sha256)throw new Error('Reviewed financial disclosure checksum mismatch');const gap=financialDisclosureGap(bytes,s,at);if(gap)saved.reviewed_disclosure_gaps=[gap];}
  const score=calculate(saved,cik,at);retainFinancialProfile(env,cik,saved);await rememberScore(env,cik,score,at,bestAvailableSourceClock(profile,at));env.financialProfileVersions.set(cik,profile.version);
  if(rescore)for(const e of (await env.DB.prepare('SELECT id FROM rs_events WHERE cik=?').bind(cik).all()).results)await enqueue(env,'rescore',{id:e.id},14,'financial-profile:'+FINANCIAL_EVIDENCE_REVISION+':'+profile.version+':'+e.id);
  return true;
}
export function installFinancialImport(env){
  env.financialProfiles=new Map();env.financialScoreCache=new Map();env.financialMaterialFilings=new Map();env.financialLoads=new Map();env.financialProfileVersions=new Map();
  env.restoreFinancialScores=async()=>{
    const rows=(await env.DB.prepare("SELECT value FROM rs_state WHERE key>='financial_score_cache:' AND key<'financial_score_cache;' LIMIT 20000").all()).results;
    for(const row of rows)try{const saved=JSON.parse(row.value);if(saved.schema===FINANCIAL_VERSION&&validCik(saved.cik)){env.financialScoreCache.set(saved.cik,saved);if(saved.calculation_revision===FINANCIAL_EVIDENCE_REVISION&&/^[a-f0-9]{64}$/.test(saved.score?.source_profile_version||''))env.financialProfileVersions.set(saved.cik,saved.score.source_profile_version);}}catch{}
    const watermarks=(await env.DB.prepare("SELECT key,value FROM rs_state WHERE key>='financial_material_filing:' AND key<'financial_material_filing;'").all()).results;
    for(const row of watermarks)try{
      const filing=JSON.parse(row.value),cik=row.key.slice('financial_material_filing:'.length);
      if(validCik(cik)&&filing.cik===cik)env.financialMaterialFilings.set(cik,filing);
    }catch{}
    return env.financialScoreCache.size;
  };
  env.scoreFinancialProfile=(cik,cutoff)=>usableCache(env,cik,env.financialScoreCache.get(cik),cutoff);
  env.pendingFinancialDisclosure=(cik,cutoff)=>
    unincorporatedFinancialFiling(env.financialScoreCache.get(cik),cutoff,env.financialMaterialFilings.get(cik));
  env.cacheFinancialFallback=async(cik,score,at,capturedAt)=>{
    const current=env.financialScoreCache.get(cik);
    const material=env.financialMaterialFilings.get(cik);
    // A date-only API refresh must not replace a newly normalized primary
    // statement while a separate material disclosure is being reconciled.
    const keepPrimary=current?.score?.source_profile_version&&current.computed_at<=at&&
      unincorporatedFinancialFiling(current,at,material)&&
      (current.score.issuer_statement_shadow||current.score.period>score.period);
    const saved=keepPrimary?current:await rememberScore(env,cik,score,at,capturedAt);
    score=saved.score;
    const newer=unincorporatedFinancialFiling(saved,at,material);
    if(newer)return {...score,score:null,status:'financial_disclosure_pending',pending_financial_filing:newer,
      ...(score.source_profile_version?{financial_disclosure_shadow:{period:score.period,score:score.score,
        source_profile_version:score.source_profile_version,accessions:saved.accessions,shadow_only:true}}:{}),
      issuer_financials:{...score.issuer_financials,score:null,status:'financial_disclosure_pending'},
      pre_revenue_shadow:{...score.pre_revenue_shadow,score:null,status:'financial_disclosure_pending'}};
    return usableCache(env,cik,saved,at)||score;
  };
  env.ensureFinancialProfile=async(cik,{maximumMs=4000}={})=>{
    cik=String(Number(cik));if(!validCik(cik))return false;
    if(env.scoreFinancialProfile(cik,new Date().toISOString()))return true;
    if(env.financialLoads.has(cik)){let timer;try{return await Promise.race([env.financialLoads.get(cik),new Promise(resolve=>{timer=setTimeout(()=>resolve(false),maximumMs);})]);}finally{clearTimeout(timer);}}
    const signal=AbortSignal.timeout(maximumMs),task=(async()=>{
      if(await loadEnhanced(env,cik,{signal,urgent:true})&&env.scoreFinancialProfile(cik,new Date().toISOString()))return true;
      if(env.financialProfiles.has(cik)&&env.pendingFinancialDisclosure(cik,new Date().toISOString()))return false;
      const prepared=await loadPreparedFinancial(env,cik,{signal});if(!prepared)return false;
      const at=new Date().toISOString();
      return Boolean(usableCache(env,cik,await rememberScore(env,cik,prepared,at),at));
    })().finally(()=>env.financialLoads.delete(cik));env.financialLoads.set(cik,task);return task;
  };
  const writing=new Map();
  env.onFinancialDisclosure=disclosure=>{
    const cik=String(disclosure.cik);
    const next=(writing.get(cik)||Promise.resolve()).catch(()=>{}).then(()=>saveDisclosure(disclosure));
    writing.set(cik,next);
    return next.finally(()=>{if(writing.get(cik)===next)writing.delete(cik);});
  };
  async function saveDisclosure(disclosure){
    const cik=String(disclosure.cik),at=new Date().toISOString();
    if(disclosure.changes_financial_statements===true&&validCik(cik)&&/^\d{10}-\d{2}-\d{6}$/.test(disclosure.accession||'')&&Number.isFinite(Date.parse(disclosure.published_at))){
      const old=env.financialMaterialFilings.get(cik);
      if(!old||Date.parse(disclosure.published_at)>Date.parse(old.published_at)){
        const filing={cik,accession:disclosure.accession,published_at:disclosure.published_at,observed_at:disclosure.captured_at||at};
        env.financialMaterialFilings.set(cik,filing);
      }
      // Keep blocking the cached score in memory if storage fails. A retried
      // disclosure must persist the newest watermark before acknowledging it.
      const latest=env.financialMaterialFilings.get(cik);
      await env.DB.prepare(`INSERT INTO rs_state VALUES(?,?,?)
        ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at
        WHERE julianday(json_extract(excluded.value,'$.published_at')) >
              julianday(json_extract(rs_state.value,'$.published_at'))`).bind(filingKey(cik),JSON.stringify(latest),at).run();
    }
    const key='financial_need:'+cik;
    const previous=(await env.DB.prepare('SELECT value FROM rs_state WHERE key=?').bind(key).first())?.value;
    const existing=previous?JSON.parse(previous):null;
    if(existing?.changes_financial_statements&&existing.filed>disclosure.filed)return;
    let request=disclosure;
    if(disclosure.changes_financial_statements&&disclosure.source_sha256){
      // Retain both the periodic and the earnings release when they arrive out of order.
      const sources=(existing?.sources||[existing]).filter(s=>s?.changes_financial_statements&&
        s.filed===disclosure.filed&&s.source_sha256!==disclosure.source_sha256);
      sources.push(disclosure);
      sources.sort((a,b)=>Number(/^(10-|20-F|40-F)/.test(b.form))-Number(/^(10-|20-F|40-F)/.test(a.form))||
        b.published_at.localeCompare(a.published_at));
      request={...sources[0],sources:sources.slice(0,8),
        observed_at:sources.map(s=>s.observed_at||s.captured_at||s.first_seen_at).filter(Boolean).sort().at(-1)};
    }else if(existing?.changes_financial_statements)return;
    await env.DB.prepare('INSERT INTO rs_state VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at').bind(key,JSON.stringify(request),at).run();
  };
}
export async function importFinancialProfiles(env,{maximum=12}={}){
  const manifest=await read(env,'financials/manifest-latest.json');if(!manifest||manifest.schema!==FINANCIAL_VERSION)return;
  const watch=new Set(WATCHLIST.map(row=>row.cik));
  const profiles=[...manifest.profiles].sort((a,b)=>Number(watch.has(b.cik))-Number(watch.has(a.cik)));
  let count=0;for(const item of profiles){
    if(count>=maximum)break;if(!validCik(item.cik)||!/^[a-f0-9]{64}$/.test(item.version))continue;
    if(env.financialProfileVersions.get(item.cik)===item.version||env.financialLoads.has(item.cik))continue;
    count++;
    const task=loadEnhanced(env,item.cik,{version:item.version,rescore:true}).finally(()=>env.financialLoads.delete(item.cik));env.financialLoads.set(item.cik,task);await task;
  }
}
