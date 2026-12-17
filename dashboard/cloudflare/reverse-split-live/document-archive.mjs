// The key identifies the original bytes. Only probe known duplicates so a new
// announcement still goes directly to its evidence write.
export async function putDocument(evidence,key,bytes,options,{known=false}={}){
  if(known){
    try{
      if(evidence.hasDocument&&await evidence.hasDocument(key,bytes.length))return;
      if(evidence.head&&(await evidence.head(key))?.size===bytes.length)return;
    }catch{
      // A failed probe must not prevent the original archival write.
    }
  }
  await evidence.put(key,bytes,options);
}

export async function archiveIndexedDocument(env,{hash,url,bytes,capturedAt,contentType,customMetadata}){
  const key='documents/'+hash;
  const saved=await env.DB.prepare('SELECT object_key,bytes FROM rs_documents WHERE sha256=?').bind(hash).first();
  await putDocument(env.EVIDENCE,key,bytes,{httpMetadata:{contentType},customMetadata},{
    known:saved?.object_key===key&&saved.bytes===bytes.length,
  });
  if(!saved)await env.DB.prepare('INSERT OR IGNORE INTO rs_documents(sha256,url,object_key,captured_at,bytes,content_type) VALUES(?,?,?,?,?,?)').bind(hash,url,key,capturedAt,bytes.length,contentType).run();
  return key;
}

// Only reuse a reviewed byte sequence at the same filing URL. The SEC can
// rotate the trailing script URL between requests to an immutable exhibit.
export async function reviewedDocument(env,url,digests,sha){
  for(const hash of digests){
    const row=await env.DB.prepare('SELECT url,object_key,bytes,captured_at FROM rs_documents WHERE sha256=?').bind(hash).first();
    if(!row||row.url!==url)continue;
    const key='documents/'+hash;
    if(row.object_key!==key||!(Date.parse(row.captured_at)<=Date.now())||
       !Number.isSafeInteger(row.bytes)||row.bytes<1||row.bytes>8*1024*1024)
      throw new Error('Reviewed filing receipt invalid');
    const object=await env.EVIDENCE.get(key);
    if(!object)continue;
    const bytes=new Uint8Array(await object.arrayBuffer());
    if(bytes.length!==row.bytes||await sha(bytes)!==hash)throw new Error('Reviewed filing archive checksum mismatch');
    return {hash,key,url,captured_at:row.captured_at,text:new TextDecoder().decode(bytes)};
  }
  return null;
}
