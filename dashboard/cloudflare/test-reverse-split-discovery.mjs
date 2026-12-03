import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {DatabaseSync} from 'node:sqlite';
import {test} from 'node:test';
import {localAdapter} from './reverse-split-live/checkpoint.mjs';
import {classifyAnnouncement} from './reverse-split-live/core.mjs';
import {
  NASDAQ_ECA_URL, NYSE_ACTION_URL, observeExchangeAlerts, parseNasdaqAlerts, parseNyseAlerts,
  splitDiscoveryEvidence,
} from './reverse-split-live/split-discovery.mjs';
import {issuerSplitDisclosure, nasdaqNoticeTerms, reviewSplitTerms} from './reverse-split-live/split-review.mjs';
import {sha, sourceURL} from './reverse-split-live/worker.mjs';

const published = '2026-11-25T14:30:00Z';
const observed = '2026-11-25T14:31:00Z';
const checked = '2026-11-25T14:32:00Z';
const late = '2026-11-25T14:46:00Z';
const url = 'https://www.nasdaqtrader.com/TraderNews.aspx?id=ECA2026-879';
const hash = '2'.repeat(64);
const notice = '<div class="newscontentbox2"><p>Issuer (MTEN) will effect a one-for-five (1-5) reverse split of its Class A Ordinary Shares. The reverse stock split and change in par value from $0.00005 to $0.00025 will become effective on Monday, November 30, 2026. The CUSIP number will change to G6S85D125.</p></div>';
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

const rss = '<rss xmlns:ndaq="http://www.nasdaqtrader.com/"><channel><title>NASDAQTrader.com</title><ndaq:numItems>1</ndaq:numItems><item><title>Reverse Stock Split for Issuer (MTEN)</title><link>http://www.nasdaqtrader.com/TraderNews.aspx?id=ECA2026-879</link><pubDate>Wed, 25 Nov 2026 14:30:00 GMT</pubDate></item></channel></rss>';
const nyse = {count: 1, results: [{market_event:'239c860b-98d3-4be7-97a1-33c65ea2ce9c', issue_symbol:'DDC', issuer_name:'Issuer',
  action_type:'Reverse Stock Split',action_date:'2026-11-30',action_status:'Pending before the Open',updated_at:published}]};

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
