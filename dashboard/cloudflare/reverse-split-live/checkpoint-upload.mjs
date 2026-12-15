import {Worker,isMainThread,parentPort,workerData} from 'node:worker_threads';
import {generationRoot} from './checkpoint-proofs.mjs';

// Only the actual multipart checkpoint PUT can run here. Authorization,
// retries, confirmation, and the lease-fenced pointer stay with the collector.
function checkTarget(url){
  const u=new URL(url);
  const match=/^\/client\/v4\/accounts\/[a-f0-9]{32}\/r2\/buckets\/[a-z0-9-]+\/objects\/(.+)$/.exec(u.pathname);
  if(u.origin!=='https://api.cloudflare.com'||u.username||u.password||u.search||u.hash||!match)
    throw Error('Unexpected checkpoint upload target');
  generationRoot(match[1]);
}

export async function sendCheckpointUpload(url,{body,method,headers,signal}){
  checkTarget(url);
  signal.throwIfAborted();
  if(method!=='PUT'||!(body instanceof Uint8Array)||body.length>256*1024*1024)
    throw Error('Invalid checkpoint upload');
  // Keep the original bytes for retry or exact ETag confirmation.
  const copy=Uint8Array.from(body);
  return new Promise((resolve,reject)=>{
    const worker=new Worker(new URL(import.meta.url),{execArgv:[],env:{},
      workerData:{url,headers,bytes:copy},transferList:[copy.buffer]});
    let settled=false;
    function done(err,res){
      if(settled)return;
      settled=true;
      signal.removeEventListener('abort',abort);
      void worker.terminate();
      if(err)reject(err);else resolve(res);
    }
    function abort(){done(signal.reason);}
    worker.once('error',()=>done(Error('Checkpoint transport error')));
    worker.once('exit',()=>done(Error('Checkpoint transport stopped')));
    worker.once('message',({status,after,error})=>{
      if(error)return done(new DOMException('Checkpoint transfer interrupted',error));
      done(null,new Response(null,{status,headers:after?{'retry-after':after}:{}}));
    });
    signal.addEventListener('abort',abort,{once:true});
    if(signal.aborted)abort();
  });
}

if(!isMainThread&&workerData?.bytes){
  const {url,headers,bytes}=workerData;
  checkTarget(url);
  try{
    const response=await fetch(url,{method:'PUT',redirect:'error',headers,body:bytes,signal:AbortSignal.timeout(45000)});
    if(response.ok&&response.status!==204){
      const result=await response.json();
      if(result.success!==true||!result.result?.key||!url.endsWith('/objects/'+result.result.key)||
        Number(result.result.size)!==bytes.length)throw Error('Unconfirmed checkpoint upload');
    }else await response.body?.cancel();
    parentPort.postMessage({status:response.status,after:response.headers.get('retry-after')});
  }catch(error){
    parentPort.postMessage({error:error.name==='TimeoutError'?'TimeoutError':'NetworkError'});
  }
}
