import test from 'node:test';
import assert from 'node:assert/strict';
import {mkdtempSync,writeFileSync,readFileSync,readdirSync,rmSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {createHash} from 'node:crypto';
import {DatabaseSync} from 'node:sqlite';
import {localAdapter} from './reverse-split-live/checkpoint.mjs';
import {limitedFetch} from './reverse-split-live/worker.mjs';
import {openRecoveryBundle,installRecoveryBundle,reconcileUnavailableFiling,drainRecoveryBodies} from './reverse-split-live/recovery-bundle.mjs';
const hash=b=>createHash('sha256').update(b).digest('hex');
const archive='https://www.prnewswire.com/news-releases/news-releases-list/?page=1&pagesize=100',article='https://www.prnewswire.com/news-releases/ordinary-302900002.html',at='2026-11-20T16:00:00Z';
function setup(t,{missingBody=false,anchor,inventoryURL=archive}={}){
 const dir=mkdtempSync(join(tmpdir(),'rs-repair-test-'));t.after(()=>rmSync(dir,{recursive:true,force:true}));const documents=[];
 const add=(url,name,body)=>{writeFileSync(join(dir,name),body);const d={url,path:name,bytes:Buffer.byteLength(body),sha256:hash(body),content_type:'text/html',retrieved_at:at};documents.push(d);return d;};
 const row=(time,id)=>`<a class="newsreleaseconsolidatelink" href="/news-releases/ordinary-${id}.html"><h3>Ordinary release</h3><small>November 20, 2026, ${time} ET</small></a>`;
 const page=add(inventoryURL,'page.html',row('09:30','302900001')+row('09:15','302900002')+row('09:00','302900003'));
 if(!missingBody)add(article,'body.html',`<meta property="og:url" content="${article}"><script>{"datePublished":"2026-11-20T14:15:00Z"}</script><section class="release-body">Ordinary report</section>`);
 const manifest={schema:'reverse_split_recovery_bundle.v1',documents,publisher:{source:'prnewswire',anchor,pages:[{page:1,url:page.url}],gaps:[{id:'gap',source_id:'prnewswire',start_at:'2026-11-20T14:10:00Z',end_at:'2026-11-20T14:20:00Z'}]}};
 const bytes=JSON.stringify(manifest),file=join(dir,'manifest.json');writeFileSync(file,bytes);const bundle=openRecoveryBundle(file,{expectedSha256:hash(bytes)});
 const db=new DatabaseSync(':memory:');t.after(()=>db.close());for(const n of readdirSync(new URL('./reverse-split-live/migrations/',import.meta.url)).filter(n=>n.endsWith('.sql')).sort())db.exec(readFileSync(new URL('./reverse-split-live/migrations/'+n,import.meta.url),'utf8'));
 db.prepare('INSERT INTO rs_source_gaps(id,source_id,start_at,end_at,created_at) VALUES(?,?,?,?,?)').run('gap','prnewswire','2026-11-20T14:10:00Z','2026-11-20T14:20:00Z',at);
 const objects=new Map(),env={DB:localAdapter(db),assertCollectorLease(){},EVIDENCE:{put:async(k,b)=>objects.set(k,b)}};return {dir,file,bundle,db,env,objects};
}
test('recovery bundle preserves late discovery clocks and cannot close a gap by inventory alone',async t=>{
 const {bundle,db,env,objects}=setup(t);await installRecoveryBundle(env,bundle,{now:at});
 const state=JSON.parse(db.prepare("SELECT value FROM rs_state WHERE key='publisher_recovery:gap'").get().value),job=db.prepare('SELECT * FROM rs_jobs').get(),payload=JSON.parse(job.payload);
 assert.equal(state.inventory_complete,true);assert.equal(state.coverage_complete,false);assert.equal(db.prepare('SELECT resolved_at FROM rs_source_gaps').get().resolved_at,null);
 assert.equal(job.state,'pending');assert.equal(job.priority,9);assert.equal(payload.first_seen_at,at);assert.equal(payload.published_at,'2026-11-20T14:15:00.000Z');assert.equal(payload.url,article);assert.ok(objects.size>=2);
 assert.equal((await installRecoveryBundle(env,bundle,{now:at})).already_installed,true);
});
test('a repair capture never freezes mutable publisher pages or current SEC metadata',async t=>{
 const {bundle}=setup(t);assert.equal(await bundle.fetchDocument(archive),null);assert.ok(await bundle.fetchDocument(article));
});
test('a dated PR Newswire capture must preserve the exact day, hour, and page URL',async t=>{
 const anchor={date:'2026-11-20',hour:'15'};
 const inventoryURL='https://www.prnewswire.com/news-releases/news-releases-list/?hour=15&month=11&day=20&year=2026&page=1&pagesize=100';
 const valid=setup(t,{anchor,inventoryURL});
 assert.equal((await installRecoveryBundle(valid.env,valid.bundle,{now:at})).gaps,1);
 const state=JSON.parse(valid.db.prepare("SELECT value FROM rs_state WHERE key='publisher_recovery:gap'").get().value);
 assert.equal(state.pages[0].url,inventoryURL);
 assert.equal(state.coverage_complete,false);

 const mismatch=setup(t,{anchor,inventoryURL:inventoryURL.replace('hour=15','hour=16')});
 await assert.rejects(installRecoveryBundle(mismatch.env,mismatch.bundle,{now:at}),/pagination/);
 assert.equal(mismatch.objects.size,0);

 const wrongDay=setup(t,{anchor:{...anchor,date:'2026-11-21'},inventoryURL:inventoryURL.replace('day=20','day=21')});
 await assert.rejects(installRecoveryBundle(wrongDay.env,wrongDay.bundle,{now:at}),/outside the dated archive day/);
 assert.equal(wrongDay.objects.size,0);
});
test('an original SEC capture fills a missing accession through the writer and filing consumer',async t=>{
 const {db,env,dir}=setup(t);
 const accession='0001493152-26-055644',cik='2015691',form='6-K',published_at='2026-11-18T13:15:20.000Z';
 const url=`https://www.sec.gov/Archives/edgar/data/${cik}/${accession.replaceAll('-','')}/${accession}.txt`;
 const original=Buffer.from(`<SEC-DOCUMENT>
<SEC-HEADER>
<ACCEPTANCE-DATETIME>20261118081520
ACCESSION NUMBER: ${accession}
CONFORMED SUBMISSION TYPE: ${form}
 CENTRAL INDEX KEY: ${cik}
</SEC-HEADER>
<DOCUMENT><TYPE>6-K<TEXT>Ordinary update to the issuer's address.</TEXT></DOCUMENT>`);
 writeFileSync(join(dir,'submission.txt'),original);
 const manifest={schema:'reverse_split_recovery_bundle.v1',
  documents:[{url,path:'submission.txt',bytes:original.length,sha256:hash(original),content_type:'text/plain',retrieved_at:at}],
  sec_filings:[{accession,cik,form,published_at}]};
 const bytes=JSON.stringify(manifest),file=join(dir,'sec.json');writeFileSync(file,bytes);
 const bundle=openRecoveryBundle(file,{expectedSha256:hash(bytes)});
 const mismatched={...bundle,manifest:{...manifest,sec_filings:[{accession,cik,form,published_at:'2026-11-18T13:15:23Z'}]}};
 await assert.rejects(installRecoveryBundle(env,mismatched,{now:at}),/acceptance clock/);
 assert.equal(db.prepare('SELECT count(*) n FROM rs_filings').get().n,0);
 assert.equal((await installRecoveryBundle(env,bundle,{now:at})).sec_filings,1);
 const queued=JSON.parse(db.prepare('SELECT payload FROM rs_jobs WHERE id=?').get('filing:'+accession).payload);
 assert.equal(queued.recovery_bundle_sha256,bundle.sha256);
 assert.equal(queued.published_at,published_at);
 assert.ok(Date.parse(queued.first_seen_at)>Date.parse(published_at));
 env.recoveryBundle=bundle;env.recoveryDocument=bundle.fetchDocument;
 assert.equal((await drainRecoveryBodies(env)).jobs,1);
 assert.equal(db.prepare('SELECT state FROM rs_filings WHERE accession=?').get(accession).state,'complete');
 assert.equal(db.prepare('SELECT sha256 FROM rs_documents WHERE url=?').get(url).sha256,hash(original));
 assert.equal(db.prepare('SELECT count(*) n FROM rs_events').get().n,0);
 assert.equal((await installRecoveryBundle(env,bundle,{now:at})).already_installed,true);
});
test('ordinary source checks always fetch current bytes; captured bytes require a matching repair job context',async t=>{
 const previous=globalThis.fetch;t.after(()=>globalThis.fetch=previous);let calls=0;globalThis.fetch=async()=>{calls++;return new Response('live bytes');};const env={recoveryBundle:{sha256:'a'.repeat(64)},recoveryDocument:async()=>({bytes:Buffer.from('capture')})};
 assert.equal(new TextDecoder().decode((await limitedFetch(env,article)).bytes),'live bytes');assert.equal(new TextDecoder().decode((await limitedFetch({...env,recoveryCapture:'a'.repeat(64)},article)).bytes),'capture');assert.equal(new TextDecoder().decode((await limitedFetch({...env,recoveryCapture:'b'.repeat(64)},article)).bytes),'live bytes');assert.equal(calls,2);
});
test('missing article bytes leave coverage untouched; document hashes and manifest pin fail closed',async t=>{
 const {bundle,db,env}=setup(t,{missingBody:true});await assert.rejects(installRecoveryBundle(env,bundle,{now:at}),/article.*missing/i);assert.equal(db.prepare('SELECT count(*) n FROM rs_jobs').get().n,0);
 const good=setup(t);writeFileSync(join(good.dir,'body.html'),'tampered');await assert.rejects(installRecoveryBundle(good.env,good.bundle,{now:at}),/hash|identity/);assert.throws(()=>openRecoveryBundle(good.file,{expectedSha256:'0'.repeat(64)}),/manifest/);
});
test('a retired SEC reference requires official same-day inventory and an already archived completed canonical job',async t=>{
 const {db,env,objects}=setup(t),original={cik:'896493',accession:'0001214659-24-016464',published_at:'2024-09-18T04:00:00.000Z',url:'https://www.sec.gov/Archives/edgar/data/896493/000121465924016464/0001214659-24-016464.txt'},canonical={...original,accession:'0001214659-24-016539',url:'https://www.sec.gov/Archives/edgar/data/896493/000121465924016539/0001214659-24-016539.txt'};
 for(const [p,state,error] of [[original,'failed','Source returned HTTP 404'],[canonical,'pending',null]])db.prepare('INSERT INTO rs_jobs(id,kind,payload,state,error,created_at,updated_at) VALUES(?,?,?,?,?,?,?)').run('history-filing:'+p.accession,'history_filing',JSON.stringify(p),state,error,at,at);
 const metadata={cik:'0000896493',filings:{recent:{accessionNumber:['new','0001214659-24-016539','old'],filingDate:['2026-11-19','2024-09-17','2021-07-16'],form:['8-K','8-K/A','8-K'],primaryDocument:['new.htm','o9172438ka2.htm','old.htm']}}},bytes=Buffer.from(JSON.stringify(metadata)),bundle={manifest:{reconcile_unavailable_filing:true},read:()=>({url:'https://data.sec.gov/submissions/CIK0000896493.json',bytes,sha256:hash(bytes),retrieved_at:at,content_type:'application/json'})};
 await assert.rejects(reconcileUnavailableFiling(env,bundle,{now:at}),/completed canonical/);db.prepare("UPDATE rs_jobs SET state='complete' WHERE id=?").run('history-filing:'+canonical.accession);await assert.rejects(reconcileUnavailableFiling(env,bundle,{now:at}),/no archived primary/);
 db.prepare('INSERT INTO rs_documents VALUES(?,?,?,?,?,?)').run('c'.repeat(64),canonical.url,'documents/'+'c'.repeat(64),at,100,'text/plain');assert.equal((await reconcileUnavailableFiling(env,bundle,{now:at})).reconciled,1);
 const row=db.prepare('SELECT * FROM rs_jobs WHERE id=?').get('history-filing:'+original.accession);assert.equal(row.state,'superseded');assert.equal(row.payload,JSON.stringify(original));assert.match(row.error,/Unavailable reference retained/);
 const proof=[...objects.entries()].filter(([key])=>key.startsWith('review/repairs/')).map(([,b])=>JSON.parse(new TextDecoder().decode(b)))[0];assert.equal(proof.original_job.error,'Source returned HTTP 404');assert.ok(proof.limitations.some(v=>v.includes('not recovered')));assert.equal((await reconcileUnavailableFiling(env,bundle,{now:at})).reconciled,0);
});

test('bounded in-process repair archives and analyzes a captured body through the real job consumer',async t=>{
 const {bundle,db,env}=setup(t);await installRecoveryBundle(env,bundle,{now:at});env.recoveryBundle=bundle;env.recoveryDocument=bundle.fetchDocument;
 db.prepare("INSERT INTO rs_jobs(id,kind,payload,state,created_at,updated_at) VALUES('unrelated','news','{}','pending',?,?)").run(at,at);
 assert.equal((await drainRecoveryBodies(env)).jobs,1);assert.equal(db.prepare("SELECT state FROM rs_jobs WHERE id LIKE 'publisher-article:%'").get().state,'complete');assert.equal(db.prepare("SELECT state FROM rs_jobs WHERE id='unrelated'").get().state,'pending');assert.equal(db.prepare('SELECT count(*) n FROM rs_documents WHERE url=?').get(article).n,1);assert.equal(db.prepare('SELECT resolved_at FROM rs_source_gaps').get().resolved_at,null);
});
test('reviewed publisher replay verifies the exact issuer from SEC submissions when the archive read is unavailable',async t=>{
 const {db,env}=setup(t),pin='b'.repeat(64),received=new Date().toISOString();
 const identityURL='https://data.sec.gov/submissions/CIK0001211805.json';
 const release=Buffer.from('<section class="release-body">My Size, Inc. (NASDAQ: MYSZ) announced a 1-for-2.65 reverse stock split of its common stock, effective after trading closes on December 10, 2026. Beginning on December 11, 2026, the common stock will trade on a split adjusted basis.</section>');
 const savedFetch=globalThis.fetch;
 t.after(()=>{globalThis.fetch=savedFetch;});
 let identityTicker='OTHER',identityReads=0;
 globalThis.fetch=async url=>{
  if(String(url)===identityURL){
   identityReads++;
   return Response.json({cik:'0001211805',tickers:[identityTicker],name:'My Size, Inc.'});
  }
  throw new Error('Unexpected request: '+url);
 };
 db.prepare("INSERT INTO rs_state VALUES('ticker_map_at',?,?)").run(received,received);
 db.prepare("INSERT INTO rs_state VALUES('ticker_map_key',?,?)").run('documents/'+'c'.repeat(64),received);
 env.EVIDENCE.get=async()=>{throw new Error('The operation was aborted due to timeout');};
 env.recoveryBundle={sha256:pin};
 env.recoveryDocument=async url=>url===article?{url,bytes:release,content_type:'text/html'}:null;
 const payload={url:article,title:'My Size announces reverse stock split',published_at:'2026-11-20T14:15:00Z',first_seen_at:received,
  discovery_path:'publisher_archive_catchup',recovery_bundle_sha256:pin,reviewed_replay:{ticker:'MYSZ',cik:'1211805',ratio:2.65,action_day:'2026-12-11'}};
 db.prepare("INSERT INTO rs_jobs(id,kind,payload,state,priority,created_at,updated_at) VALUES('reviewed','news',?,'pending',9,?,?)").run(JSON.stringify(payload),received,received);
 await drainRecoveryBodies(env);
 assert.match(db.prepare("SELECT error FROM rs_jobs WHERE id='reviewed'").get().error,/terms or issuer/);
 assert.equal(db.prepare("SELECT count(*) AS n FROM rs_events").get().n,0);

 identityTicker='MYSZ';
 db.prepare("UPDATE rs_jobs SET available_at=0 WHERE id='reviewed'").run();
 await drainRecoveryBodies(env);
 assert.equal(db.prepare("SELECT state FROM rs_jobs WHERE id='reviewed'").get().state,'complete');
 assert.equal(db.prepare("SELECT cik FROM rs_events WHERE ticker='MYSZ'").get().cik,'1211805');
 assert.ok(identityReads>=2);
 assert.ok(db.prepare('SELECT object_key FROM rs_documents WHERE url=?').get(identityURL)?.object_key);
});
test('repair yields to fresh disclosures and never claims a job after losing the collector lease',async t=>{
 const {bundle,db,env}=setup(t);await installRecoveryBundle(env,bundle,{now:at});env.recoveryBundle=bundle;env.recoveryDocument=bundle.fetchDocument;
 db.prepare("INSERT INTO rs_jobs(id,kind,payload,state,priority,created_at,updated_at) VALUES('urgent','filing','{}','pending',15,?,?)").run(new Date().toISOString(),new Date().toISOString());
 assert.equal((await drainRecoveryBodies(env)).jobs,0);assert.equal(db.prepare("SELECT state FROM rs_jobs WHERE id LIKE 'publisher-article:%'").get().state,'pending');
 db.prepare("UPDATE rs_jobs SET state='running',lease_until=? WHERE id='urgent'").run(Date.now()+60000);assert.equal((await drainRecoveryBodies(env)).jobs,0);
 db.prepare("UPDATE rs_jobs SET state='complete' WHERE id='urgent'").run();env.assertCollectorLease=()=>{throw new Error('Collector lease lost');};await assert.rejects(drainRecoveryBodies(env),/lease lost/);assert.equal(db.prepare("SELECT state FROM rs_jobs WHERE id LIKE 'publisher-article:%'").get().state,'pending');
});
test('old filings and history work cannot starve the bounded public-body repair',async t=>{
 const {bundle,db,env}=setup(t);await installRecoveryBundle(env,bundle,{now:at});env.recoveryBundle=bundle;env.recoveryDocument=bundle.fetchDocument;
 for(const [id,kind] of [['old-filing','filing'],['history','history_filing']])db.prepare("INSERT INTO rs_jobs(id,kind,payload,state,priority,created_at,updated_at) VALUES(?,?,?,'pending',15,?,?)").run(id,kind,JSON.stringify({first_seen_at:'2025-01-01T00:00:00Z'}),'2025-01-01T00:00:00Z',at);
 assert.equal((await drainRecoveryBodies(env,{maxJobs:1})).jobs,1);assert.equal(db.prepare("SELECT count(*) n FROM rs_jobs WHERE id IN ('old-filing','history') AND state='pending'").get().n,2);
});

test('a filed issuer match cannot prevent a later pinned publisher-body recovery',async t=>{
  const {bundle,db,env}=setup(t);
  const h=hash(article),id='publisher-article:v2:'+h;
  db.prepare("INSERT INTO rs_events(id,first_seen_at,payload) VALUES(?,?,?)")
    .run('news:'+h,at,JSON.stringify({issuer_release_check:{original_publisher_url:article}}));
  db.prepare("INSERT INTO rs_jobs(id,kind,state,payload,priority,created_at,updated_at) VALUES(?,'news','complete',?,14,?,?)")
    .run(id,JSON.stringify({url:article}),at,at);
  await installRecoveryBundle(env,bundle,{now:at});
  const row=db.prepare('SELECT state,payload FROM rs_jobs WHERE id=?').get(id);
  assert.equal(row.state,'pending');
  assert.equal(JSON.parse(row.payload).recovery_bundle_sha256,bundle.sha256);
  assert.equal(db.prepare('SELECT resolved_at FROM rs_source_gaps').get().resolved_at,null);
});

test('an incomplete set can fill only matching queued bodies without attesting the inventory or closing its gap',async t=>{
 const {bundle,db,env}=setup(t);
 const item={url:article,published_at:'2026-11-20T14:15:00.000Z',job_id:'publisher-article:v2:'+hash(article)};
 const original=JSON.stringify({inventory_complete:true,coverage_complete:false,items:[item,{url:'missing'}]});
 db.prepare('INSERT INTO rs_state VALUES(?,?,?)').run('publisher_recovery:gap',original,at);
 const payload={...item,discovery_path:'publisher_archive_catchup',recovery_gap_id:'gap',first_seen_at:at};
 db.prepare("INSERT INTO rs_jobs(id,kind,payload,state,priority,created_at,updated_at) VALUES(?,'news',?,'pending',4,?,?)").run(item.job_id,JSON.stringify(payload),at,at);
 const manifest={schema:bundle.manifest.schema,documents:bundle.manifest.documents.filter(d=>d.url===article),publisher_bodies:{gap_id:'gap'}};
 const partial={...bundle,manifest};
 await assert.rejects(installRecoveryBundle(env,{...partial,read:url=>{
   const doc=bundle.read(url);return {...doc,bytes:Buffer.from(doc.bytes.toString().replace('14:15','15:15'))};
 }},{now:at}),/publication/);
 assert.equal(JSON.parse(db.prepare('SELECT payload FROM rs_jobs').get().payload).recovery_bundle_sha256,undefined);
 await installRecoveryBundle(env,partial,{now:at});
 assert.equal(JSON.parse(db.prepare('SELECT payload FROM rs_jobs').get().payload).recovery_bundle_sha256,bundle.sha256);
 assert.equal(db.prepare("SELECT value FROM rs_state WHERE key='publisher_recovery:gap'").get().value,original);
 assert.equal(db.prepare('SELECT resolved_at FROM rs_source_gaps').get().resolved_at,null);
});
