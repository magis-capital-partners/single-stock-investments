// Project only source dates and counts. Never forward the private operations
// report or the ids, payloads and error strings of its individual jobs.
export function sourceHealth(ops,stateAt) {
  if(ops?.schema!=='reverse_split_operational_evidence.v1'||ops.details_complete!==true||
     !Array.isArray(ops.sources)||!ops.sources.length||
     !Array.isArray(ops.unresolved_gaps)||!Array.isArray(ops.failed_jobs))return null;
  const gaps=new Map();
  for(const {source_id,start_at} of ops.unresolved_gaps){
    const item=gaps.get(source_id)||{source_id,count:0,oldest:start_at};
    item.count++;
    if(start_at<item.oldest)item.oldest=start_at;
    gaps.set(source_id,item);
  }
  const sources=ops.sources.map(({id,kind,status,last_attempt,last_success,watermark,failures,next_attempt,coverage_gap,items})=>
    ({id,kind,status,last_attempt,last_success,watermark,failures,next_attempt,coverage_gap:gaps.has(id)?1:coverage_gap,items}));
  const jobs=ops.failed_jobs.length?[{state:'failed',count:ops.failed_jobs.length,
    oldest:ops.failed_jobs.map(j=>j.created_at).sort()[0]}]:[];
  const healthy=!jobs.length&&!gaps.size&&sources.every(s=>s.status==='healthy'&&
    s.failures===0&&!s.coverage_gap&&Number.isFinite(Date.parse(s.last_success)));
  return {source_snapshot:'operations',state_at:stateAt,
    status:healthy?'healthy':'degraded',sources,unresolved_source_gaps:[...gaps.values()],jobs,
    job_scope:'failures_only'};
}
