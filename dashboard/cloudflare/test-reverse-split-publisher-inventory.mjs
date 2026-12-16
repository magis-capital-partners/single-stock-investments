import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync,readdirSync} from 'node:fs';
import {DatabaseSync} from 'node:sqlite';
import {localAdapter} from './reverse-split-live/checkpoint.mjs';
import {publisherInventory,publisherClock} from './reverse-split-live/publisher-inventory.mjs';
import {archivedInventory,recoverPublisherGaps,publisherArchiveURL,schedulePublisherRecovery,PUBLISHER_RECOVERY_JOB} from './reverse-split-live/publisher-recovery.mjs';
import {enqueue,dispatch} from './reverse-split-live/worker.mjs';
import {createHash} from 'node:crypto';
const fixture=name=>readFileSync(new URL('./reverse-split-live/fixtures/'+name,import.meta.url),'utf8');
const hash=async b=>createHash('sha256').update(b).digest('hex');

test('live disclosures precede publisher recovery and bulk history cannot starve it',async t=>{
 const db=new DatabaseSync(':memory:');t.after(()=>db.close());for(const n of readdirSync(new URL('./reverse-split-live/migrations/',import.meta.url)).filter(n=>n.endsWith('.sql')).sort())db.exec(readFileSync(new URL('./reverse-split-live/migrations/'+n,import.meta.url),'utf8'));const queued=[],env={DB:localAdapter(db),MAX_DISPATCH:1,JOBS:{send:async body=>queued.push(body)}},put=(...args)=>enqueue(env,...args),at='2026-11-09T19:00:00Z';
 assert.equal(await schedulePublisherRecovery(env,put,Date.parse(at)),false);await put('history',{cik:'123'},3,'bulk');await put('filing',{},15,'live');db.prepare('INSERT INTO rs_source_gaps(id,source_id,start_at,end_at,created_at) VALUES(?,?,?,?,?)').run('gap','prnewswire',at,at,at);
 for(let i=0;i<5;i++)assert.equal(await schedulePublisherRecovery(env,put,Date.parse(at)+i*60_000),true);
 assert.equal(db.prepare("SELECT count(*) n FROM rs_jobs WHERE kind='publisher_recovery'").get().n,1);
 await dispatch(env);await dispatch(env,{publisherOnly:true});
 assert.deepEqual(queued.map(r=>r.id),['live',PUBLISHER_RECOVERY_JOB]);
 assert.equal(db.prepare("SELECT state FROM rs_jobs WHERE id='bulk'").get().state,'pending');
});
test('real unfiltered publisher inventories include every release with Eastern clocks',()=>{
 const pr=publisherInventory(fixture('prnewswire-inventory.html'),'prnewswire',publisherArchiveURL('prnewswire',8,'2026-11-06'));
 assert.equal(pr.length,100);assert.equal(pr[0].published_at,'2026-11-08T12:30:00.000Z');
 const gnw=publisherInventory(fixture('globe-inventory.html'),'globenewswire',publisherArchiveURL('globenewswire',1,'2026-11-06'));
 assert.equal(gnw.length,50);assert.equal(gnw[0].published_at,'2026-11-06T23:08:00.000Z');assert.ok(gnw.every(r=>r.url.startsWith('https://rss.globenewswire.com/news-release/')));
 assert.throws(()=>publisherInventory('<html><h1>Newsroom</h1></html>','globenewswire',publisherArchiveURL('globenewswire',1,'2026-11-06')),/no validated inventory/);
 assert.throws(()=>publisherClock('12:00 ET'),/missing/);
});
test('an archive access denial backs off across gaps without blocking other publishers', async t => {
 const db = new DatabaseSync(':memory:');
 t.after(() => db.close());
 for (const name of readdirSync(new URL('./reverse-split-live/migrations/', import.meta.url)).filter(n => n.endsWith('.sql')).sort()) {
  db.exec(readFileSync(new URL('./reverse-split-live/migrations/' + name, import.meta.url), 'utf8'));
 }
 const now = '2026-12-15T14:00:00Z';
 const insert = db.prepare('INSERT INTO rs_source_gaps(id,source_id,start_at,end_at,created_at) VALUES(?,?,?,?,?)');
 insert.run('prn-new', 'prnewswire', '2026-12-15T13:00:00Z', '2026-12-15T13:01:00Z', now);
 insert.run('prn-old', 'prnewswire', '2026-12-15T12:00:00Z', '2026-12-15T12:01:00Z', now);
 insert.run('globe', 'globenewswire', '2026-12-15T11:00:00Z', '2026-12-15T11:01:00Z', now);
 db.prepare('INSERT INTO rs_state VALUES(?,?,?)')
  .run('publisher_recovery:prn-old', JSON.stringify({version:'public_inventory.v2',page:2,attempts:0,pages:[],items:[]}), now);
 const requested = [];
 const env = {DB:localAdapter(db)};
 const options = {
  hash,
  enqueue: async () => assert.fail('A failed archive cannot enqueue articles'),
  fetchDocument: async url => {
   const host = new URL(url).hostname;
   requested.push(host);
   if (host === 'www.prnewswire.com') {
    throw Object.assign(new Error('Source returned HTTP 429'), {status:429,retryAfter:'7200'});
   }
   throw new Error('Different publisher temporarily unavailable');
  },
 };
 await recoverPublisherGaps(env, {...options,now});
 assert.deepEqual(requested, ['www.prnewswire.com', 'rss.globenewswire.com']);
 requested.length = 0;
 await recoverPublisherGaps(env, {...options,now:'2026-12-15T15:30:00Z'});
 assert.deepEqual(requested, ['rss.globenewswire.com'], 'The publisher Retry-After applies to all of its open gaps');
 requested.length = 0;
 await recoverPublisherGaps(env, {...options,now:'2026-12-15T16:00:00Z'});
 assert.deepEqual(requested, ['www.prnewswire.com', 'rss.globenewswire.com']);
 assert.equal(db.prepare('SELECT count(*) n FROM rs_source_gaps WHERE resolved_at IS NULL').get().n, 3);
});
test('publisher gaps close only after full interval inventory and all archived article jobs complete',async t=>{
 const db=new DatabaseSync(':memory:');t.after(()=>db.close());for(const name of readdirSync(new URL('./reverse-split-live/migrations/',import.meta.url)).filter(n=>n.endsWith('.sql')).sort())db.exec(readFileSync(new URL('./reverse-split-live/migrations/'+name,import.meta.url),'utf8'));
 const now='2026-11-09T18:00:00Z',objects=new Map(),env={DB:localAdapter(db),EVIDENCE:{put:async(k,v)=>objects.set(k,v)}};
 db.prepare('INSERT INTO rs_source_gaps(id,source_id,start_at,end_at,created_at) VALUES(?,?,?,?,?)').run('gap','globenewswire','2026-11-06T21:10:00Z','2026-11-06T21:20:00Z',now);
 const row=(time,slug)=>'<li class="row"><div class="date-source"><span>November 06, 2026 '+time+' ET</span></div><div class="mainLink"><a href="/news-release/2026/11/06/'+slug+'/0/en/ordinary.html">Ordinary title</a></div></li>';
 const html=row('16:30','3')+row('16:15','2')+row('16:00','1'),enqueue=async(kind,p,priority,id)=>{assert.equal(p.first_seen_at,now);db.prepare('INSERT OR IGNORE INTO rs_jobs(id,kind,payload,state,created_at,updated_at) VALUES(?,?,?,?,?,?)').run(id,kind,JSON.stringify(p),'pending',now,now);};
 const options={now,hash,enqueue,fetchDocument:async()=>({bytes:new TextEncoder().encode(html),content_type:'text/html'})};
 await recoverPublisherGaps(env,options);assert.equal(db.prepare('SELECT count(*) n FROM rs_jobs').get().n,1,'An ordinary headline must still get body analysis');
 await recoverPublisherGaps(env,{...options,now:'2026-11-09T18:01:00Z'});assert.equal(db.prepare('SELECT resolved_at FROM rs_source_gaps').get().resolved_at,null);
 db.prepare("UPDATE rs_jobs SET state='complete'").run();await recoverPublisherGaps(env,{...options,now:'2026-11-09T18:01:30Z'});assert.equal(db.prepare('SELECT resolved_at FROM rs_source_gaps').get().resolved_at,null,'A completed excerpt job cannot establish original article coverage');
 const article=JSON.parse(db.prepare('SELECT payload FROM rs_jobs').get().payload);db.prepare('INSERT INTO rs_documents VALUES(?,?,?,?,?,?)').run('a'.repeat(64),article.url,'documents/'+'a'.repeat(64),now,100,'text/html');await recoverPublisherGaps(env,{...options,now:'2026-11-09T18:02:00Z'});
 assert.equal(db.prepare('SELECT resolved_at FROM rs_source_gaps').get().resolved_at,'2026-11-09T18:02:00Z');assert.ok([...objects.keys()].some(k=>k.startsWith('review/source-recovery/')));assert.equal(db.prepare('SELECT start_at FROM rs_source_gaps').get().start_at,'2026-11-06T21:10:00Z');
});

