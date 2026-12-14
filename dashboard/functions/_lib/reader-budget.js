import { privateJson } from "./auth.js";

// Only published, viewer-independent responses can enter the private cache.
// Never store session data, drafts, source documents, reviews or raw filters.
const ESTIMATES = new Map(Object.entries({
  letters: 180000, workspace: 200000, ticker: 180000, ideas: 300000,
  funds: 180000, search: 160000, archive: 25000,
}));
const MAX_READS = 3500000, MAX_WRITES = 70000;
const SIGNAL = "operations/d1-usage-v1.json";
const LEDGER = "fund-letters/reader-v1/reservations.json";
export const guardedReader = (env, action) => Boolean(env?.RS_PILOT_EVIDENCE) && ESTIMATES.has(action);
const LAG = 10 * 60000;
const day = time => new Date(time).toISOString().slice(0, 10);
const quota = error => /exceeded D1.s free tier daily row (read|write) limit/i.test(String(error?.message || error));
const deferred = () => privateJson({ error: "This view needs an archive refresh. The daily database reserve is protected. Try a previously opened view or return after the next UTC reset." }, 503);

async function load(bucket, key) {
  const object = await bucket.get(key);
  return object ? object.json() : null;
}

// The snapshot comes from account analytics, outside D1. Hold estimated rows
// until the request completes, then its actual cost until analytics catches up.
// Conditional R2 writes serialize reservations across simultaneous Pages isolates.
async function update(bucket, fn) {
  for (let attempt=0; attempt<4; ++attempt) {
    const old = await bucket.get(LEDGER);
    const state = old ? await old.json() : { entries: [] };
    if (!fn(state)) return false;
    const onlyIf = old ? { etagMatches: old.etag } : { etagDoesNotMatch: "*" };
    if (await bucket.put(LEDGER, JSON.stringify(state), { onlyIf })) return true;
  }
  return false;
}

export function validUsage(s, now) {
  return s?.date === day(now) && Number.isSafeInteger(s.at) && s.at <= now &&
    now-s.at <= 45*60000 && day(s.at) === s.date &&
    [s.read, s.written].every(n => Number.isSafeInteger(n) && n>=0);
}

async function reserve(env, action, id, now) {
  const s = await load(env.RS_PILOT_EVIDENCE, SIGNAL);
  if (!validUsage(s, now)) return false;
  return update(env.PRIVATE_ARTIFACTS, state => {
    if (state.blocked === day(now) || state.at > s.at) return false;
    state.at = s.at;
    state.entries = state.entries.filter(item => item.at >= s.at-LAG);
    const used = state.entries.reduce((sum,item) => sum+item.rows, 0);
    const rows = Math.max(ESTIMATES.get(action), ...state.entries.filter(e => e.action === action).map(e => e.rows));
    if (s.written >= MAX_WRITES || s.read+used+rows >= MAX_READS || state.entries.length>=256) return false;
    state.entries.push({ id, action, at: now, rows });
    return true;
  });
}

async function settle(bucket, id, usage, exhausted) {
  return update(bucket, state => {
    const item = state.entries.find(entry => entry.id === id);
    if (item && usage.measured && !usage.failed) {
      item.rows = usage.read;
      item.at = Date.now();
    }
    if (exhausted) state.blocked = day(Date.now());
    return true;
  });
}

function metered(db, usage) {
  // The reader issues SELECTs only. D1 first() omits response metadata.
  return { prepare(sql) {
    return { bind(...args) {
      const execute = async () => {
        const result = await db.prepare(sql).bind(...args).all();
        usage.queries++;
        if (!Number.isSafeInteger(result.meta?.rows_read)) usage.measured = false;
        else usage.read += result.meta.rows_read;
        return result;
      };
      return { all: execute, first: async () => (await execute()).results?.[0] ?? null };
    }};
  }};
}

async function cacheAddress(params, role, env) {
  const sorted = new URLSearchParams(params);
  sorted.sort();
  const data = JSON.stringify([env.FUND_LETTERS_DB ? "dedicated" : "main", role, sorted.toString()]);
  const bytes = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(data));
  const hash = Array.from(new Uint8Array(bytes), x => x.toString(16).padStart(2,"0")).join("");
  // Bound the private cache to 512 replaceable slots. Check the full hash on read.
  return { hash, key: "fund-letters/reader-v1/pages/"+(parseInt(hash.slice(0,4),16)%512)+".json" };
}

async function epoch(db) {
  const { results } = await db.prepare("SELECT key,value FROM fl_settings WHERE key IN ('reader_epoch','entity_resolver','idea_themes','dedicated_database_required') ORDER BY key").bind().all();
  if (results.some(row => row.key === "dedicated_database_required")) throw new Error("The dedicated Fund Letters database binding is required");
  return results.some(row => row.key === "reader_epoch" && row.value) ? JSON.stringify(results) : null;
}

export async function readPublished({ env, db, action, params, role }, render) {
  if (!ESTIMATES.has(action)) return render(db);
  const usage = { read: 0, queries: 0, measured: true };
  const guarded = guardedReader(env, action);
  const bucket = env.PRIVATE_ARTIFACTS;
  let id, exhausted = false, status = "uncached";
  const select = metered(db, usage);
  try {
    if (!guarded) return await render(select);
    if (!bucket?.put || !bucket?.get) return deferred();
    if ((await load(bucket, LEDGER))?.blocked === day(Date.now())) {
      status = "exhausted";
      return deferred();
    }
    const version = await epoch(select);
    const {hash,key} = await cacheAddress(params, role, env);
    const now = Date.now();
    const cached = version && await load(bucket,key).catch(() => null);
    if (cached?.hash === hash && cached.version === version && cached.at <= now && now-cached.at < 7*86400000) {
      status = "hit";
      return privateJson({...cached.value, archive_cached_at: new Date(cached.at).toISOString()});
    }
    const reservation = crypto.randomUUID();
    if (!await reserve(env, action, reservation, now).catch(() => false)) {
      status = "deferred";
      return deferred();
    }
    id = reservation;
    status = "miss";
    const response = await render(select);
    if (response.ok && version && await epoch(select) === version) {
      const value = await response.clone().json();
      const body = JSON.stringify({hash,version,at:now,value});
      if (body.length <= 750000) await bucket.put(key,body).catch(() => {});
    }
    return response;
  } catch (error) {
    usage.failed = true;
    exhausted = quota(error);
    if (exhausted) {
      status = "exhausted";
      return deferred();
    }
    throw error;
  } finally {
    if (id || (guarded && bucket && exhausted)) await settle(bucket,id,usage,exhausted).catch(() => {});
    console.log(JSON.stringify({event:"fund_letters_d1", action, status, queries:usage.queries,
      rows_read:usage.measured ? usage.read : null, quota:exhausted}));
  }
}
