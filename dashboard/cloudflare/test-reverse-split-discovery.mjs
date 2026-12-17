import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {DatabaseSync} from 'node:sqlite';
import {test} from 'node:test';
import {Worker} from 'node:worker_threads';
import {localAdapter} from './reverse-split-live/checkpoint.mjs';
import {classifyAnnouncement} from './reverse-split-live/core.mjs';
import {
  NASDAQ_ECA_URL, NYSE_ACTION_URL, archiveAutomaticApprovals,observeExchangeAlerts, parseNasdaqAlerts, parseNyseAlerts,
  splitDiscoveryEvidence,
} from './reverse-split-live/split-discovery.mjs';
import {AUTO_TERMS_POLICY,issuerSplitDisclosure, nasdaqNoticeTerms, reviewSplitTerms, verifiedSecSplitTerms} from './reverse-split-live/split-review.mjs';
import {discoveryRaces,reconcileDiscovery,recordDiscovery} from './reverse-split-live/discovery-clock.mjs';
import {ISSUER_NEWSROOMS,observeIssuerNewsrooms,parseIssuerNewsroom} from './reverse-split-live/issuer-newsrooms.mjs';
import {withNewsroomReader} from './reverse-split-live/newsroom-reader.mjs';
import {pollSplitExchangeAlerts, sha, sourceURL} from './reverse-split-live/worker.mjs';

const published = '2026-11-25T14:30:00Z';
const observed = '2026-11-25T14:31:00Z';
const checked = '2026-11-25T14:32:00Z';
const late = '2026-11-25T14:46:00Z';
const url = 'https://www.nasdaqtrader.com/TraderNews.aspx?id=ECA2026-879';
const hash = '2'.repeat(64);
const notice = '<div class="newscontentbox2"><p>Issuer (MTEN) will effect a one-for-five (1-5) reverse split of its Class A Ordinary Shares. The reverse stock split and change in par value from $0.00005 to $0.00025 will become effective on Monday, November 30, 2026. The CUSIP number will change to G6S85D125.</p></div>';

test('daily reconciliation reports the source notice missing from the candidate ledger', async t => {
  const db = new DatabaseSync(':memory:');
  t.after(() => db.close());
  db.exec(readFileSync(new URL('./reverse-split-live/migrations/0001_live.sql',import.meta.url),'utf8'));
  const env = {DB:localAdapter(db)};
  const event = {id:'one', ticker:'MTEN', cik:'123', trading_date:'2026-11-30', ratio:5, sources:[{url}]};
  await recordDiscovery(env,{source:'nasdaq_eca',ticker:'MTEN',ratio:5,action_day:event.trading_date,url,received_at:observed});
  await recordDiscovery(env,{source:'newsroom:TEST',ticker:'TEST',url:'https://issuer.invalid/split',received_at:observed});
  db.prepare('INSERT INTO rs_alerts(id,event_id,created_at,kind,payload) VALUES(?,?,?,?,?)')
    .run('sec','one',observed,'sec_split_discovery', JSON.stringify({ticker:'MTEN',cik:'123',ratio:5,
      trading_date:event.trading_date,source:{url:'https://www.sec.gov/Archives/example'},received_at:observed}));
  const [day] = reconcileDiscovery(db,[event],['2026-11-25'],checked);
  assert.deepEqual(day.seen_by,{issuer:1,sec:1,exchange:1});
  assert.equal(day.matched_candidates,1);
  assert.equal(day.unmatched[0].ticker,'TEST');
  assert.equal(day.unmatched[0].reason,'candidate_missing');
});
const issuerText = 'Issuer has approved a 1-for-5 reverse split of its Class A ordinary shares. The reverse split will become effective on November 30, 2026. Beginning with the opening of trading on November 30, 2026, the Class A ordinary shares will begin trading on a post-split basis under MTEN. The new CUSIP number for the Class A ordinary shares will be G6S85D125.';
const disclosure = issuerSplitDisclosure({
  terms: classifyAnnouncement(issuerText, {published_at: published}),
  text: issuerText, source: {complete: true, sha256: hash, captured_at: observed}, ticker: 'MTEN', cik: '1948099',
  publishedAt: published, receivedAt: observed, publicationClock: 'timestamp',
});
const alert = {
  ticker: 'MTEN', source: 'nasdaq_eca', url, sha256: '3'.repeat(64),
  published_at: published, observed_at: observed, notice_received_at: observed, terms: nasdaqNoticeTerms(notice,'MTEN'),
};

