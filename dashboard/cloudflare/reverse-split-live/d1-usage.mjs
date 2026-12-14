import {pathToFileURL} from 'node:url';

const QUERY = 'query Usage($account: string!, $day: Date!) { viewer { accounts(filter:{accountTag:$account}) { d1AnalyticsAdaptiveGroups(limit:10000,filter:{date_geq:$day,date_leq:$day}) { sum { rowsRead rowsWritten } } } } }';
const key = 'operations/d1-usage-v1.json';
// Cloudflare also uses 7500 for ordinary SQL errors.
export const quotaError = e => /exceeded D1.s free tier daily row (read|write) limit/i.test(e?.message || '');

export async function publishUsage({account, token, fetcher=fetch, now=Date.now()}) {
  if (!/^[a-f0-9]{32}$/.test(account || '') || !token) throw new Error('Missing usage credentials');
  const date = new Date(now).toISOString().slice(0,10);
  const headers = {'content-type':'application/json', authorization:'Bearer '+token};
  const base = 'https://api.cloudflare.com/client/v4';
  const response = await fetcher(base+'/graphql', {method:'POST',headers,signal:AbortSignal.timeout(15000),
    body:JSON.stringify({query:QUERY,variables:{account,day:date}})});
  if (!response.ok) throw new Error('D1 analytics HTTP '+response.status);
  const data = await response.json();
  const groups = data.data?.viewer?.accounts?.[0]?.d1AnalyticsAdaptiveGroups;
  if (data.errors?.length || !Array.isArray(groups) || groups.length>=10000) throw new Error('D1 analytics unavailable');
  const snapshot = {date, at:now, read:0, written:0};
  for (const group of groups) {
    const {rowsRead, rowsWritten} = group?.sum || {};
    if (![rowsRead, rowsWritten].every(v => Number.isSafeInteger(v) && v >= 0)) throw new Error('Incomplete D1 analytics');
    snapshot.read += rowsRead;
    snapshot.written += rowsWritten;
  }
  // Share only aggregate counters. Pages never has to hold an API credential.
  const saved = await fetcher(base+'/accounts/'+account+'/r2/buckets/single-stock-reverse-splits-evidence/objects/'+key,
    {method:'PUT',headers,body:JSON.stringify(snapshot),signal:AbortSignal.timeout(15000)});
  if (!saved.ok) throw new Error('D1 snapshot HTTP '+saved.status);
  await saved.arrayBuffer();
  console.log(JSON.stringify({event:'d1_account_usage',...snapshot}));
  return snapshot;
}

// Allowances for one seed and the lease checks between refreshes. The caller
// retains its last R2 queue checkpoint when a refresh is deferred.
export function financialBudget({account,token,now=Date.now,report=publishUsage}={}) {
  let last;
  return async () => {
    const at = now();
    if (!last || at-last.at >= 180000 || last.date!==new Date(at).toISOString().slice(0,10)) {
      try { last = await report({account,token,now:at}); }
      catch { return 'analytics_unavailable'; }
    }
    if (last.read+2500 >= 3500000 || last.written+100 >= 70000) return 'daily_reserve';
    return null;
  };
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  await publishUsage({account:process.env.CLOUDFLARE_ACCOUNT_ID,token:process.env.CLOUDFLARE_API_TOKEN});
}
