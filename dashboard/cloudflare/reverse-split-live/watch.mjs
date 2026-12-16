import {pollNewsfilter} from './newsfilter.mjs';
import {pollPrnSitemap,scanPublisherReceipts,recordMarketLead} from './publisher-leads.mjs';
import {initializeAnnouncementQuotes,announcementQuoteTick} from './announcement-quotes.mjs';
// A bounded continuous process: scheduler delays do not set the in-process polling cadence.
import {openCheckpoint} from './checkpoint.mjs';
import {sha,boundedBody,limitedFetch,scheduled,dispatch,consume,enqueue,sourceURL,recordEvent,pollSplitExchangeAlerts,pollIssuerNewsroomAlerts,poll,SOURCES} from './worker.mjs';
import {initializeShadow,shadowTick,putState} from './shadow-service.mjs';
import {etDay} from './core.mjs';
import {pollIBKRBorrow} from './borrow-service.mjs';
import {initializeExecution,executionTick} from './execution-service.mjs';
import {initializeValidation,validationTick,flushValidationSamples} from './validation-service.mjs';
import {pollFlexBorrow} from './flex-borrow.mjs';
import {installFinancialImport,importFinancialProfiles,publishFinancialNeeds,refreshRecentProfiles} from './financials-import.mjs';
import {createEvaluationLoop} from './evaluation-loop.mjs';
import {evaluationHeartbeat} from './evaluation-heartbeat.mjs';
import {initializeReview,reviewTick} from './review-service.mjs';
import {preparedManifest} from './prepared-universe.mjs';
import {ensureRemoteReadIndexes} from './read-indexes.mjs';
import {createSessionHealthSampler,archiveDailyHealth} from './session-health.mjs';
import {PIPELINE_VERSION} from './pipeline-version.mjs';
import {finishHandoff} from './handoff.mjs';
import {importMarketStatus} from './market-status-import.mjs';
import {claimCollectorLease,readReclaimOwner,recordOwner} from './collector-lease.mjs';
import {operationsRefreshSettings,operationsRefresher} from './operations-publication.mjs';
import {installRecoveryBundle,installRequestedRecovery,drainRecoveryBodies} from './recovery-bundle.mjs';
import {AUTO_TERMS_POLICY} from './split-review.mjs';
import {archiveAutomaticApprovals} from './split-discovery.mjs';
import {readBusinessWire,withNewsroomReader} from './newsroom-reader.mjs';
const now=()=>new Date().toISOString();
const DASHBOARD_INTERVAL_MS=60000;
const WORKING_ARCHIVE_INTERVAL_MS=120000;
export const researchWriteBudget=(day,registrationDay)=>day===registrationDay?70000:40000;
export const needsStartupReconciliation=(last,at=Date.now())=>Number.isFinite(Date.parse(last))&&at-Date.parse(last)>15*60000;
// A long chain of separately paced SEC exhibits may outlast a normal
// first pass. Give one deferred filing its own bounded worker. Network,
// reader, cooldown and lease checks are the same as in the original job.
export async function retryTimedOutFiling(env){
  const pending=[],scoped={...env,MAX_DISPATCH:1,JOBS:{send:async body=>pending.push(body)}};
  await dispatch(scoped,{filingRetries:true});
  if(!pending.length)return;
  console.log(JSON.stringify({event:'filing_timeout_retry',id:pending[0].id,budget_ms:120_000}));
  await consume({messages:[{body:pending[0],ack(){}}]},{...scoped,RESUME_SEC_EXHIBITS:true,deadline:Date.now()+120_000});
}