test('the operations report supplies exact SEC terms without Nasdaq and withdraws them on a later conflict', async t => {
  const db = new DatabaseSync(':memory:');
  t.after(() => db.close());
  db.exec(readFileSync(new URL('./reverse-split-live/migrations/0001_live.sql',import.meta.url),'utf8'));
  const accession='0001104659-26-123456';
  const source={...disclosure.source,accession,
    url:'https://www.sec.gov/Archives/edgar/data/1948099/000110465926123456/0001104659-26-123456.txt'};
  const event={...disclosure,id:'sec:'+accession,effective_date:'2026-11-30',first_seen_at:observed,
    sources:[{url:source.url,sha256:hash,accession,form:'6-K',representation:'complete_submission'}],
    checks:{announcement:{state:'pass'}},issuer_disclosure:{...disclosure,source}};
  const candidates=[{id:event.id}];
  splitDiscoveryEvidence(db,[event],candidates,checked);
  assert.equal(candidates[0].sec_split_terms?.source_sha256,hash);
  assert.equal(candidates[0].sec_split_terms?.ratio,5);
  assert.equal(candidates[0].sec_split_terms?.new_cusip,'G6S85D125');
  for (const changed of [
    {...event,implementation_conditions:['pending shareholder approval']},
    {...event,multiple_securities:true},
    {...event,publication_clock:'date_only_next_day'},
    {...event,sources:[{...event.sources[0],representation:'official_primary_report_and_exhibits'}]},
    {...event,issuer_disclosure:{...event.issuer_disclosure,selected_terms:false}},
    {...event,issuer_disclosure:{...event.issuer_disclosure,source:{...source,captured_at:late}}},
  ]) assert.equal(verifiedSecSplitTerms(changed,[],checked),null);
  const conflict={...alert,observed_at:late,terms:{...alert.terms,ratio:10}};
  db.prepare('INSERT INTO rs_state VALUES(?,?,?)').run('split_discovery:nasdaq_eca',
    JSON.stringify({status:'degraded',alerts:[conflict]}),late);
  splitDiscoveryEvidence(db,[event],candidates,late);
  assert.equal(candidates[0].sec_split_terms,null);
  await recordDiscovery({DB:localAdapter(db)},{...conflict,received_at:late,action_day:conflict.terms.trading_date});
  db.prepare("DELETE FROM rs_state WHERE key='split_discovery:nasdaq_eca'").run();
  splitDiscoveryEvidence(db,[event],candidates,late);
  assert.equal(candidates[0].sec_split_terms,null);
  assert.ok(verifiedSecSplitTerms(event,[{...alert,observed_at:late}],late));
  const afterClose='2026-11-25T21:05:39Z', overnightReceipt='2026-11-25T21:06:52Z';
  const overnight={...event,published_at:afterClose,first_seen_at:overnightReceipt,
    issuer_disclosure:{...event.issuer_disclosure,published_at:afterClose,received_at:overnightReceipt,
      source:{...source,captured_at:overnightReceipt}}};
  const holidayFriday='2026-11-27T16:00:00Z';
  splitDiscoveryEvidence(db,[overnight],candidates,holidayFriday);
  assert.equal(candidates[0].sec_split_terms,null);
  db.prepare("DELETE FROM rs_alerts WHERE kind='split_source_receipt'").run();
  splitDiscoveryEvidence(db,[overnight],candidates,holidayFriday);
  assert.equal(candidates[0].sec_split_terms?.published_at,afterClose);
  const adjusted='2026-11-30T14:23:00Z', onDay=[{id:event.id}];
  splitDiscoveryEvidence(db,[event],onDay,adjusted);
  assert.equal(onDay[0].sec_split_terms,undefined);
  assert.equal(onDay[0].split_open_sec_terms?.new_cusip,'G6S85D125');
  assert.equal(verifiedSecSplitTerms(event,[],adjusted),null);
  assert.equal(verifiedSecSplitTerms(event,[],holidayFriday,{splitOpen:true}),null);
  assert.equal(verifiedSecSplitTerms(event,[],'2026-12-01T14:22:00Z',{splitOpen:true}),null);
  db.prepare('INSERT INTO rs_state VALUES(?,?,?)').run('split_discovery:nasdaq_eca',
    JSON.stringify({status:'ok',alerts:[conflict]}),adjusted);
  splitDiscoveryEvidence(db,[event],onDay,adjusted);
  assert.equal(onDay[0].split_open_sec_terms,null);
});

