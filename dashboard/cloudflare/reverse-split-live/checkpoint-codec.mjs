import {Worker} from 'node:worker_threads';
import {createGunzip,gzip,gunzip} from 'node:zlib';
import {promisify} from 'node:util';
import {createHash} from 'node:crypto';
import {open} from 'node:fs/promises';
import {Readable} from 'node:stream';
import {pipeline} from 'node:stream/promises';
const zip=promisify(gzip),unzip=promisify(gunzip),MAX=2*1024*1024*1024,hash=bytes=>createHash('sha256').update(bytes).digest('hex');
export const MAX_CHECKPOINT_FILE_BYTES=4*1024*1024*1024;
export const MAX_STORED_CHECKPOINT_BYTES=MAX+16*1024*1024;
export async function compressCheckpoint(bytes){
 if(bytes.length>MAX)throw new Error('Checkpoint exceeds bounded restore size');const stored=await zip(bytes,{level:1});return {stored,compression:'gzip',stored_bytes:stored.length,stored_sha256:hash(stored)};
}

const BLOCK_BYTES=1024*1024, MAX_CACHED_BYTES=256*1024*1024;
export const BLOCK_DELTA_FORMAT='sqlite_block_delta.v1';
export const COMPACT_BLOCK_DELTA_FORMAT='sqlite_block_delta.v2';
export const COMPACT_BLOCK_BYTES=64*1024;
const deltaBlockBytes=new Map([[BLOCK_DELTA_FORMAT,BLOCK_BYTES],[COMPACT_BLOCK_DELTA_FORMAT,COMPACT_BLOCK_BYTES]]);
export const supportsCheckpointDelta=format=>deltaBlockBytes.has(format);

// A busy collector can delay every zlib callback. Keep the block cache and
// all per-block work on a single private worker. Only the final upload buffer
// changes ownership. A failed worker is replaced on the next scheduled save.
export function createCheckpointCompressor(){
  let worker,active,closed=false;
  function finish(err,value){
    const job=active;
    if(!job)return;
    active=null;
    worker?.unref();
    if(err)job.reject(err);
    else job.resolve(value);
  }
  function start(){
    const instance=new Worker(new URL('./checkpoint-compressor-worker.mjs',import.meta.url),{env:{},execArgv:[]});
    worker=instance;
    const failed=error=>{
      if(worker!==instance)return;
      worker=null;
      finish(error);
    };
    instance.on('message',({result,error})=>{
      if(worker!==instance||!active)return;
      if(error)return finish(new Error(error));
      const bytes=result.payload.stored;
      result.payload.stored=Buffer.from(bytes.buffer,bytes.byteOffset,bytes.byteLength);
      finish(null,result);
    });
    instance.on('error',failed);
    instance.on('exit',()=>failed(new Error('Checkpoint worker exited')));
  }
  async function compress(image,baseDigests=null){
    if(closed)throw new Error('Checkpoint worker closed');
    if(active)throw new Error('Concurrent checkpoint encoding');
    if(!worker)start();
    return new Promise((resolve,reject)=>{
      active={resolve,reject};
      worker.ref();
      try{worker.postMessage({image,baseDigests});}
      catch(error){finish(error);}
    });
  }
  compress.close=()=>{
    closed=true;
    finish(new Error('Checkpoint worker closed'));
    const prior=worker;
    worker=null;
    return prior?.terminate();
  };
  return compress;
}

