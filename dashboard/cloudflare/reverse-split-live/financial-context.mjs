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
