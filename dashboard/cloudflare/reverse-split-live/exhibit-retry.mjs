// The dedicated retry worker processes a single bundle at a time. Retain
// only downloaded bytes, never conclusions, parsed text, or approval state.
const pendingBundles=new WeakMap();
const MAX_RETAINED=64*1024*1024, MAX_AGE_MS=20*60_000;
async function fingerprint(bytes){
  return [...new Uint8Array(await crypto.subtle.digest('SHA-256',bytes))].map(n=>n.toString(16).padStart(2,'0')).join('');
}

export async function resumableExhibits(env,index,primary,selected,fetchDocument){
  if(!env.RESUME_SEC_EXHIBITS || env.COLLECTOR_MODE!=='external_collector' ||
     env.recoveryCapture || !env.DB || selected.length<2 || primary.url!==selected[0].url)return fetchDocument;
  const bundles=pendingBundles.get(env.DB)??new Map();
  pendingBundles.set(env.DB,bundles);
  const now=Date.now();
  for(const [url,b] of bundles)if(now-b.at>=MAX_AGE_MS || now<b.at)bundles.delete(url);
  const binding=JSON.stringify([await fingerprint(index.bytes),await fingerprint(primary.bytes),selected]);
  let batch=bundles.get(index.url);
  if(!batch || batch.binding!==binding){
    bundles.delete(index.url);
    while(bundles.size>=4)bundles.delete(bundles.keys().next().value);
    batch={at:now,binding,entries:new Map(),bytes:0};
    bundles.set(index.url,batch);
  }
  let reused=0;
  const fetchPart=async(url,options)=>{
    if(env.deadline && Date.now()>=env.deadline)throw new Error('Collector source deadline reached; work will retry');
    const cached=batch.entries.get(url);
    if(cached){
      if(cached.doc.url!==url || cached.doc.bytes.length>options.maximum ||
         await fingerprint(cached.doc.bytes)!==cached.hash){
        bundles.delete(index.url);
        throw new Error('Retained SEC exhibit integrity check failed');
      }
      reused++;
      return cached.doc;
    }
    const doc=await fetchDocument(url,options);
    const used=[...bundles.values()].reduce((sum,b)=>sum+b.bytes,0);
    if(doc.url===url && doc.bytes.length<=MAX_RETAINED-used){
      const bytes=new Uint8Array(doc.bytes);
      batch.entries.set(url,{doc:{...doc,bytes},hash:await fingerprint(bytes)});
      batch.bytes+=bytes.length;
    }
    return doc;
  };
  fetchPart.completed=()=>{
    bundles.delete(index.url);
    if(reused)console.log(JSON.stringify({event:'filing_exhibits_resumed',index:index.url,reused,total:selected.length-1}));
  };
  return fetchPart;
}
