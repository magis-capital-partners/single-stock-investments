// Local scan database. Each upload has a private, non-reused generation identity.
import {DatabaseSync} from 'node:sqlite';
import {createHash, randomUUID} from 'node:crypto';
import {constants,copyFileSync,linkSync,mkdtempSync,readFileSync,statSync,readdirSync,rmSync,realpathSync} from 'node:fs';
import {open,rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join,dirname,basename} from 'node:path';
import {setTimeout as sleep} from 'node:timers/promises';
import {sha} from './worker.mjs';
import {createPruneQueue} from './checkpoint-prune.mjs';
import {verifiedBackupRoots,generationRoot} from './checkpoint-proofs.mjs';
import {captureReadSnapshot,publishReadSnapshot} from './snapshot-publish.mjs';
import {COMPACT_BLOCK_BYTES,COMPACT_BLOCK_DELTA_FORMAT,MAX_CHECKPOINT_FILE_BYTES,MAX_STORED_CHECKPOINT_BYTES,createCheckpointCompressor,restoreCheckpoint,restoreCheckpointDelta,restoreDeltaCheckpointFile,restoreFullCheckpointFile,supportsCheckpointDelta} from './checkpoint-codec.mjs';
import {operationsChannel} from './operations-publication.mjs';
import {OPERATIONS_KEY, readOperationsObject} from './operations-wire.mjs';
import {publishCheckpointSnapshot} from './snapshot-background.mjs';
import {captureWorkingCopy,FEED_STATE_KEY,openWorkingCopy} from './working-checkpoint.mjs';
const GENERATION_KEY=/^collector-state\/checkpoints\/([a-f0-9]{64})-([a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12})\.sqlite(\.gz)?$/;
export function checkpointObjectKey(receipt){
 const key=receipt.key||`collector-state/slot${receipt.slot}.sqlite`;
 if(/^collector-state\/slot[01]\.sqlite(?:\.gz)?$/.test(key))return key;
 const match=GENERATION_KEY.exec(key),digest=receipt.compression?receipt.stored_sha256:receipt.sha256;
 if(!match||match[1]!==digest||match[2]!==receipt.generation||Boolean(match[3])!==Boolean(receipt.compression))throw new Error('Invalid checkpoint object identity');
 return key;
}
const SINGLE_PUT_LIMIT=256*1024*1024;
const CHECKPOINT_PART_BYTES=96*1024*1024;
const MAX_PARTS=64;
const checkpointPartKey=(key,index)=>key+'.part-'+String(index).padStart(4,'0');
function checkpointObjectKeys(receipt){
 const key=checkpointObjectKey(receipt),partBytes=receipt.part_bytes;
 if(partBytes===undefined)return [key];
 const stored=receipt.stored_bytes,count=Math.ceil(stored/partBytes);
 if(!GENERATION_KEY.test(key)||receipt.compression!=='gzip'||!Number.isSafeInteger(stored)||
    stored>MAX_STORED_CHECKPOINT_BYTES||!Number.isSafeInteger(partBytes)||partBytes<1||
    partBytes>CHECKPOINT_PART_BYTES||count<2||count>MAX_PARTS)throw new Error('Invalid checkpoint parts');
 return Array.from({length:count},(_,index)=>checkpointPartKey(key,index));
}

function checkpointDigestKey(receipt){
 const key=checkpointObjectKey(receipt);
 if(!GENERATION_KEY.test(key)||receipt.compression!=='gzip'||receipt.format||
    !/^[a-f0-9]{64}$/.test(receipt.block_digests_sha256||''))throw new Error('Invalid full checkpoint digest index');
 return key+'.blocks';
}
async function readCheckpointDigests(storage,receipt){
 const object=await storage.get(checkpointDigestKey(receipt),{signal:AbortSignal.timeout(12000)});
 if(!object)throw new Error('Full checkpoint digest index is unavailable');
 const encoded=Buffer.from(await object.arrayBuffer()),count=Math.ceil(receipt.bytes/COMPACT_BLOCK_BYTES);
 if(!Number.isSafeInteger(count)||count<1||count>Math.ceil(MAX_CHECKPOINT_FILE_BYTES/COMPACT_BLOCK_BYTES)||encoded.length!==count*32||
    createHash('sha256').update(encoded).digest('hex')!==receipt.block_digests_sha256)throw new Error('Full checkpoint digest index checksum mismatch');
 return Array.from({length:count},(_,index)=>encoded.toString('hex',index*32,(index+1)*32));
}

const previousReceipt=receipt=>receipt?Object.fromEntries(Object.entries(receipt).filter(([key])=>key!=='previous')):null;
const receiptKeys=receipt=>new Set([receipt,receipt?.base,receipt?.previous,receipt?.previous?.base]
  .filter(value=>value?.key).flatMap(value=>[
    ...checkpointObjectKeys(value),
    ...(value.block_digests_sha256?[checkpointDigestKey(value)]:[]),
  ]));
