// Source-bound filing context for input applicability and transaction review.
import {plain} from './core.mjs';

const periodic = /^(?:10-[KQ]|20-F|40-F)(?:\/A)?$/i;
const accession = /^\d{10}-\d{2}-\d{6}$/;
const digest = /^[a-f0-9]{64}$/;
const day = /^\d{4}-\d{2}-\d{2}$/;
const textOf = text => plain(text).replace(/\s+/g, ' ');

export function changesFinancialStatements(form, text) {
  if (periodic.test(form || '')) return true;
  if (/^8-K(?:\/A)?$/i.test(form || '')) return /\bItem\s+(?:2\.01|2\.02|4\.02)\b/i.test(textOf(text));
  return /^6-K(?:\/A)?$/i.test(form || '') &&
    /\b(?:consolidated statements? of (?:operations|profit or loss|cash flows)|unaudited (?:interim |condensed )?consolidated financial statements|(?:reports?|announces?) (?:its )?(?:first |second |third |fourth |half[- ]year |interim |full[- ]year )?(?:quarter(?:ly)? )?financial results)\b/i.test(textOf(text));
}

function issuerFiling(source) {
  if (!source || !accession.test(source.accession || '') || !digest.test(source.sha256 || '')) return false;
  try {
    const url = new URL(source.url);
    return url.origin === 'https://www.sec.gov' && !url.username && !url.password &&
      url.pathname.startsWith('/Archives/edgar/data/' + Number(source.cik) + '/' + source.accession.replaceAll('-', '') + '/');
  } catch {
    return false;
  }
}

