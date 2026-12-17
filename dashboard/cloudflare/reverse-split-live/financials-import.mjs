// External collector only. Verified scores survive handoffs; urgent lookups bypass batch warming.
import {matchQuarterlyRelease} from './financial-context.mjs';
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
export const FINANCIAL_EVIDENCE_REVISION='primary_source_reconciliation.2026-12-16.v2';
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
  // The compact ledger contains only resolved facts. Rebuilding that subset
  // must never erase a refusal from the complete source profile.
  if(saved.profile.coverage.conflicts?.length){
    p.coverage.conflicts=saved.profile.coverage.conflicts;
    p.coverage.status='needs_review';
    const refusal={status:'financial_source_conflict',score:null};
    Object.assign(p.policy_financials,refusal);
    Object.assign(p.issuer_financials,refusal);
    Object.assign(p.policy_financials.pre_revenue_shadow,refusal);
  }
  const matched=(saved.releases||[]).filter(r=>saved.profile.sources.some(source=>
    source.form==='8-K' && source.sha256===r.sha256 && source.url===r.url &&
    source.filed===r.filed && source.published_at===r.published_at && source.observed_at===r.observed_at))
    .map(r=>matchQuarterlyRelease(r,saved.raw,p.policy_financials,cutoff)).filter(Boolean);
  if(matched.length){
    p.policy_financials.reconciled_releases=matched;
    p.policy_financials.financial_input_accessions=[...new Set([
      ...(p.policy_financials.financial_input_accessions||[]),...matched.map(m=>m.accession)])];
  }
  return {...p.policy_financials,facts_sha256:saved.profile.facts_sha256,profile_observed_at:saved.profile.observed_at,conflicts:p.coverage.conflicts,disclosure_gaps:[...(saved.profile.disclosure_gaps||[]),...(saved.reviewed_disclosure_gaps||[])].filter(g=>Date.parse(g.observed_at)<=Date.parse(cutoff)&&Date.parse(g.published_at)<=Date.parse(cutoff)),evidence_revision:FINANCIAL_EVIDENCE_REVISION,issuer_financials:p.issuer_financials,source_profile_version:saved.profile.version,coverage_status:p.coverage.status,source_url:saved.profile.sources[0]?.url,source_sha256:saved.profile.collection.api_source_sha256||saved.profile.sources[0]?.sha256};
}
async function verifiedCompanyFacts(env,digest,signal,urgent){
  if(!digest)return null;
  if(!/^[a-f0-9]{64}$/.test(digest))throw new Error('Financial API digest invalid');
  const object=await env.EVIDENCE.get('documents/'+digest,{signal,urgent});
  if(!object)throw new Error('Financial API cache missing');
  const bytes=new Uint8Array(await object.arrayBuffer());
  if(await sha(bytes)!==digest)throw new Error('Financial API checksum mismatch');
  return JSON.parse(new TextDecoder().decode(bytes));
}
async function loadEnhanced(env,cik,{version,signal,rescore=false,urgent=false}={}){
  const profile=await read(env,`financials/profiles/${cik}/${version||'latest'}.json`,signal,urgent);if(!profile)return false;
  if(profile.cik!==cik||profile.schema!==FINANCIAL_VERSION||!/^[a-f0-9]{64}$/.test(profile.version||'')||(version&&profile.version!==version))throw new Error('Financial profile identity mismatch');
  if(rescore && env.financialProfileVersions.get(cik)===profile.version)return true;
  const cached=env.financialScoreCache.get(cik)?.score;
  if(version && cached?.profile_observed_at && Date.parse(profile.observed_at)<Date.parse(cached.profile_observed_at))
    return false;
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
  const [ledger,rawDoc]=await Promise.all([read(env,profile.facts_object_key,signal,urgent),verifiedCompanyFacts(env,profile.collection.api_source_sha256,signal,urgent)]);
  if(!ledger||ledger.schema!==FINANCIAL_VERSION||ledger.cik!==cik||ledger.source_profile_version!==profile.version||!Array.isArray(ledger.facts)||ledger.facts.length>15000||!profile.facts_sha256||await sha(JSON.stringify(ledger))!==profile.facts_sha256)throw new Error('Financial fact ledger integrity check failed');
  const raw=rawDoc||{cik,facts:{}};if(String(Number(raw.cik))!==cik||(profile.collection.api_source_sha256&&!rawDoc))throw new Error('Financial API cache identity mismatch');
  if(signal?.aborted)throw signal.reason;
  const saved={profile,raw,facts:ledger.facts,releases:ledger.releases};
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
  env.cacheFinancialFallback=async(cik,score,at,capturedAt,raw)=>{
    const retained=env.financialProfiles.get(cik);
    if(raw&&String(Number(raw.cik))!==cik)throw new Error('Financial fallback issuer mismatch');
    // A fresh Company Facts response can omit entire foreign interim reports.
    // Recompute from the integrity-checked ledger with the new API observations.
    if(retained&&raw){
      const api={form:'SEC_COMPANYFACTS',url:score.source_url,sha256:score.source_sha256,published_at:capturedAt};
      const profile={...retained.profile,sources:[api,...retained.profile.sources.filter(r=>r.form!=='SEC_COMPANYFACTS')]};
      const combined=calculate({...retained,profile,raw},cik,at);
      score={...combined,...(score.issuer_evidence?{issuer_evidence:score.issuer_evidence}:{}),
        source_sha256:score.source_sha256,source_url:score.source_url,
        facts_sha256:retained.profile.facts_sha256};
    }
    const previous=env.financialScoreCache.get(cik);
    if(!retained && previous?.score.source_profile_version &&
       (previous.score.period>=(score.period||'') || previous.score.status==='financial_source_conflict')){
      // Losing the in-memory ledger does not invalidate an already established refusal.
      const status=['financial_source_conflict','stale_or_missing_period'].includes(previous.score.status)
        ? previous.score.status : 'financial_profile_refresh_required';
      return {...previous.score,score:null,status,issuer_financials:{...previous.score.issuer_financials,score:null,status},
        pre_revenue_shadow:{...previous.score.pre_revenue_shadow,score:null,status}};
    }
    const saved=await rememberScore(env,cik,score,at,capturedAt);
    const newer=unincorporatedFinancialFiling(saved,at,env.financialMaterialFilings.get(cik));
    if(newer)return {...score,score:null,status:'financial_disclosure_pending',pending_financial_filing:newer,
      issuer_financials:{...score.issuer_financials,score:null,status:'financial_disclosure_pending'},
      pre_revenue_shadow:{...score.pre_revenue_shadow,score:null,status:'financial_disclosure_pending'}};
    return usableCache(env,cik,saved,at)||score;
  };
  env.ensureFinancialProfile=async(cik,{maximumMs=12000}={})=>{
    cik=String(Number(cik));if(!validCik(cik))return false;
    if(env.scoreFinancialProfile(cik,new Date().toISOString()))return true;
    if(env.financialLoads.has(cik)){let timer;try{return await Promise.race([env.financialLoads.get(cik),new Promise(resolve=>{timer=setTimeout(()=>resolve(false),maximumMs);})]);}finally{clearTimeout(timer);}}
    const signal=AbortSignal.timeout(maximumMs),task=(async()=>{
      if(await loadEnhanced(env,cik,{signal,urgent:true})&&env.scoreFinancialProfile(cik,new Date().toISOString()))return true;
      // Never let the bulk API-only shard displace an expired exhibit ledger.
      // The caller will fetch fresh Company Facts and reconcile it with the ledger.
      if(env.financialProfiles.has(cik))return false;
      const prepared=await loadPreparedFinancial(env,cik,{signal});if(!prepared)return false;
      const at=new Date().toISOString();
      return Boolean(usableCache(env,cik,await rememberScore(env,cik,prepared,at),at));
    })().finally(()=>env.financialLoads.delete(cik));env.financialLoads.set(cik,task);return task;
  };
  env.onFinancialDisclosure=async disclosure=>{
    if(!validCik(disclosure.cik)||!Number(disclosure.cik))throw new Error('Invalid financial issuer');
    const cik=String(Number(disclosure.cik)),at=new Date().toISOString();
    disclosure={...disclosure,cik};
    if(disclosure.changes_financial_statements===true&&validCik(cik)&&/^\d{10}-\d{2}-\d{6}$/.test(disclosure.accession||'')&&Number.isFinite(Date.parse(disclosure.published_at))){
      const old=env.financialMaterialFilings.get(cik);
      if(!old||Date.parse(disclosure.published_at)>Date.parse(old.published_at)){
        const filing={cik,accession:disclosure.accession,published_at:disclosure.published_at,observed_at:at};
        env.financialMaterialFilings.set(cik,filing);
        await env.DB.prepare('INSERT INTO rs_state VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at').bind(filingKey(cik),JSON.stringify(filing),at).run();
      }
    }
    const key='financial_need:'+cik;
    const old=await env.DB.prepare('SELECT value FROM rs_state WHERE key=?').bind(key).first();
    if(old && Date.parse(JSON.parse(old.value).first_seen_at)>Date.parse(disclosure.first_seen_at))return;
    await env.DB.prepare('INSERT INTO rs_state VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at')
      .bind(key,JSON.stringify(disclosure),at).run();
  };
}
export async function publishFinancialNeeds(env){
  const {results}=await env.DB.prepare("SELECT key,value,updated_at FROM rs_state WHERE key>='financial_need:' AND key<'financial_need;' ORDER BY updated_at DESC LIMIT 100").all();
  if(!results.length || results[0].updated_at===env.lastNeedPublished)return;
  await env.assertCollectorLease?.();
  await env.EVIDENCE.put('collector-dashboard/recent-financial-needs.json',
    new TextEncoder().encode(JSON.stringify(results)),{urgent:true,httpMetadata:{contentType:'application/json'}});
  env.lastNeedPublished=results[0].updated_at;
}
// The complete manifest is paginated and can trail a just-published issuer.
export async function refreshRecentProfiles(env){
  const since=new Date(Date.now()-900_000).toISOString();
  const {results}=await env.DB.prepare(`SELECT cik, MAX(first_seen_at) AS seen FROM rs_events
    WHERE first_seen_at>=? AND cik IS NOT NULL AND json_extract(payload,'$.status')='scheduled'
    GROUP BY cik ORDER BY seen DESC LIMIT 40`).bind(since).all();
  env.recentProfileChecks ||= new Map();
  const active=results.map(r=>String(Number(r.cik))).filter(cik=>validCik(cik)&&!env.financialLoads.has(cik));
  const cik=active.sort((a,b)=>(env.recentProfileChecks.get(a)||0)-(env.recentProfileChecks.get(b)||0))[0];
  if(!cik)return;
  env.recentProfileChecks.set(cik,Date.now());
  const task=loadEnhanced(env,cik,{urgent:true,rescore:true,signal:AbortSignal.timeout(12000)})
    .finally(()=>env.financialLoads.delete(cik));
  env.financialLoads.set(cik,task);
  return task;
}
export async function importFinancialProfiles(env,{maximum=12}={}){
  const manifest=await read(env,'financials/manifest-latest.json');if(!manifest||manifest.schema!==FINANCIAL_VERSION)return;
  const watch=new Set(WATCHLIST.map(row=>row.cik));
  const active=(await env.DB.prepare("SELECT cik, MAX(first_seen_at) AS seen FROM rs_events WHERE first_seen_at>=? AND cik IS NOT NULL GROUP BY cik")
    .bind(new Date(Date.now()-86400000).toISOString()).all()).results;
  const recent=new Map(active.map(r=>[String(Number(r.cik)),r.seen]));
  const profiles=[...manifest.profiles].sort((a,b)=>
    (recent.get(b.cik)||'').localeCompare(recent.get(a.cik)||'')||Number(watch.has(b.cik))-Number(watch.has(a.cik)));
  let count=0;
  const failures=[];
  env.financialRetryAfter ||= new Map();
  for(const item of profiles){
    if((env.financialRetryAfter.get(item.cik)||0)>Date.now())continue;
    if(count>=maximum)break;if(!validCik(item.cik)||!/^[a-f0-9]{64}$/.test(item.version))continue;
    if(env.financialProfileVersions.get(item.cik)===item.version||env.financialLoads.has(item.cik))continue;
    count++;
    const task=loadEnhanced(env,item.cik,{version:item.version,rescore:true,urgent:recent.has(item.cik)}).finally(()=>env.financialLoads.delete(item.cik));env.financialLoads.set(item.cik,task);
    try{
      await task;
      env.financialRetryAfter.delete(item.cik);
    }catch(error){
      env.financialRetryAfter.set(item.cik,Date.now()+60_000);
      failures.push(item.cik+': '+error.message);
    }
  }
  if(failures.length)throw new Error(failures.join(', '));
}
