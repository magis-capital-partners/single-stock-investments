import {test} from 'node:test';
import assert from 'node:assert/strict';
import {DatabaseSync} from 'node:sqlite';
import {readFileSync,readdirSync} from 'node:fs';
import {localAdapter} from './reverse-split-live/checkpoint.mjs';
import {consume,dispatch,enqueue,limitedFetch,poll,sha,SOURCES} from './reverse-split-live/worker.mjs';
import * as publisher from './reverse-split-live/publisher-leads.mjs';

function setup(t){
  const db=new DatabaseSync(':memory:');
  t.after(()=>db.close());
  const dir=new URL('./reverse-split-live/migrations/',import.meta.url);
  for(const file of readdirSync(dir).filter(s=>s.endsWith('.sql')).sort())db.exec(readFileSync(new URL(file,dir),'utf8'));
  const queue=[],objects=new Map(),events=[];
  const env={DB:localAdapter(db),COLLECTOR_MODE:'external_collector',MAX_DISPATCH:1,
    JOBS:{send:async body=>queue.push(body)},EVIDENCE:{put:async(k,v)=>objects.set(k,v)}};
  const handlers={hash:sha,enqueue,recordEvent:async(_env,event)=>events.push(event)};
  return {db,env,queue,objects,events,handlers};
}
const article='https://www.prnewswire.com/news-releases/example-share-consolidation-302900001.html';
const rss=SOURCES.find(s=>s.id==='prnewswire');
test('a challenged article waits at least an hour or Retry-After while RSS remains available',async t=>{
  const {db,env,queue}=setup(t);
  const calls=[];
  t.mock.method(globalThis,'fetch',async u=>{
    calls.push(u.href);
    if(u.href===rss.url)return new Response('RSS');
    return new Response('Just a moment',{status:403,headers:{'cf-mitigated':'challenge','retry-after':'5500'}});
  });
  const id='publisher-article:v2:'+await sha(article);
  await enqueue(env,'news',{url:article,title:'Share consolidation',discovery_path:'publisher_archive_catchup'},14,id);
  await dispatch(env);
  const start=Date.now();
  await consume({messages:[{body:queue.shift(),ack(){}}]},env);
  const job=db.prepare('SELECT state,available_at,error FROM rs_jobs WHERE id=?').get(id);
  assert.equal(job.state,'pending');
  assert.ok(job.available_at>=start+5500000,'article was deferred only '+Math.round((job.available_at-start)/1000)+' seconds');
  assert.match(job.error,/403.*challenge/i);
  await limitedFetch(env,rss.url);
  assert.deepEqual(calls,[article,rss.url]);
});

const indexUrl='https://www.prnewswire.com/sitemap-news.xml';
const page=p=>indexUrl+'?page='+p;
const index='<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'+[1,2].map(p=>'<sitemap><loc>'+page(p)+'</loc></sitemap>').join('')+'</sitemapindex>';
const row=(url,title,clock='2026-12-16T09:00:00-05:00')=>'<url><loc>'+url+'</loc><news:news>'+
  '<news:publication><news:name>PR Newswire</news:name><news:language>en</news:language></news:publication>'+
  '<news:publication_date>'+clock+'</news:publication_date><news:title>'+title+'</news:title></news:news></url>';
const pageXml=rows=>'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" xmlns:news="http://www.google.com/schemas/sitemap-news/0.9">'+rows.join('')+'</urlset>';
const xmlDoc=(url,xml)=>({url,bytes:new TextEncoder().encode(xml),content_type:'application/xml; charset=utf-8'});
const now='2026-12-16T14:15:00.000Z';

test('a split crowded off the 20-entry RSS survives in the publisher index as one review lead without clearing coverage',async t=>{
  const {env,db,objects,handlers,events}=setup(t);
  const rows=Array.from({length:20},(_,i)=>row(article.replace('302900001',String(302900010+i)),'Earnings'));
  const body=pageXml([...rows,row(article,'Example Announces Share Consolidation')]);
  db.prepare('INSERT INTO rs_source_gaps(id,source_id,start_at,end_at,created_at) VALUES(?,?,?,?,?)')
    .run('gap','prnewswire','2026-12-16T13:51:00Z','2026-12-16T14:00:00Z',now);
  const calls=[];
  handlers.fetchDocument=async url=>{
    calls.push(url);
    return xmlDoc(url,url===indexUrl?index:body);
  };
  await publisher.pollPrnSitemap(env,handlers,now);
  assert.deepEqual(calls,[indexUrl,page(1)]);
  assert.equal(events.length,1);
  const lead=events[0];
  assert.equal(lead.primary_content_complete,false);
  assert.equal(lead.status,'needs_review');
  assert.equal(lead.first_seen_at,now);
  assert.equal(lead.published_at,'2026-12-16T14:00:00.000Z');
  assert.equal(lead.sources[0].url,article);
  const digest=await sha(new TextEncoder().encode(body));
  assert.equal(lead.sources[0].sha256,digest);
  assert.ok(objects.has('documents/'+digest));
  assert.equal(db.prepare('SELECT resolved_at FROM rs_source_gaps').get().resolved_at,null);
  assert.equal(db.prepare('SELECT COUNT(*) n FROM rs_jobs').get().n,1);
  assert.equal(db.prepare('SELECT id FROM rs_jobs').get().id,'publisher-article:v2:'+await sha(article));
});

