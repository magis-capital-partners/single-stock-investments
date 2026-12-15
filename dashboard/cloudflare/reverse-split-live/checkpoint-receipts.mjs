import {createHash} from 'node:crypto';
import {gzipSync,gunzipSync} from 'node:zlib';
import {generationRoot} from './checkpoint-proofs.mjs';

const ID=/^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/;
const SHA=/^[a-f0-9]{64}$/;
const MAX=2*1024*1024;
const digest=b=>createHash('sha256').update(b).digest('hex');
function paths(id){
  if(typeof id!=='string'||!ID.test(id))throw Error('Invalid receipt generation');
  return {body:'v1/prepared/'+id+'.json.gz',marker:'v1/committed/'+id+'.json'};
}
function validate(r,nested=false){
  paths(r?.generation);
  const stored=r.compression?r.stored_sha256:r.sha256;
  if(!SHA.test(r.sha256)||!SHA.test(stored)||!Number.isSafeInteger(r.bytes)||r.bytes<1||
    !Number.isFinite(Date.parse(r.at))||r.previous||generationRoot(r.key)!==r.key||
    r.key!=='collector-state/checkpoints/'+stored+'-'+r.generation+'.sqlite'+(r.compression?'.gz':'')||
    (r.compression&&(r.compression!=='gzip'||!Number.isSafeInteger(r.stored_bytes)||r.stored_bytes<=0)))
    throw Error('Invalid checkpoint receipt');
  if(r.format){
    if(nested||!['sqlite_block_delta.v1','sqlite_block_delta.v2'].includes(r.format)||
       !Array.isArray(r.changed_blocks)||!r.changed_blocks.length||r.base?.generation===r.generation||
       r.changed_blocks.some((x,i,a)=>!Number.isSafeInteger(x)||x<0||(i>0&&x<=a[i-1])))throw Error('Invalid archived delta');
    validate(r.base,true);
  }else if(r.base)throw Error('Unexpected archived base');
}
function canonical(r){
  const {previous,...receipt}=r;
  validate(receipt);
  const raw=Buffer.from(JSON.stringify(receipt,(_key,v)=>v&&typeof v==='object'&&!Array.isArray(v)
    ?Object.fromEntries(Object.keys(v).sort().map(k=>[k,v[k]])):v));
  if(raw.length>MAX)throw Error('Receipt exceeds size limit');
  return raw;
}
function marker(id,hash){
  return Buffer.from(JSON.stringify({schema:'rs_checkpoint_commit.v1',generation:id,receipt_sha256:hash}));
}
function decode(bytes){
  if(!bytes||bytes.length>MAX)throw Error('Missing or oversized receipt');
  return gunzipSync(bytes,{maxOutputLength:MAX});
}
export async function readCommittedReceipt(store,id){
  const key=paths(id);
  const ack=await store.get(key.marker);
  if(!ack)throw Error('Unconfirmed checkpoint receipt');
  const raw=decode(await store.get(key.body));
  if(!marker(id,digest(raw)).equals(ack))throw Error('Checkpoint receipt checksum mismatch');
  const r=JSON.parse(raw);
  validate(r);
  if(r.generation!==id)throw Error('Receipt identity mismatch');
  return r;
}

// Private R2 has an indefinite lock for v1/. Never overwrite a conflict.
// A lost PUT response is only accepted after an exact readback.
async function ensure(store,key,bytes,check){
  let seen=await store.get(key);
  if(seen===null){
    let failure;
    try{await store.put(key,bytes);}catch(error){failure=error;}
    seen=await store.get(key);
    if(seen===null)throw failure||Error('Missing checkpoint receipt after PUT');
  }
  if(!check(seen))throw Error('Conflicting checkpoint receipt');
}

export function createReceiptArchive(store){
  const confirmed=new Map();
  async function prepare(receipt){
    const id=receipt.generation,keys=paths(id);
    const raw=canonical(receipt),hash=digest(raw);
    if(confirmed.has(id)){
      if(confirmed.get(id)!==hash)throw Error('Receipt generation reused');
      return;
    }
    await ensure(store,keys.body,gzipSync(raw),seen=>raw.equals(decode(seen)));
    return async()=>{
      const ack=marker(id,hash);
      await ensure(store,keys.marker,ack,seen=>ack.equals(seen));
      confirmed.set(id,hash);
      if(confirmed.size>12)confirmed.delete(confirmed.keys().next().value);
    };
  }
  return {
    // Reconcile only a lineage read from the control plane or acknowledged
    // by compare-and-swap. A prepared object alone is never proof of commit.
    async reconcile(head){
      for(const r of [head?.previous?.base,head?.previous,head?.base,head]){
        if(!r?.generation)continue; // legacy slots have no immutable identity
        const confirm=await prepare(r);
        if(confirm)await confirm();
      }
    },
    async stage(next){
      const confirm=await prepare(next);
      if(!confirm)throw Error('Checkpoint generation already committed');
      return confirm;
    },
  };
}

// Restrict this adapter to two object types in a separate bucket. There is
// deliberately no list, delete, mutable head or additional D1 table here.
export function archiveStorage({bucket,request,checkLease}){
  if(!/^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$/.test(bucket))throw Error('Invalid checkpoint archive bucket');
  function route(key){
    const p=paths(key.split('/')[2]?.slice(0,36));
    if(key!==p.marker&&key!==p.body)throw Error('Invalid receipt path');
    return '/r2/buckets/'+bucket+'/objects/'+key;
  }
  return {
    async get(key){
      const response=await request(route(key),{signal:AbortSignal.timeout(20000),urgent:true},true);
      if(response.status===404){await response.body?.cancel();return null;}
      const chunks=[];let len=0;
      for await(const chunk of response.body){
        len+=chunk.length;
        if(len>MAX)throw Error('Oversized receipt');
        chunks.push(chunk);
      }
      return Buffer.concat(chunks,len);
    },
    async put(key,body){
      checkLease();
      const response=await request(route(key),{method:'PUT',headers:{'content-type':key.endsWith('.gz')?'application/gzip':'application/json'},
        signal:AbortSignal.timeout(20000),urgent:true,body});
      await response.arrayBuffer();
    }
  };
}
