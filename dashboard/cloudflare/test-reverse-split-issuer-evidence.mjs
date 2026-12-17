import {createHash} from 'node:crypto';
import {reviewedDocument} from './reverse-split-live/document-archive.mjs';
import {test} from 'node:test';
import assert from 'node:assert/strict';
import {missingCikEvidence,filingFallback, historicWire, repairedAnalysis, retryHistoricalSymbol, retryInmedSymbol, retryMissingExhibit, retryGoldExhibit, retryBtqExhibit, retryArchivedFiling, verifiedTransition, verifyWireTransition} from './reverse-split-live/issuer-evidence.mjs';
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

const bmm={id:'sec:0001554855-26-002351',cik:'1732379',ticker:'BMM',company:'Blue Moon Metals Inc.',
  published_at:'2026-11-12T21:33:56.000Z',sources:[{accession:'0001554855-26-002351',form:'6-K',
    url:'https://www.sec.gov/Archives/edgar/data/1732379/000155485526002351/0001554855-26-002351.txt',
    sha256:'0d4a23fcc208be33d0c8eab55c9df21acf89449e8fd05758f7ae9c1724f4278c',representation:'complete_submission'}]};

test('Blue Moon binds the nine-month CAD exhibit to the exact 6-K and reconciles its cells',async()=>{
  const heading='Blue Moon Metals Inc. Unaudited Condensed Interim Consolidated Financial Statements For the three and nine months ended September 30, 2026 and 2025 (Expressed in Canadian dollars)';
  const tables=[[],[['September30,2026','December31,2025'],['Cash and cash equivalents','4','93,727,694','92'],
    ['CURRENT ASSETS','103,352,914','99'],['NON-CURRENT ASSETS','336,631,423','154'],['ASSETS','439,984,337','254']],[],[],
    [['Three months ended September 30,','Nine months ended September 30,'],
     ...Array(2).fill(['NET LOSS','25,355,205','9','83,000,175','17'])],[],
    [['For the nine months ended September 30,'],['Net loss','(83,000,175)','(17)'],
     ['CASH USED IN OPERATING ACTIVITIES','(6 5,642,827 )','(15)'],['CASH AND CASH EQUIVALENTS - ENDING','93,727,694','28']]];
  const text=heading+tables.map(t=>'<table>'+t.map(r=>'<tr>'+r.map(c=>'<td>'+c+'</td>').join('')+'</tr>').join('')+'</table>').join('');
  const read=url=>({url,text,captured_at:'2026-12-16T19:00:00.000Z',hash:'e6b2fc8c37989a0791bb2e3cd0fee0aa6395eb6c2ad8098151b8a213c39def1d'});
  const result=await filingFallback(bmm,read);
  assert.deepEqual(result.filing_inputs.map(f=>[f.metric,f.currency,f.value]).sort(),[
    ['cash','CAD',93727694],['cfo','CAD',-65642827],['net_income','CAD',-83000175],['total_assets','CAD',439984337]]);
  assert.equal(result.score,null);
  for(const change of [{cik:'1'},{ticker:'ALT'},{sources:[]},{published_at:null}])
    assert.equal(await filingFallback({...bmm,...change},assert.fail),null);
  for(const wrong of [{hash:'wrong'},{text:text.replace('Canadian','US')},
      {text:text.replace('93,727,694','93,727,695')},{text:text.replace('NET LOSS','LOSS')}])
    await assert.rejects(filingFallback(bmm,url=>({...read(url),...wrong})),/Blue Moon/);
  const job={kind:'rescore',payload:JSON.stringify({id:bmm.id}),error:'Source returned HTTP 404'};
  assert.ok(retryMissingExhibit(job));
  for(const wrong of [{error:'Source returned HTTP 403'},{kind:'filing'},{payload:'{}'},{payload:'invalid'}])
    assert.ok(!retryMissingExhibit({...job,...wrong}));
});

