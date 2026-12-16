import {test} from 'node:test';
import {historyFetchScope} from './reverse-split-live/worker.mjs';
import assert from 'node:assert/strict';
import {missingCikEvidence,filingFallback, historicWire, repairedAnalysis, retryHistoricalSymbol, verifiedTransition, verifyWireTransition} from './reverse-split-live/issuer-evidence.mjs';
import {applyAnnouncementReview,REVIEWED_SCAN} from './reverse-split-live/announcement-reviews.mjs';
import {extractAnnouncementText} from './reverse-split-live/announcement-text.mjs';

const wire={id:'news:bea0ed9cfde4b89a4a503c6062a23e01a2a274832d5c7a4f901aae1b77aec400',
  ticker:'VLTLF',published_at:'2026-11-30T23:42:00.000Z',
  sources:[{sha256:'2bf4eed96a047825a1a0398be2e10085d84a0924c251d28ad92fb695417ff045',representation:'primary_publisher_rss_excerpt'}]};
const mako={id:'sec:0001062993-26-006154',cik:'1784930',ticker:'MAKO',sources:[{
  accession:'0001062993-26-006154',sha256:'09da303e27bdbee10104cf23440b8123bae43a9383e081bc91e35577494102c3'}]};

test('a symbol transition stays bound to one announcement and a single corroborated issuer',async()=>{
  assert.ok(!historicWire({...wire,sources:[]}));
  assert.ok(!historicWire({...wire,ticker:'LSTM'}));
  const resolve=ticker=>({ticker,cik:'2107904'});
  assert.equal(await verifyWireTransition(wire,()=>null,assert.fail),null);
  await assert.rejects(verifyWireTransition(wire,resolve,url=>({url,hash:'bad'})),/checksum/);
  const m=await verifyWireTransition(wire,resolve,url=>({url,
    hash:'0abf7fc1180e5f4acbe5da8c2599caa35ceede9c9b05b3e19df873212e3cabf2',
    text:'LibertyStream Infrastructure Partners Inc. Nasdaq Stock Market (Nasdaq) under the symbol "LSTM" and the OTCQB under the symbol "VLTLF".'}));
  assert.ok(m.historical_only);
  const bound={...wire,cik:m.cik,issuer_mapping:m},identity={cik:'0002107904',tickers:['LSTM'],name:'LIBERTYSTREAM INFRASTRUCTURE PARTNERS INC.'};
  assert.ok(verifiedTransition(bound,identity));
  for(const override of [{cik:'99'},{tickers:['LSTM','LIB']},{name:'Different'}])
    assert.ok(!verifiedTransition(bound,{...identity,...override}));
});

test('the alternative table is restricted to the verified filing and confirmed units', async()=>{
  assert.equal(await filingFallback({...mako,id:'sec:other'},assert.fail),null);
  await assert.rejects(filingFallback(mako,url=>({url,hash:'bad'})),/checksum/);
  await assert.rejects(filingFallback(mako,url=>({url,hash:'8ac0f7031f3e8f1fbf14d34b47ef9cd4f4b1cb8c01d28446d31db522d00f91cb',text:'other issuer'})),/scope/);
  const retry={payload:JSON.stringify({id:mako.id}),kind:'rescore',error:'Source returned HTTP 404'};
  assert.ok(repairedAnalysis(retry));
  for(const override of [{kind:'enrich'},{error:'HTTP 429'},{payload:'{'},{payload:'{}'}])assert.ok(!repairedAnalysis({...retry,...override}));
});

test('size alone never admits a scan or starts the generic reader', async()=>{
  await assert.rejects(extractAnnouncementText(new Uint8Array(REVIEWED_SCAN.bytes),{
    pdfProfile:'external_primary_report',sourceUrl:REVIEWED_SCAN.source_url,
    spawnProcess:assert.fail,onReview:assert.fail
  }), /byte limit/);
});

test('missing SEC facts identifier requires unanimous issuer and filing evidence',()=>{
  const accession='0001062993-26-006221',previous='0001062993-26-003961';
  function fixture(){
    const facts=[{accn:accession,form:'10-Q',filed:'2026-11-23'},{accn:previous,form:'10-Q',filed:'2026-07-31'}];
    return {
      raw:{entityName:'ZeroStack Corp.',facts:{'us-gaap':{Assets:{units:{USD:facts}}}}},
      event:{id:'sec:'+accession,ticker:'ZSTK',cik:'1790169',sources:[{
        url:'https://www.sec.gov/Archives/edgar/data/1790169/000106299326006221/'+accession+'.txt',
        accession,sha256:'a'.repeat(64),representation:'complete_submission'}]},
      issuer:{row:{submissions_key:'documents/'+'b'.repeat(64),refreshed_at:'2026-12-16T14:00:00Z'},
        submissions:{name:'ZeroStack Corp.',tickers:['ZSTK'],cik:'0001790169',filings:{recent:{
          accessionNumber:[accession,previous],filingDate:['2026-11-23','2026-07-31'],form:['10-Q','10-Q']
        }}}}
    };
  }
  const args=fixture(),result=missingCikEvidence('1790169',args.raw,args.event,args.issuer);
  assert.equal(result.filing_count,2);
  assert.equal(result.submissions_sha256,'b'.repeat(64));
  assert.equal(args.raw.cik,undefined);
  for(const change of [
    a=>a.raw.cik=42, a=>a.raw.cik=null, a=>a.raw.entityName='Other',
    a=>a.issuer.submissions.cik='1', a=>a.issuer.submissions.tickers=[],
    a=>a.event.cik='5', a=>a.event.sources[0].url='https://example.org/',
    a=>a.issuer.row.submissions_key='documents/bad',
    a=>a.issuer.submissions.filings.recent.form[1]='8-K',
    a=>a.issuer.submissions.filings.recent.accessionNumber[1]=accession,
    a=>a.raw.facts['us-gaap'].Assets.units.USD[0].filed='2026-11-22',
    a=>a.raw.facts['us-gaap'].Assets.units.USD.pop(),
    a=>a.raw.facts['us-gaap'].Assets.units.USD.push({accn:'other'}),
    a=>a.raw.facts={},
  ]){
    const a=fixture();change(a);
    assert.equal(missingCikEvidence('1790169',a.raw,a.event,a.issuer),null);
  }
});

