-- CIK 0001509745 was Leap Therapeutics (LPTX) when the split took place.
-- The SEC annual report confirms completion. Nasdaq identifies the trading date.
INSERT OR IGNORE INTO rs_history(id,cik,effective_date,known_at,verified,payload)
VALUES(
 '1509745:2023-06-21','1509745','2023-06-21','2025-03-27T04:00:00.000Z',1,
 json_object(
  'cik','1509745','ticker','LPTX','effective_date','2023-06-21',
  'legal_effective_date','2023-06-20','first_adjusted_trading_date','2023-06-21',
  'ratio',10,'known_at','2025-03-27T04:00:00.000Z','verified',json('true'),
  'verification','reviewed_completed_primary_filing',
  'source_url','https://www.sec.gov/Archives/edgar/data/1509745/000141057825000454/0001410578-25-000454.txt',
  'source_sha256','dbb6183a7843c72f2426a42a6d620b12c01da79cc3652378122673a96c91b4a7',
  'source_filed_on','2025-03-26',
  'exchange_notice_url','https://www.nasdaqtrader.com/TraderNews.aspx?id=ECA2023-360',
  'legal_effective_source_url','https://leaptherapeutics.gcs-web.com/news-releases/news-release-details/leap-therapeutics-announces-reverse-stock-split',
  'source_locator','Note 1, Nature of Business, Basis of Presentation and Liquidity',
  'backfilled_at',strftime('%Y-%m-%dT%H:%M:%fZ','now')
 )
);

-- Re-evaluate current research at the actual run time and retain prior decisions.
INSERT OR IGNORE INTO rs_jobs(id,kind,payload,priority,created_at,updated_at)
SELECT 'history-rescore:cyph-2023:'||id,'rescore',
 json_object('id',id,'published_at',published_at),12,
 strftime('%Y-%m-%dT%H:%M:%fZ','now'),strftime('%Y-%m-%dT%H:%M:%fZ','now')
FROM rs_events
WHERE cik IN ('1509745','0001509745') AND result='needs_review'
 AND effective_date>=date('now') AND json_extract(payload,'$.status')='scheduled';