test('isolated newsroom reads preserve the fetch receipt and reject an individual failed site',async()=>{
  const receipt='2026-11-25T14:31:01.000Z';
  const program=[
    "import {parentPort} from 'node:worker_threads';",
    "parentPort.on('message',({id,url})=>{",
    " const document={url,received_at:"+JSON.stringify(receipt)+",bytes:new Uint8Array([65,66])};",
    " if (url.endsWith('/one')) parentPort.postMessage({id,document},[document.bytes.buffer]);",
    " else parentPort.postMessage({id,error:'Website timeout'});",
    "});",
  ].join('\n');
  const source=new URL('data:text/javascript,'+encodeURIComponent(program));
  const result=await withNewsroomReader(fetchDocument=>Promise.allSettled([
    fetchDocument('https://issuer.example/one',{maximum:100}),
    fetchDocument('https://issuer.example/two',{maximum:100}),
  ]),{startWorker:()=>new Worker(source,{env:{}})});
  assert.equal(result[0].value.received_at,receipt);
  assert.deepEqual([...result[0].value.bytes],[65,66]);
  assert.equal(result[1].reason.message,'Website timeout');
});

test('terms match requires the exact issuer and exchange ratio, class, market day and CUSIP', () => {
  assert.equal(disclosure.trading_date, '2026-11-30');
  assert.deepEqual(alert.terms, {ratio: 5, trading_date:'2026-11-30', security_class:'class a ordinary shares', new_cusip: 'G6S85D125'});
  const check = reviewSplitTerms(disclosure, [alert], checked);
  assert.equal(check.status, 'terms_match');
  assert.equal(check.approval_enabled, false);
  for (const terms of [{ratio: 10}, {trading_date:'2026-12-01'}, {new_cusip:'G6S85D111'}, {security_class:'class b ordinary shares'}]) {
    assert.equal(reviewSplitTerms(disclosure,[{...alert, terms:{...alert.terms,...terms}}],checked).status,'review_required');
  }
});

