import {easternTime, etDay, POLICY} from './core.mjs';
import {sessions} from './shadow-core.mjs';

const sessionsByDay = new Map(sessions.map(session => [session.day, session]));
const clock = value => Date.parse(value ?? '');
const terms = row => [row.cik, row.ticker, row.ratio, row.effective_date, row.legal_effective_date, row.trading_date];
const primary = new Set(['complete_submission', 'official_primary_report_and_exhibits', 'original_release']);

function passed(row) {
  return row.status === 'scheduled' && row.result === 'passes_screen' && !row.metadata_error &&
    !row.implementation_conditions?.length && !row.multiple_securities &&
    row.financials?.status !== 'financial_source_conflict' &&
    row.checks?.fundamentals?.reason !== 'financial_source_conflict' &&
    Number.isFinite(row.financials?.score) && row.financials.score >= POLICY.minimum_score &&
    Number.isInteger(row.financials?.signal_count) && row.financials.signal_count >= POLICY.minimum_signals &&
    ['announcement', 'repeat', 'fundamentals', 'timing'].every(key => row.checks?.[key]?.state === 'pass');
}

export function openingResearch(db, event, now) {
  if (event.publication_clock !== 'timestamp' || !Number.isFinite(clock(event.published_at)) || !passed(event)) return null;
  const day = etDay(event.published_at), session = sessionsByDay.get(day), received = clock(event.first_seen_at);
  if (!session ||
      !(clock(event.published_at) >= clock(easternTime(day, '04:00:00')) &&
        clock(event.published_at) < clock(session.open) && received < clock(session.open))) return null;

  // The last decision at the cutoff wins, including a conflict that followed a pass.
  const row = db.prepare(`SELECT id,recorded_at,payload FROM rs_decisions WHERE event_id=? AND policy=?
    AND julianday(recorded_at)>=julianday(?) AND julianday(recorded_at)<julianday(?) AND julianday(recorded_at)<=julianday(?)
    ORDER BY julianday(recorded_at) DESC,id DESC LIMIT 1`)
    .get(event.id, POLICY.id, event.first_seen_at, session.open, now);
  if (!row) return null;
  const prior = JSON.parse(row.payload);
  if (!passed(prior) || JSON.stringify(terms(prior)) !== JSON.stringify(terms(event))) return null;
  const currentHashes = new Set((event.sources ?? []).map(source => source.sha256));
  const source_sha256s = [...new Set((prior.sources ?? []).filter(source =>
    primary.has(source.representation) && currentHashes.has(source.sha256) && /^[a-f0-9]{64}$/.test(source.sha256)
  ).map(source => source.sha256))];
  return source_sha256s.length ? {decision_id: row.id, completed_at: row.recorded_at, source_sha256s} : null;
}

// Queue ordering only. The entry policy still requires a complete pre-open
// decision, a qualifying original clock and all local checks.
export function researchFloor(at) {
  const day=etDay(at), session=sessionsByDay.get(day);
  const start=clock(easternTime(day,'04:00:00'));
  return new Date(session && at>=start && at<clock(session.open) ? start : at-900_000).toISOString();
}

export function observedEntryDeadline(event) {
  if (event.status !== 'scheduled' || event.duplicate_of || event.implementation_conditions?.length ||
      event.checks?.announcement?.state === 'fail') return null;
  const earliest = Math.min(clock(event.first_seen_at), clock(event.published_at));
  return event.publication_clock === 'timestamp' && Number.isFinite(earliest) ? new Date(earliest + 900_000).toISOString() : null;
}

// Only the pilot knows the configured cover reserve and the final entry cutoff.
// Keep the pre-open *research* boundary separate from the intraday clock.
export function displayTiming(event){
  const deadline=observedEntryDeadline(event);
  if(!deadline)return {entry_deadline:null};
  const day=etDay(event.published_at),session=sessionsByDay.get(day),published=clock(event.published_at);
  if(!session||published<clock(easternTime(day,'04:00:00'))||published>=clock(session.close))
    return {entry_deadline:null};
  if(published<clock(session.open))
    return {entry_deadline:null,opening_research_due_before:new Date(clock(session.open)).toISOString()};
  const cutoff=clock(easternTime(day,'15:30:00'));
  return {entry_deadline:published>=cutoff?null:new Date(Math.min(clock(deadline),cutoff,clock(session.close))).toISOString()};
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