test('two disjoint full PR Newswire lists with the same publication minute open a coverage gap',async t=>{
  const {db,env}=setup(t);
  const feed=start=>'<rss><channel>'+Array.from({length:20},(_,i)=>
    '<item><title>Update</title><pubDate>Wed, 16 Dec 2026 14:00:00 GMT</pubDate><link>'+
    article.replace('302900001',String(start+i))+'</link></item>').join('')+'</channel></rss>';
  const read=start=>poll(env,rss,{fetchDocument:async u=>xmlDoc(u,feed(start))});
  const count=()=>db.prepare("SELECT COUNT(*) n FROM rs_source_gaps WHERE source_id='prnewswire'").get().n;
  await read(302900001);
  await read(302900006);
  assert.equal(count(),0);
  await read(302900026);
  assert.equal(count(),1);
  await read(302900026);
  assert.equal(count(),1);
  assert.equal(db.prepare('SELECT state FROM rs_jobs LIMIT 1').get(),undefined);
});

test('backup discovery rotates pages, honors its own 403 pause across runs and rejects off-site entries',async t=>{
  const {env,db,handlers,objects,events}=setup(t);
  const calls=[];
  let blocked=true;
  const step=ms=>publisher.pollPrnSitemap(env,handlers,new Date(Date.parse(now)+ms).toISOString());
  handlers.fetchDocument=async url=>{
    calls.push(url);
    if(blocked)throw Object.assign(new Error('Source returned HTTP 403'),{status:403});
    if(url===indexUrl)return xmlDoc(url,index);
    if(url===page(1))return xmlDoc(url,pageXml([row(article,'Clamshell split frame')]));
    return xmlDoc(url,pageXml([row(article,'Share consolidation'),row(article.replace('www.prnewswire.com','invalid.example'),'Reverse stock split')]));
  };
  await assert.rejects(step(0),/403/);
  blocked=false;
  await step(3599999);
  assert.deepEqual(calls,[indexUrl]);
  await step(3600000);
  assert.equal(objects.size,1);
  await assert.rejects(step(3615000),/Invalid PR Newswire sitemap release/);
  assert.deepEqual(calls,[indexUrl,indexUrl,page(1),page(2)]);
  assert.equal(objects.size,1);
  assert.deepEqual(events,[]);
  assert.equal(db.prepare('SELECT count(*) n FROM rs_jobs').get().n,0);
});

test('the backup revisits page two quickly when a burst pushes the previous head off page one',async t=>{
  const {env,handlers,events}=setup(t);
  const calls=[];
  const step=ms=>publisher.pollPrnSitemap(env,handlers,new Date(Date.parse(now)+ms).toISOString());
  let rolled=false;
  const full=pageXml(Array.from({length:100},(_,i)=>row(article.replace('302900001',String(302900010+i)),'Update','2026-12-16T09:17:00-05:00')));
  handlers.fetchDocument=async url=>{
    calls.push(url);
    if(url===indexUrl)return xmlDoc(url,index);
    if(!rolled)return xmlDoc(url,pageXml([row(article.replace('302900001','302910002'),'Other news')]));
    if(url===page(1))return xmlDoc(url,full);
    return xmlDoc(url,pageXml([row(article,'Consolidation of Common Shares','2026-12-16T09:16:00-05:00')]));
  };
  await step(0);
  await step(15000);
  rolled=true;
  await step(300000);
  await step(315000);
  assert.deepEqual(calls,[indexUrl,page(1),page(2),page(1),page(2)]);
  assert.equal(events.length,1);
});

test('a PR Newswire consolidation headline is detected immediately even without the words share consolidation',async t=>{
  const {env,db}=setup(t);
  const xml='<rss><channel><item><title>Example Announces Consolidation of its Ordinary Shares</title>'+
    '<pubDate>Wed, 16 Dec 2026 14:00:00 GMT</pubDate><link>'+article+'</link></item></channel></rss>';
  await poll(env,rss,{fetchDocument:async u=>xmlDoc(u,xml)});
  const pending=db.prepare("SELECT kind,priority,payload FROM rs_jobs WHERE state='pending'").all();
  assert.equal(pending.length,1);
  assert.equal(pending[0].priority,15);
  assert.equal(JSON.parse(pending[0].payload).primary_publisher,'prnewswire');
});