test('late, conditional, date-only and incomplete proof stays in review', () => {
  const cases = [
    [disclosure, [alert], late, published, 'original_window_closed'],
    [disclosure, [alert], checked, '2026-11-24T14:30:00Z', 'original_window_closed'],
    [disclosure, [{...alert, notice_received_at: late}], checked, published, 'exchange_terms_missing_or_disagree'],
    [disclosure, [{...alert, observed_at: late}], checked, published, 'independent_exact_exchange_notice_required'],
    [disclosure, [{...alert, published_at: null}], checked, published, 'exchange_terms_missing_or_disagree'],
    [disclosure, [{...alert, source:'nyse_corporate_actions'}], checked, published, 'independent_exact_exchange_notice_required'],
    [{...disclosure, open_conditions:true}, [alert], checked, published, 'implementation_condition_open'],
    [{...disclosure, publication_clock:'date_only_next_day'}, [alert], checked, published, 'primary_disclosure_clock_unverified'],
    [{...disclosure, source:{...disclosure.source, complete:false}}, [alert], checked, published, 'complete_primary_document_required'],
    [{...disclosure, ratio_candidates:[5,200]}, [alert], checked, published, 'selected_ratio_unresolved'],
  ];
  for (const [issuer, alerts, at, original, refusal] of cases) {
    const check = reviewSplitTerms(issuer, alerts, at, original);
    assert.equal(check.status,'review_required');
    assert.ok(check.reasons.includes(refusal),refusal);
  }
  const correction = {...alert, terms:null, observed_at:'2026-11-25T14:31:30Z'};
  assert.equal(reviewSplitTerms(disclosure,[alert,correction],checked).status,'review_required');
  assert.equal(nasdaqNoticeTerms(notice.replace('Ordinary Shares','American Depositary Shares'),'MTEN'),null);
  assert.equal(nasdaqNoticeTerms(notice,'OTHER'),null);
});

test('automatic approvals archive one exact, current decision and hold contradictory conversion terms',async () => {
  const db=new DatabaseSync(':memory:');
  db.exec(readFileSync(new URL('./reverse-split-live/migrations/0001_live.sql',import.meta.url),'utf8'));
  try{
    const env={DB:localAdapter(db)};
    const contradiction=issuerText+' The shares held immediately before the reverse split will be divided by 15.';
    const disputed=issuerSplitDisclosure({
      terms:classifyAnnouncement(issuerText,{published_at:published}),text:contradiction,source:disclosure.source,
      ticker:'MTEN',cik:'1948099',publishedAt:published,receivedAt:observed,publicationClock:'timestamp',
    });
    assert.equal(disputed.contradictory_mechanics,true);
    const event={id:'sample',ticker:'MTEN',cik:'1948099',ratio:5,status:'scheduled',effective_date:'2026-11-30',
      first_seen_at:observed,published_at:published,sources:[{sha256:hash}],issuer_disclosure:disclosure};
    db.prepare('INSERT INTO rs_events(id,first_seen_at,payload) VALUES(?,?,?)').run(event.id,observed,JSON.stringify(event));
    db.prepare('INSERT INTO rs_state VALUES(?,?,?)').run('split_discovery:nasdaq_eca',JSON.stringify({status:'ok',checked_at:checked,alerts:[alert]}),checked);
    await archiveAutomaticApprovals(env,checked);
    assert.equal(db.prepare("SELECT count(*) AS n FROM rs_alerts").get().n,0);
    db.prepare('INSERT INTO rs_state VALUES(?,?,?)').run('split_terms_approval_policy',JSON.stringify(AUTO_TERMS_POLICY),checked);
    await archiveAutomaticApprovals(env,checked);
    await archiveAutomaticApprovals(env,checked);
    assert.equal(db.prepare("SELECT count(*) AS n FROM rs_alerts").get().n,1);
    const candidates=[{id:event.id}];
    const snapshot=splitDiscoveryEvidence(db,[event],candidates,checked);
    assert.equal(snapshot.approval_enabled,true);
    assert.equal(candidates[0].split_review.approval_status,'approved');
    assert.equal(snapshot.recent_approvals[0].payload.exchange_notice.sha256,alert.sha256);
    splitDiscoveryEvidence(db,[{...event,issuer_disclosure:disputed}],candidates,checked);
    assert.equal(candidates[0].split_review.approval_status,'held');
    assert.ok(candidates[0].split_review.reasons.includes('split_mechanics_disagree'));
    splitDiscoveryEvidence(db,[event],candidates,late);
    assert.equal(candidates[0].split_review.approval_status,'held');
  }finally{db.close();}
});

