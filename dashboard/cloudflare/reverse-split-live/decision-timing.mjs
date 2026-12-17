import {easternTime, etDay, POLICY} from './core.mjs';
import {sessions} from './shadow-core.mjs';
import {reportedPressRelease} from './split-review.mjs';

const sessionsByDay = new Map(sessions.map(session => [session.day, session]));
const clock = value => Date.parse(value ?? '');
// A later financial revision must not change the size justified by the earlier receipt.
const terms = row => [row.cik, row.ticker, row.ratio, row.effective_date, row.legal_effective_date, row.trading_date,
  row.ordinal_min, row.financials?.score, row.financials?.period, row.financials?.signal_count];
const primary = new Set(['complete_submission', 'official_primary_report_and_exhibits', 'original_release']);

export function announcementSession(publishedAt) {
  const published = clock(publishedAt);
  if (!Number.isFinite(published)) return null;
  const day = etDay(published), session = sessionsByDay.get(day);
  if (session && published >= clock(easternTime(day, '04:00:00')) && published < clock(session.close)) {
    return {session, kind: published < clock(session.open) ? 'premarket' : 'regular'};
  }
  if (published < clock(sessions[0]?.close)) return null;
  const next = sessions.find(row => row.day > day || row.day === day && clock(row.open) > published);
  return next ? {session: next, kind:'next_session'} : null;
}

export const sessionEntryCutoff = session =>
  Math.min(clock(easternTime(session.day,'15:30:00')), clock(session.close));

function originalPublicationBlocker(event) {
  const disclosure = event.issuer_disclosure;
  const reference = reportedPressRelease(event);
  if (!reference) {
    if (disclosure?.source?.complete && disclosure.source.accession &&
        !Object.hasOwn(disclosure, 'press_release_reference') &&
        announcementSession(event.published_at)?.kind === 'next_session') {
      return 'SEC filing is awaiting original publication review';
    }
    return null;
  }
  const original = clock(event.published_at);
  if (Number.isFinite(original)) {
    const day = etDay(original);
    if (reference.day && day < reference.day) return null;
    // A same-day release issued before a pre-open filing still points to this open.
    const target = announcementSession(event.published_at);
    if (day === reference.day && target?.session.day === day && target.kind !== 'regular') return null;
    const verifiedWire = event.sources?.some(source =>
      source.representation === 'original_release' && /^[a-f0-9]{64}$/.test(source.sha256 ?? '') &&
      (clock(source.published_at) === original ||
        (!source.published_at && event.id?.startsWith('news:') && original < clock(disclosure?.published_at))));
    if (verifiedWire && (!reference.day || day === reference.day)) return null;
  }
  return 'Original press release publication time is unverified';
}

function passed(row) {
  return row.status === 'scheduled' && row.result === 'passes_screen' && !row.metadata_error &&
    !row.implementation_conditions?.length && !row.multiple_securities &&
    row.financials?.status !== 'financial_source_conflict' &&
    row.checks?.fundamentals?.reason !== 'financial_source_conflict' &&
    Number.isFinite(row.financials?.score) && row.financials.score >= POLICY.minimum_score && row.financials.score <= 100 &&
    Number.isInteger(row.financials?.signal_count) && row.financials.signal_count >= POLICY.minimum_signals &&
    ['announcement', 'repeat', 'fundamentals', 'timing'].every(key => row.checks?.[key]?.state === 'pass');
}

function researchProof(db, event, now, target, latest) {
  if (event.publication_clock !== 'timestamp' || !Number.isFinite(clock(event.published_at)) ||
      !passed(event) || originalPublicationBlocker(event)) return null;
  if (clock(event.first_seen_at) >= latest) return null;

  // The last decision at the cutoff wins, including a conflict that followed a pass.
  const row = db.prepare(`SELECT id,recorded_at,payload FROM rs_decisions WHERE event_id=? AND policy=?
    AND julianday(recorded_at)>=julianday(?) AND julianday(recorded_at)<julianday(?) AND julianday(recorded_at)<=julianday(?)
    ORDER BY julianday(recorded_at) DESC,id DESC LIMIT 1`)
    .get(event.id, POLICY.id, event.first_seen_at, new Date(latest).toISOString(), now);
  if (!row) return null;
  const prior = JSON.parse(row.payload);
  if (!passed(prior) || JSON.stringify(terms(prior)) !== JSON.stringify(terms(event))) return null;
  const currentHashes = new Set((event.sources ?? []).map(source => source.sha256));
  const source_sha256s = [...new Set((prior.sources ?? []).filter(source =>
    primary.has(source.representation) && currentHashes.has(source.sha256) && /^[a-f0-9]{64}$/.test(source.sha256)
  ).map(source => source.sha256))];
  return source_sha256s.length ? {decision_id: row.id, completed_at: row.recorded_at, source_sha256s,
    ...(target.kind === 'next_session' ? {session_day:target.session.day} : {})} : null;
}

