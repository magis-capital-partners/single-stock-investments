import {etDay, iso, plain} from './core.mjs';

export const AUTO_TERMS_POLICY = 'rs_exact_issuer_exchange_terms.v1';
export const SEC_TERMS_SCHEMA = 'rs_sec_split_terms.v1';
const WINDOW_MS = 15 * 60_000;
const HASH = /^[a-f0-9]{64}$/;
const SYMBOL = /^[A-Z][A-Z0-9.-]{0,11}$/;
const CUSIP = /^[A-Z0-9]{8}\d$/;
const SECURITY = /(?:class\s+[a-z]\s+)?(?:ordinary|common)\s+(?:stock|shares?)/gi;
const SHARE_CLASS = /^(?:class [a-z] )?(?:ordinary|common) shares$/;
const LISTED_SYMBOL = /\bunder\s+(?:the\s+)?(?:Company(?:['’]|&rsquo;)s\s+)?(?:(?:existing|same|current)\s+)?(?:(?:trading|ticker)\s+)?symbol\s*(?:["'“‘]|&(?:ldquo|lsquo|quot);)?([A-Z][A-Z0-9.-]{0,11})\b/g;
const DATE = /(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2},\s+20\d{2}/gi;

// A certificate can take effect on one date and convert the shares on
// another. Only a dated conversion clause contradicts the report's split
// date here. A filing date or a separate trading date is not a conversion.
const CONVERSION = new RegExp(
  '(' + DATE.source + ')' +
  String.raw`\s*\(\s*(?:the\s+)?(?:["“]|&ldquo;)?\s*Effective Time\s*(?:["”]|&rdquo;)?\s*\)\s*,?\s*` +
  String.raw`each\s+(?:set|group)\s+of\b.{0,85}?\bshares\b.{0,380}?\b(?:shall|will)\s+be\s+(?:combined|converted)\s+into\s+(?:one|1)\b`, 'gi',
);
const NEW_CUSIP = /\bnew CUSIP(?: number)?(?: for (?:the\s+)?(?:Company(?:['’]|&rsquo;|&#39;)s\s+)?((?:Class [A-Z] )?(?:common|ordinary) (?:stock|shares?))(?: following the (?:reverse (?:stock )?split|share consolidation))?)?(?:\s+(?:will be|of|is|to))?\s*[:#]?\s*([A-Z0-9]{6} ?[A-Z0-9]{2} ?\d)\b/gi;
const CHANGED_CUSIP = /\bCUSIP number of (?:the\s+)?((?:Class [A-Z] )?(?:common|ordinary) (?:stock|shares?)) will change to\s*([A-Z0-9]{6} ?[A-Z0-9]{2} ?\d)\b/gi;
const PRESS_RELEASE = new RegExp(
  '\\b(?:on (' + DATE.source + '),?\\s+)?(?:the (?:company|issuer|registrant)|we)\\s+' +
  '(?:previously\\s+)?issued (?:a|its) press release (?:announcing|to announce) ' +
  '(?:(?:the|its|a) )?(?:[a-z\\d.]+-for-[a-z\\d.]+ )?(?:reverse (?:stock |share )?split|share consolidation)\\b', 'gi',
);
const PREVIOUS_RELEASE = new RegExp(
  '\\b(?:the (?:company|issuer|registrant)|we) previously announced ' +
  '(?:(?:the|its) )?(?:reverse (?:stock |share )?split|share consolidation) in (?:a|its) press release' +
  '(?: dated (' + DATE.source + '))?\\b', 'gi',
);
const stamp = v => Date.parse(v ?? '');
const unique = values => [...new Set(values)];

function securityClasses(text) {
  return unique([...text.matchAll(SECURITY)].map(m => m[0].toLowerCase().replace(/\s+/g, ' ').replace(/(?:stock|shares?)$/, 'shares')));
}

// A ticker's final punctuation can precede an encoded closing quote. Keep
// the next sentence (often the mechanics for every class) out of its scope.
function sentences(text) {
  return text.replace(/([.!?])(?:["'”’]|&(?:rdquo|rsquo|quot);)(?=\s|$)/gi, '$1')
    .replace(/\s+/g, ' ').split(/(?<=[.!?])\s+/);
}

function listedClauses(text) {
  return sentences(text).filter(clause =>
    /\b(?:ordinary|common)\s+(?:shares?|stock)\b/i.test(clause) &&
    /post[ -](?:split|(?:share[ -])?consolidation)|(?:split|share consolidation)[ -]adjusted/i.test(clause));
}

export function listedSplitSymbol(text) {
  const symbols = unique(listedClauses(plain(text))
    .flatMap(clause => [...clause.matchAll(LISTED_SYMBOL)].map(match => match[1])));
  return symbols.length === 1 ? symbols[0] : null;
}

function disclosedSecurityClass(disclosure) {
  const classes = disclosure.security_classes ?? [];
  if (classes.length === 1) return classes[0];
  const listed = disclosure.listed_security_class;
  return disclosure.split_adjusted_ticker === disclosure.ticker && classes.includes(listed) ? listed : null;
}

function continuingWarrantSymbols(text) {
  return unique([...text.matchAll(/\bwarrants\s+(?:(?:are expected to|will)\s+)?continue trading\s+on\s+(?:the\s+)?Nasdaq\s+under\s+(?:the\s+)?(?:existing|same|current)\s+(?:(?:trading|ticker)\s+)?symbol\s*(?:["'“‘]|&(?:ldquo|lsquo|quot);)?([A-Z][A-Z0-9.-]{0,11})\b/gi)]
    .map(match => match[1].toUpperCase()));
}

function datedTradingClauses(text) {
  const days = [];
  // Some releases put the date before "will begin trading". Use only sentences
  // that explicitly describe split-adjusted trading and name exactly one date.
  for (const sentence of sentences(text)) {
    if (!/\btrading\b/i.test(sentence) || !/(?:(?:split|share consolidation).adjusted|post[- ](?:share )?(?:split|consolidation))/i.test(sentence)) continue;
    const dates = unique([...sentence.matchAll(DATE)].map(m => iso(m[0])?.slice(0, 10)).filter(Boolean));
    if (dates.length === 1) days.push(dates[0]);
  }
  return unique(days);
}

export function issuerSplitDisclosure({terms, text, source, ticker, cik, publishedAt, receivedAt, publicationClock}) {
  const body = plain(text).replace(/\s+/g, ' ');
  const marketDates = unique([terms.trading_date, ...datedTradingClauses(body)].filter(Boolean));
  const classes = securityClasses(body);
  const listedTicker = listedSplitSymbol(text);
  const boundClasses = listedClauses(body).filter(clause =>
    ticker && listedTicker === ticker && marketDates.length === 1 &&
    datedTradingClauses(clause).includes(marketDates[0]) && !/\b(?:ADS|ADR|depositary)\b/i.test(clause) &&
    [...clause.matchAll(LISTED_SYMBOL)].some(match => match[1] === ticker)
  ).map(securityClasses);
  const listedClasses = unique(boundClasses.flat());
  const listedClass = boundClasses.length && boundClasses.every(group => group.length === 1) &&
    listedClasses.length === 1 ? listedClasses[0] : null;
  const scopedClass = listedClass ?? (classes.length === 1 ? classes[0] : null);
  const cusips = [...body.matchAll(NEW_CUSIP), ...body.matchAll(CHANGED_CUSIP)];
  const distinctCusips = unique(cusips.map(match => match[2].replaceAll(' ', '').toUpperCase()));
  const conflictingCusipClass = cusips.some(match=>/\bclass [a-z]\b/i.test(match[1]||'') &&
    securityClasses(match[1])[0]!==scopedClass);
  const openConditions = Boolean(terms.implementation_conditions?.length) ||
    /\bsubject to\b.{0,90}\b(?:approval|consent|clearance)\b|\b(?:if|pending)\b.{0,24}\b(?:exchange|nasdaq|nyse|shareholder|stockholder)\b.{0,48}\bapproval\b/i.test(body);
  const releaseMentions = source?.accession ? [...body.matchAll(PRESS_RELEASE), ...body.matchAll(PREVIOUS_RELEASE)] : [];
  const releaseDates = releaseMentions.flatMap(([, date]) => date ? [iso(date + ' UTC')?.slice(0, 10)] : [])
    .filter(Boolean).sort();
  const conversions = unique([...body.matchAll(CONVERSION)].map(m => iso(m[1])?.slice(0, 10)).filter(Boolean));
  const mechanics = [...body.matchAll(/\b(?:shares|common stock|ordinary stock)\b[^.!?]{0,160}\bdivided by (\d+(?:\.\d+)?)\b/gi)]
    .map(match=>Number(match[1]));
  return {
    status: terms.status, ratio: terms.ratio, ratio_candidates: terms.ratio_candidates ?? [],
    legal_effective_date: terms.legal_effective_date ?? null,
    trading_date: marketDates.length === 1 ? marketDates[0] : null,
    conflicting_trading_dates: marketDates.length > 1,
    open_conditions: openConditions,
    ...(conversions.length ? {share_conversion_dates: conversions} : {}),
    contradictory_mechanics: mechanics.some(value=>value!==terms.ratio) ||
      conversions.some(day => day !== terms.legal_effective_date),
    selected_terms: terms.terms_version === 'clause_bound_dates.2026-11-11.v1',
    source, ticker, cik, published_at: publishedAt, received_at: receivedAt,
    publication_clock: publicationClock,
    press_release_reference: releaseMentions.length ? {day: releaseDates[0] ?? null} : null,
    security_classes: classes, listed_security_class:listedClass,
    new_cusip: distinctCusips.length === 1 && !conflictingCusipClass ? distinctCusips[0] : null,
    split_adjusted_ticker: listedTicker, continuing_warrant_symbols: continuingWarrantSymbols(body),
  };
}

export function reportedPressRelease(event) {
  return event.press_release_reference ?? event.issuer_disclosure?.press_release_reference ?? null;
}

export function verifiedOrdinarySplitSecurity(event, tickers) {
  const disclosure = event.issuer_disclosure, source = disclosure?.source;
  if (!disclosure || event.status !== 'scheduled' || disclosure.status !== 'scheduled' ||
      event.implementation_conditions?.length || !Number.isFinite(event.ratio) || event.ratio <= 1 ||
      !disclosure.selected_terms || disclosure.open_conditions || disclosure.contradictory_mechanics ||
      disclosure.conflicting_trading_dates || disclosure.ratio !== event.ratio ||
      disclosure.ratio_candidates?.length !== 1 || disclosure.ratio_candidates[0] !== event.ratio ||
      disclosure.ticker !== event.ticker || disclosure.split_adjusted_ticker !== event.ticker ||
      !SYMBOL.test(event.ticker ?? '') || disclosure.cik !== event.cik || !/^\d{1,10}$/.test(event.cik ?? '') || !Number(event.cik) ||
      !SHARE_CLASS.test(disclosedSecurityClass(disclosure) ?? '') ||
      !CUSIP.test(disclosure.new_cusip ?? '') || !source?.complete || !HASH.test(source.sha256 ?? '') ||
      !Array.isArray(disclosure.continuing_warrant_symbols) ||
      disclosure.continuing_warrant_symbols.includes(event.ticker)) return false;
  const accession = /^\d{10}-\d{2}-\d{6}$/.test(source.accession ?? '') ? source.accession : null;
  if (!accession || source.url !== `https://www.sec.gov/Archives/edgar/data/${Number(event.cik)}/${accession.replaceAll('-', '')}/${accession}.txt` ||
      !event.sources?.some(row => row.url === source.url && row.accession === accession &&
        row.sha256 === source.sha256 && row.representation === 'complete_submission' &&
        /^(?:8-K|6-K)(?:\/A)?$/.test(row.form ?? ''))) return false;
  return Array.isArray(tickers) && tickers.includes(event.ticker) && tickers.every(symbol =>
    symbol === event.ticker || disclosure.continuing_warrant_symbols.includes(symbol));
}

export function nasdaqNoticeTerms(html, ticker) {
  // Restrict the parser to the notice body. The sidebar links to earlier
  // notices, and can contain dates, ratios or names from a different action.
  const notice = /<div\b[^>]*\bclass=["']newscontentbox2["'][^>]*>([\s\S]*?)<\/div>/i.exec(html);
  if (!notice || !SYMBOL.test(ticker)) return null;
  const text = plain(notice[1]).replace(/\s+/g, ' ');
  const escaped = ticker.replace(/[.]/g, '\\.');
  const announcement = new RegExp('\\(' + escaped + '\\) will effect (?:a |an )?[^(]{0,96}\\(1\\s*[-:–]\\s*(\\d+(?:\\.\\d+)?)\\) reverse (?:stock |share )?split(?: and par value change)? of (?:its |the )?([^.!?]{1,90})\\.', 'i').exec(text);
  const day = /reverse (?:stock |share )?split(?:[^.!?]|\.(?=\d)){0,160}\bwill become effective on (?:[A-Za-z]+, )?([A-Za-z]+ \d{1,2}, 20\d{2})\b/i.exec(text);
  const cusip = /\bCUSIP number will change to ([A-Z0-9]{9})\b/i.exec(text);
  if (!announcement || !day || !cusip || /cancel(?:led|ed|lation)|postpon|rescission|subject to|\b(?:ADS|ADR|depositary)\b/i.test(text)) return null;
  const classes = securityClasses(announcement[2]);
  const ratio = Number(announcement[1]);
  const tradingDate = iso(day[1])?.slice(0, 10);
  if (!Number.isFinite(ratio) || ratio <= 1 || !tradingDate || classes.length !== 1) return null;
  return {ratio, trading_date: tradingDate, security_class: classes[0], new_cusip: cusip[1].toUpperCase()};
}

export function verifiedSecSplitTerms(event, exchangeAlerts, at, {splitOpen=false}={}) {
  const disclosure = event.issuer_disclosure;
  const securityClass = disclosure && disclosedSecurityClass(disclosure);
  if (!disclosure || event.status !== 'scheduled' || event.multiple_securities ||
      event.implementation_conditions?.length || event.checks?.announcement?.state !== 'pass' ||
      event.publication_clock !== 'timestamp' || disclosure.publication_clock !== 'timestamp' ||
      disclosure.cik !== event.cik || !/^\d{1,10}$/.test(event.cik ?? '') || !Number(event.cik) ||
      disclosure.ticker !== event.ticker || !SYMBOL.test(event.ticker ?? '') ||
      disclosure.status !== 'scheduled' || !disclosure.selected_terms ||
      disclosure.open_conditions || disclosure.contradictory_mechanics || disclosure.conflicting_trading_dates ||
      !Number.isFinite(event.ratio) || event.ratio <= 1 || disclosure.ratio !== event.ratio ||
      disclosure.ratio_candidates?.length !== 1 || disclosure.ratio_candidates[0] !== event.ratio ||
      !SHARE_CLASS.test(securityClass ?? '') || !CUSIP.test(disclosure.new_cusip ?? '')) return null;
  const {source, legal_effective_date, trading_date} = disclosure;
  const day = etDay(at);
  if (!legal_effective_date || !trading_date || legal_effective_date > trading_date ||
      legal_effective_date !== event.legal_effective_date || trading_date !== event.trading_date ||
      !event.effective_date || (splitOpen
        ? trading_date !== day || event.effective_date > day
        : [legal_effective_date, trading_date, event.effective_date].some(date => date <= day))) return null;
  const match = /^https:\/\/www\.sec\.gov\/Archives\/edgar\/data\/(\d{1,10})\/(\d{18})\/(\d{10}-\d{2}-\d{6})\.txt$/.exec(source?.url ?? '');
  if (!match || Number(match[1]) !== Number(event.cik) || match[3] !== source.accession ||
      match[2] !== source.accession.replaceAll('-', '') || !source.complete || !HASH.test(source.sha256 ?? '') ||
      !event.sources?.some(row => row.url === source.url && row.sha256 === source.sha256 &&
        row.accession === source.accession && row.representation === 'complete_submission' &&
        /^(?:8-K|6-K)(?:\/A)?$/.test(row.form ?? ''))) return null;
  const original = stamp(event.published_at), published = stamp(disclosure.published_at);
  const received = stamp(disclosure.received_at), captured = stamp(source.captured_at);
  if (!(original <= published && stamp(event.first_seen_at) <= received &&
        published <= received && received <= captured && captured <= stamp(at))) return null;
  // The SEC can prove terms without an exchange notice. An observed conflicting
  // notice for this action withdraws that proof, including a known cancellation.
  const conflict = exchangeAlerts.some(notice => {
    const observed = stamp(notice.observed_at ?? notice.received_at);
    if (notice.ticker !== event.ticker || observed > stamp(at) ||
        !(observed >= original || notice.terms?.trading_date === trading_date || notice.action_day === trading_date)) return false;
    const label = notice.title ?? notice.listing_status ?? '';
    if (/cancel|postpon|reschedul|rescission|withdraw/i.test(label)) return true;
    const other = notice.terms;
    return other ? other.ratio !== event.ratio || other.trading_date !== trading_date ||
      other.security_class !== securityClass || other.new_cusip !== disclosure.new_cusip :
      /correct|ratio change/i.test(label) || Boolean(notice.action_day && notice.action_day !== trading_date);
  });
  if (conflict) return null;
  return {
    schema: SEC_TERMS_SCHEMA, cik: event.cik, ticker: event.ticker, ratio: event.ratio,
    legal_effective_date, trading_date, new_cusip: disclosure.new_cusip, security_class: securityClass,
    source_url: source.url, source_sha256: source.sha256, accession: source.accession,
    published_at: disclosure.published_at, received_at: disclosure.received_at, captured_at: source.captured_at,
  };
}

export function reviewSplitTerms(disclosure, exchangeAlerts, at, originalPublication = disclosure?.published_at,
                                {approvalPolicy=null, entryDeadline}={}) {
  const now = stamp(at);
  const published = stamp(disclosure?.published_at);
  const received = stamp(disclosure?.received_at);
  const captured = stamp(disclosure?.source?.captured_at);
  const original = stamp(originalPublication);
  const cutoff = entryDeadline ? stamp(entryDeadline) : Math.min(published, original) + WINDOW_MS;
  const issues = [];
  let matching = null;
  if (!disclosure) {
    issues.push('separate_primary_disclosure_required');
  } else {
    if (disclosure.publication_clock !== 'timestamp' || !(original <= published && published <= received && received <= captured && captured <= now)) {
      issues.push('primary_disclosure_clock_unverified');
    }
    if (!HASH.test(disclosure.source?.sha256 ?? '') || !disclosure.source.complete) issues.push('complete_primary_document_required');
    if (!SYMBOL.test(disclosure.ticker ?? '') || !/^\d{1,10}$/.test(disclosure.cik ?? '')) issues.push('issuer_identity_unresolved');
    if (disclosure.status !== 'scheduled' || !disclosure.selected_terms ||
        !Number.isFinite(disclosure.ratio) || !(disclosure.ratio > 1) || disclosure.ratio_candidates?.length !== 1 ||
        disclosure.ratio_candidates[0] !== disclosure.ratio) issues.push('selected_ratio_unresolved');
    if (disclosure.contradictory_mechanics) issues.push('split_mechanics_disagree');
    if (!disclosure.legal_effective_date || !disclosure.trading_date || disclosure.conflicting_trading_dates ||
        disclosure.legal_effective_date > disclosure.trading_date ||
        disclosure.trading_date < etDay(Number.isFinite(now) ? now : 0)) issues.push('legal_or_trading_date_unresolved');
    if (disclosure.open_conditions) issues.push('implementation_condition_open');

    const notices = exchangeAlerts.filter(alert => alert.source === 'nasdaq_eca' &&
      alert.ticker === disclosure.ticker && stamp(alert.observed_at) <= now);
    if (!notices.length) {
      issues.push('independent_exact_exchange_notice_required');
    } else {
      // Never let a conflicting, cancelled or unreadable later notice fall back
      // to an older match. Mutated notices retain the receipt of the new bytes.
      const latest = [...notices].sort((a, b) => stamp(b.observed_at) - stamp(a.observed_at) ||
        stamp(b.published_at) - stamp(a.published_at))[0];
      const terms = latest.terms;
      const noticeTime = stamp(latest.published_at);
      const observed = stamp(latest.observed_at);
      const conflict = notices.some(notice => notice !== latest &&
        notice.terms?.trading_date === terms?.trading_date &&
        JSON.stringify(notice.terms) !== JSON.stringify(terms));
      const fetched = stamp(latest.notice_received_at);
      matching = {url: latest.url, sha256: latest.sha256, published_at: latest.published_at,
        observed_at: latest.observed_at, notice_received_at: latest.notice_received_at};
      if (!terms || conflict || terms.ratio !== disclosure.ratio || terms.trading_date !== disclosure.trading_date ||
          terms.security_class !== disclosedSecurityClass(disclosure) || terms.new_cusip !== disclosure.new_cusip ||
          !CUSIP.test(terms.new_cusip ?? '') ||
          !HASH.test(latest.sha256 ?? '') || !(noticeTime <= observed && observed <= fetched && fetched <= now)) {
        issues.push('exchange_terms_missing_or_disagree');
      }
    }
    if (!(entryDeadline ? now < cutoff : now <= cutoff)) issues.push('original_window_closed');
  }
  const approval_enabled=approvalPolicy===AUTO_TERMS_POLICY;
  return {
    status: issues.length ? 'review_required' : 'terms_match',
    reasons: issues, disclosure: disclosure ?? null, exchange_notice: matching,
    deadline: Number.isFinite(cutoff) ? new Date(cutoff).toISOString() : null,
    approval_enabled, approval_policy:approval_enabled?approvalPolicy:null,
    approval_status:approval_enabled&&!issues.length?'approved':'held',
    reviewed_at:at,
  };
}