const rss = '<rss xmlns:ndaq="http://www.nasdaqtrader.com/"><channel><title>NASDAQTrader.com</title><ndaq:numItems>1</ndaq:numItems><item><title>Reverse Stock Split for Issuer (MTEN)</title><link>http://www.nasdaqtrader.com/TraderNews.aspx?id=ECA2026-879</link><pubDate>Wed, 25 Nov 2026 14:30:00 GMT</pubDate></item></channel></rss>';
const nyse = {count: 1, results: [{market_event:'239c860b-98d3-4be7-97a1-33c65ea2ce9c', issue_symbol:'DDC', issuer_name:'Issuer',
  action_type:'Reverse Stock Split',action_date:'2026-11-30',action_status:'Pending before the Open',updated_at:published}]};

test('the collector accepts a slow NYSE body within its own deadline', async t => {
  const db = new DatabaseSync(':memory:');
  t.after(() => db.close());
  db.exec(readFileSync(new URL('./reverse-split-live/migrations/0001_live.sql',import.meta.url),'utf8'));
  t.mock.timers.enable({apis:['Date','setTimeout'],now:new Date(checked)});
  const timeouts = new Map();
  t.mock.method(AbortSignal, 'timeout', ms => {
    const controller = new AbortController();
    timeouts.set(controller.signal, ms);
    setTimeout(() => controller.abort(new DOMException('Response timed out','TimeoutError')), ms);
    return controller.signal;
  });
  const started = Promise.withResolvers();
  let nasdaqBudget;
  t.mock.method(globalThis, 'fetch', async (address, {signal}) => {
    if (address.href === NASDAQ_ECA_URL) {
      nasdaqBudget = timeouts.get(signal);
      return new Response(rss.replace('Items>1','Items>0').replace(/<item>.*<\/item>/,''));
    }
    assert.equal(address.href, NYSE_ACTION_URL);
    const body = new ReadableStream({
      start(stream) {
        const complete = setTimeout(() => {
          stream.enqueue(new TextEncoder().encode(JSON.stringify(nyse)));
          stream.close();
        }, 25_000);
        signal.addEventListener('abort', () => {
          clearTimeout(complete);
          stream.error(signal.reason);
        }, {once:true});
      },
    });
    started.resolve();
    return new Response(body);
  });
  const polling = pollSplitExchangeAlerts({DB:localAdapter(db)});
  await started.promise;
  // Deliver the mocked headers before advancing only the body clock.
  await new Promise(resolve=>setImmediate(resolve));
  t.mock.timers.tick(25_000);
  const [nasdaq, result] = await polling;
  assert.equal(result.status, 'ok', result.error);
  assert.equal(result.alerts[0].ticker, 'DDC');
  assert.equal(nasdaq.status, 'ok', nasdaq.error);
  assert.equal(nasdaqBudget, 12_000);
});

test('old and new merger updates stay out of split reconciliation',async t=>{
  const db=new DatabaseSync(':memory:');
  t.after(()=>db.close());
  db.exec(readFileSync(new URL('./reverse-split-live/migrations/0001_live.sql',import.meta.url),'utf8'));
  const title='(UPDATED: Merger closed) Information Regarding the Tender Offer of Issuer (MTEN)';
  assert.deepEqual(parseNasdaqAlerts(rss.replace('Reverse Stock Split for Issuer (MTEN)',title)),[]);
  assert.equal(parseNasdaqAlerts(rss.replace('Reverse Stock Split for Issuer (MTEN)','(CANCELLED) Reverse Stock Split for Issuer (MTEN)')).length,1);
  await recordDiscovery({DB:localAdapter(db)},{source:'nasdaq_eca',url,ticker:'MTEN',title,received_at:observed});
  assert.deepEqual(reconcileDiscovery(db,[],['2026-11-25'],checked)[0].unmatched,[]);
});

