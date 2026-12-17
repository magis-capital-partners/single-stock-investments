import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync,readdirSync} from 'node:fs';
import {DatabaseSync} from 'node:sqlite';
import {localAdapter} from './reverse-split-live/checkpoint.mjs';
import {boundedBody,sha,enqueue} from './reverse-split-live/worker.mjs';
import {pollNewsfilter,publisherLink,queuePublisher} from './reverse-split-live/newsfilter.mjs';
import {nasdaqPublisherLinks} from './reverse-split-live/split-discovery.mjs';
import {nasdaqNoticeTerms} from './reverse-split-live/split-review.mjs';

const link='https://www.globenewswire.com/news-release/2026/12/15/3421799/0/en/powell-max-limited-announces-1-for-4-share-consolidation-effective-december-17-2026.html';
const now=()=>'2026-12-16T22:00:00.000Z';
function setup(t) {
  const db=new DatabaseSync(':memory:'),dir=new URL('./reverse-split-live/migrations/',import.meta.url);
  for(const f of readdirSync(dir).filter(x=>x.endsWith('.sql')).sort())db.exec(readFileSync(new URL(f,dir),'utf8'));
  t.after(()=>db.close());
  const state=()=>JSON.parse(db.prepare("SELECT value FROM rs_state WHERE key='split_discovery:newsfilter'").get().value);
  return {db,env:{DB:localAdapter(db)},state};
}
const cfg={apiKey:'fixture-key',readBody:boundedBody,enqueue,hash:sha,now};
const row=(i,sourceUrl=link)=>({id:String(i).padStart(32,'0'),title:'Issuer announces a share consolidation',
  sourceUrl,publishedAt:'2026-12-15T13:00:00Z',url:'https://newsfilter.io/articles/summary'});
const page=(from,articles)=>Response.json({from,size:5,articles});

test('PMAX par value terms and original release are confined to Nasdaq notice fields',()=>{
  const html='<a href="https://unrelated.example/">Press Release</a><h3>Resources</h3><ul><li><a href="'+link+'">Press Release</a></li></ul>'+
    '<div class="newscontentbox2"><p>Issuer (PMAX) will effect a one-for-four (1-4) reverse split and par value change of its Class A Ordinary Shares. The reverse stock split will become effective on Thursday, December 17, 2026. The CUSIP number will change to G7200G142.</p></div>';
  assert.deepEqual(nasdaqNoticeTerms(html,'PMAX'),{ratio:4,trading_date:'2026-12-17',security_class:'class a ordinary shares',new_cusip:'G7200G142'});
  assert.equal(nasdaqNoticeTerms(html.replace('The reverse','Postponed. The reverse'),'PMAX'),null);
  assert.deepEqual(nasdaqPublisherLinks(html),[link]);
  for(const bad of [link.replace('https','http'),link.replace('www.','www.user@'),link.replace('.com/','.com.other.test/'),link.replace('news-release','redirect'),'https://newsfilter.io/articles/123'])assert.equal(publisherLink(bad),null);
});
test('Starter pages use authenticated search, one original job and actual reception time, never a synthetic announcement',async t=>{
  const {db,env,state}=setup(t),seen=[];
  await pollNewsfilter(env,{...cfg,request:async(url,opts)=>{
    assert.equal(url,'https://api.newsfilter.io/search');
    assert.equal(opts.headers.Authorization,cfg.apiKey);
    assert.equal(opts.redirect,'error');
    const q=JSON.parse(opts.body);assert.equal(q.size,5);
    assert.match(q.query,/share consolidation/);
    const bounds=q.query.match(/publishedAt:\[(\d{13}) TO (\d{13})\]$/);
    assert.ok(bounds, 'Newsfilter rejects ISO time fields inside the search range');
    assert.equal(Number(bounds[1]),Date.parse(now())-72*3600000);
    assert.equal(Number(bounds[2]),Date.parse('2026-12-16T20:55:00Z'));
    seen.push(q.from);
    return q.from?page(5,[row(6,'https://other.example/article')]):page(0,[1,2,3,4,5].map(i=>row(i,link+'?id='+i)));
  }});
  assert.deepEqual(seen,[0,5]);assert.equal(state().status,'ok');assert.equal(state().requests_24h,2);
  assert.equal(state().unsupported,1);assert.equal(state().queued_total,1);
  assert.equal(db.prepare('SELECT COUNT(*) n FROM rs_events').get().n,0);
  const payload=JSON.parse(db.prepare("SELECT payload FROM rs_jobs WHERE kind='news'").get().payload);
  assert.equal(payload.url,link);assert.equal(payload.first_seen_at,now());
  assert.equal(payload.published_at,undefined);assert.equal(payload.discovery_path,'newsfilter');
  assert.equal(await queuePublisher(env,link,{...cfg,now:now(),via:'nasdaq_release_link'}),false);
  db.prepare("INSERT INTO rs_source_gaps(id,source_id,start_at,end_at,created_at) VALUES('wire','globenewswire','2026-12-15T12:59:45Z','2026-12-15T13:01:00Z',?)").run(now());
  await pollNewsfilter(env,{...cfg,request:async()=>page(0,[row(1)])});
  assert.equal(state().mode,'gap');assert.equal(state().gap_windows,1);assert.equal(state().queued,0);
  assert.equal(db.prepare('SELECT resolved_at FROM rs_source_gaps').get().resolved_at,null);
  await pollNewsfilter(env,{...cfg,request:async()=>{throw Error('repeat search');}});
  assert.equal(state().status,'ok');assert.equal(state().requests_24h,3);
});
test('no key, incomplete pagination, rate limits and credential failures never advance the watermark or leak provider data',async t=>{
  const {db,env,state}=setup(t);
  await pollNewsfilter(env,{...cfg,apiKey:''});assert.equal(state().status,'not_configured');
  await pollNewsfilter(env,{...cfg,request:async()=>page(0,[row(1),row(1)])});
  assert.equal(state().status,'degraded');assert.equal(state().watermark,undefined);
  await pollNewsfilter(env,{...cfg,now:()=>'2026-12-16T22:03:00Z',request:async()=>new Response(cfg.apiKey,{status:429,headers:{'retry-after':'7200'}})});
  assert.equal(state().retry_at,'2026-12-17T00:03:00.000Z');
  await pollNewsfilter(env,{...cfg,now:()=>'2026-12-16T23:00:00Z',request:async()=>page(0,[])});
  assert.equal(state().http,429);
  await pollNewsfilter(env,{...cfg,now:()=>'2026-12-17T00:04:00Z',request:async()=>{throw Error(cfg.apiKey);}});
  assert.ok(!JSON.stringify(db.prepare('SELECT * FROM rs_state').all()).includes(cfg.apiKey));
  assert.equal(db.prepare('SELECT COUNT(*) n FROM rs_jobs').get().n,0);
});
test('a rolling local request limit survives a restart',async t=>{
  const {db,env,state}=setup(t);
  db.prepare("INSERT INTO rs_state VALUES('newsfilter:request_times',?,?)").run(JSON.stringify({times:Array(95).fill(Date.parse(now()))}),now());
  let calls=0;
  await pollNewsfilter(env,{...cfg,request:async()=>{calls++;return page(0,[]);}});
  assert.equal(calls,0);assert.equal(state().status,'degraded');assert.equal(state().watermark,undefined);
});