function cleanup(dir){const target=realpathSync(dir),parent=realpathSync(tmpdir()),equal=(a,b)=>process.platform==='win32'?a.toLowerCase()===b.toLowerCase():a===b;if(!equal(dirname(target),parent)||!basename(target).startsWith('reverse-split-'))throw new Error('Unsafe collector temporary directory');rmSync(target,{recursive:true,force:true});}

function checkpointBase(receipt){
  const base=receipt.base;
  if(!supportsCheckpointDelta(receipt.format)||!base?.generation||base.format||base.base||base.previous||base.compression!=='gzip'||base.key===receipt.key)
    throw new Error('Invalid full base for checkpoint delta');
  return base;
}

export async function readCheckpoint(storage,receipt){
  async function get(value){
    const keys=checkpointObjectKeys(value);
    if(keys.length===1){
      const object=await storage.get(keys[0]);
      if(!object)throw new Error('Committed collector checkpoint is unavailable');
      return new Uint8Array(await object.arrayBuffer());
    }
    const stored=Buffer.allocUnsafe(value.stored_bytes);
    for(const [index,key] of keys.entries()){
      const object=await storage.get(key);
      if(!object)throw new Error('Committed collector checkpoint part is unavailable');
      const bytes=new Uint8Array(await object.arrayBuffer()),offset=index*value.part_bytes;
      if(bytes.length!==Math.min(value.part_bytes,stored.length-offset))throw new Error('Checkpoint part length mismatch');
      stored.set(bytes,offset);
    }
    return stored;
  }
  if(!receipt.format)return restoreCheckpoint(await get(receipt),receipt);
  const base=checkpointBase(receipt);
  const [stored,full]=await Promise.all([get(receipt),get(base)]);
  return restoreCheckpointDelta(stored,receipt,await restoreCheckpoint(full,base));
}

async function* checkpointChunks(storage,receipt){
  const keys=checkpointObjectKeys(receipt);
  for(const [index,key] of keys.entries()){
    const object=await storage.get(key);
    if(!object)throw new Error('Committed collector checkpoint part is unavailable');
    const partBytes=receipt.part_bytes?Math.min(receipt.part_bytes,receipt.stored_bytes-index*receipt.part_bytes):null;
    const chunks=object.body??[new Uint8Array(await object.arrayBuffer())];
    let received=0;
    for await(const chunk of chunks){
      received+=chunk.length;
      if(partBytes!==null&&received>partBytes)throw new Error('Checkpoint part length mismatch');
      yield chunk;
    }
    if(partBytes!==null&&received!==partBytes)throw new Error('Checkpoint part length mismatch');
  }
}

export async function restoreCheckpointToFile(storage,receipt,path){
  const base=receipt.format?checkpointBase(receipt):receipt;
  const handle=await open(path,'wx+',0o600);
  let complete=false;
  try{
    await restoreFullCheckpointFile(checkpointChunks(storage,base),base,handle);
    if(receipt.format)await restoreDeltaCheckpointFile(checkpointChunks(storage,receipt),receipt,handle);
    await handle.sync();
    complete=true;
  }finally{
    try{await handle.close();}
    finally{if(!complete)await rm(path,{force:true});}
  }
}

async function confirmTimedOutUpload(env,key,body,delta){
  const etag=createHash('md5').update(body).digest('hex');
  const deadline=AbortSignal.timeout(delta?4500:10500);
  // These are read-only probes of a never-reused key. A delayed original PUT
  // may finish, but sending a second large body would add another stall.
  const delays=delta?[0,900,1600]:[0,1800,2100,3500];
  for(const delay of delays){
    if(delay)await sleep(delay,undefined,{signal:deadline}).catch(()=>{});
    if(deadline.aborted)return false;
    env.assertCollectorLease?.();
    const signal=AbortSignal.any([deadline,AbortSignal.timeout(2200)]);
    const metadata=await env.EVIDENCE.stat(key,{signal}).catch(()=>null);
    if(metadata)return metadata.size===body.length&&metadata.etag===etag;
  }
  return false;
}

export function localAdapter(db){const make=(sql,args=[])=>({bind:(...values)=>make(sql,values),first:async()=>db.prepare(sql).get(...args)||null,all:async()=>({results:db.prepare(sql).all(...args)}),run:async()=>({meta:{changes:Number(db.prepare(sql).run(...args).changes)}})});return {prepare:sql=>make(sql),batch:async statements=>{db.exec('BEGIN');try{const rows=[];for(const s of statements)rows.push(await s.run());db.exec('COMMIT');return rows;}catch(e){db.exec('ROLLBACK');throw e;}}};}

