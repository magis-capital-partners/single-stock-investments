import {readFileSync,renameSync,statSync,writeFileSync} from 'node:fs';
import {join} from 'node:path';
import {generationRoot} from './checkpoint-proofs.mjs';

const MAX_KEYS=512;
const REPORT=(event,fields={})=>console.error(JSON.stringify({event,...fields}));

// This is a bound on pending work, never a source of delete authority.
// Replaying even an old queue must pass every live check inside remove().
export function createPruneQueue({directory,owner,remove,delays=[30000,120000,600000]}){
  const file=directory&&join(directory,'.checkpoint-prune.json');
  const pending=new Map(),stop=new AbortController();
  let running=false,timer,disabled=false;
  const validKey=key=>{generationRoot(key);return true;};
  function persist(){
    if(!file||disabled)return;
    try{
      const retry=[...pending.values()].filter(x=>x.attempt>0);
      writeFileSync(file+'.next',JSON.stringify({owner,retry}),{mode:0o600,flush:true});
      renameSync(file+'.next',file);
    }catch{
      disabled=true;
      REPORT('checkpoint_prune_queue_unavailable');
    }
  }
  function schedule(){
    clearTimeout(timer);
    if(disabled||stop.signal.aborted||running||!pending.size)return;
    const next=Math.min(...Array.from(pending.values(),item=>item.due));
    const wait=next-Date.now();
    if(wait>0){timer=setTimeout(schedule,Math.min(wait,600000));timer.unref();return;}
    running=true;
    queueMicrotask(drain);
  }
  async function drain(){
    try{
      while(!disabled&&!stop.signal.aborted){
        const item=[...pending.values()].find(x=>x.due<=Date.now());
        if(!item)return;
        const {key,attempt}=item;
        try{
          const signal=AbortSignal.any([stop.signal,AbortSignal.timeout(20000)]);
          await remove(key,signal);
          if(stop.signal.aborted)return;
          pending.delete(key);
          if(attempt)persist();
        }catch(error){
          if(stop.signal.aborted)return;
          const delay=delays[attempt];
          REPORT('checkpoint_prune_deferred',{key,attempt:attempt+1,retry_ms:delay??null,error_type:error.name});
          if(delay===undefined)pending.delete(key);
          else pending.set(key,{key,attempt:attempt+1,due:Date.now()+delay});
          persist();
        }
      }
    }finally{running=false;schedule();}
  }
  if(file){
    try{
      if(statSync(file).size>256*1024)throw Error();
      const doc=JSON.parse(readFileSync(file,'utf8'));
      if(doc.owner!==owner||!Array.isArray(doc.retry)||doc.retry.length>MAX_KEYS)throw Error();
      for(const {key,attempt,due} of doc.retry){
        if(!validKey(key)||pending.has(key)||!Number.isInteger(attempt)||attempt<1||
          attempt>delays.length||!Number.isSafeInteger(due)||due<0)throw Error();
        pending.set(key,{key,attempt,due});
      }
    }catch(error){
      if(error.code!=='ENOENT'){disabled=true;REPORT('checkpoint_prune_queue_invalid');}
    }
  }
  schedule();
  return {
    enqueue(key){
      if(stop.signal.aborted||disabled||pending.has(key))return;
      if(pending.size>=MAX_KEYS){REPORT('checkpoint_prune_queue_full');return;}
      validKey(key);
      pending.set(key,{key,attempt:0,due:Date.now()});
      schedule();
    },
    close(){stop.abort();clearTimeout(timer);pending.clear();},
  };
}
