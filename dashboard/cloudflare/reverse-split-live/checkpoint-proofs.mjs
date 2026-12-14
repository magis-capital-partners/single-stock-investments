// Proof checks run in the existing asynchronous prune task, never inside a save.
// A proof pins an entire generation even if it names just one part or the index.
export const BACKUP_PREFIX='collector-state/verified-backups/';
const PREFIX='collector-state/checkpoints/';
const MEMBER=/^(collector-state\/checkpoints\/[a-f0-9]{64}-[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}\.sqlite(?:\.gz)?)(?:\.part-\d{4}|\.blocks)?$/;
export function generationRoot(key){
  const root=typeof key==='string'&&MEMBER.exec(key)?.[1];
  if(!root)throw new Error('Invalid backup checkpoint reference');
  return root;
}

function validateReceipt(receipt){
  if(generationRoot(receipt?.key)!==receipt.key)throw new Error('Invalid backup receipt');
  if(receipt.format&&!receipt.base)throw new Error('Missing backup delta base');
  for(const name of ['previous','base'])if(Object.hasOwn(receipt,name))validateReceipt(receipt[name]);
}

function collectPins(value,pins){
  if(typeof value==='string'&&value.startsWith(PREFIX))pins.add(generationRoot(value));
  if(value&&typeof value==='object')for(const child of Object.values(value))collectPins(child,pins);
}

async function readProof(object,size){
  if(!object||(object.size!=null&&object.size!==size)){
    await object?.body?.cancel?.();
    throw new Error('Missing or changed backup proof');
  }
  // A chunked GET may lack Content-Length. Never buffer more than LIST
  // promised, even if the object changed between the two requests.
  if(!object.body?.getReader){
    const bytes=await object.arrayBuffer();
    if(bytes.byteLength!==size)throw new Error('Incomplete backup proof');
    return bytes;
  }
  const reader=object.body.getReader(),bytes=new Uint8Array(size);
  let used=0;
  try{
    for(;;){
      const {done,value}=await reader.read();
      if(done)break;
      if(used+value.byteLength>size)throw new Error('Backup proof size changed');
      bytes.set(value,used);
      used+=value.byteLength;
    }
    if(used!==size)throw new Error('Incomplete backup proof');
    return bytes;
  }finally{await reader.cancel();}
}

export async function verifiedBackupRoots(storage,signal){
  const pins=new Set(),seen=new Set();
  for await(const {key,size} of storage.listBackupProofs({signal})){
    signal.throwIfAborted();
    if(!key.startsWith(BACKUP_PREFIX)||!key.endsWith('.json')||seen.has(key)||
       !Number.isSafeInteger(size)||size<=0||size>2*1024*1024)throw new Error('Invalid backup proof listing');
    seen.add(key);
    const object=await storage.get(key,{signal,urgent:true});
    const bytes=await readProof(object,size);
    const proof=JSON.parse(new TextDecoder('utf-8',{fatal:true}).decode(bytes));
    if(proof?.proof_key!==key||!Array.isArray(proof.uploads)||!proof.uploads.length)
      throw new Error('Invalid backup proof');
    validateReceipt(proof.receipt);
    for(const item of proof.uploads)pins.add(generationRoot(item?.key));
    collectPins(proof,pins);
  }
  return pins;
}
