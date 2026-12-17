// Node-only snapshot publication. Capture synchronously with the SQLite checkpoint;
// publish views only AFTER its durable checkpoint pointer commits.
import {createHash} from 'node:crypto';
import {readinessSnapshot} from './readiness.mjs';
import {operationalEvidence} from './operational-evidence.mjs';
import {operationsText} from './operations-publication.mjs';
const id=v=>createHash('sha256').update(v).digest('hex'),parse=r=>JSON.parse(r.payload);
const trim=t=>{const {book,fills,daily_marks,...rest}=t;return rest;};
export function trackCard(t){const row=Object.fromEntries(Object.entries(t).filter(([,v])=>v===null||['string','number','boolean'].includes(typeof v)));if(t.decision_snapshot)row.decision_snapshot={score:t.decision_snapshot.score,ordinal_min:t.decision_snapshot.ordinal_min};for(const k of ['pnl','gates','feasibility','public_borrow'])if(t[k])row[k]=t[k];return row;}
// Stream both views in one ordered scan. A page and its hash are immutable.
// A reader sees a replacement index only after all its pages are acknowledged.
function* trackPages(db,type){
  const prefix='cards/'+type;
  const group=key=>({key,chunk:[],pages:[],count:0});
  const all=group(prefix+'/index.json'),policies=new Map();
  function page(view){
    const chunk=view.chunk;
    view.chunk=[];
    const key=prefix+'/pages/'+id(JSON.stringify(chunk))+'.json';
    const last=chunk.at(-1);
    view.pages.push({key,last:{id:last.id,enrolled_at:last.enrolled_at},
      states:[...new Set(chunk.map(t=>t.state))],
      lookup:[...new Set(chunk.flatMap(t=>[t.ticker,t.cik].filter(Boolean).map(v=>String(v).toUpperCase())))]});
    return {key,value:chunk};
  }
  const sql=type==='shadow'?'SELECT payload FROM rs_shadow_tracks ORDER BY enrolled_at DESC,id':
    'SELECT payload FROM rs_execution_tracks ORDER BY id';
  for(const row of db.prepare(sql).iterate()){
    const card=trackCard(parse(row)),policy=card.policy_id;
    if(!policies.has(policy))policies.set(policy,group(prefix+'/policy/'+id(policy)+'/index.json'));
    for(const view of [all,policies.get(policy)]){
      view.count++;
      view.chunk.push(card);
      if(view.chunk.length===100)yield page(view);
    }
  }
  for(const view of [all,...policies.values()]){
    if(view.chunk.length)yield page(view);
    yield {key:view.key,value:{schema:'reverse_split_track_pages.v1',count:view.count,pages:view.pages}};
  }
}
// Health must survive a yield before any large inventory is built or uploaded.
export const CURRENT_KEYS = new Set(['health.json','financial-needs.json','shadow.json',
  'operations.json','execution.json','validation.json','readiness.json']);

