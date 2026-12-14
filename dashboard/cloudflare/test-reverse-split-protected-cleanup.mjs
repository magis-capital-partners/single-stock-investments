import test from 'node:test';
import assert from 'node:assert/strict';
import {remoteEnvironment} from './reverse-split-live/collector.mjs';
import {verifiedBackupRoots,BACKUP_PREFIX} from './reverse-split-live/checkpoint-proofs.mjs';

const generation=i=>'collector-state/checkpoints/'+('a'.repeat(64))+'-00000000-0000-4000-8000-'+String(i).padStart(12,'0')+'.sqlite.gz';
const proof=n=>({proof_key:BACKUP_PREFIX+n+'.json',receipt:{key:generation(n)},uploads:[{key:generation(n)+'.part-0000'}]});
const row=p=>({key:p.proof_key,size:Buffer.byteLength(JSON.stringify(p))});

test('retry re-reads all proof pages and blocks a newly pinned generation',async()=>{
 const one=proof(1),two=proof(2);
 two.receipt={...two.receipt,base:{key:generation(3)},format:'sqlite_block_delta.v2'};
 two.extra={origin:generation(4)+'.blocks'};
 let tries=0,checks=0;
 const store=remoteEnvironment({token:'fixture',account:'fixture',bucket:'fixture',database:'fixture',
   evidenceInterval:0,retryPause:async()=>{},fetcher:async(url,options)=>{
     const {pathname,searchParams}=new URL(url);
     if(options.method==='DELETE'){tries++;return new Response(null,{status:503});}
     if(searchParams.has('prefix')){
       assert.equal(searchParams.get('prefix'),BACKUP_PREFIX);
       const second=searchParams.has('cursor');
       if(second)assert.equal(searchParams.get('cursor'),'next+page');
       return Response.json({success:true,result:[row(second?two:one)],
         result_info:tries&&!second?{is_truncated:true,cursor:'next+page'}:{is_truncated:false}});
     }
     const p=pathname.endsWith(one.proof_key)?one:two;
     return new Response(JSON.stringify(p),{headers:{'content-length':String(row(p).size)}});
   }}).EVIDENCE;
 const signal=AbortSignal.timeout(5000);
 await store.deleteCheckpoint(generation(3),{signal,allowed:async()=>{
   checks++;
   const pins=await verifiedBackupRoots(store,signal);
   if(checks===2)assert.ok(pins.has(generation(4)));
   return !pins.has(generation(3));
 }});
 assert.equal(checks,2);
 assert.equal(tries,1);
});

test('missing, truncated, corrupt, repeated or unreadable proof listings cannot authorize removal',async()=>{
 for(const mode of ['empty','missing rows','truncated','cursor loop','broken','missing file','bad receipt','mismatch']){
   let deletes=0;
   const store=remoteEnvironment({token:'fixture',account:'fixture',bucket:'fixture',database:'fixture',evidenceInterval:0,
     fetcher:async(url,options)=>{
       if(options.method==='DELETE'){deletes++;return new Response(null,{status:204});}
       const p=proof(1);
       if(mode==='bad receipt')p.receipt={...p.receipt,format:'sqlite_block_delta.v2'};
       if(new URL(url).searchParams.has('prefix')){
         if(mode==='empty')return Response.json({success:true,result:[]});
         if(mode==='missing rows')return Response.json({success:true});
         if(mode==='truncated')return Response.json({success:true,result:[row(p)],result_info:{is_truncated:true}});
         if(mode==='cursor loop')return Response.json({success:true,result:[],result_info:{cursor:'duplicate'}});
         return Response.json({success:true,result:[row(p)]});
       }
       if(mode==='missing file')return new Response(null,{status:404});
       const raw=mode==='broken'?'!'.repeat(row(p).size):JSON.stringify(p);
       return new Response(raw,{headers:{'content-length':String(row(p).size+(mode==='mismatch'?1:0))}});
     }}).EVIDENCE;
   const signal=AbortSignal.timeout(3000);
   await assert.rejects(store.deleteCheckpoint(generation(4),{signal,allowed:async()=>{
     await verifiedBackupRoots(store,signal);
     return true;
   }}));
   assert.equal(deletes,0,mode);
 }
});

test('proof bodies without a length header must still match the byte count from the list',async()=>{
 const p=proof(7),raw=JSON.stringify(p);
 for(const body of [raw,raw.slice(1),raw+' ']){
   const store=remoteEnvironment({token:'fixture',account:'fixture',bucket:'fixture',database:'fixture',evidenceInterval:0,
     fetcher:async url=>new URL(url).searchParams.has('prefix')
       ?Response.json({success:true,result:[row(p)]}):new Response(body)}).EVIDENCE;
   const read=verifiedBackupRoots(store,AbortSignal.timeout(3000));
   if(body===raw)assert.ok((await read).has(generation(7)));
   else await assert.rejects(read,/incomplete|size/i);
 }
});
