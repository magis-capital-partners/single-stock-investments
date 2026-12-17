import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync,readdirSync} from 'node:fs';
import {DatabaseSync} from 'node:sqlite';
import {localAdapter} from './reverse-split-live/checkpoint.mjs';
import {operationalEvidence} from './reverse-split-live/operational-evidence.mjs';
import {filedRelease} from './reverse-split-live/filed-release.mjs';
import {consume,enqueue,dispatch,sha} from './reverse-split-live/worker.mjs';

const title='Sample Corp Announces Reverse Stock Split';
const url='https://www.prnewswire.com/news-releases/sample-302900000.html';
const published_at='2026-12-10T14:00:00.000Z',first_seen_at='2026-12-10T14:01:00.000Z';
const accession='0000000010-26-000011';
const source='https://www.sec.gov/Archives/edgar/data/10/000000001026000011/'+accession+'.txt';
const job={title,url,published_at,discovery_path:'publisher_archive_catchup',first_seen_at:'2026-12-11T15:00:00.000Z'};
const data=`<SEC-HEADER>
ACCESSION NUMBER: ${accession}
CONFORMED SUBMISSION TYPE: 8-K
CENTRAL INDEX KEY: 0000000010
</SEC-HEADER>
<DOCUMENT>
<TYPE>EX-99.2
<FILENAME>exhibit.htm
<TEXT><html><p>Exhibit 99.2</p><p>${title}</p>
<p>Seattle, December 10, 2026. Sample Corp (Nasdaq: TEST) announces a 1-for-10 reverse stock split.
The ordinary shares will begin trading on a split adjusted basis on December 16, 2026.
The new price will reflect the consolidation at the opening of the regular trading session.</p></html>
</TEXT>
</DOCUMENT>`;

async function fixture(t,raw=data){
  const db=new DatabaseSync(':memory:');
  t.after(()=>db.close());
  for(const n of readdirSync(new URL('./reverse-split-live/migrations/',import.meta.url)).filter(n=>n.endsWith('.sql')).sort())
    db.exec(readFileSync(new URL('./reverse-split-live/migrations/'+n,import.meta.url),'utf8'));
  const digest=await sha(url),bytes=new TextEncoder().encode(raw),id='news:'+digest;
  const payload={id,cik:'10',ticker:'TEST',company:title,published_at,first_seen_at,status:'needs_review',
    primary_content_complete:false,sources:[{url,representation:'primary_publisher_rss_excerpt'}]};
  db.prepare("INSERT INTO rs_events(id,cik,ticker,company,published_at,first_seen_at,payload) VALUES(?,?,?,?,?,?,?)")
    .run(id,'10','TEST',title,published_at,first_seen_at,JSON.stringify(payload));
  const filed='2026-12-10T17:30:00.000Z',docHash=await sha(bytes);
  db.prepare("INSERT INTO rs_filings VALUES(?,?,?,?,?,?,?,'complete',NULL)")
    .run(accession,'10','8-K',filed,filed,source,docHash);
  const pending=[],env={DB:localAdapter(db),COLLECTOR_MODE:'external_collector',
    JOBS:{send:async x=>pending.push(x)},MAX_DISPATCH:1,
    EVIDENCE:{get:async key=>key==='documents/'+docHash?{size:bytes.length,arrayBuffer:async()=>bytes.buffer}:null}};
  return {db,env,id,digest,pending};
}

test('an archived SEC issuer exhibit supplies the release without proving a wire interval',async t=>{
  const {db,env,id,digest,pending}=await fixture(t);
  const ref=await filedRelease(env,job,sha);
  assert.equal(ref.exhibit_url,new URL('exhibit.htm',source).href);
  assert.equal(ref.filed_at,'2026-12-10T17:30:00.000Z');
  assert.match(ref.text,/1-for-10/);
  const jobId='publisher-article:v2:'+digest;
  const requests=[];
  t.mock.method(globalThis,'fetch',async u=>{requests.push(String(u));throw new Error('offline');});
  await enqueue(env,'news',job,14,jobId);
  await dispatch(env);
  await consume({messages:[{body:pending[0],ack(){}}]},env);
  const out=JSON.parse(db.prepare('select payload from rs_events where id=?').get(id).payload);
  assert.equal(db.prepare('select state from rs_jobs where id=?').get(jobId).state,'complete');
  assert.equal(out.first_seen_at,first_seen_at);
  assert.equal(out.published_at,published_at);
  assert.equal(out.issuer_release_check.publisher_body_recovered,false);
  assert.equal(out.issuer_release_check.original_clock_eligible,false);
  assert.equal(out.issuer_release_check.accession,accession);
  assert.equal(out.status,'needs_review');
  assert.equal(out.trading_date,null);
  assert.equal(out.sources.length,2);
  assert.ok(!requests.includes(url));
  assert.equal(db.prepare('select count(*) n from rs_documents where url=?').get(url).n,0);
});

