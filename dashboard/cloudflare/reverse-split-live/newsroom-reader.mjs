import {isMainThread,parentPort,Worker,workerData} from 'node:worker_threads';
import {ISSUER_NEWSROOMS} from './issuer-newsrooms.mjs';
import {limitedFetch,SOURCES} from './worker.mjs';

const maximumDocument = 1024 * 1024;
const newsroomAgent = 'Magis Capital Research/1.0';

async function readDocument(url,maximum) {
  if (workerData?.source==='businesswire') {
    const source=SOURCES.find(row=>row.id==='businesswire');
    if (url!==source.url || maximum!==source.maximum_bytes) throw new Error('Unapproved Business Wire request');
    // The broad feed is several megabytes. Use a fresh connection and its own
    // download budget so publisher delays cannot consume the SEC poll budget.
    return limitedFetch({SEC_USER_AGENT:newsroomAgent},url,{maximum,timeoutMs:30_000});
  }
  if (!Number.isSafeInteger(maximum)||maximum<1||maximum>maximumDocument||
      !ISSUER_NEWSROOMS.some(site=>site.url===url||site.article.test(url))) {
    throw new Error('Unapproved newsroom request');
  }
  const doc=await limitedFetch({deadline:Date.now()+18_000,SEC_USER_AGENT:newsroomAgent},url,{maximum});
  return {...doc,received_at:new Date().toISOString()};
}

if (!isMainThread) {
  parentPort.on('message',async ({id,url,maximum})=>{
    try {
      const document=await readDocument(url,maximum);
      parentPort.postMessage({id,document},[document.bytes.buffer]);
    } catch (error) {
      parentPort.postMessage({id,error:error.message});
    }
  });
}

export async function withNewsroomReader(poll,{startWorker=()=>new Worker(new URL(import.meta.url),{env:{}}),responseTimeoutMs=30_000}={}) {
  // Network waits and connection reuse are isolated from the collector.
  // The collector still serializes and owns all database and archive writes.
  const reader=startWorker(), pending=new Map();
  let nextId=0, failed=null;
  function rejectPending(error) {
    failed=error;
    for (const job of pending.values()) {
      clearTimeout(job.timer);
      job.reject(error);
    }
    pending.clear();
  }
  reader.on('message',({id,document,error})=>{
    const job=pending.get(id);
    if (!job) return;
    pending.delete(id);
    clearTimeout(job.timer);
    if (error) job.reject(new Error(error));
    else job.resolve(document);
  });
  reader.on('error',rejectPending);
  reader.on('exit',()=>rejectPending(new Error('Newsroom reader exited')));
  const fetchDocument=(url,{maximum})=>new Promise((resolve,reject)=>{
    if (failed) {
      reject(failed);
      return;
    }
    const id=++nextId;
    const timer=setTimeout(()=>{
      pending.delete(id);
      reject(new Error('Isolated newsroom reader did not respond in time'));
    },responseTimeoutMs);
    pending.set(id,{resolve,reject,timer});
    try {
      reader.postMessage({id,url,maximum});
    } catch (error) {
      pending.delete(id);
      clearTimeout(timer);
      reject(error);
    }
  });
  try {
    return await poll(fetchDocument);
  } finally {
    await reader.terminate();
  }
}

export const readBusinessWire=(url,options)=>withNewsroomReader(read=>read(url,options),{
  startWorker:()=>new Worker(new URL(import.meta.url),{env:{},workerData:{source:'businesswire'}}),
  responseTimeoutMs:37_000,
});