test('direct feeds preserve source clocks, deduplicate unchanged notices and report independent failures', async () => {
  assert.equal(parseNasdaqAlerts(rss)[0].url,url);
  assert.equal(parseNyseAlerts(nyse)[0].terms,null);
  assert.throws(() => sourceURL('https://www.nasdaqtrader.com/other'));
  assert.throws(() => sourceURL('https://www.nyse.com/api/nyseservice/v1/corpax/?page_size=9999'));
  assert.throws(() => parseNasdaqAlerts(rss.replace('Items>1','Items>2')));
  assert.throws(() => parseNyseAlerts({count:5,results:[]}));
  const db = new DatabaseSync(':memory:');
  db.exec(readFileSync(new URL('./reverse-split-live/migrations/0001_live.sql',import.meta.url),'utf8'));
  try {
    const env = {DB: localAdapter(db)};
    const enc = new TextEncoder();
    let calls = [], archives = 0, fail = false, at = observed;
    const sources = {[NASDAQ_ECA_URL]:rss,[NYSE_ACTION_URL]:JSON.stringify(nyse),[url]:notice};
    const fetchDocument = async address => {
      calls.push(address);
      if (address === NYSE_ACTION_URL && fail) throw new Error('Source timed out');
      return {url:address,bytes:enc.encode(sources[address])};
    };
    const archiveDocument = async doc => {
      archives++;
      return {hash:await sha(doc.bytes),text:new TextDecoder().decode(doc.bytes)};
    };
    await observeExchangeAlerts(env,{fetchDocument,archiveDocument,now:()=>at});
    assert.equal(archives,1);
    fail = true;
    at = checked;
    calls = [];
    await observeExchangeAlerts(env,{fetchDocument,archiveDocument,now:()=>at});
    assert.deepEqual(new Set(calls),new Set([NASDAQ_ECA_URL,NYSE_ACTION_URL]));
    assert.equal(archives,1);
    const candidates = [{id:'sample'}];
    const event = {id:'sample', ticker:'MTEN', cik:'1948099', ratio:5, status:'scheduled',
      first_seen_at:observed,published_at:published,sources:[{sha256:hash}],issuer_disclosure:disclosure};
    const result = splitDiscoveryEvidence(db,[event],candidates,checked);
    assert.equal(result.exchange.nyse_corporate_actions.status,'degraded');
    assert.equal(result.exchange.nasdaq_eca.alerts[0].observed_at,observed);
    assert.equal(candidates[0].split_review.status,'terms_match');
    splitDiscoveryEvidence(db,[event],candidates,'2026-11-25T14:35:00Z');
    assert.ok(candidates[0].split_review.reasons.includes('independent_exact_exchange_notice_required'));
  } finally {
    db.close();
  }
});