test('the section divider requires the reviewed document, page count and review page',()=>{
  const hash='7caff09efd4f4149c0f7842b8e8357933cc4781babb72a0dbe9568168dda9bfb';
  const result={schema:'announcement_text.v1',pages:386,complete:false,review_pages:[377],text:'Native text'};
  assert.match(applyAnnouncementReview(result,hash).text,/28.0 CERTIFICATES/);
  assert.equal(applyAnnouncementReview(result,hash).OCR_admitted_to_signals,false);
  assert.equal(applyAnnouncementReview(result,'0'.repeat(64)).complete,false);
  assert.equal(applyAnnouncementReview({...result,review_pages:[377,378]},hash).complete,false);
  assert.equal(applyAnnouncementReview({...result,pages:385},hash).complete,false);
});

test('a historical Rallybio rescore requires the original wire and both sides of the dated symbol change',async()=>{
  const event={id:'news:e80f90eff98ba5147559b861a20e376395fd82161a38306483e4686d45c57c8b',ticker:'RLYB',cik:'1739410',
    published_at:'2026-11-10T22:15:00.000Z',sources:[{
      representation:'primary_publisher_rss_excerpt',
      sha256:'c7b0aff9e77159966816170276a7ec17863773f02ea64213fa041bad25226451',
      url:'https://www.businesswire.com/news/home/20261108364985/en/Rallybio-Announces-Reverse-Stock-Split-of-Common-Stock-in-Connection-with-the-Proposed-Merger-with-Avenzo/'}]};
  const resolve=ticker=>({ticker,cik:'1739410'});
  const read=url=>({url,hash:'45c3dc0021a76eb49ae45709083eead2b3adb675eab7abdb767bf49c8939a855',
    captured_at:'2026-12-16T18:37:00.000Z',
    text:'Shares of Rallybio’s common stock were historically listed on The Nasdaq Capital Market under the symbol “RLYB” through the close of trading on November 20, 2026. Shares of the Company’s common stock commenced trading on The Nasdaq Capital Market on November 23, 2026 under the symbol “AVZO.”'});
  assert.ok(historicWire(event));
  for(const changed of [{id:'news:other'},{ticker:'AVZO'},{cik:'9'},{sources:[]},{published_at:'2026-12-01T00:00:00Z'}])
    assert.equal(await verifyWireTransition({...event,...changed},assert.fail,assert.fail),null);
  assert.equal(await verifyWireTransition(event,t=>({...resolve(t),cik:'9'}),assert.fail),null);
  for(const changed of [{hash:'other'},{text:'Rallybio AVZO'},{captured_at:event.published_at}])
    await assert.rejects(verifyWireTransition(event,resolve,url=>({...read(url),...changed})),/checksum|dates/);
  const mapping=await verifyWireTransition(event,resolve,read);
  const current={cik:'0001739410',name:'Avenzo Therapeutics, Inc.',tickers:['AVZO']};
  const bound={...event,issuer_mapping:mapping};
  assert.equal(mapping.ticker,'RLYB');
  assert.ok(mapping.historical_only && verifiedTransition(bound,current));
  assert.ok(!verifiedTransition(event,current));
  for(const changed of [{cik:'1'},{name:'Different issuer'},{tickers:['AVZO','NEW']},{tickers:['RLYB']}])
    assert.ok(!verifiedTransition(bound,{...current,...changed}));
  const job={kind:'rescore',payload:JSON.stringify({id:event.id}),error:'Wire ticker disagrees with SEC submissions'};
  assert.ok(retryHistoricalSymbol(job));
  for(const wrong of [{kind:'filing'},{payload:'{'},{payload:'{}'},{error:'Unexpected'}])
    assert.ok(!retryHistoricalSymbol({...job,...wrong}));
});

test('only deadline retries in the separate historical filing queue receive more time',()=>{
  const start=20_000, isolated={ISOLATED_HISTORY:true,deadline:start+55_000};
  const retry={kind:'history_filing',error:'Collector source deadline reached; work will retry'};
  assert.equal(historyFetchScope(isolated,retry,start).deadline,start+135_000);
  assert.equal(isolated.deadline,start+55_000);
  for(const row of [{...retry,error:null},{...retry,error:'SEC access is in backoff'},
      {...retry,kind:'filing'},{...retry,kind:'history'},{...retry,kind:'rescore'}])
    assert.equal(historyFetchScope(isolated,row,start),isolated);
  const shared={deadline:start+30_000};
  assert.equal(historyFetchScope(shared,retry,start),shared);
});