function periodicBody(raw, form) {
  const sections = [...raw.matchAll(/<DOCUMENT>([\s\S]*?)<\/DOCUMENT>/gi)];
  if (!sections.length) return raw;
  return sections.find(([, section]) => /<TYPE>\s*([^\s<]+)/i.exec(section)?.[1]?.toUpperCase() === form.toUpperCase())?.[1] || '';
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

// This template provides corroboration only. Never add rounded amounts to a
// score or use a subsidiary's separate results as consolidated statement data.
const quarters = [
  ['first', 'three', 'March 31', '01-01', '03-31'],
  ['second', 'six', 'June 30', '04-01', '06-30'],
  ['third', 'nine', 'September 30', '07-01', '09-30'],
];
const measures = [
  ['RevenueFromContractWithCustomerExcludingAssessedTax', 'quarter', 1],
  ['OperatingIncomeLoss', 'quarter', -1],
  ['ProfitLoss', 'quarter', -1],
  ['CashAndCashEquivalentsAtCarryingValue', 'instant', 1],
  ['Assets', 'instant', 1],
  ['NetCashProvidedByUsedInOperatingActivities', 'year', -1],
];

export function quarterlyRelease(text, source) {
  if (source.form !== '8-K' || !issuerFiling(source) || !day.test(source.filed) ||
      !source.url.endsWith('/' + source.accession + '.txt')) return null;
  const header = text.split('</SEC-HEADER>', 1)[0];
  if (header.length > 100000 || !/<SEC-HEADER>/.test(header) ||
      header.match(/CENTRAL INDEX KEY:\s*\d+/g)?.length !== 1 ||
      Number(/CENTRAL INDEX KEY:\s*(\d+)/.exec(header)?.[1]) !== Number(source.cik) ||
      /ACCESSION NUMBER:\s*(\S+)/.exec(header)?.[1] !== source.accession ||
      /FILED AS OF DATE:\s*(\d+)/.exec(header)?.[1] !== source.filed.replaceAll('-', '') ||
      !/CONFORMED SUBMISSION TYPE:\s*8-K\s*\n/.test(header) ||
      !/ITEM INFORMATION:\s*Results of Operations and Financial Condition/i.test(header) ||
      /non.reliance|completion of acquisition|restatement/i.test(header)) return null;
  const exhibits = [...text.matchAll(/<DOCUMENT>\s*<TYPE>EX-99[^\n]*\n([\s\S]*?)<\/DOCUMENT>/gi)];
  if (!exhibits.length || exhibits.some(m => m[1].length > 1000000)) return null;
  const statements = exhibits.map(m => textOf(m[1]).toLowerCase())
    .filter(s => s.includes('condensed consolidated statements of operations'));
  if (statements.length !== 1) return null;
  const sections = statements[0].split('condensed consolidated ');
  if (sections.length !== 4) return null;
  const [,operations,balances,cashFlows] = sections;
  if (!operations.startsWith('statements of operations') || !balances.startsWith('balance sheets') ||
      !cashFlows.startsWith('statements of cash flows') || sections.slice(1).some(s =>
        !/^.{1,60}\(unaudited (?:· )?in u\.s\. dollars, thousands[, )]/.test(s) ||
        /\b(?:restat\w+|non.reliance|correction|pro.forma|revised results)\b/.test(s))) return null;
  const heading = /three months ended (\w{3} \d{2}) (\w+) months ended \1 q([123]) (20\d\d) /.exec(operations);
  if (!heading) return null;
  const [,short,months,q,year] = heading, [quarter,span,date] = quarters[q-1];
  const prior = Number(year)-1, ytd = Number(q)*3+'m '+year+' '+Number(q)*3+'m '+prior;
  if (span !== months || short !== date.toLowerCase().replace(/^(\w{3})\w+/, '$1') ||
      !operations.includes(heading[0]+'q'+q+' '+prior+' '+ytd+' revenue ') ||
      !balances.includes('assets '+short+', '+year+' dec 31, '+prior) ||
      !cashFlows.includes(span+' months ended '+date.toLowerCase()+') operating '+ytd)) return null;
  // Only read the first column. Require the complete row and the correct
  // number of comparative columns, so a missing value cannot shift a year.
  const cell = '(?:\\$ )?(?:\\([0-9,]+\\)|[0-9,]+)';
  function current(section, label, columns) {
    const rows = [...section.matchAll(new RegExp('\\b'+label+' ('+cell+')(?: '+cell+'){'+(columns-1)+'}(?![0-9,]| (?:\\$ )?[0-9(])','g'))];
    if (rows.length !== 1) return null;
    const token = rows[0][1].replace('$ ','');
    if (!/^(?:\d{1,3}(?:,\d{3})*|\(\d{1,3}(?:,\d{3})*\))$/.test(token)) return null;
    return Number(token.replace(/[(),]/g,'')) * 1000 * (token.startsWith('(') ? -1 : 1);
  }
  const amounts = [current(operations, ytd+' revenue', 4), current(operations,'loss from operations',4),
    current(operations,'net loss',4), current(balances,'cash and cash equivalents',2),
    current(balances,'total assets',2), current(cashFlows,'net cash used in operating activities',2)];
  if (amounts.some((v, i) => !Number.isSafeInteger(v) || v * measures[i][2] <= 0)) return null;
  const {cik, accession, url, sha256, filed, published_at, observed_at} = source;
  return {cik, accession, url, sha256, filed, published_at, observed_at, year, quarter, amounts};
}

export function matchQuarterlyRelease(receipt, raw, score, cutoff) {
  if (!receipt || !issuerFiling(receipt) || Number(raw?.cik) !== Number(receipt.cik) ||
      !Number.isFinite(score?.score) || score.currency !== 'USD' || score.status !== 'scored') return null;
  const {year,quarter,amounts,filed,published_at,observed_at} = receipt;
  const dates = quarters.find(q => q[0] === quarter);
  if (!dates || !Array.isArray(amounts) || amounts.length !== measures.length ||
      !amounts.every(Number.isSafeInteger) ||
      !(Date.parse(published_at) <= Date.parse(observed_at) && Date.parse(observed_at) <= Date.parse(cutoff)) ||
      score.period !== year+'-'+dates[4] || !(score.period < filed)) return null;
  let periodicAccession;
  for (const [i, [tag, duration]] of measures.entries()) {
    const start = duration === 'instant' ? null : year+'-'+(duration === 'year' ? '01-01' : dates[3]);
    const rows = (raw.facts?.['us-gaap']?.[tag]?.units?.USD || []).filter(r =>
      r.form === '10-Q' && r.filed === filed && r.end === score.period && (r.start || null) === start);
    if (rows.length !== 1 || !accession.test(rows[0].accn) || !Number.isFinite(rows[0].val)) return null;
    periodicAccession ||= rows[0].accn;
    if (periodicAccession !== rows[0].accn || rows[0].val !== amounts[i]) return null;
  }
  if (!score.evidence?.some(row => row.accn === periodicAccession)) return null;
  return {...receipt, periodic_accession:periodicAccession, basis:'same_day_10q_six_consolidated_amounts.v1'};
}