export function openingResearch(db, event, now) {
  const target=announcementSession(event.published_at);
  return target?.kind==='premarket' ? researchProof(db,event,now,target,clock(target.session.open)) : null;
}

export function nextSessionResearch(db, event, now) {
  const target=announcementSession(event.published_at);
  if(target?.kind!=='next_session'||[event.effective_date,event.legal_effective_date,event.trading_date]
    .some(day=>day&&day<=target.session.day)) return null;
  return researchProof(db,event,now,target,sessionEntryCutoff(target.session));
}

// Queue ordering only. The entry policy still requires a complete pre-open
// decision, a qualifying original clock and all local checks.
export function researchFloor(at,{includeOvernight=false}={}) {
  const day=etDay(at), session=sessionsByDay.get(day);
  const start=clock(easternTime(day,'04:00:00'));
  if(session && at>=start && (at<clock(session.open)||includeOvernight&&at<sessionEntryCutoff(session))){
    const previous=sessions[sessions.indexOf(session)-1];
    return new Date(includeOvernight&&previous?clock(previous.close):start).toISOString();
  }
  return new Date(at-900_000).toISOString();
}

export function researchStillRelevant(published, now){
  const first=clock(published),at=clock(now),target=announcementSession(published);
  return first<=at&&(first>=clock(researchFloor(at))||
    target?.kind==='next_session'&&at<sessionEntryCutoff(target.session));
}

export function observedEntryDeadline(event) {
  if (event.status !== 'scheduled' || event.duplicate_of || event.implementation_conditions?.length ||
      event.checks?.announcement?.state === 'fail' || originalPublicationBlocker(event)) return null;
  const earliest = Math.min(clock(event.first_seen_at), clock(event.published_at));
  return event.publication_clock === 'timestamp' && Number.isFinite(earliest) ? new Date(earliest + 900_000).toISOString() : null;
}

// Only the pilot knows the configured cover reserve and the final entry cutoff.
// Keep the pre-open *research* boundary separate from the intraday clock.
export function displayTiming(event){
  const deadline=observedEntryDeadline(event);
  if (!deadline) {
    const blocker = event.status === 'scheduled' ? originalPublicationBlocker(event) : null;
    return {entry_deadline:null, ...(blocker ? {original_publication_blocker:blocker} : {})};
  }
  const target=announcementSession(event.published_at);
  if(!target)return {entry_deadline:null};
  const {session,kind}=target,published=clock(event.published_at);
  if(kind==='next_session'){
    const dates=[event.effective_date,event.legal_effective_date,event.trading_date].filter(Boolean);
    if(!dates.length||dates.some(day=>day<=session.day))return {entry_deadline:null};
    return {entry_session_day:session.day,next_session_open:session.open,entry_deadline:new Date(sessionEntryCutoff(session)).toISOString()};
  }
  if(kind==='premarket')
    return {entry_deadline:null,opening_research_due_before:new Date(clock(session.open)).toISOString()};
  const cutoff=sessionEntryCutoff(session);
  return {entry_deadline:published>=cutoff?null:new Date(Math.min(clock(deadline),cutoff)).toISOString()};
}

// Initial score timing comes from immutable decisions, never a later rescore.
export function decisionTiming(db,event,now=new Date().toISOString()){
 const received=Date.parse(event.first_seen_at);if(!Number.isFinite(received))return {first_analysis_at:null,first_scored_at:null,receipt_to_analysis_seconds:null,receipt_to_filters_seconds:null,first_scored_decision_id:null};
 const first=db.prepare('SELECT id,recorded_at FROM rs_decisions WHERE event_id=? AND recorded_at>=? AND recorded_at<=? ORDER BY recorded_at,id LIMIT 1').get(event.id,event.first_seen_at,now);
 const scored=db.prepare("SELECT id,recorded_at FROM rs_decisions WHERE event_id=? AND recorded_at>=? AND recorded_at<=? AND json_type(payload,'$.financials.score') IN ('integer','real') AND coalesce(json_extract(payload,'$.financials.signal_count'),0)>=3 AND json_extract(payload,'$.metadata_error') IS NULL ORDER BY recorded_at,id LIMIT 1").get(event.id,event.first_seen_at,now);
 const pass=db.prepare("SELECT recorded_at FROM rs_decisions WHERE event_id=? AND recorded_at>=? AND recorded_at<=? AND json_extract(payload,'$.result')='passes_screen' ORDER BY recorded_at,id LIMIT 1").get(event.id,event.first_seen_at,now);
 const seconds=row=>row?(Date.parse(row.recorded_at)-received)/1000:null;
 return {first_pass_at:pass?.recorded_at||null,first_analysis_at:first?.recorded_at||null,first_scored_at:scored?.recorded_at||null,receipt_to_analysis_seconds:seconds(first),receipt_to_filters_seconds:seconds(scored),first_scored_decision_id:scored?.id||null};
}
