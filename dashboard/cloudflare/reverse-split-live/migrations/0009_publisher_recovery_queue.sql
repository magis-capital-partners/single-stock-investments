-- Each legacy job scanned the same open intervals. Preserve its row and
-- retire redundant pending work. The interval records and proofs are intact.
UPDATE rs_jobs SET state='superseded', token=NULL, lease_until=0
WHERE kind='publisher_recovery' AND id LIKE 'publisher-recovery:v3:%'
 AND state IN ('pending','queued');
