#!/usr/bin/env node
// The same research engine runs on GitHub-hosted runners or an independent machine.
// Cloudflare Free serves the dashboard; it does not parse financial filings.
import {pathToFileURL} from 'node:url';
import {appendFileSync} from 'node:fs';
import {parseArgs} from 'node:util';
import {setTimeout as delay} from 'node:timers/promises';
import {scheduled,dispatch,consume} from './worker.mjs';
import {openCheckpoint} from './checkpoint.mjs';
import {sendCheckpointUpload} from './checkpoint-upload.mjs';
import {archiveStorage,createReceiptArchive} from './checkpoint-receipts.mjs';
import {BACKUP_PREFIX,generationRoot} from './checkpoint-proofs.mjs';
import {makeMarketData} from './market-data.mjs';
import {makeDatabentoMarket} from './databento-market.mjs';
import {initializeShadow,shadowTick,putState} from './shadow-service.mjs';
import {watchCollector} from './watch.mjs';
import {createFeedReader} from './feed-reader.mjs';
import {recoverWatch} from './recovery.mjs';
import {extractAnnouncementText} from './announcement-text.mjs';
import {makeWarmDispatcher} from './warm-successor.mjs';
import {openRecoveryBundle,installRecoveryBundle} from './recovery-bundle.mjs';
import {quotaError} from './d1-usage.mjs';

