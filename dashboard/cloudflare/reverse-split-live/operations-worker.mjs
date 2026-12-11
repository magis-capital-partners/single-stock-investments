// Worker thread for operations-publication.mjs. It owns a read-only copy of the last
// captured checkpoint and evaluates operationalEvidence on it, off the collector's
// event loop. It never opens the live working database and makes no network call.
import {parentPort,workerData} from 'node:worker_threads';
import {DatabaseSync} from 'node:sqlite';
import {gzipSync} from 'node:zlib';
import {writeFileSync,rmSync,statSync} from 'node:fs';
import {join} from 'node:path';
import {operationalEvidence} from './operational-evidence.mjs';
import {operationsText,operationsDigest} from './operations-publication.mjs';
import {FEED_CHECKPOINT_KIND,FEED_STATE_KEY,readWorkingCopy} from './working-checkpoint.mjs';
const GENERATION=/^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/;
let db=null,file=null,generation=null,working=null;
function release(){try{db?.close();}finally{db=null;if(file)rmSync(file,{force:true});file=null;generation=null;}}
function load({generation:next,sha256,bytes,name,length}){
  if(!GENERATION.test(String(next)))throw new Error('Invalid checkpoint generation');
  if(name&&!/^capture-[0-9]+\.sqlite$/.test(name))throw new Error('Invalid checkpoint image');
  const path=join(workerData.dir,name||'durable-'+next+'.sqlite');
  let opened;
  try{
    if(name){
      // This private hard link points to the exact immutable capture hashed
      // by the saver. The main process exposes its generation only after CAS.
      if(statSync(path).size!==length)throw new Error('Checkpoint image length mismatch');
    }else{
      const data=new Uint8Array(bytes);
      if(operationsDigest(data)!==sha256)throw new Error('Committed checkpoint copy checksum mismatch');
      writeFileSync(path,data);
    }
    opened=new DatabaseSync(path,{readOnly:true});
  }catch(error){
    try{opened?.close();}finally{rmSync(path,{force:true});}
    throw error;
  }
  release();db=opened;file=path;generation=next;
}
function evaluateWorking(now,maxStateAgeMs){
  if(!workerData.workingFile)throw new Error('Missing persistent operations source');
  working??=new DatabaseSync(workerData.workingFile,{readOnly:true});
  working.exec('BEGIN');
  try{
    const copy=readWorkingCopy(working);
    const state=working.prepare('SELECT value FROM rs_state WHERE key=?');
    const runtime=JSON.parse(state.get('shadow_runtime')?.value||'null');
    const stateAt=state.get(FEED_STATE_KEY)?.value;
    const stateAge=Date.parse(now)-Date.parse(stateAt),heartbeatAge=Date.parse(now)-Date.parse(runtime?.heartbeat_at);
    if(!(stateAge>=0)||runtime?.status!=='running'||!(heartbeatAge>=-2000&&heartbeatAge<=180000))return {reason:'local_collector_unhealthy',stateAt};
    if(stateAge>maxStateAgeMs)return {reason:'paused_checkpoint_too_old',stateAt};
    const started=performance.now();
    const view=operationalEvidence(working,now);
    const text=operationsText({...view,state_checkpoint:{kind:FEED_CHECKPOINT_KIND,working_copy_id:copy.id}},stateAt);
    return {text,digest:operationsDigest(text),stateAt,renderMs:Math.round(performance.now()-started)};
  }finally{working.exec('ROLLBACK');}
}
parentPort.on('message',message=>{
  const {id,type}=message;
  try{
    if(type==='load'){load(message);parentPort.postMessage({id,ok:true,generation});}
    else if(type==='evaluate'){
      if(!db||message.generation!==generation)throw new Error('Committed checkpoint copy is not loaded');
      const started=performance.now();
      const text=operationsText(operationalEvidence(db,message.now),message.stateAt);
      parentPort.postMessage({id,ok:true,text,digest:operationsDigest(text),renderMs:Math.round(performance.now()-started)});
    }else if(type==='evaluate_working'){parentPort.postMessage({id,ok:true,...evaluateWorking(message.now,message.maxStateAgeMs)});}
    else if(type==='compress'){
      // This worker keeps live report compression off the collector and shared zlib queue.
      const compressed=new Uint8Array(gzipSync(message.bytes,{level:1}));
      parentPort.postMessage({id,ok:true,compressed},[compressed.buffer]);
    }
    else if(type==='close'){release();working?.close();parentPort.postMessage({id,ok:true});parentPort.close();}
    else throw new Error('Unknown operations worker request');
  }catch(error){parentPort.postMessage({id,ok:false,error:error.message});}
});