export function captureHealth(db, stateAt) {
  const sources = db.prepare('SELECT * FROM rs_sources').all();
  const jobs = db.prepare('SELECT state,count(*) AS count,min(created_at) AS oldest FROM rs_jobs GROUP BY state').all();
  const state = Object.fromEntries(db.prepare("SELECT key,value FROM rs_state WHERE key IN ('last_tick','last_completed_tick','service_mode','last_reconciliation','reconciliation_error')").all().map(r=>[r.key,r.value]));
  const gaps = db.prepare("SELECT source_id,count(*) AS count,min(start_at) AS oldest FROM rs_source_gaps WHERE resolved_at IS NULL GROUP BY source_id").all();
  const counts = db.prepare('SELECT result,count(*) AS count FROM rs_events GROUP BY result').all();
  return {key:'health.json', value:{
    status:sources.length && sources.every(s=>s.status==='healthy' && !s.coverage_gap && !s.failures)
      && !gaps.length && !jobs.some(j=>j.state==='failed') ? 'healthy' : 'degraded',
    sources,jobs,state,counts,unresolved_source_gaps:gaps,state_at:stateAt,
    scope:'Public research sources from the durable private archive.',
    schedule_note:'Continuous external collector with bounded checkpoint publication.'
  }};
}
export function captureReadSnapshot(db,{operations:preparedOperations=null,health=null,deferDetails=false}={}){
  const state=key=>JSON.parse(db.prepare('SELECT value FROM rs_state WHERE key=?').get(key)?.value||'null');
  const legacy=db.prepare("SELECT * FROM rs_shadow_tracks WHERE state<>'retrospective'").all().map(parse),execution=db.prepare("SELECT * FROM rs_execution_tracks WHERE state<>'retrospective'").all().map(parse);
  const policies=db.prepare('SELECT * FROM rs_shadow_policies ORDER BY registered_at,id').all().map(r=>({...parse(r),registered_at:r.registered_at}));
  const daily=db.prepare('SELECT payload FROM rs_shadow_daily ORDER BY day DESC,policy_id LIMIT 1500').all().map(parse),executionDaily=db.prepare('SELECT payload FROM rs_execution_daily ORDER BY day DESC LIMIT 500').all().map(parse);
  const borrow=db.prepare('SELECT * FROM rs_borrow_observations ORDER BY observed_at DESC,id').all().map(parse),summary=state('shadow_summary'),runtime=state('shadow_runtime'),validation=state('validation_summary'),plan=state('validation_plan'),execSummary=state('execution_summary'),borrowHealth=state('shadow_borrow_health'),flex=state('flex_borrow_health');
  const events=db.prepare('SELECT * FROM rs_events ORDER BY first_seen_at DESC,id').all().map(parse),cards=events.map(e=>({...Object.fromEntries(['id','cik','ticker','company','ratio','effective_date','published_at','first_seen_at','analyzed_at','result','status','ordinal_min','reason'].map(k=>[k,e[k]])),financials:e.financials?{score:e.financials.score,period:e.financials.period,status:e.financials.status,signal_count:e.financials.signal_count}:null}));
  // Do not query or retain the entire historical ledger before the first current page.
  function* details(){
    yield* trackPages(db,'shadow');
    yield* trackPages(db,'execution');
    for(const [type,tracks,table] of [['shadow',legacy,'rs_shadow_records'],['execution',execution,'rs_execution_records']])for(const track of tracks){
      const records=db.prepare(`SELECT * FROM ${table} WHERE track_id=? ORDER BY recorded_at,id`).all(track.id).map(r=>({...r,payload:parse(r)})),evidence=type==='shadow'?db.prepare('SELECT payload FROM rs_shadow_evidence WHERE event_id=? ORDER BY observed_at DESC LIMIT 100').all(track.event_id).map(parse):[],size=type==='shadow'?100:25,recordIndex=[];
      if(records.length>size)for(let i=0;i<records.length;i+=size){const chunk=records.slice(i,i+size),key=`tracks/${type}/${id(track.id)}/records/${id(JSON.stringify(chunk))}.json`;yield ({key,value:chunk});recordIndex.push({key,first:[chunk[0].recorded_at,chunk[0].id],last:[chunk.at(-1).recorded_at,chunk.at(-1).id]});}
      yield ({key:`tracks/${type}/${id(track.id)}.json`,value:{track:type==='shadow'?track:trim(track),records:recordIndex.length?[]:records,record_index:recordIndex,evidence}});
    }
    for(const event of events){const decisions=db.prepare('SELECT * FROM rs_decisions WHERE event_id=? ORDER BY recorded_at DESC LIMIT 100').all(event.id).map(r=>({...r,payload:parse(r)}));yield ({key:'events/'+id(event.id)+'.json',value:{event,decisions}});}
  }
  const envelope={version:'reverse_split_shadow.v1',research_only:true,authority:'none',execution_ready:false,publication_mode:'private_snapshot'};
  const readiness=readinessSnapshot(db),operations=preparedOperations||operationalEvidence(db),main={...envelope,summary,runtime,policies,daily,execution:execSummary,validation,readiness,review:state('shadow_review_summary'),operations:{...operations,candidates:[],announcement_quotes:null,details_complete:false},borrow:{health:borrowHealth,actual_charge_health:flex,observations:borrow.slice(0,50)},executable_tracks:execution.filter(t=>t.state!=='retrospective').sort((a,b)=>b.updated_at.localeCompare(a.updated_at)).slice(0,100).map(t=>({...trackCard(t),borrow_ledger:t.borrow_ledger})),status:runtime?.status==='running'?(runtime.market_data?.quote_access==='received'?'tracking':'tracking_signals'):runtime?.status||'starting'};
  const cardObjects=[];for(const [type,tracks] of [['shadow',legacy],['execution',execution]])for(const policy of new Set(tracks.map(t=>t.policy_id)))cardObjects.push({key:`cards/${type}/policy/${id(policy)}.json`,value:tracks.filter(t=>t.policy_id===policy).map(trackCard)});
  const financialNeeds=db.prepare("SELECT key,value FROM rs_state WHERE key>='financial_need:' AND key<'financial_need;'").all();
  const at=new Date().toISOString();
  return {objects:[health||captureHealth(db,at),{key:'readiness.json',value:{...envelope,...readiness}},{key:'financial-needs.json',value:financialNeeds},{key:'shadow.json',value:main},{key:'operations.json',value:operations},{key:'execution.json',value:{...envelope,summary:execSummary,daily:executionDaily}},{key:'validation.json',value:{...envelope,summary:validation,plan}},{key:'cards/shadow.json',value:legacy.map(trackCard)},{key:'cards/execution.json',value:execution.map(trackCard)},...cardObjects,{key:'events.json',value:cards},...(deferDetails?[]:details())],...(deferDetails?{details}:{}),borrow,borrowHealth,flex,envelope,at};
}
export async function publishReadSnapshot(env,db,snapshot,{shouldYield=()=>false,operations=null}={}){
  async function put(key,value){env.assertCollectorLease?.();const text=JSON.stringify(value),digest=id(text),marker='snapshot:'+key,old=db.prepare('SELECT value FROM rs_state WHERE key=?').get(marker)?.value;if(old===digest)return;await env.EVIDENCE.put('collector-dashboard/'+key,new TextEncoder().encode(text),{httpMetadata:{contentType:'application/json'}});db.prepare('INSERT INTO rs_state VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at').run(marker,digest,snapshot.at);}
  // Complete the current-state objects before yielding older derived pages.
  // Persisted content hashes let the successor resume history without losing work.
  // operations.json goes through the checkpoint's operations channel when there is one,
  // so it is ordered against between-checkpoint refreshes of the same object.
  for(let i=0;i<snapshot.objects.length;i++){if(!CURRENT_KEYS.has(snapshot.objects[i].key)&&shouldYield())return {complete:false};const object=snapshot.objects[i];if(operations&&object.key==='operations.json'&&snapshot.stateAt){const published=await operations.publish({text:operationsText(object.value,snapshot.stateAt),stateAt:snapshot.stateAt,generatedAt:object.value.generated_at,kind:'full_checkpoint'});if(!published.published&&!['superseded','unchanged'].includes(published.reason))throw new Error('Operations publication refused: '+published.reason);}else await put(object.key,object.value);}
  const days={};for(const row of snapshot.borrow){const day=row.observed_at.slice(0,10);(days[day]||=[]).push(row);}
  for(const [day,observations] of Object.entries(days)){if(shouldYield())return {complete:false};await put('borrow/'+day+'.json',observations);}
  if(shouldYield())return {complete:false};
  await put('manifest.json',{at:snapshot.at,days:Object.keys(days).sort().reverse(),borrow_health:snapshot.borrowHealth,flex:snapshot.flex,envelope:snapshot.envelope});
  return {complete:true};
}
