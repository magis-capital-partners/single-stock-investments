// Source-bound filing context for input applicability and transaction review.
import {plain, easternTime} from './core.mjs';

const periodic = /^(?:10-[KQ]|20-F|40-F)(?:\/A)?$/i;
const accession = /^\d{10}-\d{2}-\d{6}$/;
const digest = /^[a-f0-9]{64}$/;
const day = /^\d{4}-\d{2}-\d{2}$/;
const textOf = text => plain(text).replace(/\s+/g, ' ');

export function changesFinancialStatements(form, text) {
  if (periodic.test(form || '')) return true;
  if (/^8-K(?:\/A)?$/i.test(form || '')) return /\bItem\s+(?:2\.01|2\.02|4\.02)\b/i.test(textOf(text));
  return /^6-K(?:\/A)?$/i.test(form || '') &&
    /\b(?:consolidated statements? of (?:operations|profit or loss|cash flows)|audited financial statements for the fiscal year ended|announced (?:its )?unaudited financial results for the (?:quarter|three months|six months|fiscal year) (?:and fiscal year )?ended|unaudited (?:interim |condensed )?consolidated financial statements|(?:reports?|announces?) (?:its )?(?:first |second |third |fourth |half[- ]year |interim |full[- ]year )?(?:quarter(?:ly)? )?financial results)\b/i.test(textOf(text));
}

function issuerFiling(source) {
  if (!source || !/^\d{1,10}$/.test(source.cik || '') || !accession.test(source.accession || '') || !digest.test(source.sha256 || '')) return false;
  try {
    const url = new URL(source.url);
    return url.origin === 'https://www.sec.gov' && !url.username && !url.password && !url.search && !url.hash &&
      url.pathname.startsWith('/Archives/edgar/data/' + Number(source.cik) + '/' + source.accession.replaceAll('-', '') + '/');
  } catch {
    return false;
  }
}

// SEC complete-submission headers carry acceptance in Eastern wall time. The feed
// clock or a date from an index cannot upgrade an unbound document to intraday use.
export function exactFilingClock(raw, source, capturedAt) {
  if (!issuerFiling({...source, sha256:source.source_sha256}) || !source.url.endsWith('/'+source.accession+'.txt') ||
      !Number.isFinite(Date.parse(capturedAt))) return null;
  const preamble = raw.slice(0, 16384).split('<DOCUMENT>', 1)[0];
  const header = /^\s*<SEC-DOCUMENT>[^\r\n]*\r?\n<SEC-HEADER>([\s\S]*?)(?:<\/SEC-HEADER>|$)/.exec(preamble)?.[1];
  if (!header) return null;
  const acceptance = /<ACCEPTANCE-DATETIME>(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})/.exec(header);
  if (!acceptance || /ACCESSION NUMBER:\s*([\d-]+)/.exec(header)?.[1] !== source.accession ||
      Number(/CENTRAL INDEX KEY:\s*(\d+)/.exec(header)?.[1]) !== Number(source.cik)) return null;
  const [, y, m, d, hh, mm, ss] = acceptance;
  const date=y+'-'+m+'-'+d, utc=Date.parse(date+'T'+hh+':'+mm+':'+ss+'Z');
  if (!Number.isFinite(utc)||new Date(utc).toISOString().slice(0,10)!==date||Number(hh)>23) return null;
  const accepted = easternTime(date, hh+':'+mm+':'+ss);
  if (Date.parse(accepted) > Date.parse(capturedAt)) return null;
  return {publication_clock:'sec_acceptance', published_at:accepted, observed_at:capturedAt};
}

function periodicBody(raw, form) {
  const sections = [...raw.matchAll(/<DOCUMENT>([\s\S]*?)<\/DOCUMENT>/gi)];
  if (!sections.length) return raw;
  return sections.find(([, section]) => /<TYPE>\s*([^\s<]+)/i.exec(section)?.[1]?.toUpperCase() === form.toUpperCase())?.[1] || '';
}

// A selected-results release can corroborate a periodic filing. Its rounded
// figures never supply missing score inputs and never resolve a restatement.
export function earningsReleaseComparison(raw, source) {
  if (source.form !== '8-K' || source.publication_clock !== 'sec_acceptance' || !issuerFiling(source)) return null;
  const primary = textOf(periodicBody(raw, source.form));
  const items = [...primary.matchAll(/\bItem\s+(\d+\.\d+)\b/gi)].map(m=>m[1]);
  if (!items.includes('2.02') || items.some(item=>!['2.02','9.01'].includes(item))) return null;
  const text = textOf(raw);
  const selected = /Historical selected financial data related to all operations:(.*?)Management Comments/i.exec(text)?.[1];
  if (!selected) return null;
  const heading = /\(In thousands, except shares and per share data\)\s+Quarter Ended ([A-Za-z]+ \d{1,2})\s+Six Months Ended \1\s+(\d{4})\s+(\d{4})\s+\2\s+\3/i.exec(selected);
  const balance = /\(In thousands\) As of ([A-Za-z]+ \d{1,2}, \d{4}) As of /i.exec(selected);
  if (!heading || balance?.[1] !== heading[1]+', '+heading[2]) return null;
  const end = Date.parse(balance[1]+' UTC');
  if (!Number.isFinite(end)) return null;
  const amounts={};
  for(const [metric,label] of Object.entries({revenues:'Revenue',operating_income:'Operating Income',
    net_income:'Net Income',cash:'Cash and Cash Equivalents',total_assets:'Total Assets',stockholders_equity:"Stockholders' Equity"})){
    const m=new RegExp('\\b'+label+'\\s+\\$\\s*([\\d,]+)\\s+\\$','i').exec(selected);
    if(!m)return null;
    amounts[metric]=Number(m[1].replaceAll(',',''))*1000;
  }
  return {...source,kind:'selected_quarter_results',period:new Date(end).toISOString().slice(0,10),amounts};
}

