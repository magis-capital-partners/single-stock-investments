// Snapshot-time research diagnostics. No broker/network access or strategy changes.
import {DAY, etDay} from './core.mjs';
import {brokerGates} from './execution-core.mjs';
import {PIPELINE_VERSION} from './pipeline-version.mjs';
import {decisionTiming, displayTiming, openingResearch, nextSessionResearch, researchFloor, researchStillRelevant} from './decision-timing.mjs';
import {financialAssessment} from './financial-assessment.mjs';
import {splitDiscoveryEvidence} from './split-discovery.mjs';
import {issuerHistoryQuery, reviewedPriorHistory, WATCHLIST} from './split-history.mjs';
const parse=r=>JSON.parse(r.payload),date=v=>Number.isFinite(Date.parse(v))?Date.parse(v):null;
export function operationalEvidence(db,now=new Date().toISOString(),{includeCandidates=true}={}){
 const state=key=>JSON.parse(db.prepare('SELECT value FROM rs_state WHERE key=?').get(key)?.value||'null'),day=etDay(now),runtime=state('shadow_runtime'),prepared=state('prepared_summary'),review=state('shadow_review_summary'),plan=review?.plan;
 const sources=db.prepare('SELECT * FROM rs_sources').all().map(s=>({...s,
   last_incident:state('source_incidents:'+s.id)?.at(-1)??null,age_seconds:date(s.last_success)===null?null:(date(now)-date(s.last_success))/1000}));
 const gaps=db.prepare('SELECT * FROM rs_source_gaps WHERE resolved_at IS NULL ORDER BY start_at').all(),failed=db.prepare("SELECT id,kind,error,created_at,updated_at FROM rs_jobs WHERE state='failed' ORDER BY created_at").all();
 const pendingAnalysis=db.prepare(`SELECT kind,created_at,
   coalesce(json_extract(payload,'$.requested_at'),json_extract(payload,'$.published_at')) AS published_at
   FROM rs_jobs WHERE state IN ('pending','queued','running') AND priority>=11
   AND kind IN ('filing','news','history','history_filing','rescore')
   AND max(julianday(created_at),coalesce(julianday(json_extract(payload,'$.requested_at')),0))<=julianday(?)
   AND julianday(coalesce(json_extract(payload,'$.requested_at'),json_extract(payload,'$.published_at')))>=julianday(?)
   ORDER BY created_at`).all(new Date(date(now)-120_000).toISOString(),
     researchFloor(date(now),{includeOvernight:true})).filter(row=>researchStillRelevant(row.published_at,now));
 const events=db.prepare('SELECT payload FROM rs_events WHERE first_seen_at>=? ORDER BY first_seen_at DESC').all(plan?.starts_at||'0000').map(parse),tracks=db.prepare("SELECT payload FROM rs_execution_tracks WHERE state<>'retrospective'").all().map(parse);
 // Historical cohorts grow independently of the current event count. Index once
 // so each candidate and eligibility check visits only that event's own tracks.
 const tracksByEvent=new Map();for(const track of tracks){let own=tracksByEvent.get(track.event_id);if(!own){own=[];tracksByEvent.set(track.event_id,own);}own.push(track);}
 const rates=db.prepare('SELECT payload FROM rs_borrow_observations WHERE day=? ORDER BY observed_at,id').all(day).map(parse),latest=new Map();for(const r of rates)if(['indicative','coverage'].includes(r.kind))latest.set(r.ticker,r);
 const universe=[...new Set(db.prepare('SELECT ticker FROM rs_events WHERE ticker IS NOT NULL').all().map(r=>r.ticker).filter(t=>/^[A-Z][A-Z0-9.-]{0,11}$/.test(t)))],quoted=universe.filter(t=>latest.get(t)?.status==='quoted');
 const entered=tracks.filter(t=>t.entry_shares>0),unique=new Map();for(const t of entered)if(!unique.has(t.event_id))unique.set(t.event_id,t);
 // Mirror the pilot's duplicate_records across scheduled actions. Preserve
 // both records and their own clocks, suppress only the later displayed window.
 const byIssuer=new Map(),duplicates=new Map();
 const actionDay=e=>[e.effective_date,e.legal_effective_date,e.trading_date]
  .filter(value=>/^\d{4}-\d{2}-\d{2}$/.test(value)).sort()[0];
 for(const event of [...events].sort((a,b)=>(a.first_seen_at||'~').localeCompare(b.first_seen_at||'~')||a.id.localeCompare(b.id))){
  if(event.status!=='scheduled'||!Number(event.cik)||event.synthetic_control||event.id.startsWith('synthetic-control:'))continue;
  const cik=Number(event.cik),day=actionDay(event),rows=byIssuer.get(cik)||[];
  const original=rows.find(r=>!r.day||!day||r.day===day);
  if(original)duplicates.set(event.id,original.id);
  rows.push({day,id:event.id});
  byIssuer.set(cik,rows);
 }
 // A matching exhibit explains a refusal. It cannot change either clock,
 // remove a blocker, or qualify a wire-only detection for trading.
 const approvals=new Set();
 for(const wire of events){
   const check=wire.issuer_release_check;
   if(check?.authorization_only&&check.representation==='sec_filed_issuer_release'&&
      check.original_clock_eligible===false&&check.sha256&&check.accession)
     approvals.add([wire.cik,wire.ticker,check.accession,check.sha256].join(':'));
 }
 const candidates=includeCandidates?events.map(event=>{
  const e=duplicates.has(event.id)?{...event,duplicate_of:duplicates.get(event.id)}:event;
  const own=tracksByEvent.get(e.id)||[],base=own.filter(t=>!t.policy_id.includes('_delay'));
  const timing=displayTiming(e),source=e.issuer_disclosure?.source;
  if(timing.original_publication_blocker&&source?.complete&&
     approvals.has([e.cik,e.ticker,source.accession,source.sha256].join(':')))
    timing.original_publication_blocker='Matched press release confirmed authorization only. Publication time for the final terms remains unverified.';
  return {
   id:e.id,cik:e.cik,ticker:e.ticker,company:e.company,status:e.status,ratio:e.ratio??null,
   completed_date:e.completed_date,duplicate_of:e.duplicate_of,
   effective_date:e.effective_date,legal_effective_date:e.legal_effective_date||null,trading_date:e.trading_date||null,
   implementation_conditions:e.implementation_conditions||[],result:e.result,
   published_at:e.published_at,publication_clock:e.publication_clock,first_seen_at:e.first_seen_at,analyzed_at:e.analyzed_at,
   source_to_receipt_seconds:e.source_delay_seconds??null,...decisionTiming(db,e,now),
   ...timing,opening_research:e.duplicate_of?null:openingResearch(db,e,now),
   session_research:e.duplicate_of?null:nextSessionResearch(db,e,now),
   checks:e.checks||{},financial_assessment:financialAssessment(e),financials:{score:e.financials?.score??null,
    signal_count:e.financials?.signal_count??0,period:e.financials?.period,status:e.financials?.status,
    source_profile_version:e.financials?.source_profile_version,evidence_revision:e.financials?.evidence_revision,
    source_sha256:e.financials?.source_sha256,issuer_financials:e.financials?.issuer_financials,
    input_states:e.financials?.inputs?Object.fromEntries(Object.entries(e.financials.inputs).map(([key,value])=>[key,value.status])):undefined,
    pre_revenue_shadow:e.financials?.pre_revenue_shadow,
    pending_financial_filing:e.financials?.pending_financial_filing},
   financial_transaction:e.financial_transaction,
   ordinal_min:e.ordinal_min,metadata_error:e.metadata_error,entered:own.some(t=>t.entry_shares>0),
   cohort_outcomes:base.map(t=>({policy_id:t.policy_id,lane:t.lane,state:t.state,reason:t.reason,gates:t.gates,
    entry_shares:t.entry_shares,remaining_shares:t.remaining_shares,pnl:t.pnl})),
   source_urls:(e.sources||[]).map(s=>({url:s.url,sha256:s.sha256})),
  };
 }):[];
 const staleSources=sources.filter(s=>s.age_seconds===null||s.age_seconds>(/^sec-(?:10|20|40)/.test(s.id)?plan?.financial_source_freshness_seconds||600:plan?.source_freshness_seconds||120));
 const eligibilityEvents=events.filter(e=>e.result==='passes_screen'&&date(now)-date(e.first_seen_at)<900000||(tracksByEvent.get(e.id)||[]).some(t=>t.remaining_shares>0));
 const eligibility=eligibilityEvents.map(e=>({event_id:e.id,ticker:e.ticker,...brokerGates(db.prepare('SELECT payload FROM rs_shadow_evidence WHERE event_id=?').all(e.id).map(parse),now,e)}));
 const exchange=state('public_market_status_health'),producer=exchange?.producer,producerAge=date(producer?.generated_at)===null?null:(date(now)-date(producer.generated_at))/1000,producerFresh=producerAge!==null&&producerAge>=0&&producerAge<=180&&['market_closed','partial_free_exchange_evidence','waiting_for_minute_boundary'].includes(producer.status);
 const producerClock=date(producer?.generated_at)===null?'unavailable':new Intl.DateTimeFormat('en-US',{timeZone:'America/New_York',month:'short',day:'numeric',hour:'numeric',minute:'2-digit',second:'2-digit',timeZoneName:'short'}).format(new Date(producer.generated_at)),producerLabel=typeof producer?.status==='string'?producer.status.replaceAll('_',' '):'unknown';
 const dependencies=[
  {id:'collection',status:runtime?.status==='running'&&date(now)-date(runtime.heartbeat_at)<=180000?'tracking':'blocked',detail:'Fresh collector heartbeat and checksum-bound checkpoint are required.'},
  {id:'announcement_coverage',status:gaps.length||staleSources.length?'blocked':'tracking',detail:`${gaps.length} unresolved intervals; ${staleSources.length} stale or unobserved sources.`,missing:gaps.map(g=>g.id)},
  {id:'document_analysis',status:failed.length||pendingAnalysis.length?'blocked':'tracking',
    detail:`${pendingAnalysis.length} entry-related jobs have waited at least two minutes. ${failed.length} terminal failures.`,
    delayed_jobs:pendingAnalysis.length,oldest_delayed_at:pendingAnalysis[0]?.created_at??null},
  {id:'prepared_financials',status:prepared?.complete_for_declared_universe?'classified':'blocked',detail:'Universe classification does not mean all issuers are scoreable. Per-company inputs and freshness still gate entry.',summary:prepared},
  {id:'quotes',status:runtime?.market_data?.quote_access==='received'?'observed_not_session_validated':'blocked',detail:'Mini selected-venue BBO; connection heartbeats do not prove fresh quotes.',market_data:runtime?.market_data},
  {id:'IBKR_public_borrow',status:quoted.length===universe.length&&universe.length?'observed_indications':'incomplete',detail:`${quoted.length}/${universe.length} resolved symbols have same-day indications; none imply an allocated locate.`},
  {id:'IBKR_account_eligibility',status:eligibility.length&&eligibility.every(g=>!g.reasons.some(r=>r.startsWith('ibkr_')))?'dated_evidence_observed':'evidence_required',detail:'Dated IBKR borrow allocation and margin evidence required per security. Public inventory and Flex account totals cannot grant hypothetical approvals.'},
  {id:'public_exchange_observer',status:producerFresh?'tracking':'blocked',detail:producer?`Public exchange observer: ${producerLabel}. Last check ${producerClock}. Recent checks do not establish short-sale clearance or broker approval.`:'Public exchange observer heartbeat is missing; no trading permission is inferred.',heartbeat_age_seconds:producerAge,producer},
  {id:'market_status',status:eligibility.length&&eligibility.every(g=>!g.reasons.some(r=>/ssr|halt/.test(r)))?'dated_evidence_observed':'evidence_required',detail:'Free Nasdaq Trader halt snapshots update once per minute. The daily SSR file proves positive carry-in restrictions only; absent symbols are not intraday clearance. Mini has no status schema. Missing status still blocks executable fills.',public_exchange:state('public_market_status_health')},
  {id:'forward_trading_evidence',status:entered.length?'review_fills_and_costs':'awaiting_qualifying_forward_signal',detail:'A quiet session cannot demonstrate profitability or announcement-to-fill execution.'},
 ];
 const splitDiscovery = includeCandidates ? splitDiscoveryEvidence(db,events,candidates,now) : null;
 const watchlist=includeCandidates?WATCHLIST.map(issuer=>{
  const saved=state('financial_score_cache:'+issuer.cik),score=saved?.score;
  const age=(date(day)-date(score?.period))/DAY;
  const history=issuerHistoryQuery(issuer.cik,day);
  const known=reviewedPriorHistory(db.prepare(history.sql).all(...history.args).map(parse),now);
  const latest=candidates.find(candidate=>candidate.cik===issuer.cik);
  const conflict=latest?.financials?.status==='financial_source_conflict'||score?.status==='financial_source_conflict';
  return {...issuer,financial_status:conflict?'financial_source_conflict':!score?.period||age<0||age>200?'stale_or_missing_period':score.status,
   financial_period:score?.period??null,financial_checked_at:saved?.computed_at??null,
   verified_prior_splits:new Set(known.filter(row=>row.verified).map(row=>row.effective_date)).size};
 }):[];
 return {schema:'reverse_split_operational_evidence.v1',details_complete:includeCandidates,split_discovery:splitDiscovery,watchlist,announcement_quotes:state('announcement_quote_summary'),generated_at:now,day,status:dependencies.some(d=>d.status==='blocked')?'needs_attention':'evidence_incomplete',pipeline_version:PIPELINE_VERSION,handoff_preparation:state('handoff_preparation'),source_recovery:db.prepare("SELECT key,value FROM rs_state WHERE key LIKE 'publisher_recovery:%'").all().map(r=>{const s=JSON.parse(r.value);return {gap_id:r.key.slice('publisher_recovery:'.length),version:s.version,status:s.status,page:s.page,discovered:s.discovered,pending_bodies:s.pending_bodies,coverage_complete:s.coverage_complete,proof:s.proof,error:s.error,observed_at:s.observed_at};}),repairs:db.prepare("SELECT key,value FROM rs_state WHERE key LIKE 'repair:%'").all().map(r=>({version:r.key.slice(7),...JSON.parse(r.value)})),eligibility,dependencies,sources,unresolved_gaps:gaps,failed_jobs:failed,repair:state('repair:document_readers.2026-11-09.v1'),borrow_daily:{universe:universe.length,observed:universe.filter(t=>latest.has(t)).length,quoted:quoted.length,missing:universe.filter(t=>!quoted.includes(t)),latest_pass:state('shadow_borrow_health'),flex:state('flex_borrow_health'),indications_are_not_locates:true},candidate_count:events.length,candidates,distinct_entered_events:unique.size,distinct_entered_companies:new Set(entered.map(t=>t.cik).filter(Boolean)).size,conditional_entries:entered.filter(t=>t.lane==='capacity').length,evidence_gated_entries:entered.filter(t=>t.lane==='executable').length,open_liabilities:entered.filter(t=>t.remaining_shares>0).map(t=>({id:t.id,ticker:t.ticker,remaining_shares:t.remaining_shares,stale_mark:t.mark_stale,action_unresolved:t.action_unresolved,pnl:t.pnl})),missing_cost_positions:entered.filter(t=>t.pnl?.complete_net_pnl==null).length,delayed_cohorts_registered:db.prepare("SELECT count(*) AS n FROM rs_execution_policies WHERE id LIKE '%_delay%s.v1'").get().n,daily_review:state('daily_operating_review:'+day),actual_broker_fills:0,actual_pnl:null,authority:'none',research_only:true,orders:0,broker_connections:0};
}