// Keep one committed local image for refreshes, which evaluate only already-durable state.
export async function openCheckpoint(env,{retainDurableBytes=false,operationsOptions={},publishOperationsFromFull=true,prepareOperations=null,writeDeltas=false,workingDirectory=null,pruneRetryDelays,maxCheckpointPutBytes=SINGLE_PUT_LIMIT}={}){
  if(!Number.isSafeInteger(maxCheckpointPutBytes)||maxCheckpointPutBytes<1||maxCheckpointPutBytes>SINGLE_PUT_LIMIT)
    throw new Error('Invalid checkpoint PUT size limit');
  const remote=env.controlDB,dir=mkdtempSync(join(tmpdir(),'reverse-split-'));
  let file=join(dir,'research.sqlite'),workingCopy=null,db,receipt,receiptValue,publicationTask=null,latestSnapshot=null,deferDerived=false,saving=Promise.resolve(),durable=null,refreshPointer=false,fullBase=null;
  // Large checkpoint blobs have a different latency budget from D1 pointer updates.
  const uploadTimeoutMs=Math.max(250,Math.min(35000,Math.floor((operationsOptions.maxStateAgeMs??75000)/2)));
  // A busy collector can take longer than five seconds to process a D1
  // reply. Only the persistent background writer has an independent feed.
  // Keep startup and foreground saves short, and stay inside the 30s
  // lease margin for both a conditional update and its later readback.
  const pointerSignal=()=>AbortSignal.timeout(Math.min(workingCopy?20000:5000,uploadTimeoutMs));
  const readPointer=()=>remote.prepare("SELECT value FROM rs_state WHERE key='collector_checkpoint'",{signal:pointerSignal()}).first();
  async function restore(path){
    if(receipt)await restoreCheckpointToFile(env.EVIDENCE,receipt,path);
  }
  async function initialize(db){
    for(const name of readdirSync(new URL('./migrations/',import.meta.url)).filter(n=>n.endsWith('.sql')).sort())db.exec(readFileSync(new URL('./migrations/'+name,import.meta.url),'utf8'));
    const bootstrap=readFileSync(new URL('./bootstrap.json',import.meta.url)),bootstrapHash=await sha(bootstrap);
    if(!db.prepare("SELECT value FROM rs_state WHERE key='prior_history_bootstrap'").get()||db.prepare("SELECT value FROM rs_state WHERE key='prior_history_bootstrap'").get().value!==bootstrapHash){
      const data=JSON.parse(bootstrap);if(data.schema!=='reverse_split_prior_history.v1')throw new Error('Unexpected historical action seed');
      db.exec('BEGIN');try{for(const r of data.records){if(!r.verified||!r.cik||!r.effective_date||!r.known_at||!r.source_url?.startsWith('https://'))throw new Error('Unbound historical action');db.prepare('INSERT OR IGNORE INTO rs_history(id,cik,effective_date,known_at,verified,payload) VALUES(?,?,?,?,1,?)').run(r.cik+':'+r.effective_date,r.cik,r.effective_date,r.known_at,JSON.stringify(r));}db.prepare("INSERT INTO rs_state(key,value,updated_at) VALUES('prior_history_bootstrap',?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at").run(bootstrapHash,new Date().toISOString());db.exec('COMMIT');}catch(e){db.exec('ROLLBACK');throw e;}
    }
  }
  try{
    receiptValue=(await readPointer())?.value??null;receipt=JSON.parse(receiptValue||'null');
    if(workingDirectory){
      workingCopy=await openWorkingCopy(workingDirectory,receipt,{restore,initialize,getFeed:async()=>{
        const object=await env.EVIDENCE.get(OPERATIONS_KEY,{signal:AbortSignal.timeout(8000),urgent:true});
        return readOperationsObject(object);
      }});
      ({db,path:file}=workingCopy);
    }else{
      await restore(file);
      // This ephemeral database restores the committed archive on every start.
      db=new DatabaseSync(file);
      db.exec('PRAGMA journal_mode=DELETE; PRAGMA synchronous=OFF');
      await initialize(db);
    }
    env.DB=localAdapter(db);
  }catch(e){db?.close();cleanup(dir);throw e;}
  const operations=operationsChannel(env,{db,...operationsOptions});
  const feedClock=workingCopy?db.prepare('INSERT INTO rs_state VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at WHERE excluded.updated_at>rs_state.updated_at'):null;
  const feedClockInterval=Math.min(5000,Math.floor((operationsOptions.maxStateAgeMs??75000)/3));
  let lastFeedState=0;
  const compressCheckpoint=createCheckpointCompressor();
  async function commitPointer(next,at){
    env.assertCollectorLease?.();
    const value=JSON.stringify(next),lease=env.collectorLeaseOwner?" AND EXISTS(SELECT 1 FROM rs_state WHERE key='collector_lease' AND substr(value,instr(value,':')+1)=? AND CAST(value AS INTEGER)>?)":'',args=env.collectorLeaseOwner?[env.collectorLeaseOwner,Date.now()+30000]:[];
    const options={signal:pointerSignal()};
    try{
      const ok=receiptValue===null
        ?await remote.prepare("INSERT INTO rs_state(key,value,updated_at) SELECT 'collector_checkpoint',?,? WHERE NOT EXISTS(SELECT 1 FROM rs_state WHERE key='collector_checkpoint')"+lease+" ON CONFLICT(key) DO NOTHING RETURNING key",options).bind(value,at,...args).first()
        :await remote.prepare("UPDATE rs_state SET value=?,updated_at=? WHERE key='collector_checkpoint' AND value=?"+lease+" RETURNING key",options).bind(value,at,receiptValue,...args).first();
      if(!ok)throw new Error('Collector lease lost or checkpoint superseded before checkpoint commit; original evidence preserved');
      receipt=next;receiptValue=value;
    }catch(error){
      // The server may have committed despite a timeout. Reload the current
      // pointer before the next compare-and-swap; never promote an assumed ACK.
      refreshPointer=true;
      throw error;
    }
  }
  const canPrune=()=>env.EVIDENCE.deleteCheckpoint||env.EVIDENCE.delete;
  async function pruneIfUnreferenced(key,signal){
    const allowed=async()=>{
      signal.throwIfAborted();
      const pins=await verifiedBackupRoots(env.EVIDENCE,signal);
      if(pins.has(generationRoot(key)))return false;
      const lease=env.collectorLeaseOwner;
      const select="SELECT value FROM rs_state WHERE key='collector_checkpoint'";
      const row=lease
        ?await remote.prepare(select+" AND EXISTS(SELECT 1 FROM rs_state WHERE key='collector_lease' AND substr(value,instr(value,':')+1)=? AND CAST(value AS INTEGER)>?)",{signal}).bind(lease,Date.now()+30000).first()
        :await remote.prepare(select,{signal}).first();
      const current=JSON.parse(row?.value??'null');
      if(!current||!current.key)throw new Error('Missing recovery pointer during cleanup');
      const candidate=generationRoot(key);
      const retained=receiptKeys(current);
      for(const entry of [current,current.previous]){
        if(entry&&!entry.key&&![0,1].includes(entry.slot))throw new Error('Invalid recovery pointer during cleanup');
        if(entry?.format)checkpointBase(entry);
      }
      signal.throwIfAborted();
      env.assertCollectorLease?.();
      for(const member of retained){
        if(member.startsWith('collector-state/checkpoints/')&&generationRoot(member)===candidate)return false;
      }
      return true;
    };
    // The REST adapter rechecks after pacing and on each retry. Single-shot
    // storage implementations have no internal retry or queue.
    if(env.EVIDENCE.deleteCheckpoint)return env.EVIDENCE.deleteCheckpoint(key,{signal,allowed});
    if(await allowed())await env.EVIDENCE.delete(key,{signal});
  }
  const pruneQueue=createPruneQueue({directory:workingCopy&&workingDirectory,owner:workingCopy?.id,
    delays:pruneRetryDelays,remove:async(key,signal)=>{
      env.assertCollectorLease?.();
      await pruneIfUnreferenced(key,signal);
    }});
  const pruneCheckpoint=key=>pruneQueue.enqueue(key);
  async function storeCheckpoint(bytes,at,{image=null,generation=randomUUID(),captureMs=null,onCommitted=null}={}){
    env.assertCollectorLease?.();
    if(refreshPointer){
      receiptValue=(await readPointer())?.value??null;
      receipt=JSON.parse(receiptValue||'null');
      if(receipt)checkpointObjectKey(receipt);
      refreshPointer=false;
    }
    const archive=env.checkpointReceipts;
    // Repair an interrupted marker before allowing another rotation.
    if(archive){
      try{await archive.reconcile(receipt);}
      catch(error){
        console.error(JSON.stringify({event:'checkpoint_receipt_reconcile_failed',error_type:error.name}));
        throw error;
      }
    }
    const hashStarted=Date.now(), rawDigest=image?null:createHash('sha256').update(bytes).digest('hex');
    if(retainDurableBytes&&prepareOperations){
      try{prepareOperations({receipt:{at,generation,sha256:rawDigest},...(image?{image}:{bytes})});}
      catch(error){console.error(JSON.stringify({event:'operations_preparation_deferred',error:error.message}));}
    }
    const parent=receipt,base=parent?.format?parent.base:parent;
    if(writeDeltas&&image&&base?.block_digests_sha256&&fullBase?.receipt.key!==base.key){
      try{
        const digests=await readCheckpointDigests(env.EVIDENCE,base);
        fullBase={receipt:previousReceipt(base),digests};
      }catch(error){
        console.error(JSON.stringify({event:'checkpoint_base_recovery_failed',error:error.message}));
      }
    }
    const compatibleBase=fullBase&&(parent?.key===fullBase.receipt.key||parent?.base?.key===fullBase.receipt.key);
    const preparationStarted=Date.now();
    const encoded=image?await compressCheckpoint(image,writeDeltas&&compatibleBase?fullBase.digests:null):null;
    const compressionCompleted=Date.now(),digest=encoded?.sha256??rawDigest,length=image?.length??bytes.length;
    const payload=encoded?.payload,delta=payload?.indices?payload:null;
    const key=`collector-state/checkpoints/${payload?.stored_sha256||digest}-${generation}.sqlite`+(encoded?'.gz':'');
    const next={slot:parent?.slot===0?1:0,sha256:digest,bytes:length,at,key,generation};
    if(workingCopy)next.working_copy_id=workingCopy.id;
    if(encoded)Object.assign(next,{compression:encoded.compression,stored_bytes:payload.stored_bytes,stored_sha256:payload.stored_sha256});
    if(delta)Object.assign(next,{format:COMPACT_BLOCK_DELTA_FORMAT,changed_blocks:delta.indices,base:fullBase.receipt});
    if(parent)next.previous=previousReceipt(parent);
    env.assertCollectorLease?.();
    const body=payload?.stored||bytes;
    if(encoded&&body.length>maxCheckpointPutBytes)next.part_bytes=Math.min(CHECKPOINT_PART_BYTES,maxCheckpointPutBytes);
    const indexBytes=!delta&&writeDeltas&&encoded?Buffer.from(encoded.digests.join(''),'hex'):null;
    if(indexBytes)next.block_digests_sha256=createHash('sha256').update(indexBytes).digest('hex');
    const uploadKeys=checkpointObjectKeys(next),uploaded=[];
    // A small delta should not occupy the save path for a full archive's
    // timeout. Allow ten seconds of overhead plus transfer at 8 MB/s.
    const transferTimeoutMs=delta?Math.min(uploadTimeoutMs,10000+Math.ceil(body.length/8000000)*1000):uploadTimeoutMs;
    const storageFormat=next.format||'full';
    let uploadCompleted,uploadTimeoutAt=null,confirmReceipt,receiptPending=false,phase='upload';
    const uploadStarted=Date.now();
    try{
      const upload=async(objectKey,part,contentType)=>{
        env.assertCollectorLease?.();
        try{
          await env.EVIDENCE.put(objectKey,part,{httpMetadata:{contentType},urgent:true,signal:AbortSignal.timeout(transferTimeoutMs)});
        }catch(error){
          if(!['TimeoutError','AbortError'].includes(error.name)||!env.EVIDENCE.stat)throw error;
          uploadTimeoutAt??=Date.now();
          if(!await confirmTimedOutUpload(env,objectKey,part,Boolean(delta)))throw error;
        }
        uploaded.push(objectKey);
      };
      for(const [index,objectKey] of uploadKeys.entries()){
        const part=next.part_bytes?body.subarray(index*next.part_bytes,(index+1)*next.part_bytes):body;
        await upload(objectKey,part,next.part_bytes?'application/octet-stream':encoded?'application/gzip':'application/vnd.sqlite3');
      }
      if(indexBytes)await upload(checkpointDigestKey(next),indexBytes,'application/octet-stream');
      uploadCompleted=Date.now();
      if(archive){
        phase='receipt';
        confirmReceipt=await archive.stage(next);
      }
      phase='pointer';
      await commitPointer(next,at);
    }catch(error){
      if((next.part_bytes||indexBytes)&&!uploadCompleted&&canPrune())for(const uploadedKey of uploaded)pruneCheckpoint(uploadedKey);
      operations.record({event:'checkpoint_failed',at:new Date().toISOString(),state_at:at,generation,phase,error_type:error.name,upload_started_at:new Date(uploadStarted).toISOString(),upload_timeout_at:uploadTimeoutAt===null?null:new Date(uploadTimeoutAt).toISOString(),
        transfer_timeout_ms:transferTimeoutMs,capture_ms:captureMs,compression_ms:compressionCompleted-preparationStarted,
        hash_and_key_ms:preparationStarted-hashStarted+uploadStarted-compressionCompleted,
        stored_bytes:body.length,storage_format:storageFormat});
      throw error;
    }
    if(confirmReceipt){
      try{await confirmReceipt();}
      catch(error){
        // The CAS is already durable. Do not retry it or prune anything.
        // The next save must confirm this generation from its parent.
        receiptPending=true;
        console.error(JSON.stringify({event:'checkpoint_receipt_marker_deferred',error_type:error.name}));
      }
    }
    if(!delta&&writeDeltas)fullBase=encoded?.digests?{receipt:previousReceipt(next),digests:encoded.digests}:null;
    onCommitted?.(next);
    operations.record({event:'checkpoint_committed',at:new Date().toISOString(),state_at:at,generation,...(archive?{receipt_archive:receiptPending?'pending':'verified'}:{}),upload_started_at:new Date(uploadStarted).toISOString(),upload_completed_at:new Date(uploadCompleted).toISOString(),upload_confirmation:uploadTimeoutAt===null?'put_response':'storage_metadata',upload_timeout_at:uploadTimeoutAt===null?null:new Date(uploadTimeoutAt).toISOString(),transfer_timeout_ms:transferTimeoutMs,capture_ms:captureMs,compression_ms:compressionCompleted-preparationStarted,hash_and_key_ms:preparationStarted-hashStarted+uploadStarted-compressionCompleted,stored_bytes:body.length,storage_format:storageFormat,checkpoint_block_bytes:encoded?COMPACT_BLOCK_BYTES:null,compressed_blocks:encoded?.compressed_blocks??0,reused_compression_blocks:encoded?.reused_compression_blocks??0});
    // Keep both restorable generations and any full image either depends on.
    const retained=receiptKeys(next);
    if(!receiptPending&&canPrune())for(const obsolete of receiptKeys(parent)){
      if(GENERATION_KEY.test(obsolete.replace(/(?:\.part-\d{4}|\.blocks)$/,''))&&!retained.has(obsolete))pruneCheckpoint(obsolete);
    }
    return next;
  }
  async function publishSnapshot(snapshot,options){
    const result=snapshot.receipt?await publishCheckpointSnapshot(env,db,snapshot,{...options,operations,publishOperations:publishOperationsFromFull&&!workingCopy}):await publishReadSnapshot(env,db,snapshot,{...options,operations});
    const at=result.at||snapshot.at;
    if(!env.snapshotActivated){await remote.prepare("INSERT INTO rs_state VALUES('collector_publication','r2',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at").bind(at).run();env.snapshotActivated=true;}
    env.publicationHealth={status:result.complete?'published':'current_published_history_pending',snapshot_at:at,history_complete:result.complete,...(result.deferred?{deferred:result.deferred}:{})};
  }
  function discardSnapshot(snapshot){
    if(snapshot?.path)rmSync(snapshot.path,{force:true});
  }
  function queueSnapshot(snapshot){
    discardSnapshot(latestSnapshot);
    latestSnapshot=snapshot;
    if(publicationTask)return;
    publicationTask=(async()=>{
      while(latestSnapshot){
        const current=latestSnapshot;
        latestSnapshot=null;
        try{await publishSnapshot(current,{shouldYield:()=>deferDerived||Boolean(latestSnapshot)});}
        finally{discardSnapshot(current);}
      }
    })().catch(e=>{
      env.publicationHealth={status:'retry_pending',error:e.message};
      console.error(JSON.stringify({event:'snapshot_publication_retry',error:e.message}));
    }).finally(()=>{publicationTask=null;});
  }
  async function saveInternal({publicationMode='d1',backgroundViews=false,checkpointOnly=false}={}){
      if(checkpointOnly&&publicationMode!=='r2')throw new Error('Checkpoint-only handoff requires private R2 publication');
      if(workingCopy&&(publicationMode!=='r2'||env.CHECKPOINT_COMPRESSION!=='gzip'||!backgroundViews))throw new Error('Persistent RS checkpoints require compressed background R2 backups');
      for(const p of env.pending.splice(0))await env.DB.prepare("UPDATE rs_jobs SET state='pending',token=NULL WHERE id=? AND token=? AND state='queued'").bind(p.id,p.token).run();
      const at=new Date().toISOString(),jobs=db.prepare('SELECT state,count(*) AS count,min(created_at) AS oldest FROM rs_jobs GROUP BY state').all();
      db.prepare("INSERT INTO rs_state(key,value,updated_at) VALUES('collector_job_counts',?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at").run(JSON.stringify(jobs),at);
      if(publicationMode==='r2'){
        // No writes can interleave with this capture of the rollback-journal
        // database. The workers and compressor all read the same private file.
        const started=Date.now(),snapshot=checkpointOnly||backgroundViews?null:captureReadSnapshot(db);
        const generation=randomUUID(),compressed=env.CHECKPOINT_COMPRESSION==='gzip';
        const path=compressed?join(dir,'capture-'+generation+'.sqlite'):null;
        let image,bytes,stateAt=at;
        try{
          if(path){
            if(workingCopy)stateAt=await captureWorkingCopy(file,path);
            else copyFileSync(file,path,constants.COPYFILE_FICLONE);
            image={path,length:statSync(path).size};
          }else bytes=readFileSync(file);
          const captured=Date.now();
          const next=await storeCheckpoint(bytes,stateAt,{image,generation,captureMs:captured-started,onCommitted:retainDurableBytes&&!workingCopy?committed=>{
            const old=durable?.image;
            durable={generation,at:committed.at,sha256:committed.sha256,image,bytes};
            if(old)rmSync(old.path,{force:true});
          }:null});
          env.checkpointHealth={state_at:stateAt,bytes:next.bytes,stored_bytes:next.stored_bytes||next.bytes,capture_ms:captured-started,store_ms:Date.now()-captured,total_ms:Date.now()-started};
          if(backgroundViews&&!checkpointOnly){
            if(image){
              const linked=join(dir,'dashboard-'+generation+'.sqlite');
              linkSync(image.path,linked);
              queueSnapshot({path:linked,receipt:next});
            }else queueSnapshot({stored:bytes,receipt:next});
          }else if(snapshot){
            snapshot.stateAt=next.at;
            await publishSnapshot(snapshot);
          }
          return next;
        }finally{
          if(path&&(!image||durable?.image!==image))rmSync(path,{force:true});
        }
      }
      const publications=[];
      const backgroundDue=Date.now()-Number(db.prepare("SELECT value FROM rs_state WHERE key='source_publication_at'").get()?.value||0)>=300000;
      async function changed(kind,id,payload,statement){if(kind==='source'&&!backgroundDue)return;const hash=await sha(payload),key='published:'+kind+':'+id,old=db.prepare('SELECT value FROM rs_state WHERE key=?').get(key)?.value;if(old!==hash)publications.push({key,hash,statement});}
      for(const r of db.prepare('SELECT * FROM rs_sources').all())await changed('source',r.id,JSON.stringify(r),remote.prepare('INSERT INTO rs_sources(id,kind,url,last_attempt,last_success,watermark,status,error,failures,next_attempt,coverage_gap,items) VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET last_attempt=excluded.last_attempt,last_success=excluded.last_success,watermark=excluded.watermark,status=excluded.status,error=excluded.error,failures=excluded.failures,next_attempt=excluded.next_attempt,coverage_gap=excluded.coverage_gap,items=excluded.items').bind(...['id','kind','url','last_attempt','last_success','watermark','status','error','failures','next_attempt','coverage_gap','items'].map(k=>r[k])));
      for(const r of db.prepare('SELECT * FROM rs_events').all())await changed('event',r.id,r.payload,remote.prepare('INSERT INTO rs_events(id,cik,ticker,company,effective_date,published_at,first_seen_at,analyzed_at,result,score,ordinal_min,revision,payload) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET ticker=excluded.ticker,company=excluded.company,effective_date=excluded.effective_date,published_at=excluded.published_at,analyzed_at=excluded.analyzed_at,result=excluded.result,score=excluded.score,ordinal_min=excluded.ordinal_min,revision=excluded.revision,payload=json_set(excluded.payload,\'$.first_seen_at\',rs_events.first_seen_at) WHERE rs_events.payload<>excluded.payload').bind(...['id','cik','ticker','company','effective_date','published_at','first_seen_at','analyzed_at','result','score','ordinal_min','revision','payload'].map(k=>r[k])));
      for(const r of db.prepare('SELECT * FROM rs_decisions').all())await changed('decision',r.id,r.payload,remote.prepare('INSERT OR IGNORE INTO rs_decisions(id,event_id,recorded_at,policy,payload) VALUES(?,?,?,?,?)').bind(r.id,r.event_id,r.recorded_at,r.policy,r.payload));
      for(const r of db.prepare('SELECT * FROM rs_alerts').all())await changed('alert',r.id,r.payload,remote.prepare('INSERT OR IGNORE INTO rs_alerts(id,event_id,created_at,kind,payload) VALUES(?,?,?,?,?)').bind(r.id,r.event_id,r.created_at,r.kind,r.payload));
      for(const r of db.prepare('SELECT * FROM rs_shadow_policies').all())await changed('shadow-policy',r.id,r.payload,remote.prepare('INSERT OR IGNORE INTO rs_shadow_policies VALUES(?,?,?)').bind(r.id,r.registered_at,r.payload));
      for(const r of db.prepare('SELECT * FROM rs_shadow_tracks').all())await changed('shadow-track',r.id,r.payload,remote.prepare('INSERT INTO rs_shadow_tracks(id,event_id,policy_id,cik,ticker,enrolled_at,signal_at,due_at,state,reason,updated_at,payload) VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET ticker=excluded.ticker,signal_at=excluded.signal_at,due_at=excluded.due_at,state=excluded.state,reason=excluded.reason,updated_at=excluded.updated_at,payload=excluded.payload').bind(...['id','event_id','policy_id','cik','ticker','enrolled_at','signal_at','due_at','state','reason','updated_at','payload'].map(k=>r[k])));
      for(const r of db.prepare('SELECT * FROM rs_shadow_records').all())await changed('shadow-record',r.id,r.payload,remote.prepare('INSERT OR IGNORE INTO rs_shadow_records VALUES(?,?,?,?,?,?)').bind(r.id,r.track_id,r.event_id,r.kind,r.recorded_at,r.payload));
      for(const r of db.prepare('SELECT * FROM rs_shadow_quotes').all())await changed('shadow-quote',r.id,r.payload,remote.prepare('INSERT OR IGNORE INTO rs_shadow_quotes VALUES(?,?,?,?,?)').bind(r.id,r.ticker,r.quote_at,r.observed_at,r.payload));
      for(const r of db.prepare('SELECT * FROM rs_shadow_evidence').all())await changed('shadow-evidence',r.id,r.payload,remote.prepare('INSERT OR IGNORE INTO rs_shadow_evidence VALUES(?,?,?,?,?)').bind(r.id,r.event_id,r.kind,r.observed_at,r.payload));
      for(const r of db.prepare('SELECT * FROM rs_shadow_daily').all())await changed('shadow-day',r.id,r.payload,remote.prepare('INSERT INTO rs_shadow_daily VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload').bind(r.id,r.policy_id,r.day,r.payload));
      for(const r of db.prepare('SELECT * FROM rs_execution_policies').all())await changed('execution-policy',r.id,r.payload,remote.prepare('INSERT OR IGNORE INTO rs_execution_policies VALUES(?,?,?)').bind(r.id,r.registered_at,r.payload));
      for(const r of db.prepare('SELECT * FROM rs_execution_tracks').all())await changed('execution-track',r.id,r.payload,remote.prepare('INSERT INTO rs_execution_tracks VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET ticker=excluded.ticker,state=excluded.state,updated_at=excluded.updated_at,payload=excluded.payload').bind(r.id,r.event_id,r.policy_id,r.ticker,r.state,r.updated_at,r.payload));
      for(const r of db.prepare('SELECT * FROM rs_execution_daily').all())await changed('execution-day',r.id,r.payload,remote.prepare('INSERT INTO rs_execution_daily VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload').bind(r.id,r.policy_id,r.day,r.payload));
      const cursors=[];
      for(const [table,fields] of [['rs_execution_records',['id','track_id','recorded_at','kind','payload']],['rs_borrow_observations',['id','ticker','day','kind','as_of','observed_at','payload']]]){
        const key='publication_cursor:'+table,last=Number(db.prepare('SELECT value FROM rs_state WHERE key=?').get(key)?.value||0),rows=db.prepare(`SELECT rowid AS sequence,* FROM ${table} WHERE rowid>? ORDER BY rowid`).all(last);
        for(const r of rows)publications.push({statement:remote.prepare(`INSERT OR IGNORE INTO ${table} VALUES(${fields.map(()=>'?').join(',')})`).bind(...fields.map(k=>r[k]))});
        if(rows.length)cursors.push({key,value:String(rows.at(-1).sequence)});
      }
      const keys=['last_tick','last_completed_tick','service_mode','last_reconciliation','reconciliation_error','collector_job_counts','last_collector_run','shadow_started_at','shadow_summary','execution_summary','validation_plan','validation_summary','shadow_borrow_health','flex_borrow_health'];
      const routineKeys=['last_tick','last_completed_tick','collector_job_counts'];
      const stateRows=db.prepare('SELECT * FROM rs_state').all().filter(r=>keys.includes(r.key)&&(backgroundDue||!routineKeys.includes(r.key))),states=[];
      for(const r of stateRows){const key='published:state:'+r.key,hash=await sha(JSON.stringify([r.value,r.updated_at]));if(db.prepare('SELECT value FROM rs_state WHERE key=?').get(key)?.value!==hash)states.push({r,key,hash});}
      const next=await storeCheckpoint(readFileSync(file),at);
      // The committed checkpoint is authoritative before any dashboard publication.
      // A failed publication retries from that checkpoint and cannot erase a simulated fill.
      for(let i=0;i<publications.length;i+=60){const group=publications.slice(i,i+60);await remote.batch(group.map(p=>p.statement));for(const p of group)if(p.key)db.prepare('INSERT INTO rs_state(key,value,updated_at) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at').run(p.key,p.hash,at);}
      for(const {key,value} of cursors)db.prepare('INSERT INTO rs_state VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at').run(key,value,at);
      if(backgroundDue)db.prepare("INSERT INTO rs_state VALUES('source_publication_at',?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at").run(String(Date.now()),at);
      if(states.length){await remote.batch(states.map(({r})=>remote.prepare('INSERT INTO rs_state(key,value,updated_at) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at').bind(r.key,r.value,r.updated_at)));for(const {key,hash} of states)db.prepare('INSERT INTO rs_state(key,value,updated_at) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at').run(key,hash,at);}
      return next;
  }
  return {
    save(options){const task=saving.catch(()=>{}).then(()=>saveInternal(options));saving=task;return task;},
    changedSince(at){return Boolean(db.prepare('SELECT id FROM rs_events WHERE analyzed_at>? LIMIT 1').get(at));},
    operations,
    workingFile:workingCopy?.path||null,
    markFeedState(at){
      if(!feedClock)return;
      const ms=Date.parse(at);
      if(!Number.isFinite(ms)||ms-lastFeedState<feedClockInterval)return;
      env.assertCollectorLease?.();
      if(feedClock.run(FEED_STATE_KEY,at,at).changes!==1)return;
      lastFeedState=ms;
      return at;
    },
    durable(){return durable&&{generation:durable.generation,at:durable.at,sha256:durable.sha256};},
    durableImage(generation){return durable?.generation===generation?durable.image:null;},
    takeDurableBytes(generation){if(durable?.generation!==generation||!durable.bytes)return null;const bytes=durable.bytes;durable.bytes=null;return bytes;},
    async flush({handoff=false}={}){if(handoff)deferDerived=true;if(publicationTask)await publicationTask;},
    close(){compressCheckpoint.close();pruneQueue.close();db.close();cleanup(dir);},
  };
}