const auxx={id:'sec:0001104659-26-126904',cik:'1961592',ticker:'AUXX',company:'Gold X2 Mining Inc.',
  published_at:'2026-11-13T19:29:17.000Z',sources:[{accession:'0001104659-26-126904',form:'6-K',
    url:'https://www.sec.gov/Archives/edgar/data/1961592/000110465926126904/0001104659-26-126904.txt',
    sha256:'02da02c170e8408546489cbee204201e74cd212ac09d834819c30af32a81002e',representation:'complete_submission'}]};

test('Gold X2 checks the split signs and extracts nine-month operating cash separately from quarterly losses',async()=>{
  const heading='GOLD X2 MINING INC. Condensed Consolidated Interim Financial Statements For the three and nine months ended September 30, 2026 and 2025 Expressed in Canadian Dollars';
  const tables=[[['September30,2026$','December31,2025$'],['Cash and cash equivalents (Note 10)','80','30'],
    ['Total Assets','200','70'],['Total equity','140','50'],['Total liabilities','60','20'],
    ['Total Liabilities and Equity','200','70']],[],
    [['ThreemonthsendedSeptember30,','NinemonthsendedSeptember30,'],['2026$','2025$','2026$','2025$'],
     ['Loss from operating activities','(11',')','(3',')','(42',')','(25',')'],
     ['Loss and comprehensive loss for the period','(9',')','(2',')','(34',')','(19',')']],[],
    [['NinemonthsendedSeptember30,'],['2026$','2025$'],['Loss for the period','(34',')','(19',')'],
     ['Cash and cash equivalents used in operating activities','(37',')','(17',')'],
     ['Cash and cash equivalents, end of period (Note 10)','80','30'],['Change in cash and cash equivalents','50','15']]];
  const text=heading+tables.map(t=>'<table>'+t.map(r=>'<tr>'+r.map(c=>'<td>'+c+'</td>').join('')+'</tr>').join('')+'</table>').join('');
  const read=url=>({url,text,captured_at:'2026-12-16T19:00:00.000Z',hash:'19ed2b4bb19539c4d5ba871bdf9fb926f9c3a8fab6e1d25a5dbfab54a572cb21'});
  const result=await filingFallback(auxx,read);
  assert.equal(result.score,null);
  assert.deepEqual(result.filing_inputs.filter(f=>f.start).map(f=>[f.metric,f.currency,f.value]).sort(),
    [['cfo','CAD',-37],['net_income','CAD',-34],['operating_income','CAD',-42]]);
  for(const change of [{ticker:'ALT'},{cik:'1'},{sources:[]},{published_at:null}])
    assert.equal(await filingFallback({...auxx,...change},assert.fail),null);
  for(const wrong of [{hash:'bad'},{text:text.replace('(37','37')},{text:text.replace('Canadian','US')},
      {text:text.replace('(34','(39')},{text:text.replace('140','148')},{text:text.replace('2026$','2025$')}])
    await assert.rejects(filingFallback(auxx,url=>({...read(url),...wrong})),/Gold X2/);
  const job={kind:'rescore',payload:JSON.stringify({id:auxx.id}),error:'Source returned HTTP 404'};
  assert.ok(retryGoldExhibit(job));
  for(const wrong of [{error:'Timeout'},{kind:'filing'},{payload:JSON.stringify({id:bmm.id})},{payload:'bad'}])
    assert.ok(!retryGoldExhibit({...job,...wrong}));
});

const inmed={id:'news:09c5bcad0019704b718b0233702474d0693515c00c65e1f1dbd7dc2ca507e21a',cik:'1728328',ticker:'INM',published_at:'2026-11-06T21:05:00.000Z',
  sources:[{url:'https://www.prnewswire.com/news-releases/inmed-pharmaceuticals-completes-closing-of-merger-with-mentari-therapeutics-302932393.html',sha256:'2ff5c10963b99d441ce54073ed2fa4e26c0810fac99a0e5bf70f463c172652fe',representation:'original_release'}]};