test('issuer headline and body keep the original receipt and rank against separate matching lanes',async () => {
  const db=new DatabaseSync(':memory:');
  db.exec(readFileSync(new URL('./reverse-split-live/migrations/0001_live.sql',import.meta.url),'utf8'));
  const source=ISSUER_NEWSROOMS.find(site=>site.ticker==='YMAT');
  const link='https://ir.j-starholding.com/pressreleases/detail/sample';
  const falseLink='<a href="https://example.com/reverse-stock-split">Reverse stock split</a>';
  const quiet='<a href="/pressreleases/detail/ordinary">Sales results</a>'+falseLink;
  const headline='<a href="/pressreleases/detail/sample">Announces a 1-for-5 share consolidation</a>';
  const encoder=new TextEncoder();
  let content=quiet, at=published, downloads=0, archive=0;
  const opts={newsrooms:[source],now:()=>at,
    fetchDocument:async url=>{
      if (url===link) downloads++;
      return {url,bytes:encoder.encode(url===link?issuerText:content),
        received_at:content===quiet ? published : '2026-11-25T14:30:59.000Z'};
    },
    archiveDocument:async doc=>{
      archive++;
      return {hash:await sha(doc.bytes),text:new TextDecoder().decode(doc.bytes)};
    }};
  try{
    assert.equal(parseIssuerNewsroom(source,quiet).link_count,1);
    const env={DB:localAdapter(db)};
    await observeIssuerNewsrooms(env,opts);
    content=quiet+headline;
    at=observed;
    await observeIssuerNewsrooms(env,opts);
    at=checked;
    await observeIssuerNewsrooms(env,opts);
    assert.equal(downloads,1);
    assert.equal(archive,2);
    const primary='https://www.sec.gov/Archives/edgar/data/1875016/sample.txt';
    await recordDiscovery(env,{source:'sec',url:primary,ticker:'YMAT',cik:'1875016',received_at:checked,action_day:'2026-11-30',ratio:5});
    await recordDiscovery(env,{source:'wire:previous',url:'https://www.globenewswire.com/previous',ticker:'YMAT',received_at:published,action_day:'2026-11-30',ratio:5,baseline:true});
    await recordDiscovery(env,{source:'wire:different_action',url:'https://www.globenewswire.com/other',ticker:'YMAT',received_at:published,action_day:'2026-12-09',ratio:5});
    const [race]=discoveryRaces(db,[{id:'sample',ticker:'YMAT',cik:'1875016',status:'scheduled',ratio:5,
      effective_date:'2026-11-30',first_seen_at:checked,sources:[{url:primary}]}],checked,{});
    assert.equal(race.first_source,'newsroom:YMAT');
    assert.equal(race.margin_seconds,61);
    assert.equal(race.observations.find(o=>o.source==='newsroom:YMAT').received_at,'2026-11-25T14:30:59.000Z');
    assert.equal(race.observations.find(o=>o.source==='newsroom:YMAT').published_at,null);
    assert.ok(!race.observations.some(o=>o.source==='wire:different_action'));
  }finally{db.close();}
});

test('NYSE retries a silent connection only once within the original 30s and keeps the full response body budget',async t=>{
  const {readSourceResponse}=await import('./reverse-split-live/worker.mjs');
  t.mock.timers.enable({apis:['Date','setTimeout'],now:new Date(checked)});
  t.mock.method(AbortSignal,'timeout',ms=>{
    const timer=new AbortController();
    setTimeout(()=>timer.abort(new DOMException('No reply','TimeoutError')),ms);
    return timer.signal;
  });
  let calls=0;
  const input={url:NYSE_ACTION_URL,timeoutMs:30000,maximum:100000,userAgent:'test'};
  t.mock.method(globalThis,'fetch',async (url,{signal})=>{
    assert.equal(url.href,NYSE_ACTION_URL);
    ++calls;
    if(calls===2)return new Response('{"ok":true}');
    return new Promise((_,reject)=>signal.addEventListener('abort',()=>reject(signal.reason),{once:true}));
  });
  const first=readSourceResponse(input);
  t.mock.timers.tick(10000);
  await new Promise(r=>setImmediate(r));
  assert.equal(calls,2);
  assert.equal(new TextDecoder().decode((await first).bytes),'{"ok":true}');
  const second=assert.rejects(readSourceResponse(input),{name:'TimeoutError'});
  t.mock.timers.tick(10000);
  await new Promise(r=>setImmediate(r));
  t.mock.timers.tick(20000);
  await second;
  assert.equal(calls,4);
});
test('NYSE does not retry a denial, a server response or a failed body',async t=>{
  const {readSourceResponse}=await import('./reverse-split-live/worker.mjs');
  const input={url:NYSE_ACTION_URL,timeoutMs:30000,maximum:100000,userAgent:'test'};
  let calls=0;
  t.mock.method(globalThis,'fetch',async ()=>{
    ++calls;
    if(calls===4)return new Response(new ReadableStream({start(s){s.error(new DOMException('stalled','TimeoutError'));}}));
    return new Response('',{status:[403,429,503][calls-1]});
  });
  for(const status of [403,429,503])assert.equal((await readSourceResponse(input)).status,status);
  await assert.rejects(readSourceResponse(input),{name:'TimeoutError'});
  assert.equal(calls,4);
});