export async function watchCollector(env,{interval=1,maximumMs=300*60000,standbyMs=0,sleep=ms=>new Promise(r=>setTimeout(r,ms)),shouldStop=()=>false,operations=operationsRefreshSettings(),workingDirectory=process.env.RS_COLLECTOR_WORKING_DIR}={}){
  const remote=env.controlDB,token=crypto.randomUUID(),started=Date.now();let lease,checkpoint,stopping=false,ticks=0,jobs=0,lastSaved=0,lastFullSaved=0,lastRecordCount=0,lastHeartbeat=0,lastImport=0,lastNews=0,lastBorrow=0,lastEnrichment=Date.now(),lastFullEvaluation=0,budgetDay,baseline={},flexTask=null,financialTask=null,sourceTask=null,enrichmentTask=null,newsTask=null,borrowTask=null,evaluation,unsubscribe,leaseTimer,leaseError,renewing=Promise.resolve(),saving=Promise.resolve(),evaluationSavePending=false;let activeSymbols=new Set();
  let announcementTimer,announcementTask=null,refresher=null,operationsTimer,operationsTask=null,operationsCheckpointTask=null,operationsCheckpointRetryAt=0;let evaluationTimer,draining=false,normalHandoff=false,warmTask=null,warmQueued=false,warmAttempts=0,warmRetryAt=0;const stop=()=>{stopping=true;};process.once('SIGTERM',stop);process.once('SIGINT',stop);
  let archiveTask=null,archiveNextAt=0;
  let newsfilterTask,lastNewsfilter=0;
  let prnTask,repairTask,inventoryTask,sitemapTask,lastInventory=0,nextArchiveArticle=0;
  let filingRetryTask,lastFilingRetry=0;
  let historyTask,sourceTimer,urgentTimer,urgentJob,needsTask,recentProfileTask,indexTask,lastIndex=0;
  let businessWireTask=null,lastBusinessWire=0;
  let publisherRecoveryTask=null,lastPublisherRecovery=0;
  let recoveryTimer,recoveryTask=null,runtimeStatus='starting',runtimeHeartbeatAt=null;
  let exchangeTask = null, lastExchange = 0, discoveryStartup = true;
  const approvalPolicy=process.env.RS_AUTO_SPLIT_TERMS==='off'?null:AUTO_TERMS_POLICY;
  env.ISOLATED_PUBLISHER_RECOVERY=true;
  env.ISOLATED_FILING_RETRIES=true;
  const sessionHealth=createSessionHealthSampler(env,()=>({
    status:runtimeStatus,heartbeat_at:runtimeHeartbeatAt,market_data:env.market?.health||null,publication:env.publicationHealth||null,
  }),error=>console.error(JSON.stringify({event:'session_health_sample_deferred',error:error.message})));
  let lastCycleAt=null;
  const publishHeartbeat=async(status,error=null,evaluatedAt=null)=>{
    runtimeStatus=status;runtimeHeartbeatAt=evaluatedAt??now();
    const value={mode:'continuous_external',status,started_at:new Date(started).toISOString(),heartbeat_at:runtimeHeartbeatAt,...(evaluatedAt?{last_cycle_at:lastCycleAt,cycle_delayed:Date.parse(evaluatedAt)-Date.parse(lastCycleAt??new Date(started).toISOString())>180000}:{}),interval_seconds:interval,source_poll_target_seconds:15,quote_evaluation:'event_driven_serialized',ticks,jobs,error,maximum_minutes:Number.isFinite(maximumMs)?maximumMs/60000:null,broker_connections:0,pipeline_version:PIPELINE_VERSION,pipeline_commit:process.env.RS_PIPELINE_COMMIT||null,storage_usage:{scope:'collector_only_not_account_total',day:budgetDay,rows_read:Number(baseline.rows_read||0)+(env.usage?.rows_read||0),rows_written:Number(baseline.rows_written||0)+(env.usage?.rows_written||0),read_ceiling:450000,write_ceiling:researchWriteBudget(budgetDay,env.EXECUTION_REGISTRATION_DAY)},market_data:env.market?.health||null,publication:env.publicationHealth||null,checkpoint:env.checkpointHealth||null,operations_publication:refresher?.health()||null,restored_financial_scores:env.financialScoreCache?.size||0,memory:{...process.memoryUsage(),max_rss_bytes:process.resourceUsage().maxRSS*1024,retained_financial_profiles:env.financialProfiles?.size||0}};
    await putState({DB:remote},'shadow_runtime',value);
    if(evaluatedAt)env.assertCollectorLease();
    await putState(env,'shadow_runtime',value);
    if(evaluatedAt)env.assertCollectorLease();
    await env.EVIDENCE.put('collector-dashboard/runtime.json',new TextEncoder().encode(JSON.stringify(value)),{httpMetadata:{contentType:'application/json'}});
  };
  const progress=evaluationHeartbeat({
    publish:publishHeartbeat,
    available:()=>!stopping&&!draining&&!leaseError&&!shouldStop(),
    checkLease:()=>env.assertCollectorLease(),
    onError:error=>console.error(JSON.stringify({event:'evaluation_heartbeat_deferred',error_type:error.name})),
  });
  const heartbeat=async(status,error=null)=>{
    if(checkpoint?.workingFile)await progress.report(status,error);
    else await publishHeartbeat(status,error);
    // The main cycle's audit schedule is independent of evaluation pulses.
    lastHeartbeat=Date.now();
  };
  async function budget(){const day=now().slice(0,10);if(day!==budgetDay){budgetDay=day;baseline=JSON.parse((await remote.prepare('SELECT value FROM rs_state WHERE key=?').bind('collector_usage:'+day).first())?.value||'{}');Object.assign(env.usage,{rows_read:0,rows_written:0,queries:0});}return Number(baseline.rows_read||0)+env.usage.rows_read<450000&&Number(baseline.rows_written||0)+env.usage.rows_written<researchWriteBudget(day,env.EXECUTION_REGISTRATION_DAY);}
  const renewLease=()=>{renewing=renewing.then(async()=>{const next=String(Date.now()+600000)+':'+token,ok=await remote.prepare("UPDATE rs_state SET value=?,updated_at=? WHERE key='collector_lease' AND value=? RETURNING value").bind(next,now(),lease).first();if(!ok)throw new Error('Collector lease lost');lease=next;}).catch(e=>{leaseError=e;stopping=true;});return renewing;};
  async function save(options={}){
    if(checkpoint?.workingFile&&!options.handoff){
      if(archiveTask||Date.now()<archiveNextAt)return;
      archiveNextAt=Date.now()+WORKING_ARCHIVE_INTERVAL_MS;
      archiveTask=saveInternal(options).catch(error=>{
        console.error(JSON.stringify({event:'background_archive_deferred',error:error.message}));
      }).finally(()=>{archiveTask=null;});
      return;
    }
    const task=saving.catch(()=>{}).then(()=>saveInternal(options));saving=task;return task;
  }
  // The checkpoint CAS checks the owner against D1. This extra local check
  // avoids a potentially long control-plane read ahead of every upload.
  const checkpointTarget=Math.max(1000,Math.min(60000,Math.floor(operations.maxStateAgeMs/3)));
  const checkpointDue=()=>Date.now()-Date.parse(checkpoint.durable()?.at)>=checkpointTarget;
  async function saveInternal({checkpointOnly=false,onlyIfDue=false}={}){
    if(onlyIfDue&&!checkpointDue())return;
    env.assertCollectorLease();
    await flushValidationSamples(env);
    // A signal can force an immediate durable save. With the independent
    // operations publisher active, only background views wait for their slot.
    const renderViews=!checkpointOnly&&(operations.intervalMs===0||!lastFullSaved||Date.now()-lastFullSaved>=DASHBOARD_INTERVAL_MS);
    await checkpoint.save({publicationMode:env.PUBLICATION_MODE,backgroundViews:true,checkpointOnly:!renderViews});
    lastSaved=Date.now();
    if(renderViews)lastFullSaved=lastSaved;
    await remote.prepare('INSERT INTO rs_state VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at',{signal:AbortSignal.timeout(5000)}).bind('collector_usage:'+budgetDay,JSON.stringify({rows_read:Number(baseline.rows_read||0)+env.usage.rows_read,rows_written:Number(baseline.rows_written||0)+env.usage.rows_written}),now()).run();
  }
  try{
    const ownerFile=process.env.RS_COLLECTOR_OWNER_FILE,claimed=await claimCollectorLease(remote,{owner:token,reclaimOwner:readReclaimOwner(ownerFile),waitMs:Math.min(standbyMs,maximumMs),sleep,shouldStop:()=>stopping||shouldStop(),onWaiting:async status=>{const value={...status,status:'prepared_waiting_for_lease',pipeline_commit:process.env.RS_PIPELINE_COMMIT||null,market_data_connections:0,broker_connections:0,orders:0};await env.EVIDENCE.put('collector-standby/latest.json',new TextEncoder().encode(JSON.stringify(value)),{httpMetadata:{contentType:'application/json'}});}});
    if(!claimed)return {skipped:true,reason:'Another collector owns the bounded lease or standby ended'};lease=claimed.lease;recordOwner(ownerFile,token);
    leaseTimer=setInterval(renewLease,120000);env.collectorLeaseOwner=token;env.assertCollectorLease=()=>{if(leaseError)throw leaseError;if(Date.now()>=Number(lease.split(':')[0]))throw new Error('Collector lease expired');};
    const persistentDirectory=operations.intervalMs>0?workingDirectory:null;
    await ensureRemoteReadIndexes(remote);checkpoint=await openCheckpoint(env,{workingDirectory:persistentDirectory,retainDurableBytes:operations.intervalMs>0&&!persistentDirectory,publishOperationsFromFull:operations.intervalMs===0,operationsOptions:{maxStateAgeMs:operations.maxStateAgeMs},prepareOperations:candidate=>refresher?.prepare(candidate),writeDeltas:process.env.RS_CHECKPOINT_DELTA==='1'});if(env.recoveryBundle)await installRecoveryBundle(env,env.recoveryBundle);await installRequestedRecovery(env);env.CHECKPOINT_COMPRESSION='gzip';env.PUBLICATION_MODE='r2';env.FAST_MONITOR=true;env.ENABLE_DELAY_STUDY=true;env.eventSerial=new Map();env.EXPECTED_CADENCE_SECONDS='15';installFinancialImport(env);await env.restoreFinancialScores();await initializeShadow(env);await initializeExecution(env);await initializeValidation(env);await initializeReview(env);await initializeAnnouncementQuotes(env);announcementTimer=setInterval(()=>{if(!stopping&&!draining&&!announcementTask)announcementTask=announcementQuoteTick(env).catch(error=>console.error(JSON.stringify({event:'announcement_quotes_degraded',error:error.message}))).finally(()=>{announcementTask=null;});},1000);await budget();
    evaluation=createEvaluationLoop({shouldEvaluate:ticker=>!stopping&&(activeSymbols.has(ticker)||(['AAPL','SPY','IWM'].includes(ticker)&&env.validationPlan&&Date.now()>=Date.parse(env.validationPlan.start_at)&&Date.now()<=Date.parse(env.validationPlan.end_at))),onError:error=>console.error(JSON.stringify({event:'quote_evaluation_degraded',error:error.message})),evaluate:async event=>{
      const full=!!event||Date.now()-lastFullEvaluation>=15000,options={...(event?{event}:{}),pricesOnly:!full};await shadowTick(env,options);await executionTick(env,options);await validationTick(env);await reviewTick(env);
      if(full){lastFullEvaluation=Date.now();activeSymbols=new Set((await env.DB.prepare("SELECT ticker FROM rs_shadow_tracks WHERE state IN ('armed','partial_entry','open','exit_pending') UNION SELECT ticker FROM rs_execution_tracks WHERE state IN ('armed','partial_entry','open','exit_pending')").all()).results.map(r=>r.ticker));}
      if(full){const recent=(await env.DB.prepare('SELECT ticker FROM rs_events WHERE first_seen_at>=? AND ticker IS NOT NULL').bind(new Date(Date.now()-900000).toISOString()).all()).results.map(r=>r.ticker);env.market?.reconcileSymbols?.([...activeSymbols,...recent,...(env.announcementQuoteSymbols||[])]);}
      const count=(await env.DB.prepare('SELECT (SELECT count(*) FROM rs_shadow_records)+(SELECT count(*) FROM rs_execution_records) AS count').first()).count;
      const advancedAt=checkpoint.markFeedState(now());
      if(advancedAt)progress.advanced(advancedAt);
      if(!stopping&&!draining&&count!==lastRecordCount&&Date.now()-lastSaved>=5000&&!evaluationSavePending){evaluationSavePending=true;save().then(()=>{lastRecordCount=count;}).catch(error=>console.error(JSON.stringify({event:'quote_checkpoint_deferred',error:error.message}))).finally(()=>{evaluationSavePending=false;});}
    }});
    unsubscribe=env.market?.onQuote?.(ticker=>{
      if(!stopping)sessionHealth.sample(Date.now(),true);
      evaluation.notify(ticker);
    });
    evaluationTimer=setInterval(()=>{
      if(stopping)return;
      sessionHealth.sample();
      evaluation.notify(null);
    },1000);
    const lastTick=(await env.DB.prepare("SELECT value FROM rs_state WHERE key='last_completed_tick'").first())?.value;
    const sourceGap=await env.DB.prepare("SELECT id FROM rs_source_gaps WHERE resolved_at IS NULL AND source_id LIKE 'sec-%' LIMIT 1").first();if(needsStartupReconciliation(lastTick)||sourceGap)await enqueue(env,'reconcile',{day:etDay(now())},12,'startup-gap:'+etDay(now())+':'+lastTick);
    env.onShadowDecision=async event=>{
      const enrolled=await env.DB.prepare("SELECT state,payload FROM rs_shadow_tracks WHERE event_id=? UNION ALL SELECT state,payload FROM rs_execution_tracks WHERE event_id=?").bind(event.id,event.id).all();
      if(enrolled.results.length&&enrolled.results.every(r=>r.state==='retrospective'&&!JSON.parse(r.payload).entry_shares))return;
      await evaluation.run(event);
      const active=await env.DB.prepare("SELECT id FROM rs_execution_tracks WHERE event_id=? AND (state IN ('armed','partial_entry','open','exit_pending') OR json_extract(payload,'$.entry_shares')>0) UNION ALL SELECT id FROM rs_shadow_tracks WHERE event_id=? AND (state IN ('armed','partial_entry','open','exit_pending') OR json_extract(payload,'$.entry_shares')>0) LIMIT 1").bind(event.id,event.id).first();
      // Repeated untraded historical revisions are routine work. Opportunities
      // and any traded-position revisions commit before this callback returns.
      if(active){if(!borrowTask)borrowTask=pollIBKRBorrow(env).then(()=>evaluation.run()).catch(error=>console.error(JSON.stringify({event:'borrow_refresh_deferred',error:error.message}))).finally(()=>{borrowTask=null;});await save();}
    };
    await heartbeat('starting');
    if(env.market?.health?.status!=='not_configured')try{await env.market.quote('AAPL');}catch(e){await putState(env,'shadow_quote_error',{at:now(),message:e.message});}
    await putState(env,'split_terms_approval_policy',approvalPolicy);
    await evaluation.run();borrowTask=pollIBKRBorrow(env).catch(()=>{}).finally(()=>{borrowTask=null;});await save();
    if(checkpoint.workingFile)await heartbeat('running');
    // The publisher evaluates a committed SQLite view off the collector loop.
    if(operations.intervalMs>0){refresher=operationsRefresher({checkpoint,intervalMs:operations.intervalMs,maxStateAgeMs:operations.maxStateAgeMs});operationsTimer=setInterval(()=>{
      if(stopping||draining||shouldStop())return;try{env.assertCollectorLease();}catch{return;}
      // Keep the saved research state current even when the main loop waits on a
      // filing job. This uses the existing serialized save path and skips the
      // expensive derived dashboard pages. Full views retain their own cadence.
      if(!checkpoint.workingFile&&!operationsCheckpointTask&&Date.now()>=operationsCheckpointRetryAt&&checkpointDue()){
        operationsCheckpointRetryAt=Date.now()+Math.min(5000,checkpointTarget);
        operationsCheckpointTask=save({checkpointOnly:true,onlyIfDue:true}).catch(error=>console.error(JSON.stringify({event:'operations_checkpoint_deferred',error:error.message}))).finally(()=>{operationsCheckpointTask=null;});
      }
      if(operationsTask||!refresher.due())return;
      operationsTask=refresher.refresh().catch(error=>console.error(JSON.stringify({event:'operations_refresh_deferred',error:error.message}))).finally(()=>{operationsTask=null;});
    },refresher.tickMs);}
    if(env.recoveryBundle||process.env.RS_RECOVERY_REQUEST)recoveryTimer=setInterval(()=>{
      if(stopping||draining||shouldStop()||recoveryTask)return;
      recoveryTask=drainRecoveryBodies(env,{shouldStop:()=>stopping||draining||shouldStop()}).then(result=>{jobs+=result.jobs;}).catch(error=>console.error(JSON.stringify({event:'public_recovery_deferred',error:error.message}))).finally(()=>{recoveryTask=null;});
    },1000);
    // Feed checks and first analysis must progress during slow routine downloads.
    // Each callback is single-flight, lease-bound and uses the shared SEC slot.
    const available=()=>!stopping&&!draining&&!shouldStop()&&!leaseError;
    const checkSources=()=>{
      if(!available())return;
      try{env.assertCollectorLease();}catch{return;}
      // A slow filing or a publisher archive must not delay the finite RSS
      // inventory. Each source still respects its own failure backoff.
      if(!prnTask){
        prnTask=poll({...env,deadline:Date.now()+30_000},SOURCES.find(s=>s.id==='prnewswire'))
          .catch(error=>console.error(JSON.stringify({event:'prnewswire_poll_degraded',error:error.message})))
          .finally(()=>{prnTask=null;});
      }
      if(!newsfilterTask&&Date.now()-lastNewsfilter>=60_000) {
        lastNewsfilter=Date.now();
        newsfilterTask=pollNewsfilter(env,{apiKey:process.env.NEWSFILTER_API_KEY,request:fetch,
          readBody:boundedBody,hash:sha,enqueue,now})
          .catch(()=>console.error(JSON.stringify({event:'newsfilter_poll_degraded'})))
          .finally(()=>{newsfilterTask=null;});
      }
      if(!newsTask&&Date.now()-lastNews>=60000&&env.market?.health?.status!=='not_configured'){
        lastNews=Date.now();
        newsTask=(async()=>{
          for(const item of await env.market.news()){
            await recordMarketLead(env,item,{hash:sha,recordEvent,enqueue,sourceURL,now:now()});
          }
        })().catch(error=>putState(env,'shadow_news_error',{at:now(),message:error.message}))
          .finally(()=>{newsTask=null;});
      }
      if(!repairTask){
        repairTask=(async()=>{
          const pending=[],scoped={...env,MAX_DISPATCH:1,JOBS:{send:async body=>pending.push(body)}};
          // One recovery claim at a time. A backlogged financial queue must
          // not starve already enumerated articles. Honor publisher denials.
          const archiveArticle=Date.now()>=nextArchiveArticle;
          await dispatch(scoped,{repairOnly:true,archiveArticle});
          if(pending.length)await consume({messages:[{body:pending[0],ack(){}}]},
            {...scoped,deadline:Date.now()+55_000});
          if(pending[0]?.id.startsWith('publisher-article:v2:')){
            const result=await env.DB.prepare('SELECT error FROM rs_jobs WHERE id=?').bind(pending[0].id).first();
            nextArchiveArticle=Date.now()+(/HTTP (403|429)/.test(result?.error||'')?3600000:3000);
          }
        })().catch(error=>console.error(JSON.stringify({event:'announcement_repair_deferred',error:error.message})))
          .finally(()=>{repairTask=null;});
      }
      if(!sitemapTask&&persistentDirectory&&env.COLLECTOR_MODE==='external_collector'){
        const scoped={...env,deadline:Date.now()+30_000};
        sitemapTask=pollPrnSitemap(env,{hash:sha,enqueue,recordEvent,
          fetchDocument:(url,options)=>limitedFetch(scoped,url,options)})
          .then(result=>{if(result)console.log(JSON.stringify({event:'prn_sitemap_page',...result}));})
          .catch(error=>console.error(JSON.stringify({event:'prn_sitemap_deferred',error:error.message})))
          .finally(()=>{sitemapTask=null;});
      }
      if(!inventoryTask&&Date.now()-lastInventory>=60_000){
        lastInventory=Date.now();
        inventoryTask=scanPublisherReceipts(env,{enqueue,recordEvent,hash:sha})
          .catch(error=>console.error(JSON.stringify({event:'publisher_inventory_deferred',error:error.message})))
          .finally(()=>{inventoryTask=null;});
      }
      if(!sourceTask){
        sourceTask=scheduled({cron:new Date().getUTCHours()===8?'17 8 * * *':'continuous'},
          {...env,DEFER_DISPATCH:true,ISOLATED_BUSINESSWIRE:true,ISOLATED_PRNEWSWIRE:true})
          .catch(error=>console.error(JSON.stringify({event:'source_poll_degraded',error:error.message})))
          .finally(()=>{sourceTask=null;});
      }
      if(!indexTask && Date.now()-lastIndex>=60_000){
        lastIndex=Date.now();
        indexTask=(async()=>{
          const pending=[],scoped={...env,MAX_DISPATCH:1,JOBS:{send:async body=>pending.push(body)}};
          await dispatch(scoped,{reconcileOnly:true});
          if(pending.length)await consume({messages:[{body:pending[0],ack(){}}]},
            {...scoped,ISOLATED_PUBLISHER_RECOVERY:true,deadline:Date.now()+60_000});
        })().catch(error=>console.error(JSON.stringify({event:'index_reconciliation_deferred',error:error.message})))
          .finally(()=>{indexTask=null;});
      }
      if(!recentProfileTask){
        recentProfileTask=refreshRecentProfiles(env)
          .catch(error=>console.error(JSON.stringify({event:'recent_profile_deferred',error:error.message})))
          .finally(()=>{recentProfileTask=null;});
      }
      if(!needsTask){
        needsTask=publishFinancialNeeds(env)
          .catch(error=>console.error(JSON.stringify({event:'financial_needs_deferred',error:error.message})))
          .finally(()=>{needsTask=null;});
      }
    };
    checkSources();
    sourceTimer=setInterval(checkSources,15000);
    urgentTimer=setInterval(()=>{
      if(!available())return;
      try{env.assertCollectorLease();}catch{return;}
      if(!filingRetryTask&&Date.now()-lastFilingRetry>=5000){
        lastFilingRetry=Date.now();
        filingRetryTask=retryTimedOutFiling(env)
          .catch(error=>console.error(JSON.stringify({event:'filing_retry_deferred',error:error.message})))
          .finally(()=>{filingRetryTask=null;});
      }
      if(!historyTask){
        historyTask=(async()=>{
          const pending=[],scoped={...env,MAX_DISPATCH:1,JOBS:{send:async body=>pending.push(body)}};
          await dispatch(scoped,{minimumPriority:11,historyOnly:true});
          if(pending.length)await consume({messages:[{body:pending[0],ack(){}}]},
            {...scoped,deadline:Date.now()+55_000});
        })().catch(error=>console.error(JSON.stringify({event:'split_history_deferred',error:error.message})))
          .finally(()=>{historyTask=null;});
      }
      if(urgentJob)return;
      urgentJob=(async()=>{
        const pending=[],scoped={...env,MAX_DISPATCH:1,JOBS:{send:async body=>pending.push(body)}};
        await dispatch(scoped,{announcementOnly:true,minimumPriority:14});
        if(!pending.length)return;
        await consume({messages:[{body:pending[0],ack(){}}]},{...scoped,deadline:Date.now()+55_000});
        jobs++;
      })().catch(error=>console.error(JSON.stringify({event:'announcement_dispatch_deferred',error:error.message})))
        .finally(()=>{urgentJob=null;});
    },1000);
    while(!stopping&&!shouldStop()&&Date.now()-started<maximumMs){
      const cycle=Date.now();
      if(!warmQueued&&!warmTask&&env.queueWarmSuccessor&&warmAttempts<3&&cycle>=warmRetryAt&&cycle>=started+maximumMs-600000){warmAttempts++;warmTask=env.queueWarmSuccessor().then(result=>{warmQueued=true;return putState(env,'handoff_preparation',{status:'successor_dispatched',attempts:warmAttempts,...result});}).catch(error=>{warmRetryAt=Date.now()+30000;return putState(env,'handoff_preparation',{status:'dispatch_retry_pending',attempts:warmAttempts,error:error.message});}).finally(()=>{warmTask=null;});}
      if(Number(lease.split(':')[0])-Date.now()<480000)await renewLease();env.assertCollectorLease();
      // Frequent research state is checkpointed to private object storage. The
      // database allowance never suspends detection, quotes, exits or validation.
      await budget();
      env.deadline=Date.now()+45000;
      try{
        await installRequestedRecovery(env);
        if(Date.now()-lastImport>15000){const records=(await remote.prepare("SELECT payload FROM rs_shadow_evidence WHERE kind IN ('locate','margin','ssr','trading_status','cost_reconciliation','corporate_action') AND observed_at>=? ORDER BY observed_at LIMIT 1000").bind(new Date(Date.now()-7*86400000).toISOString()).all()).results;for(const r of records){const e=JSON.parse(r.payload);await env.DB.prepare('INSERT OR IGNORE INTO rs_shadow_evidence VALUES(?,?,?,?,?)').bind(e.id,e.event_id,e.kind,e.observed_at,r.payload).run();}if(!financialTask)financialTask=Promise.allSettled([importFinancialProfiles(env),preparedManifest(env).then(m=>putState(env,'prepared_summary',m?.summary||{status:'not_prepared'})),importMarketStatus(env)]).then(results=>{for(const result of results)if(result.status==='rejected')console.error(JSON.stringify({event:'research_import_retry',error:result.reason.message}));}).finally(()=>{financialTask=null;});lastImport=Date.now();}
        // Price and exit work precede filing backlogs. Source polling has a bounded deadline.
        await evaluation.run();
        if(!businessWireTask&&Date.now()-lastBusinessWire>=15000){
          lastBusinessWire=Date.now();
          businessWireTask=poll(env,SOURCES.find(source=>source.id==='businesswire'),{fetchDocument:readBusinessWire})
            .catch(error=>console.error(JSON.stringify({event:'businesswire_poll_degraded',error:error.message})))
            .finally(()=>{businessWireTask=null;});
        }
        if(!publisherRecoveryTask&&Date.now()-lastPublisherRecovery>=60_000){
          lastPublisherRecovery=Date.now();
          publisherRecoveryTask=(async()=>{
            const pending=[],scoped={...env,JOBS:{send:async body=>pending.push(body)},MAX_DISPATCH:1};
            await dispatch(scoped,{publisherOnly:true});
            const body=pending.shift();
            if(body)await consume({messages:[{body,ack(){}}]},{...scoped,deadline:Date.now()+25_000});
          })().catch(error=>console.error(JSON.stringify({event:'publisher_recovery_deferred',error:error.message})))
            .finally(()=>{publisherRecoveryTask=null;});
        }
        if (!exchangeTask && Date.now() - lastExchange >= 60_000) {
          lastExchange = Date.now();
          exchangeTask = Promise.allSettled([
            pollSplitExchangeAlerts(env).then(async exchange=>{
              await archiveAutomaticApprovals(env,now());
              return exchange;
            }),
            withNewsroomReader(fetchDocument=>pollIssuerNewsroomAlerts(env,fetchDocument)),
          ]).then(results=>{
            if (discoveryStartup) {
              const describe=result=>result.status==='fulfilled'
                ? result.value.map(row=>({ticker:row.ticker,coverage:row.coverage,
                  status:Date.parse(row.checked_at)>=started?row.status:'awaiting_post_restart_poll',
                  checked_at:row.checked_at}))
                : [{status:'degraded',error:result.reason.message}];
              console.log(JSON.stringify({event:'rs_discovery_started',pipeline_commit:process.env.RS_PIPELINE_COMMIT||null,
                automatic_terms_policy:approvalPolicy,exchange:describe(results[0]),newsrooms:describe(results[1])}));
              discoveryStartup=false;
            }
            for (const result of results) if (result.status==='rejected') throw result.reason;
          })
            .catch(error => console.error(JSON.stringify({event:'split_exchange_poll_degraded',error:error.message})))
            .finally(() => { exchangeTask = null; });
        }
        if(!enrichmentTask&&Date.now()-lastEnrichment>=5000){
          lastEnrichment=Date.now();
          enrichmentTask=(async()=>{
            // Own a separate queue message and clock so the document fetch, archive,
            // and ordinary filing backlog do not consume the enrichment attempt.
            const pending=[],scoped={...env,JOBS:{send:async body=>pending.push(body)},MAX_DISPATCH:1};
            await dispatch(scoped,{enrichment:true});
            const body=pending.shift();
            if(body)await consume({messages:[{body,ack(){}}]},{...scoped,deadline:Date.now()+50_000});
          })().catch(error=>console.error(JSON.stringify({event:'enrichment_deferred',error:error.message}))).finally(()=>{enrichmentTask=null;});
        }
        let handled=0;const jobsStarted=Date.now();
        while(!stopping&&Date.now()-jobsStarted<Math.max(1000,interval*1000)&&handled<2){
          if(!env.pending.length)await dispatch(env,{minimumPriority:10,enrichment:false});
          if(!env.pending.length)await dispatch(env,{maximumPriority:9,enrichment:false});
          const body=env.pending.shift();if(!body)break;
          const row=await env.DB.prepare('SELECT priority FROM rs_jobs WHERE id=?').bind(body.id).first();
          await consume({messages:[{body,ack(){}}]},{...env,deadline:Date.now()+(row?.priority>=10?55000:30000)});
          jobs++;handled++;
        }
        if (handled) await archiveAutomaticApprovals(env,now());
        if(Date.now()-lastBorrow>60000){if(!borrowTask)borrowTask=pollIBKRBorrow(env).catch(()=>{}).finally(()=>{borrowTask=null;});if(!flexTask)flexTask=pollFlexBorrow(env).catch(()=>{}).finally(()=>{flexTask=null;});lastBorrow=Date.now();}
        ticks++;lastCycleAt=now();if(Date.now()-lastHeartbeat>=60000){await archiveDailyHealth(env);}
        if(Date.now()-lastHeartbeat>=60000){await heartbeat('running');await checkpoint.operations.archiveAudit().catch(error=>console.error(JSON.stringify({event:'operations_audit_archive_deferred',error:error.message})));}
        const records=(await env.DB.prepare('SELECT (SELECT count(*) FROM rs_shadow_records)+(SELECT count(*) FROM rs_execution_records) AS count').first()).count;
        const active=await env.DB.prepare("SELECT id FROM rs_execution_tracks WHERE state IN ('armed','partial_entry','open','exit_pending') UNION ALL SELECT id FROM rs_shadow_tracks WHERE state IN ('armed','partial_entry','open','exit_pending') LIMIT 1").first();
        if(Date.now()-lastFullSaved>=(active?DASHBOARD_INTERVAL_MS:2*DASHBOARD_INTERVAL_MS)||(records!==lastRecordCount&&Date.now()-lastSaved>=5000)){await save();lastRecordCount=records;}
      }catch(e){await heartbeat('degraded',e.message);if(/lease lost/i.test(e.message))throw e;console.error(JSON.stringify({event:'shadow_cycle_degraded',error:e.message}));}
      await sleep(Math.max(1000,interval*1000-(Date.now()-cycle)));
    }
    env.assertCollectorLease();normalHandoff=!stopping;return {ticks,jobs,started_at:new Date(started).toISOString(),finished_at:now(),mode:'continuous_shadow'};
  }finally{
    draining=true;
    clearInterval(urgentTimer);clearInterval(sourceTimer);
    try{await finishHandoff({keepQuotes:normalHandoff&&!stopping&&!leaseError,
      drain:async()=>{await Promise.allSettled([prnTask,newsfilterTask,repairTask,inventoryTask,sitemapTask,urgentJob,needsTask,recentProfileTask,indexTask,historyTask,filingRetryTask]);if(recoveryTask)await recoveryTask;if(operationsCheckpointTask)await operationsCheckpointTask;if(operationsTask)await operationsTask;if(sourceTask)await sourceTask;if(businessWireTask)await businessWireTask;if(publisherRecoveryTask)await publisherRecoveryTask;if(enrichmentTask)await enrichmentTask;if(exchangeTask)await exchangeTask;if(newsTask)await newsTask;if(borrowTask)await borrowTask;if(flexTask)await flexTask;if(financialTask)await financialTask;if(warmTask)await warmTask;if(announcementTask)await announcementTask;if(env.financialLoads?.size)await Promise.allSettled([...env.financialLoads.values()]);await archiveTask;await saving;await checkpoint?.flush({handoff:true});},
      quiesce:async()=>{stopping=true;clearInterval(evaluationTimer);clearInterval(announcementTimer);clearInterval(operationsTimer);if(operationsTask)await operationsTask;env.onAnnouncementDetection=null;unsubscribe?.();env.onShadowDecision=null;await sessionHealth.flush();await evaluation?.close();},
      persist:async()=>{if(checkpoint){try{await heartbeat(normalHandoff?'handoff':'stopped');}finally{await save({checkpointOnly:true,handoff:true});}}},
      close:async()=>{try{await refresher?.close();}finally{checkpoint?.close();}}});}finally{
    process.removeListener('SIGTERM',stop);process.removeListener('SIGINT',stop);clearInterval(evaluationTimer);
    clearInterval(announcementTimer);clearInterval(operationsTimer);clearInterval(recoveryTimer);clearInterval(leaseTimer);await renewing;await env.market?.releaseForHandoff?.();delete env.assertCollectorLease;delete env.collectorLeaseOwner;env.DB=remote;await remote.prepare("UPDATE rs_state SET value='0',updated_at=? WHERE key='collector_lease' AND value=?").bind(now(),lease||'').run();
    }
  }
}