test('a failed article resumes with bounded backoff without proving the gap',async t=>{
 const db=new DatabaseSync(':memory:');t.after(()=>db.close());
 for(const name of readdirSync(new URL('./reverse-split-live/migrations/',import.meta.url)).filter(n=>n.endsWith('.sql')).sort())db.exec(readFileSync(new URL('./reverse-split-live/migrations/'+name,import.meta.url),'utf8'));
 const now='2026-11-09T18:00:00Z',objects=new Map(),env={DB:localAdapter(db),EVIDENCE:{put:async(k,v)=>objects.set(k,v)}};
 db.prepare('INSERT INTO rs_source_gaps(id,source_id,start_at,end_at,created_at) VALUES(?,?,?,?,?)').run('gap','globenewswire','2026-11-06T21:10:00Z','2026-11-06T21:20:00Z',now);
 const row=(time,slug)=>'<li class="row"><div class="date-source"><span>November 06, 2026 '+time+' ET</span></div><div class="mainLink"><a href="/news-release/2026/11/06/'+slug+'/0/en/ordinary.html">Ordinary title</a></div></li>';
 const html=row('16:30','3')+row('16:15','2')+row('16:00','1'),enqueue=async(kind,p,priority,id)=>{assert.equal(p.first_seen_at,now);db.prepare('INSERT OR IGNORE INTO rs_jobs(id,kind,payload,state,created_at,updated_at) VALUES(?,?,?,?,?,?)').run(id,kind,JSON.stringify(p),'pending',now,now);};
 const options={now,hash,enqueue,fetchDocument:async()=>({bytes:new TextEncoder().encode(html),content_type:'text/html'})};
 await recoverPublisherGaps(env,options);assert.equal(db.prepare('SELECT count(*) n FROM rs_jobs').get().n,1,'An ordinary headline must still get body analysis');
 await recoverPublisherGaps(env,{...options,now:'2026-11-09T18:01:00Z'});assert.equal(db.prepare('SELECT resolved_at FROM rs_source_gaps').get().resolved_at,null);
 const run=async hour=>{
   await recoverPublisherGaps(env,{...options,now:new Date(Date.parse(now)+hour*3600000).toISOString(),
      fetchDocument:async()=>assert.fail('must not re-fetch inventory')});
   return db.prepare("SELECT state FROM rs_jobs").get().state;
 };
 const fail=error=>db.prepare("UPDATE rs_jobs SET state='failed',error=?").run(error);
 fail('Source returned HTTP 503');
 assert.equal(await run(0.5),'failed');
 assert.equal(await run(1),'pending');
 fail('HTTP 503');
 assert.equal(await run(2),'failed');
 assert.equal(await run(7),'pending');
 fail('HTTP 503');
 assert.equal(await run(15),'failed');
 assert.equal(db.prepare('SELECT resolved_at FROM rs_source_gaps').get().resolved_at,null);
});

