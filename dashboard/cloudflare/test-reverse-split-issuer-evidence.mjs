import {test} from 'node:test';
import assert from 'node:assert/strict';
import {filingFallback, historicWire, repairedAnalysis, verifiedTransition, verifyWireTransition} from './reverse-split-live/issuer-evidence.mjs';
import {REVIEWED_SCAN} from './reverse-split-live/announcement-reviews.mjs';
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
