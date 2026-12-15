import {parentPort} from 'node:worker_threads';
import {assembleCheckpoint,createLocalCompressor,encodeCheckpointDelta} from './checkpoint-codec.mjs';

const encode=createLocalCompressor();
parentPort.on('message',async({image,baseDigests})=>{
  try{
    const encoded=await encode(image);
    const payload=encodeCheckpointDelta(encoded,baseDigests)||assembleCheckpoint(encoded);
    // Small pooled allocations must never transfer the entire slab.
    if(payload.stored.byteLength!==payload.stored.buffer.byteLength)
      payload.stored=Uint8Array.from(payload.stored);
    const {blocks,...fields}=encoded;
    const result={...fields,payload,digests:payload.indices?null:blocks.map(block=>block.digest)};
    parentPort.postMessage({result},[payload.stored.buffer]);
  }catch(error){
    parentPort.postMessage({error:error.message});
  }
});