test('reject changed issuers, clocks, ambiguous exhibits, titles and non-release documents',async t=>{
  for(const raw of [data.replace('0000000010\n</SEC','0000000020\n</SEC'),data.replace('TEST','ABCD'),
     data.replace('December 10','December 11'),data.replace('Sample Corp Announces','Sample Corp Cancels'),
     data.replace('EX-99.2','8-K'),data+data.slice(data.indexOf('<DOCUMENT>'))]){
    const {env}=await fixture(t,raw);
    assert.equal(await filedRelease(env,job,sha),null);
  }
  const {env}=await fixture(t);
  for(const more of [{recovery_gap_id:'gap'},{recovery_bundle_sha256:'pin'},{reviewed_replay:{}},
    {title:'Unrelated Business Announces Reverse Stock Split'},{first_seen_at:'2026-12-09T00:00:00Z'}])
    assert.equal(await filedRelease(env,{...job,...more},sha),null);
  // R2's HTTP adapter may omit content length. Oversize is not corruption.
  env.EVIDENCE.get=async()=>({arrayBuffer:async()=>new Uint8Array(5504904).buffer});
  assert.equal(await filedRelease(env,job,sha),null);
  env.EVIDENCE.get=async()=>({arrayBuffer:async()=>new Uint8Array([0]).buffer});
  await assert.rejects(filedRelease(env,job,sha),/checksum/);
});

test('a Business Wire RSS excerpt can match one filed release, never a different feed or publisher ID',async t=>{
  const {env,db,id}=await fixture(t,data.replace('December 10','Dec. 10'));
  const business='https://www.businesswire.com/news/home/20261210798537/en/Sample-Corp-Announces-Reverse-Stock-Split/';
  const key='news:'+await sha(business);
  const prev=JSON.parse(db.prepare('SELECT payload FROM rs_events WHERE id=?').get(id).payload);
  const item={...job,url:business,source:'businesswire',first_seen_at};
  const feed='https://feed.businesswire.com/rss/home/?rss=G1QFDERJXkJcFVJYWQ==';
  const update=(feed_url)=>db.prepare('UPDATE rs_events SET id=?,payload=?').run(key,JSON.stringify({...prev,id:key,
    discovery_path:'businesswire',publication_clock:'timestamp',sources:[{url:business,sha256:'a'.repeat(64),
    representation:'primary_publisher_rss_excerpt',feed_url}]}));
  update(feed);
  assert.equal((await filedRelease(env,item,sha))?.accession,accession);
  for(const more of [{url:business.replace('798537','798539')},{source:'prnewswire'},{first_seen_at:published_at}]){
    assert.equal(await filedRelease(env,{...item,...more},sha),null);
  }
  update('https://example.com/');
  assert.equal(await filedRelease(env,item,sha),null);
});

test('an authorization-only exhibit explains the missing clock on its exact filing and never opens a window',async t=>{
  const raw=data.replace('announces a 1-for-10 reverse stock split.',
    'authorizes the board to effect a reverse stock split at a ratio of up to 1-for-10, with the final ratio and timing, if any, to be determined by the board.')
    .replace('The ordinary shares will begin trading on a split adjusted basis on December 16, 2026.',
      'If the board elects to proceed, the company will announce the final reverse stock split ratio and effective date.');
  const {db,env,id,digest,pending}=await fixture(t,raw);
  t.mock.method(globalThis,'fetch',async()=>{throw new Error('offline');});
  await enqueue(env,'news',job,14,'publisher-article:v2:'+digest);
  await dispatch(env);
  await consume({messages:[{body:pending[0],ack(){}}]},env);
  const wire=JSON.parse(db.prepare('SELECT payload FROM rs_events WHERE id=?').get(id).payload);
  assert.equal(wire.issuer_release_check?.authorization_only,true);
  const record={id:'sec:'+accession,cik:'10',ticker:'TEST',published_at:'2026-12-10T21:30:00Z',
    first_seen_at:'2026-12-10T21:31:00Z',publication_clock:'timestamp',status:'scheduled',effective_date:'2026-12-16',
    issuer_disclosure:{press_release_reference:{day:'2026-12-10'},source:{url:source,accession,sha256:await sha(raw),complete:true}}};
  db.prepare('INSERT INTO rs_events(id,cik,ticker,published_at,first_seen_at,payload) VALUES(?,?,?,?,?,?)')
    .run(record.id,record.cik,record.ticker,record.published_at,record.first_seen_at,JSON.stringify(record));
  const report=()=>operationalEvidence(db,new Date().toISOString()).candidates.find(c=>c.id===record.id);
  assert.match(report().original_publication_blocker,/authorization only/i);
  assert.equal(report().entry_deadline,null);
  assert.equal(report().published_at,record.published_at);
  record.issuer_disclosure.source.sha256='c'.repeat(64);
  db.prepare('UPDATE rs_events SET payload=? WHERE id=?').run(JSON.stringify(record),record.id);
  assert.equal(report().original_publication_blocker,'Original press release publication time is unverified');
});