test('a completed adjacent inventory can repair discovery but only archived and analyzed bodies close the gap',async t=>{
 const db=new DatabaseSync(':memory:');t.after(()=>db.close());
 for(const n of readdirSync(new URL('./reverse-split-live/migrations/',import.meta.url)).filter(n=>n.endsWith('.sql')).sort())
   db.exec(readFileSync(new URL('./reverse-split-live/migrations/'+n,import.meta.url),'utf8'));
 const now='2026-12-16T12:00:00.000Z',at='2026-12-03T15:00:00.000Z',url=publisherArchiveURL('prnewswire',12,'2026-12-03');
 const html=['10:05','10:00','09:57'].map((time,i)=>
   '<a href="/news-releases/story-'+i+'.html" class="newsreleaseconsolidatelink"><h3>Story '+i+
   '<small>Dec 03, 2026, '+time+' ET</small></h3></a>').join('');
 const bytes=new TextEncoder().encode(html),sha256=await hash(bytes),queued=[];
 const env={DB:localAdapter(db),COLLECTOR_MODE:'external_collector',
   EVIDENCE:{get:async key=>{assert.equal(key,'documents/'+sha256);return {arrayBuffer:async()=>bytes.buffer};}}};
 const page={page:12,url,sha256,object_key:'documents/'+sha256,observed_at:now,count:3,
    newest:'2026-12-03T15:05:00.000Z',oldest:'2026-12-03T14:57:00.000Z'};
 db.prepare('INSERT INTO rs_state VALUES(?,?,?)').run('publisher_recovery:prnewswire:old',JSON.stringify({
   version:'public_inventory.v2',coverage_complete:true,proof:{sha256},pages:[page]}),now);
 const gap={source_id:'prnewswire',start_at:at,end_at:at};
 const options={fetchDocument:assert.fail,enqueue:async(...args)=>queued.push(args),hash,now};
 db.prepare('INSERT INTO rs_source_gaps(id,source_id,start_at,end_at,created_at) VALUES(?,?,?,?,?)').run('gap','prnewswire',at,at,at);
 await recoverPublisherGaps(env,options);
 assert.equal(queued.length,1);
 assert.equal(queued[0][1].published_at,at);
 assert.equal(queued[0][1].first_seen_at,now);
 assert.equal(db.prepare("SELECT resolved_at FROM rs_source_gaps WHERE id='gap'").get().resolved_at,null);
 await recoverPublisherGaps(env,options);
 assert.equal(queued.length,1);
 assert.equal(JSON.parse(db.prepare("SELECT value FROM rs_state WHERE key='publisher_recovery:gap'").get().value).pending_bodies,1);
 assert.equal(await archivedInventory(env,{...gap,start_at:page.oldest},hash,now),null);
 bytes[0]=0;
 await assert.rejects(archivedInventory(env,gap,hash,now),/checksum/);
});