test('the InMed merger binds one original release to the November 9 transition with no ticker reuse',async()=>{
  const resolve=ticker=>({ticker,cik:'1728328'});
  const text='InMed Common Shares were historically listed on The Nasdaq Capital Market under the symbol "INM." On November 9, 2026, shares of Company Common Stock began trading on The Nasdaq Capital Market under the symbol "MTRI."';
  const read=url=>({url,text,captured_at:'2026-11-11T01:00:00.000Z',
    hash:'7a6dffdd2a3273fad89490d6147133fe24683a953b077beaed11602fc64f50d7'});
  const mapping=await verifyWireTransition(inmed,resolve,read);
  assert.equal(mapping.ticker,'INM');
  assert.equal(mapping.current_ticker,'MTRI');
  const identity={cik:'0001728328',tickers:['MTRI'],name:'Mentari Therapeutics, Inc.'};
  const event={...inmed,issuer_mapping:mapping};
  assert.ok(verifiedTransition(event,identity));
  for(const change of [{sources:[]},{ticker:'MTRI'},{cik:'1739410'},{published_at:'2026-11-09T15:00:00.000Z'}])
    assert.ok(!verifiedTransition({...event,...change},identity));
  for(const change of [{name:'Unrelated issuer'},{tickers:['MTRI','NEW']},{cik:'1739410'}])
    assert.ok(!verifiedTransition(event,{...identity,...change}));
  for(const change of [{text:text.replace('November 9','November 1')},{captured_at:inmed.published_at},{hash:'changed'}])
    await assert.rejects(verifyWireTransition(inmed,resolve,url=>({...read(url),...change})),/checksum|dates/);
  const job={kind:'rescore',error:'Wire ticker disagrees with SEC submissions',payload:JSON.stringify({id:inmed.id})};
  assert.ok(retryInmedSymbol(job));
  assert.ok(!retryHistoricalSymbol(job));
  assert.ok(!retryInmedSymbol({...job,error:'Source returned HTTP 404'}));
});

test('Amdocs requires exactly the two reviewed covers in the original 139-page report',()=>{
  const hash='af5625bbc545e705bb234457ea6843168c0ff57ed71088c68a80c6bea65df4ae';
  const value={schema:'announcement_text.v1',text:'Native body',complete:false,pages:139,review_pages:[1,2]};
  const out=applyAnnouncementReview(value,hash);
  assert.ok(out.complete);
  assert.match(out.text,/Native body[^]*amdocs. Annual Report 2026/);
  assert.equal(out.OCR_admitted_to_signals,false);
  for(const change of [{pages:138},{review_pages:[1]},{review_pages:[1,2,3]}])
    assert.equal(applyAnnouncementReview({...value,...change},hash).complete,false);
  assert.equal(applyAnnouncementReview(value,'different').complete,false);
});

const btq={id:'sec:0001062993-26-006528',cik:'1821866',ticker:'BTQ',company:'BTQ Technologies Corp.',
  published_at:'2026-12-15T01:04:18.000Z',sources:[{accession:'0001062993-26-006528',form:'6-K',
    url:'https://www.sec.gov/Archives/edgar/data/1821866/000106299326006528/0001062993-26-006528.txt',
    sha256:'95c99e45be473794a79ab1eed2f1408df53887c3333846c3677fa43b830a6b2b',representation:'complete_submission'}]};

