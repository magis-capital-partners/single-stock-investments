// Keep response-body reads and abort timers off the busy simulation thread.
// The reader has no environment, database, archive or collector lease.
import {isMainThread,parentPort,Worker,workerData} from 'node:worker_threads';
import {isFeedRequest,readSourceResponse} from './worker.mjs';

if(!isMainThread&&workerData?.feedReader){
  parentPort.on('message',async ({id,request,expires})=>{
    try{
      if(!isFeedRequest(request.url)||!Number.isSafeInteger(request.maximum)||
         request.maximum<1||request.maximum>8*1024*1024)throw new Error('Unsupported feed request');
      const remaining=expires-Date.now();
      if(remaining<=0)throw new Error('Collector source deadline reached; work will retry');
      const response=await readSourceResponse({...request,timeoutMs:Math.min(remaining,request.timeoutMs)});
      parentPort.postMessage({id,response,finished:Date.now()},response.bytes?[response.bytes.buffer]:[]);
    }catch(error){
      parentPort.postMessage({id,error:{name:error.name,message:error.message}});
    }
  });
}

export function createFeedReader(start=()=>new Worker(new URL(import.meta.url),{env:{},workerData:{feedReader:true}})){
  const pending=new Map();
  let reader,sequence=0,closed=false;
  function fail(worker,error){
    if(reader!==worker)return;
    reader=null;
    for(const job of pending.values()){
      clearTimeout(job.timer);
      job.reject(error);
    }
    pending.clear();
  }
  function launch(){
    const worker=start();
    worker.on('message',({id,response,error,finished})=>{
      const job=pending.get(id);
      if(!job)return;
      pending.delete(id);
      clearTimeout(job.timer);
      if(error)return job.reject(Object.assign(new Error(error.message),{name:error.name}));
      const lag=Date.now()-finished;
      if(lag>=1000)console.warn(JSON.stringify({event:'feed_delivery_delayed',host:job.host,
        request_ms:finished-job.started,delivery_ms:lag}));
      job.resolve(response);
    });
    worker.on('error',error=>fail(worker,error));
    worker.on('exit',()=>fail(worker,new Error('Feed reader exited')));
    return worker;
  }
  function request(input){
    return new Promise((resolve,reject)=>{
      if(closed)return reject(new Error('Feed reader closed'));
      if(!isFeedRequest(input.url))return reject(new Error('Unsupported feed request'));
      reader??=launch();
      const worker=reader,id=++sequence,started=Date.now(),expires=started+input.timeoutMs;
      // Guard a hung worker separately. Only the reader owns the HTTP deadline.
      const timer=setTimeout(()=>{
        fail(worker,new Error('Feed reader did not respond'));
        void worker.terminate();
      },input.timeoutMs+5000);
      pending.set(id,{resolve,reject,timer,started,host:new URL(input.url).hostname});
      try{worker.postMessage({id,request:input,expires});}
      catch(error){clearTimeout(timer);pending.delete(id);reject(error);}
    });
  }
  async function close(){
    closed=true;
    if(!reader)return;
    const worker=reader;
    fail(worker,new Error('Feed reader closed'));
    await worker.terminate();
  }
  return {request,close};
}
