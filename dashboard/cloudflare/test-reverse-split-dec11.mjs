import test from 'node:test';
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {readFileSync} from 'node:fs';
import {gunzipSync} from 'node:zlib';
import {classifyAnnouncement, plain, screen} from './reverse-split-live/core.mjs';
import {filingText} from './reverse-split-live/worker.mjs';

const notices = JSON.parse(readFileSync(new URL('./reverse-split-live/fixtures/dec11/notices.json', import.meta.url)));
const dir=new URL('./reverse-split-live/fixtures/dec11/',import.meta.url);
function bodyOf(notice) {
  const bytes=gunzipSync(readFileSync(new URL(notice.file,dir)));
  assert.equal(createHash('sha256').update(bytes).digest('hex'),notice.source_sha256);
  return filingText(bytes.toString(),{includeCertificates:true});
}
for (const notice of notices) {
  test(`December 11 ${notice.ticker} ${notice.accession || 'publisher RSS'}`, () => {
    const parsed = classifyAnnouncement(bodyOf(notice), notice);
    assert.equal(parsed.status, notice.expected_status);
    assert.equal(parsed.effective_date, null);
    if (notice.ticker === 'IVHI' || notice.ticker === 'PCLA') {
      assert.equal(parsed.historical_date, notice.ticker === 'IVHI' ? '2026-12-08' : '2026-01-26');
    }
    assert.equal(screen({...notice, ...parsed}, {score: 90}, [], notice.first_decision_at).checks.announcement.state, 'fail');
  });
}

test('a complete upcoming implementation survives nearby historical and risk language', () => {
  const notice = notices.find(row => row.ticker === 'PCLA');
  const parsed = classifyAnnouncement(bodyOf(notice) +
    '\nThe board selected the final ratio of 1-for-12 for its new reverse stock split. ' +
    'The reverse stock split will become effective on December 18, 2026.', notice);
  const prior = [{cik:notice.cik, effective_date:'2026-01-26', known_at:'2026-01-27T15:00:00Z', verified:true}];
  assert.equal(parsed.effective_date, '2026-12-18');
  assert.equal(screen({...notice, ...parsed}, {score: 80}, prior, notice.first_decision_at).result, 'passes_screen');
});

test('the archived wire headline matches the issuer’s complete filed release',()=>{
  const wire=notices.find(n=>!n.accession);
  const filed=notices.find(n=>n.accession==='0001213900-26-128676');
  const title=bodyOf(wire).split('\n')[0].trim();
  const exhibit=bodyOf(filed).split(/<TYPE>\s*EX-99.1/i)[1];
  assert.ok(plain(exhibit).replace(/\s+/g,' ').includes(title));
  assert.match(plain(exhibit).replace(/\s+/g,' '),/has not yet determined/i);
  assert.equal(classifyAnnouncement(exhibit,filed).status,'authorization');
  assert.equal(wire.cik,null);
});

const session=JSON.parse(readFileSync(new URL('session.json',dir)));
test('Box R timeouts, final write and NY4 unchanged replies retain independent clocks',()=>{
  assert.equal(session.sec_errors.length,3);
  assert.ok(session.sec_errors.every(r=>r.source==='sec-8-K'&&r.error==='Source request timed out'));
  const [staged,failed]=session.publications;
  assert.equal(staged.report_bytes,7534290);
  assert.equal(failed.error_type,'TimeoutError');
  assert.equal(failed.publication_id,staged.publication_id);
  assert.equal(Date.parse(failed.at)-Date.parse(staged.at),20730);
  assert.equal(session.ny4_feed.filter(row=>row.http_status===304).length,16);
  const verified=session.ny4_feed.filter(row=>row.local_committed_at);
  assert.ok(verified.every(r=>r.publication_id!==failed.publication_id));
  assert.equal(verified.at(-1).publication_id,session.publications.at(-1).publication_id);
});
for(const [accession,job] of Object.entries(session.job_deferrals)){
  test(`measured eligible time behind routine filings for ${accession}`,()=>{
    const claim=job.lease_until-600000;
    const deferrals=job.deferred_at.map(Date.parse),start=Date.parse(job.created_at);
    const ready=[start,...deferrals.map(ms=>ms+120000)];
    const stopped=[...deferrals,claim];
    let held=0,count=0;
    for(const routine of session.routine_jobs){
      for(const [i,from] of ready.entries()){
        const overlap=Math.min(stopped[i],Date.parse(routine.updated_at))-Math.max(from,routine.lease_until-600000);
        if(overlap>0){held+=overlap;count++;}
      }
    }
    const expected=accession.endsWith('136435')?[1453204,360000,108953,7]:[948131,600000,20370,1];
    assert.deepEqual([claim-start,120000*deferrals.length,held,count],expected);
  });
}

test('the synthetic Friday ticket consumed by the fake broker matches the production screen',()=>{
  const row=JSON.parse(readFileSync(new URL('upcoming-simulation.json',dir)));
  const terms=classifyAnnouncement(row.body,row);
  const decision=screen({...row,...terms},row.financials,row.prior,row.analyzed_at);
  assert.equal(row.simulation,true);
  assert.equal(row.candidate.source_sha256,createHash('sha256').update(row.body).digest('hex'));
  for(const key of ['ratio','effective_date','trading_date','status','implementation_conditions'])assert.deepEqual(terms[key],row.candidate[key]);
  for(const key of ['result','checks','ordinal_min'])assert.deepEqual(decision[key],row.candidate[key]);
  assert.equal(decision.result,'passes_screen');
});