test('BTQ uses the earlier statement date, checks cash movement and keeps nine months distinct from the quarter',async()=>{
  const heading='BTQ TECHNOLOGIES CORP. Condensed Interim Consolidated Financial Statements Three and Nine Months Ended September 30, 2026 and 2025 (Expressed in Canadian dollars)';
  const tables=[[['September30,2026$','December31,2025$'],['Cash','21','20'],['Totalassets','52','33'],
    ['Totalliabilities','11','2'],["Totalshareholders'equity",'41','31'],["Totalliabilitiesandshareholders'equity",'52','33']],[],
    [['ThreemonthsendedSeptember30,','NinemonthsendedSeptember30,'],['2026','2025','2026','2025'],
     ['Netlossandcomprehensivelossfortheperiod','(19',')','(9',')','(56',')','(12',')']],[],[],
    [['NinemonthsendedSeptember30,2026$','NinemonthsendedSeptember30,2025$'],
     ['Netlossfortheperiod','(56',')','(12',')'],['Netcashusedinoperatingactivities','(25',')','(7',')'],
     ['Netcashusedininvestingactivities','(1',')','(6',')'],['Netcashprovidedbyfinancingactivities','27','37'],
     ['Changeincash','1','30'],['Cash,beginningofperiod','20','9'],['Cash,endofperiod','21','39']]];
  const text=heading+tables.map(t=>'<table>'+t.map(r=>'<tr>'+r.map(c=>'<td>'+c+'</td>').join('')+'</tr>').join('')+'</table>').join('');
  const read=url=>({url,text,captured_at:'2026-12-16T23:00:00.000Z',hash:'678d09a27c5b46f50712e56e204b8545557f03a54bb540253aaaf38f8c326386'});
  const result=await filingFallback(btq,read);
  assert.equal(result.score,null);
  assert.deepEqual(result.filing_inputs.map(f=>[f.metric,f.currency,f.value]).sort(),[
    ['cash','CAD',21],['cfo','CAD',-25],['net_income','CAD',-56],['stockholders_equity','CAD',41],['total_assets','CAD',52]]);
  assert.ok(result.filing_inputs.every(f=>f.accession==='0001062993-26-006141'&&
    f.published_at==='2026-11-17T02:45:15.000Z'&&f.filed==='2026-11-17'&&f.observed_at==='2026-12-16T23:00:00.000Z'));
  for(const change of [{cik:'1'},{ticker:'ALT'},{sources:[]},{published_at:null}])
    assert.equal(await filingFallback({...btq,...change},assert.fail),null);
  for(const wrong of [{hash:'wrong'},{text:text.replace('Canadian','US')},{text:text.replace('(25','(24')},
      {text:text.replace('(56','(55')},{text:text.replace('Ninemonths','Three')},{captured_at:'2026-11-10T13:22:00Z'}])
    await assert.rejects(filingFallback(btq,url=>({...read(url),...wrong})),/BTQ/);
  const job={kind:'enrich',payload:JSON.stringify({id:btq.id}),error:'Source returned HTTP 404'};
  assert.equal(retryBtqExhibit(job),true);
  for(const change of [{error:'timeout'},{payload:'{'},{payload:JSON.stringify({id:bmm.id})}])
    assert.equal(retryBtqExhibit({...job,...change}),false);
});

test('reviewed filings reuse only the exact archived representation with the original receipt',async()=>{
  const text='original',url='https://www.sec.gov/Archives/edgar/data/1/test.htm';
  const sha=b=>createHash('sha256').update(b).digest('hex'),hash=sha(text);
  const row={url,object_key:'documents/'+hash,bytes:8,captured_at:'2026-11-10T21:45:24.000Z'};
  let data=text;
  const env={DB:{prepare:()=>({bind:h=>({first:()=>h===hash?row:null})})},
    EVIDENCE:{get:key=>key===row.object_key&&data!==null?{arrayBuffer:()=>new TextEncoder().encode(data).buffer}:null}};
  const read=()=>reviewedDocument(env,url,['a'.repeat(64),hash],sha);
  const saved=await read();
  assert.equal(saved.captured_at,row.captured_at);
  assert.equal(saved.text,text);
  assert.equal(saved.hash,hash);
  assert.equal(await reviewedDocument(env,url+'x',[hash],sha),null);
  data=null;
  assert.equal(await read(),null);
  data='tampered';
  await assert.rejects(read(),/checksum/);
  row.object_key='documents/'+'a'.repeat(64);
  await assert.rejects(read(),/receipt/);
});

test('only the reviewed BTQ checksum failure and InMed identity failure are replayed',()=>{
  const job={kind:'enrich',error:'BTQ exhibit checksum mismatch',payload:JSON.stringify({id:btq.id})};
  assert.ok(retryArchivedFiling(job));
  assert.ok(!retryArchivedFiling({...job,payload:JSON.stringify({id:bmm.id})}));
  assert.ok(!retryArchivedFiling({...job,error:'timeout'}));
  assert.ok(retryArchivedFiling({...job,payload:JSON.stringify({id:inmed.id}),error:'Wire ticker disagrees with SEC submissions'}));
});
