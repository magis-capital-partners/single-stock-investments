// Daily and profile requests with only an event ID both read the *current*
// event and current evidence. Neither replays a historical decision. One
// persisted result can cover identical untouched requests that were waiting
// before the read. Retain each queue row and link it to the actual analysis.
export async function coverWaitingScores(env, row, result, started, finished) {
  if (!env.controlDB || env.DB === env.controlDB || row.kind !== 'rescore'
      || !/^(daily-rescore|financial-profile):/.test(row.id)
      || !result?.id || result.metadata_error
      || !/^[0-9a-f]{64}$/.test(result.financials?.source_sha256 || '')
      || row.payload !== JSON.stringify({id:result.id})
      || !(Date.parse(result.analyzed_at) >= started && result.analyzed_at <= finished)) return;
  // Local working SQLite only. Check both the successful job's ownership and
  // the saved event revision. An interrupted completion leaves extra work.
  await env.DB.prepare(`UPDATE rs_jobs SET state='superseded',token=NULL,lease_until=0,updated_at=?,error=?
    WHERE state='pending' AND kind='rescore' AND payload=? AND attempts=0 AND error IS NULL
      AND (id GLOB 'daily-rescore:*' OR id GLOB 'financial-profile:*')
      AND created_at<? AND updated_at<? AND available_at<=? AND token IS NULL
      AND EXISTS (SELECT 1 FROM rs_jobs done WHERE done.id=? AND done.state='complete'
                  AND done.token=? AND done.updated_at=?)
      AND EXISTS (SELECT 1 FROM rs_events WHERE id=? AND analyzed_at=?
                  AND json_extract(payload, '$.financials.source_sha256')=?
                  AND json_extract(payload, '$.metadata_error') IS NULL)`)
    .bind(finished, 'Covered by '+row.id+' at '+result.analyzed_at, row.payload,
      new Date(started).toISOString(),new Date(started).toISOString(),started,
      row.id,row.token,finished,result.id,result.analyzed_at,result.financials.source_sha256).run();
}
