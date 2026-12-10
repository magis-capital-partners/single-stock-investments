-- The old identity lookup reported archive timeouts as a terms mismatch.
-- Give affected reviewed publisher jobs one run with the new SEC identity path.
UPDATE rs_jobs
SET state='pending', attempts=0, available_at=0, lease_until=0, token=NULL, error=NULL
WHERE kind='news'
 AND id LIKE 'reviewed-split-replay:%'
 AND json_type(payload,'$.reviewed_replay')='object'
 AND json_extract(payload,'$.recovery_bundle_sha256') IS NOT NULL
 AND state IN ('pending','failed')
 AND error='Reviewed replay terms or issuer do not match the primary source'
 AND NOT EXISTS (
  SELECT 1 FROM rs_state WHERE key='repair:reviewed_publisher_identity_retry.v1'
 );

INSERT OR IGNORE INTO rs_state(key,value,updated_at)
VALUES('repair:reviewed_publisher_identity_retry.v1','true',strftime('%Y-%m-%dT%H:%M:%fZ','now'));