// `httpStatus`, not `status`: financial harvest treats `status` 403/429 as an SEC cooldown and 404 as terminal.
export class ResearchStorageError extends Error{constructor(message,{httpStatus,service,method,path,code}={}){super(message);this.name='ResearchStorageError';Object.assign(this,{httpStatus,service,method,path,cloudflareCode:code});}}
// One rejected object write is deferred by callers that rewrite it later; credential failures and D1 control-plane errors are never deferred.
export const isolatedWriteFailure=e=>e instanceof ResearchStorageError&&e.service==='R2'&&e.method==='PUT'&&![401,403].includes(e.httpStatus);
const CONTENT_TYPE=/^[a-z0-9!#$%&'*+.^_`|~-]+\/[a-z0-9!#$%&'*+.^_`|~-]+(?:\s*;\s*[a-z0-9!#$%&'*+.^_`|~-]+=(?:[a-z0-9!#$%&'*+.^_`|~-]+|"[^"\\\x00-\x1f\x7f]*"))*$/i;
// Upstream servers supply archived documents' content types; R2 receives only a well-formed single media type.
export const safeContentType=value=>{const v=typeof value==='string'?value.trim():'';return v.length&&v.length<=255&&CONTENT_TYPE.test(v)?v:'application/octet-stream';};
export function cloudflareErrorDetail(text,secret){
  let detail=String(text||'');try{const body=JSON.parse(detail),errors=[...(body.errors||[]),...(Array.isArray(body.result)?body.result.flatMap(r=>r?.error?[{message:r.error}]:[]):[])];if(errors.length)detail=errors.map(e=>(e.code?e.code+' ':'')+(e.message||'')).join('; ');}catch{}
  if(secret)detail=detail.split(secret).join('[redacted]');detail=detail.replace(/\s+/g,' ').trim();return detail.length>300?detail.slice(0,300)+'…':detail;
}
export function remoteEnvironment({token,account,database,bucket,receiptBucket,checkpointUpload,fetcher=fetch,cadence=300,maxJobs=40,evidenceInterval=500,retryPause=delay}={}){
  if(!token||!account||!database||!bucket)throw new Error('Collector requires configured Cloudflare credentials and isolated research resources');
  const pending=[],usage={rows_read:0,rows_written:0,queries:0},base=`https://api.cloudflare.com/client/v4/accounts/${account}`,headers={authorization:'Bearer '+token};
  let evidenceSlot=0,environment;
  async function request(path,options={},allowMissing=false,authorizeDelete=null){
    for(let attempt=0;attempt<4;attempt++){
      if(path.startsWith('/r2/')&&!options.urgent){const slot=Math.max(Date.now(),evidenceSlot);evidenceSlot=slot+evidenceInterval;await delay(Math.max(0,slot-Date.now()),undefined,{signal:options.signal});}
      if(attempt&&options.method==='PUT')await (environment?.assertCollectorLease||environment?.assertFinancialLease||environment?.assertPreparationLease||environment?.assertStatusLease)?.();
      if(options.method==='DELETE'&&!(await authorizeDelete()))return null;
      options.signal?.throwIfAborted();const signal=options.signal?AbortSignal.any([options.signal,AbortSignal.timeout(45000)]):AbortSignal.timeout(45000);
      const {urgent,...requestOptions}=options;
      const send=checkpointUpload&&options.method==='PUT'&&path.startsWith(prefix+'collector-state/checkpoints/')&&options.body?.length>=1024*1024
        ?checkpointUpload:fetcher;
      const r=await send(base+path,{...requestOptions,headers:{...headers,...options.headers},signal});
      const daily = r.status===429 && path.startsWith('/d1/') && quotaError({message:await r.clone().text()});
      if(!daily&&(r.status===429||(path.startsWith('/r2/')&&[500,502,503,504].includes(r.status)))&&attempt<3){const seconds=Math.max(5,Math.min(120,Number(r.headers.get('retry-after'))||(r.status===429?30:1+attempt)));await r.body?.cancel();await retryPause(seconds*1000,undefined,{signal:options.signal});continue;}
      if(!r.ok&&!(allowMissing&&r.status===404)){
        const text=await r.text().then(t=>t.slice(0,4000),()=>''),method=(options.method||'GET').toUpperCase(),service=path.startsWith('/d1/')?'D1':path.startsWith('/r2/')?'R2':'Cloudflare API',shown=path.length>200?path.slice(0,200)+'…':path,detail=cloudflareErrorDetail(text,token);let code;try{code=JSON.parse(text).errors?.[0]?.code;}catch{}
        // Keep the "Research storage HTTP <status>" prefix: recoverWatch classifies transient failures by it.
        throw new ResearchStorageError(`Research storage HTTP ${r.status} from ${service} ${method} ${shown}`+(detail?`: ${detail}`:''),{httpStatus:r.status,service,method,path:shown,code});
      }
      return r;
    }
  }
  async function sql(body,{signal}={}){const r=await request(`/d1/database/${database}/query`,{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify(body),signal}),result=await r.json();if(!result.success||result.result?.some(x=>x.success===false)){const detail=cloudflareErrorDetail(JSON.stringify(result),token);throw new ResearchStorageError('Research database query failed'+(detail?`: ${detail}`:''),{httpStatus:r.status,service:'D1',method:'POST',path:`/d1/database/${database}/query`,code:result.errors?.[0]?.code});}for(const row of result.result){usage.rows_read+=Number(row.meta?.rows_read||0);usage.rows_written+=Number(row.meta?.rows_written||0);usage.queries++;}return result.result;}
  const prepare=(query,params=[],options)=>({bind:(...values)=>prepare(query,values,options),first:async()=>((await sql({sql:query,params},options))[0].results||[])[0]||null,all:async()=>({results:(await sql({sql:query,params},options))[0].results||[]}),run:async()=>(await sql({sql:query,params},options))[0],_query:query,_params:params});
  const DB={prepare:(query,options)=>prepare(query,[],options),batch:async statements=>sql({batch:statements.map(s=>({sql:s._query,params:s._params}))})};
  const prefix=`/r2/buckets/${encodeURIComponent(bucket)}/objects/`;
  const EVIDENCE={
    // `urgent` skips the shared R2 pacer; it still retries 429/5xx.
    async put(key,bytes,options={}){const response=await request(prefix+key.split('/').map(encodeURIComponent).join('/'),{method:'PUT',headers:{'content-type':safeContentType(options.httpMetadata?.contentType)},body:bytes,urgent:options.urgent===true,signal:options.signal});await response.arrayBuffer();},
    async *listBackupProofs({signal}){
      const query=new URLSearchParams({prefix:BACKUP_PREFIX,per_page:'1000'}),cursors=new Set();
      let count=0;
      while(true){
        const response=await request(prefix.slice(0,-1)+'?'+query,{signal,urgent:true});
        const page=await response.json(),info=page.result_info===undefined?{}:page.result_info;
        if(page.success!==true||!Array.isArray(page.result)||!info||typeof info!=='object'||Array.isArray(info)||
           (info.is_truncated!==undefined&&typeof info.is_truncated!=='boolean'))
          throw new Error('Invalid R2 backup inventory');
        for(const row of page.result){count++;yield row;}
        const cursor=info.cursor;
        if(cursor==null||cursor===''){
          // The live bucket already has a verified backup. An empty listing
          // cannot authorize removal, even if a replacement bucket is empty.
          if(!count||info.is_truncated||(page.result.length>=1000&&info.is_truncated===undefined))
            throw new Error('Missing or incomplete R2 backup inventory');
          return;
        }
        if(typeof cursor!=='string'||cursors.has(cursor))throw new Error('Invalid R2 backup cursor');
        cursors.add(cursor);query.set('cursor',cursor);
      }
    },
    async deleteCheckpoint(key,{signal,allowed}){
      generationRoot(key);
      const response=await request(prefix+key,{method:'DELETE',signal},true,allowed);
      if(!response)return; // a fresh proof or pointer blocked removal
      if(response.status===404||response.status===204){await response.body?.cancel();return;}
      // A locked object can return HTTP 200 with success:false.
      const result=await response.json();
      if(result.success!==true||result.result?.key!==key)
        throw Error('R2 did not acknowledge checkpoint deletion');
    },
    async get(key,{signal,urgent=false}={}){const r=await request(prefix+key.split('/').map(encodeURIComponent).join('/'),{signal,urgent},true);if(r.status===404){await r.body?.cancel();return null;}const length=r.headers.get('content-length');return {body:r.body,size:length===null?null:Number(length),httpMetadata:{contentType:r.headers.get('content-type')},json:()=>r.json(),text:()=>r.text(),arrayBuffer:()=>r.arrayBuffer()};},
    // The account REST route does not support HEAD. Cancel the exact-key GET
    // after headers and avoid a Class A LIST just to confirm a known document.
    async hasDocument(key,size){
      const r=await request(prefix+key.split('/').map(encodeURIComponent).join('/'),{signal:AbortSignal.timeout(3000)},true);
      const length=r.headers.get('content-length');
      await r.body?.cancel();
      return r.ok&&(length===null||Number(length)===size);
    },
    async stat(key,{signal}={}){
      const query=new URLSearchParams({prefix:key,per_page:'1'});
      const response=await request(prefix.slice(0,-1)+'?'+query,{signal,urgent:true});
      const page=await response.json();
      if(page.success!==true||!Array.isArray(page.result))throw new Error('Invalid R2 object metadata response');
      const entry=page.result.find(row=>row.key===key);
      return entry?{size:entry.size,etag:entry.etag}:null;
    },
  };
  environment={DB,controlDB:DB,EVIDENCE,JOBS:{send:async body=>pending.push(body)},extractAnnouncementText,ENABLED:'true',SEC_USER_AGENT:'MagisCapitalResearch/1.0 (reverse-split monitoring; contact: drewgoldman01@gmail.com)',EXPECTED_CADENCE_SECONDS:String(cadence),MAX_DISPATCH:1,COLLECTOR_MODE:'external_collector',SHADOW_ENABLED:'true',pending,maxJobs,usage};
  if(receiptBucket){
    if(receiptBucket===bucket)throw Error('Checkpoint receipts require an isolated bucket');
    environment.checkpointReceipts=createReceiptArchive(archiveStorage({
      bucket:receiptBucket,request,checkLease:()=>environment.assertCollectorLease?.()
    }));
  }
  return environment;
}

export async function runOnce(env,{maximumMs=210000,reconcile=false}={}){
  const now=Date.now(),token=crypto.randomUUID(),lease=String(now+Math.max(600000,maximumMs+180000))+':'+token,remote=env.controlDB;
  env.deadline=now+maximumMs;
  env.DB=remote;Object.assign(env.usage,{rows_read:0,rows_written:0,queries:0});
  await env.DB.prepare("INSERT OR IGNORE INTO rs_state(key,value,updated_at) VALUES('collector_lease','0',?)").bind(new Date().toISOString()).run();
  const acquired=await env.DB.prepare("UPDATE rs_state SET value=?,updated_at=? WHERE key='collector_lease' AND CAST(value AS INTEGER)<=? RETURNING value").bind(lease,new Date().toISOString(),now).first();
  if(!acquired)return {skipped:true,reason:'Another collector owns the bounded lease'};
  const usageKey='collector_usage:'+new Date(now).toISOString().slice(0,10),priorUsage=JSON.parse((await env.DB.prepare('SELECT value FROM rs_state WHERE key=?').bind(usageKey).first())?.value||'{}');
  const withinBudget=()=>Number(priorUsage.rows_read||0)+(env.usage?.rows_read||0)<500000&&Number(priorUsage.rows_written||0)+(env.usage?.rows_written||0)<50000;
  const counts={jobs:0,started_at:new Date(now).toISOString(),mode:'external_collector'};let checkpoint,lastSave=counts.started_at;
  try{
    if(!withinBudget())return {skipped:true,reason:'Research daily database budget reached; preserving headroom for the existing dashboard'};
    checkpoint=await openCheckpoint(env);
    if(env.recoveryBundle)await installRecoveryBundle(env,env.recoveryBundle);
    if(env.SHADOW_ENABLED==='true'){await initializeShadow(env);env.market ||= makeMarketData({key:process.env.MASSIVE_API_KEY||process.env.POLYGON_API_KEY});env.onShadowDecision=async event=>{await shadowTick(env,{event});};await shadowTick(env);}
    await scheduled({cron:reconcile?'17 8 * * *':'external'},env);
    await checkpoint.save();
    while(Date.now()-now<maximumMs&&counts.jobs<env.maxJobs&&withinBudget()){
      if(!env.pending.length)await dispatch(env);
      const body=env.pending.shift();if(!body)break;
      await consume({messages:[{body,ack(){}}]},env);counts.jobs++;
      if(counts.jobs%8===0||checkpoint.changedSince(lastSave)){await checkpoint.save();lastSave=new Date().toISOString();}
    }
    counts.finished_at=new Date().toISOString();
    await env.DB.prepare("INSERT INTO rs_state(key,value,updated_at) VALUES('last_collector_run',?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at").bind(JSON.stringify(counts),counts.finished_at).run();
    return counts;
  }finally{
    // A runner ending before its work budget never strands its locally dispatched messages.
    for(const p of env.pending.splice(0))await env.DB.prepare("UPDATE rs_jobs SET state='pending',token=NULL WHERE id=? AND token=? AND state='queued'").bind(p.id,p.token).run();
    try{if(checkpoint)await checkpoint.save();}finally{
      checkpoint?.close();env.DB=remote;
      const total={rows_read:Number(priorUsage.rows_read||0)+(env.usage?.rows_read||0),rows_written:Number(priorUsage.rows_written||0)+(env.usage?.rows_written||0)};
      await remote.prepare('INSERT INTO rs_state(key,value,updated_at) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at').bind(usageKey,JSON.stringify(total),new Date().toISOString()).run();
      await remote.prepare("UPDATE rs_state SET value='0',updated_at=? WHERE key='collector_lease' AND value=?").bind(new Date().toISOString(),lease).run();
    }
  }
}

async function main(){
  const {values}=parseArgs({options:{watch:{type:'boolean',default:false},interval:{type:'string',default:'1'},'run-minutes':{type:'string',default:'300'},'standby-seconds':{type:'string',default:'0'},'max-jobs':{type:'string',default:'40'},reconcile:{type:'boolean',default:false}}});
  const cadence=Math.max(1,Number(values.interval)||1),env=remoteEnvironment({checkpointUpload:values.watch&&process.env.RS_COLLECTOR_WORKING_DIR?sendCheckpointUpload:null,receiptBucket:values.watch?process.env.RS_CHECKPOINT_RECEIPT_BUCKET:null,token:process.env.CLOUDFLARE_API_TOKEN,account:process.env.CLOUDFLARE_ACCOUNT_ID||'e1cac493b315c8fd7398500dd1bfd687',database:process.env.REVERSE_SPLIT_DATABASE_ID||'de0ec6d5-9619-48be-b02e-d007456517ee',bucket:process.env.REVERSE_SPLIT_EVIDENCE_BUCKET||'single-stock-reverse-splits-evidence',cadence:values.watch?cadence:300,maxJobs:Math.min(150,Math.max(1,Number(values['max-jobs'])||40))});
  const reference=makeMarketData({key:process.env.MASSIVE_API_KEY||process.env.POLYGON_API_KEY});
  if(process.env.RS_RECOVERY_BUNDLE){env.recoveryBundle=openRecoveryBundle(process.env.RS_RECOVERY_BUNDLE,{expectedSha256:process.env.RS_RECOVERY_BUNDLE_SHA256});env.recoveryDocument=env.recoveryBundle.fetchDocument;}
  env.market=process.env.DATABENTO_API_KEY?makeDatabentoMarket({key:process.env.DATABENTO_API_KEY,reference}):reference;
  env.queueWarmSuccessor=makeWarmDispatcher({token:process.env.RS_WARM_DISPATCH_TOKEN,repository:process.env.GITHUB_REPOSITORY});
  let stopRequested=false;const stop=()=>{stopRequested=true;};
  const feedReader=values.watch?createFeedReader():null;
  if(values.watch){
    env.feedRequest=feedReader.request;
    process.once('SIGINT',stop);process.once('SIGTERM',stop);
  }
  try{
    if(values.watch){const maximumMs=Number(values['run-minutes'])===0?Infinity:Math.min(310,Math.max(1,Number(values['run-minutes'])||300))*60000,standbyMs=Math.max(0,Math.min(1800,Number(values['standby-seconds'])||0))*1000,result=await recoverWatch(remaining=>watchCollector(env,{interval:cadence,maximumMs:remaining,standbyMs}),{maximumMs,shouldStop:()=>stopRequested});if(process.env.GITHUB_OUTPUT)appendFileSync(process.env.GITHUB_OUTPUT,'continue='+(!result.skipped)+'\n');console.log(JSON.stringify(result));}
    else console.log(JSON.stringify(await runOnce(env,{reconcile:values.reconcile})));
  }catch(e){console.error(JSON.stringify({event:'collector_failed',error:e.message}));process.exitCode=1;}
  finally{process.removeListener('SIGINT',stop);process.removeListener('SIGTERM',stop);env.market.close?.();await feedReader?.close();}
}
if(process.argv[1]&&import.meta.url===pathToFileURL(process.argv[1]).href)await main();