export function createLocalCompressor(){
  let previous=[];

  return async function compress(image){
    if(!Number.isSafeInteger(image.length)||image.length<=0||image.length>MAX_CHECKPOINT_FILE_BYTES)
      throw new Error('Checkpoint exceeds bounded restore size');
    const handle=await open(image.path,'r');
    const rawHash=createHash('sha256'),blockBytes=COMPACT_BLOCK_BYTES;
    const count=Math.ceil(image.length/blockBytes),blocks=new Array(count);
    const input=Buffer.allocUnsafe(Math.min(2*BLOCK_BYTES,image.length));
    let storedBytes=0, reused=0;
    try{
      // Read the private file in order for the exact recovery hash, then
      // encode two streams of changed blocks without tying up the pool.
      for(let position=0;position<image.length;position+=input.length){
        const batch=input.subarray(0,Math.min(input.length,image.length-position));
        let offset=0;
        while(offset<batch.length){
          const {bytesRead}=await handle.read(batch,offset,batch.length-offset,position+offset);
          if(!bytesRead)throw new Error('Incomplete collector checkpoint capture');
          offset+=bytesRead;
        }
        rawHash.update(batch);
        let nextBlock=0;
        async function encode(){
          while(nextBlock<batch.length){
            const at=nextBlock;
            nextBlock+=blockBytes;
            const index=(position+at)/blockBytes;
            const bytes=batch.subarray(at,at+blockBytes),digest=hash(bytes),prior=previous[index];
            const block=prior?.digest===digest?prior:{digest,stored:Buffer.from(await zip(bytes,{level:1}))};
            blocks[index]=block;
            storedBytes+=block.stored.length;
            if(storedBytes>MAX_STORED_CHECKPOINT_BYTES)throw new Error('Compressed checkpoint exceeds bounded storage size');
            if(block===prior)reused++;
          }
        }
        const encoded=await Promise.allSettled([encode(),encode()]);
        const failure=encoded.find(result=>result.status==='rejected');
        if(failure)throw failure.reason;
      }
    }finally{await handle.close();}
    // Preserve a useful cache even when the compressed image grows past the
    // memory bound. Other blocks still encode and restore normally.
    let cacheBytes=0;
    previous=blocks.map(block=>{
      if(cacheBytes+block.stored.length>MAX_CACHED_BYTES)return null;
      cacheBytes+=block.stored.length;
      return block;
    });
    return {compression:'gzip',stored_bytes:storedBytes,sha256:rawHash.digest('hex'),blocks,
      compressed_blocks:count-reused,reused_compression_blocks:reused};
  };
}

function assembleBlocks(blocks,storedBytes){
  const stored=Buffer.concat(blocks.map(block=>block.stored),storedBytes);
  return {stored,stored_bytes:storedBytes,stored_sha256:hash(stored)};
}

export function assembleCheckpoint(encoded){
  return assembleBlocks(encoded.blocks,encoded.stored_bytes);
}

export function encodeCheckpointDelta(encoded,baseDigests){
  if(!encoded.blocks||!baseDigests)return null;
  const indices=[],changed=[];
  let storedBytes=0;
  for(const [index,block] of encoded.blocks.entries()){
    if(block.digest===baseDigests[index])continue;
    indices.push(index);changed.push(block);storedBytes+=block.stored.length;
  }
  if(!indices.length||storedBytes>=encoded.stored_bytes*.6)return null;
  return {...assembleBlocks(changed,storedBytes),indices};
}

function boundedReceipt(receipt,maximum=MAX){
  if(!Number.isSafeInteger(receipt.bytes)||receipt.bytes<=0||receipt.bytes>maximum)throw new Error('Invalid bounded checkpoint receipt');
}
function checkStored(stored,receipt){
  if(stored.length!==receipt.stored_bytes||hash(stored)!==receipt.stored_sha256)throw new Error('Compressed checkpoint checksum mismatch; original evidence preserved');
}
function checkRestored(bytes,receipt){
  if(bytes.length!==receipt.bytes||hash(bytes)!==receipt.sha256)throw new Error('Collector checkpoint checksum mismatch; original evidence preserved');
  return bytes;
}
export async function restoreCheckpoint(stored,receipt){
 boundedReceipt(receipt);
 if(receipt.format||receipt.compression&&receipt.compression!=='gzip')throw new Error('Unsupported full checkpoint encoding');
 if(receipt.compression)checkStored(stored,receipt);
 const bytes=receipt.compression?await unzip(stored,{maxOutputLength:receipt.bytes}):stored;
 return checkRestored(bytes,receipt);
}

function deltaLayout(receipt){
  const blockBytes=deltaBlockBytes.get(receipt.format);
  const indices=receipt.changed_blocks,count=Math.ceil(receipt.bytes/blockBytes);
  if(!blockBytes||receipt.compression!=='gzip'||!Array.isArray(indices)||!indices.length||indices.length>count||
     indices.some((index,offset)=>!Number.isInteger(index)||index<0||index>=count||offset>0&&index<=indices[offset-1]))throw new Error('Invalid checkpoint delta block indices');
  const lengthOf=index=>Math.min(blockBytes,receipt.bytes-index*blockBytes);
  const changeBytes=indices.reduce((total,index)=>total+lengthOf(index),0);
  return {indices,blockBytes,lengthOf,changeBytes};
}

export async function restoreCheckpointDelta(stored,receipt,base){
  boundedReceipt(receipt);
  const {indices,blockBytes,lengthOf,changeBytes}=deltaLayout(receipt);
  checkStored(stored,receipt);
  const changed=await unzip(stored,{maxOutputLength:changeBytes});
  if(changed.length!==changeBytes)throw new Error('Checkpoint delta length mismatch');
  const bytes=receipt.bytes<=base.length?base.subarray(0,receipt.bytes):Buffer.alloc(receipt.bytes);
  if(receipt.bytes>base.length)bytes.set(base);
  let offset=0;
  for(const index of indices){
    const stop=offset+lengthOf(index);
    bytes.set(changed.subarray(offset,stop),index*blockBytes);
    offset=stop;
  }
  return checkRestored(bytes,receipt);
}