export function corroboratedReleases(context, sources, facts, score, cik, cutoff) {
  const used=new Set((score.evidence||[]).map(r=>r.accn).filter(Boolean)), result=[];
  for(const release of context){
    if(release.kind!=='selected_quarter_results'||release.period!==score.period||release.cik!==cik||
        !issuerFiling(release)||release.publication_clock!=='sec_acceptance'||
        !Number.isFinite(Date.parse(release.published_at))||!Number.isFinite(Date.parse(release.observed_at))||
        Date.parse(release.published_at)>Date.parse(release.observed_at)||Date.parse(release.observed_at)>Date.parse(cutoff)||
        !sources.some(s=>s.url===release.url&&s.sha256===release.sha256&&s.accession===release.accession&&
          s.observed_at===release.observed_at&&s.published_at===release.published_at))continue;
    // Require one independently accepted 10-Q to confirm all six current USD
    // values, including the quarter (not year-to-date) income statement.
    const quarter=facts.filter(r=>r.form==='10-Q'&&r.kind==='inline_xbrl'&&used.has(r.accession)&&
      r.cik===cik&&r.publication_clock==='sec_acceptance'&&r.currency==='USD'&&r.end===release.period&&r.filed===release.filed&&r.source_sha256!==release.sha256);
    for(const accession of new Set(quarter.map(r=>r.accession))){
      const matches=['revenues','operating_income','net_income','cash','total_assets','stockholders_equity'].every(metric=>
        quarter.some(r=>r.accession===accession&&r.metric===metric&&r.value===release.amounts?.[metric]&&
          (!r.start||Math.abs((Date.parse(r.end)-Date.parse(r.start))/86400000-91)<9)));
      if(matches){result.push({accession:release.accession,source_sha256:release.sha256,period:release.period,
        matching_periodic_accession:accession});break;}
    }
  }
  return result;
}

export function preRevenueDisclosure(raw, source) {
  if (!issuerFiling(source) || !periodic.test(source.form || '') || !day.test(source.report_end || '') ||
      !Number.isFinite(Date.parse(source.published_at)) || !Number.isFinite(Date.parse(source.observed_at))) return null;
  const body = textOf(periodicBody(raw, source.form));
  const sentence = /\b(?:the company|we)\s+(?:(?:does|do) not have any products (?:approved )?for sale and\s+)?(?:(?:has|have) not generated (?:any )?revenue(?:s)?|(?:has|have) generated no revenue(?:s)?)\s+(?:to date|since inception)\b/i.exec(body);
  if (!sentence) return null;
  return {kind:'no_revenue_since_inception',cik:String(Number(source.cik)),period:source.report_end,
    accession:source.accession,url:source.url,sha256:source.sha256,
    published_at:source.published_at,observed_at:source.observed_at,statement:sentence[0]};
}

export function currentPreRevenueDisclosure(rows, cik, period, cutoff, sources) {
  return (rows || []).filter(row => {
    if (row.kind !== 'no_revenue_since_inception' || row.cik !== String(Number(cik)) ||
        row.period !== period || !issuerFiling(row)) return false;
    const clocks = [Date.parse(row.published_at), Date.parse(row.observed_at), Date.parse(cutoff)];
    return clocks.every(Number.isFinite) && clocks[0] <= clocks[1] && clocks[1] <= clocks[2] &&
      sources.some(source => source.sha256 === row.sha256 && source.url === row.url && Date.parse(source.published_at) === Date.parse(row.published_at));
  }).sort((a,b) => b.published_at.localeCompare(a.published_at))[0] || null;
}

export function transactionContext(text, source) {
  if (!source?.url?.startsWith('https://') || !digest.test(source.sha256 || '') ||
      !Number.isFinite(Date.parse(source.published_at))) return null;
  const body = textOf(text);
  const merger = /\b(?:reverse (?:stock |share )?split|share consolidation)\b.{0,190}\b(?:in connection with|immediately prior to|conditional on)\b.{0,110}\b(?:merger|closing)\b/i.test(body);
  const cashDividend=/\b(?:pre[- ]closing cash dividend|special cash dividend)\b/i.test(body) ||
    /\bpre[- ]closing dividend\b/i.test(body)&&/\b(?:payable|paid) in cash\b/i.test(body);
  const distribution = cashDividend &&
    /\b(?:reverse (?:stock |share )?split|share consolidation)\b/i.test(body);
  if (!merger && !distribution) return null;
  return {scope:'announced_transaction_terms',merger_linked:merger,cash_distribution_disclosed:distribution,
    historical_financials:'standalone_issuer',post_transaction_financials:merger?'pro_forma_review_required':null,
    source:{url:source.url,sha256:source.sha256,published_at:source.published_at}};
}