async function* verifiedCheckpointStream(chunks,receipt){
  const compressed=receipt.compression==='gzip';
  const bound=compressed?receipt.stored_bytes:receipt.bytes;
  const expected=compressed?receipt.stored_sha256:receipt.sha256;
  if(!Number.isSafeInteger(bound)||bound<1||bound>(compressed?MAX_STORED_CHECKPOINT_BYTES:MAX_CHECKPOINT_FILE_BYTES))
    throw new Error('Invalid bounded checkpoint storage size');
  const digest=createHash('sha256');
  let length=0;
  for await(const chunk of chunks){
    length+=chunk.length;
    if(length>bound)throw new Error('Checkpoint stored length mismatch; original evidence preserved');
    digest.update(chunk);
    yield chunk;
  }
  if(length!==bound||digest.digest('hex')!==expected)
    throw new Error('Checkpoint checksum mismatch; original evidence preserved');
}

async function decodeToFile(chunks,receipt,consume){
  if(receipt.compression&&receipt.compression!=='gzip')throw new Error('Unsupported checkpoint encoding');
  const source=Readable.from(verifiedCheckpointStream(chunks,receipt),{objectMode:false});
  try{
    if(receipt.compression==='gzip')await pipeline(source,createGunzip(),consume);
    else await pipeline(source,consume);
  }catch(error){
    if(/^Z_/.test(error.code||''))throw new Error('Compressed checkpoint checksum mismatch or invalid gzip; original evidence preserved',{cause:error});
    throw error;
  }
}

async function writeAt(handle,bytes,position){
  let offset=0;
  while(offset<bytes.length){
    const {bytesWritten}=await handle.write(bytes,offset,bytes.length-offset,position+offset);
    if(bytesWritten<1)throw new Error('Incomplete checkpoint restore write');
    offset+=bytesWritten;
  }
}

export async function restoreFullCheckpointFile(chunks,receipt,handle){
  boundedReceipt(receipt,MAX_CHECKPOINT_FILE_BYTES);
  if(receipt.format)throw new Error('Unsupported full checkpoint encoding');
  const digest=createHash('sha256');
  let length=0;
  await decodeToFile(chunks,receipt,async decoded=>{
    for await(const chunk of decoded){
      if(length+chunk.length>receipt.bytes)throw new Error('Collector checkpoint length mismatch');
      digest.update(chunk);
      await writeAt(handle,chunk,length);
      length+=chunk.length;
    }
  });
  if(length!==receipt.bytes||digest.digest('hex')!==receipt.sha256)
    throw new Error('Collector checkpoint checksum mismatch; original evidence preserved');
}

// Apply only the changed blocks to a base already verified in this private file.
export async function restoreDeltaCheckpointFile(chunks,receipt,handle){
  boundedReceipt(receipt,MAX_CHECKPOINT_FILE_BYTES);
  const {indices,blockBytes,lengthOf}=deltaLayout(receipt);
  let block=0,withinBlock=0;
  await decodeToFile(chunks,receipt,async decoded=>{
    for await(const chunk of decoded){
      let offset=0;
      while(offset<chunk.length){
        if(block>=indices.length)throw new Error('Checkpoint delta length mismatch');
        const index=indices[block],length=lengthOf(index);
        const toWrite=Math.min(chunk.length-offset,length-withinBlock);
        await writeAt(handle,chunk.subarray(offset,offset+toWrite),index*blockBytes+withinBlock);
        offset+=toWrite;
        withinBlock+=toWrite;
        if(withinBlock===length){block++;withinBlock=0;}
      }
    }
  });
  if(block!==indices.length)throw new Error('Checkpoint delta length mismatch');
  await handle.truncate(receipt.bytes);
  const digest=createHash('sha256'),scratch=Buffer.allocUnsafe(BLOCK_BYTES);
  let offset=0;
  while(offset<receipt.bytes){
    const {bytesRead}=await handle.read(scratch,0,Math.min(scratch.length,receipt.bytes-offset),offset);
    if(!bytesRead)throw new Error('Incomplete checkpoint delta restore');
    digest.update(scratch.subarray(0,bytesRead));
    offset+=bytesRead;
  }
  if(digest.digest('hex')!==receipt.sha256)
    throw new Error('Collector checkpoint checksum mismatch; original evidence preserved');
}
