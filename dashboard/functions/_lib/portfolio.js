import { requireDatabase } from "./http.js";
import { normalizeMatches, rememberContracts } from "./contracts.js";
import { RS_SYSTEM, applyOperatorHoldPins, drewSymbolsFromSleeveRows, lsUniverseSymbols, michaelResidualPositions } from "./owner_residual.js";

const DECIMAL = /^-?[0-9]+(?:\.[0-9]+)?$/;
const OWNERS = new Set(["all", "drew", "michael", "unallocated"]);
// Every non-base position names how it was translated, and the set is closed so a
// new source cannot arrive unreviewed.
//
//   identity                   same-currency row, rate 1
//   ibkr_flex_rate             fxRateToBase, stated per row by Flex; preferred,
//                              and the only source once the collector is gone
//   ibkr_exchange_rate         the rate IBKR states for the currency (Gateway)
//   ibkr_portfolio_translation inferred from marketValue / (position x price),
//                              usable only when that ratio is not ~1
//   fx_unavailable             an honest failure: null rate, degraded quality
const FX_SOURCES = new Set([
  "identity", "ibkr_flex_rate", "ibkr_exchange_rate", "ibkr_portfolio_translation", "fx_unavailable",
]);
const DEGRADED_QUALITY = new Set(["estimated", "unknown"]);

function hex(bytes) {
  return [...bytes].map((value) => value.toString(16).padStart(2, "0")).join("");
}

// Signing domains. An undomained signature covers "<ts>\n<nonce>\n<body>"
// (every existing route). A domained one covers "<domain>\n<ts>\n<nonce>\n<body>".
// Because the timestamp must be exactly ten digits and a domain must start with
// a letter, the two message shapes can never coincide: a domained signature
// fails every undomained check and vice versa, whatever body is attached.
const SIGNING_DOMAIN = /^[a-z][a-z_]{0,31}$/;

export async function verifyPortfolioHmac(request, env, body, { domain = null } = {}) {
  if (domain !== null && !SIGNING_DOMAIN.test(String(domain))) throw new Error("Invalid signing domain");
  const expected = String(env?.PORTFOLIO_INGEST_TOKEN || "");
  const timestamp = request.headers.get("x-portfolio-timestamp") || "";
  const nonce = request.headers.get("x-portfolio-nonce") || "";
  const supplied = (request.headers.get("x-portfolio-signature") || "").toLowerCase();
  const seconds = Number(timestamp);
  if (expected.length < 32 || !/^\d{10}$/.test(timestamp) || !/^[a-f0-9]{32}$/.test(nonce)
      || !/^[a-f0-9]{64}$/.test(supplied) || !Number.isFinite(seconds)
      || Math.abs(Date.now() / 1000 - seconds) > 300) return false;
  const encoder = new TextEncoder();
  const key = await crypto.subtle.importKey("raw", encoder.encode(expected), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const prefix = encoder.encode(`${domain ? `${domain}\n` : ""}${timestamp}\n${nonce}\n`);
  const message = new Uint8Array(prefix.byteLength + body.byteLength);
  message.set(prefix);
  message.set(new Uint8Array(body), prefix.byteLength);
  const computed = hex(new Uint8Array(await crypto.subtle.sign("HMAC", key, message)));
  const left = encoder.encode(computed);
  const right = encoder.encode(supplied);
  let difference = left.length ^ right.length;
  for (let i = 0; i < Math.min(left.length, right.length); i += 1) difference |= left[i] ^ right[i];
  return difference === 0 ? { timestamp, nonce } : false;
}

export function requirePrivateArchive(env) {
  if (!env?.PRIVATE_ARTIFACTS) throw new Error("Missing required R2 binding: PRIVATE_ARTIFACTS");
  return env.PRIVATE_ARTIFACTS;
}

export function validateAccountSnapshot(payload) {
  if (payload?.schema_version !== "account_snapshot.v1" || !payload.source_run_id
      || !payload.account_alias || !payload.as_of || typeof payload.complete !== "boolean"
      || !/^[A-Z]{3}$/.test(payload.base_currency || "")
      || !Array.isArray(payload.account_values) || !Array.isArray(payload.positions)) {
    throw new TypeError("Invalid account_snapshot.v1 envelope");
  }
  for (const row of payload.positions) {
    if (!Number.isInteger(row.conid) || row.conid <= 0 || !row.symbol || !row.sec_type
        || !row.currency || row.base_currency !== payload.base_currency
        || !["shares", "contracts", "units", "cash"].includes(row.quantity_unit)
        || !DECIMAL.test(String(row.quantity))
        || (row.account_alias && row.account_alias !== payload.account_alias)) {
      throw new TypeError("Invalid canonical position row");
    }
    const nativeCurrency = row.native_currency || row.currency;
    if (nativeCurrency !== payload.base_currency && row.market_value != null) {
      // A non-base row must still state both sides of the translation and name its
      // source, so nothing can be silently mixed into base totals.
      if (!DECIMAL.test(String(row.market_value_native)) || !DECIMAL.test(String(row.market_value_base))
          || !FX_SOURCES.has(row.fx_source)) {
        throw new TypeError("Non-base position is missing explicit native/base FX fields");
      }
      // The rate itself may be genuinely underivable: IBKR implies it from
      // marketValue/marketPrice, and a zero mark (no market-data permission on the
      // listing venue, a halted name) or a flat row makes that ratio indeterminate.
      // That is a property of one position, so it degrades that row's quality
      // instead of failing the envelope -- OPERATIONS.md requires an incomplete
      // account to stay visible, "never an empty account".
      if (row.fx_source !== "fx_unavailable"
          && (!DECIMAL.test(String(row.fx_rate_to_base)) || !row.fx_as_of)) {
        throw new TypeError("Non-base position declares an FX source without a usable rate");
      }
      // A flat row is zero on both sides, so there is no exposure to misstate and no
      // rate to miss; only a position carrying value has to admit it is estimated.
      const carriesValue = Number(row.market_value_native) !== 0 || Number(row.market_value_base) !== 0;
      if (row.fx_source === "fx_unavailable" && carriesValue && !DEGRADED_QUALITY.has(row.quality)) {
        throw new TypeError("Untranslated non-base position must be marked estimated or unknown");
      }
    }
  }
  for (const row of payload.open_orders || []) {
    if (!Number.isInteger(row.order_id) || (row.ownership && !["hub", "foreign", "legacy"].includes(row.ownership))) {
      throw new TypeError("Invalid broker open-order row");
    }
  }
  return payload;
}

const STRATEGY_PRODUCERS = new Set(["spx_0dte", "ls_risk", "ls_bucket5_live", "ls_bucket5_product"]);

export function validateStrategySnapshot(payload) {
  if (payload?.schema_version !== "strategy_snapshot.v1" || !payload.producer
      || !STRATEGY_PRODUCERS.has(payload.producer) || !payload.source_run_id || !payload.as_of
      || typeof payload.complete !== "boolean" || !Array.isArray(payload.rows)) {
    throw new TypeError("Invalid strategy_snapshot.v1 envelope");
  }
  for (const row of payload.rows) {
    if (!row?.row_id || !row.reconciliation_role || !row.exposure_basis) {
      throw new TypeError("Invalid strategy snapshot row");
    }
    if (payload.producer === "ls_bucket5_product" && (row.reconciliation_role !== "research_only" || row.conid)) {
      throw new TypeError("B5 product snapshot cannot broker-reconcile");
    }
    if (payload.producer === "ls_bucket5_live" && row.bucket !== "B5") {
      throw new TypeError("live B5 snapshot leaked a non-B5 row");
    }
  }
  return payload;
}

export function validateAllocationProjection(payload) {
  if (payload?.schema_version !== "allocation_projection.v1" || !payload.projection_id
      || !payload.source_run_id || !payload.account_alias || !payload.as_of
      || !Array.isArray(payload.allocations) || !Array.isArray(payload.cash_events) || !Array.isArray(payload.reconciliation_breaks)
      || !Array.isArray(payload.order_events)) throw new TypeError("Invalid allocation_projection.v1 envelope");
  return payload;
}

export function validateFlexEod(payload) {
  if (payload?.schema_version !== "flex_eod.v1" || !payload.source_run_id || !payload.account_alias
      || !/^\d{4}-\d{2}-\d{2}$/.test(payload.session_date || "") || !payload.as_of
      || !Array.isArray(payload.positions) || !Array.isArray(payload.trades)
      || !Array.isArray(payload.cash_transactions) || !Array.isArray(payload.nav_rows)) {
    throw new TypeError("Invalid flex_eod.v1 envelope");
  }
  return payload;
}

export async function sha256Hex(bytes) {
  return hex(new Uint8Array(await crypto.subtle.digest("SHA-256", bytes)));
}

export async function reserveNonce(db, nonce) {
  // Replay protection only. Do not prune here: the command poller hits claim/
  // publish every ~15s, and a time-range DELETE without idx_portfolio_nonce_received
  // full-scans the table (~4–6k rows each). That alone burned ~26M free-tier row
  // reads/day and exhausted the quota before midnight UTC. Retention is owned by
  // prune_cloudflare_d1.py on deploy (and migration 0016 indexes received_at).
  const result = await db.prepare("INSERT OR IGNORE INTO portfolio_ingest_nonces(nonce) VALUES (?)").bind(nonce).run();
  return Number(result.meta?.changes || 0) === 1;
}

export async function storeAccountSnapshot(env, payload, bytes) {
  const db = requireDatabase(env);
  const archive = requirePrivateArchive(env);
  const digest = await sha256Hex(bytes);
  const ownership = validateSnapshotOwnership(payload);
  if (!ownership && payload.complete && payload.completeness?.feed === 'flex_eod') {
    const current = await db.prepare("SELECT completeness_json FROM portfolio_source_runs WHERE source='ibkr' AND complete=1 AND account_alias=? ORDER BY as_of DESC, received_at DESC, rowid DESC LIMIT 1").bind(payload.account_alias).first();
    if (parseCompleteness(current?.completeness_json).ownership_required) throw new TypeError("Verified lot ownership cannot be replaced by a legacy snapshot");
  }
  const objectKey = `portfolio/account/${payload.account_alias}/${payload.as_of.slice(0, 10)}/${payload.source_run_id}.json`;
  const existing = await db.prepare("SELECT content_sha256 FROM portfolio_source_runs WHERE source_run_id=?").bind(payload.source_run_id).first();
  if (existing) {
    if (existing.content_sha256 !== digest) throw new TypeError("source_run_id reused with different content");
    return { duplicate: true, object_key: objectKey };
  }
  await archive.put(objectKey, bytes, { httpMetadata: { contentType: "application/json" }, customMetadata: { schema: payload.schema_version, sha256: digest } });
  const statements = [
    db.prepare(`INSERT INTO portfolio_source_runs
      (source_run_id,schema_version,source,account_alias,as_of,complete,completeness_json,content_sha256,object_key)
      VALUES (?,?,?,?,?,?,?,?,?)`).bind(payload.source_run_id, payload.schema_version, "ibkr", payload.account_alias, payload.as_of, payload.complete ? 1 : 0, JSON.stringify(payload.completeness || {}), digest, objectKey),
  ];
  for (const row of payload.account_values) {
    if (!DECIMAL.test(String(row.value))) throw new TypeError(`Invalid account value ${row.tag}`);
    statements.push(db.prepare(`INSERT INTO portfolio_account_values
      (source_run_id,tag,currency,segment,model_code,value_decimal,source,as_of) VALUES (?,?,?,?,?,?,?,?)`)
      .bind(payload.source_run_id, row.tag, row.currency || "", row.segment || "", row.model_code || "", String(row.value), row.source, row.as_of));
  }
  for (const row of payload.positions) {
    statements.push(db.prepare(`INSERT INTO portfolio_positions
      (source_run_id,account_alias,conid,model_code,symbol,local_symbol,description,sec_type,currency,exchange_name,expiry,
       strike_decimal,right_code,multiplier_decimal,quantity_decimal,average_cost_decimal,mark_decimal,market_value_decimal,
       unrealized_pnl_decimal,realized_pnl_decimal,daily_pnl_decimal,source,quality,as_of,quantity_unit,base_currency,
       native_currency,fx_rate_to_base_decimal,fx_as_of,fx_source,average_cost_native_decimal,mark_native_decimal,
       market_value_native_decimal,market_value_base_decimal,unrealized_pnl_base_decimal,realized_pnl_base_decimal,daily_pnl_base_decimal)
      VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)`).bind(
      payload.source_run_id, payload.account_alias, row.conid, row.model_code || "", row.symbol, row.local_symbol || null,
      row.description || null, row.sec_type, row.currency, row.exchange || null, row.expiry || null, row.strike || null,
      row.right || null, row.multiplier || null, String(row.quantity), row.average_cost ?? null, row.mark ?? null,
      row.market_value ?? null, row.unrealized_pnl ?? null, row.realized_pnl ?? null, row.daily_pnl ?? null,
      row.source, row.quality || "unknown", row.as_of,
      row.quantity_unit, payload.base_currency, row.native_currency || row.currency, row.fx_rate_to_base ?? null,
      row.fx_as_of ?? null, row.fx_source ?? null, row.average_cost_native ?? row.average_cost ?? null,
      row.mark_native ?? row.mark ?? null, row.market_value_native ?? null, row.market_value_base ?? row.market_value ?? null,
      row.unrealized_pnl_base ?? row.unrealized_pnl ?? null, row.realized_pnl_base ?? row.realized_pnl ?? null,
      row.daily_pnl_base ?? row.daily_pnl ?? null,
    ));
  }
  for (const row of payload.open_orders || []) {
    statements.push(db.prepare(`INSERT INTO portfolio_broker_orders
      (source_run_id,account_alias,client_id,order_id,perm_id,conid,symbol,action,order_type,total_quantity_decimal,limit_price_decimal,tif,status,order_ref,ownership,parent_id,oca_group,as_of)
      VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)`).bind(
      payload.source_run_id, payload.account_alias, row.client_id ?? null, row.order_id, row.perm_id ?? null,
      row.conid ?? null, row.symbol || null, row.action || null, row.order_type || null, row.total_quantity ?? null,
      row.limit_price ?? null, row.tif || null, row.status || null, row.order_ref || null, row.ownership || "foreign",
      row.parent_id ?? null, row.oca_group || null, row.as_of || payload.as_of,
    ));
  }
  const latestAccountRun = `SELECT source_run_id FROM portfolio_source_runs
    WHERE source='ibkr' AND complete=1 AND account_alias=? ORDER BY as_of DESC, received_at DESC, rowid DESC LIMIT 1`;
  if (ownership) {
    // Record every verified projection. Refresh active allocations in the
    // same transaction only if this snapshot became the latest complete run.
    // Match loadPortfolio's receipt ordering when a correction shares its as_of.
    const projectionId = `${payload.source_run_id}:ownership`;
    statements.push(
      db.prepare(`DELETE FROM portfolio_allocations WHERE account_alias=? AND (${latestAccountRun})=?`)
        .bind(payload.account_alias, payload.account_alias, payload.source_run_id),
      db.prepare("INSERT INTO portfolio_allocation_projections VALUES (?,?,?,?,?,?,CURRENT_TIMESTAMP)")
        .bind(projectionId, payload.source_run_id, payload.account_alias, payload.as_of, digest, objectKey),
    );
    const rows = ownership.allocations.map(row => [row.conid, row.model_code || "", row.owner,
      row.strategy, row.quantity_decimal, row.confidence]);
    statements.push(db.prepare(`INSERT INTO portfolio_allocations
      (allocation_id,account_alias,conid,model_code,owner,strategy,bucket,quantity_decimal,confidence,effective_at,ended_at)
      SELECT ? || ':' || key, ?, json_extract(value,'$[0]'), json_extract(value,'$[1]'),
        json_extract(value,'$[2]'), json_extract(value,'$[3]'), NULL, json_extract(value,'$[4]'),
        json_extract(value,'$[5]'), ?, NULL
      FROM json_each(?) WHERE (${latestAccountRun})=?`).bind(
      projectionId, payload.account_alias, payload.as_of, JSON.stringify(rows), payload.account_alias, payload.source_run_id));
  }
  await db.batch(statements);
  // Every position seeds the contract cache. This is what makes the order
  // ticket's symbol box useful without asking IBKR anything: the account's own
  // holdings are the contracts most likely to be traded again, and remembering
  // them here means the box still answers on a weekend, when `ibc.service` is
  // legitimately down and no live lookup can resolve.
  //
  // It is seeded *after* the batch above has durably committed the source run
  // and every position, and it is not broker truth -- the hub re-qualifies at
  // preview time regardless, so a missing row costs a redundant qualify, not a
  // wrong order. Throwing here therefore reports a fully successful ingest as
  // HTTP 500, which is how the Flex publisher spent 2026-08-27..2026-09-09
  // exiting 1 and failing its systemd unit every night while its rows landed
  // correctly every night. Degrade the cache, never the snapshot; the count and
  // any error ride back in the response so a silent cache stays impossible.
  let contractsCached = 0;
  let contractCacheError = null;
  try {
    if (ownership) {
      const latest = await db.prepare(latestAccountRun).bind(payload.account_alias).first();
      if (latest?.source_run_id !== payload.source_run_id) {
        return { duplicate: false, object_key: objectKey, contracts_cached: 0 };
      }
    }
    contractsCached = await rememberContracts(db, normalizeMatches(payload.positions.map((row) => ({
      conid: row.conid, symbol: row.symbol, local_symbol: row.local_symbol,
      sec_type: row.sec_type, currency: row.currency, exchange: row.exchange,
      trading_class: row.trading_class, expiry: row.expiry, strike: row.strike,
      right: row.right, multiplier: row.multiplier, description: row.description,
    })), payload.positions.length), "position");
  } catch (error) {
    contractCacheError = error instanceof Error ? error.message : String(error);
    console.error(JSON.stringify({
      message: "contract cache seeding failed; snapshot already committed",
      source_run_id: payload.source_run_id, error: contractCacheError,
    }));
  }
  return {
    duplicate: false, object_key: objectKey, contracts_cached: contractsCached,
    ...(contractCacheError ? { contract_cache_error: contractCacheError } : {}),
  };
}

export async function storeStrategySnapshot(env, payload, bytes) {
  const db = requireDatabase(env);
  const archive = requirePrivateArchive(env);
  const digest = await sha256Hex(bytes);
  const objectKey = `portfolio/strategy/${payload.producer}/${payload.as_of.slice(0, 10)}/${payload.source_run_id}.json`;
  const existing = await db.prepare("SELECT content_sha256 FROM portfolio_source_runs WHERE source_run_id=?").bind(payload.source_run_id).first();
  if (existing) {
    if (existing.content_sha256 !== digest) throw new TypeError("source_run_id reused with different content");
    return { duplicate: true, object_key: objectKey };
  }
  await archive.put(objectKey, bytes, { httpMetadata: { contentType: "application/json" }, customMetadata: { schema: payload.schema_version, sha256: digest } });
  await db.batch([
    db.prepare(`INSERT INTO portfolio_source_runs
      (source_run_id,schema_version,source,account_alias,as_of,complete,completeness_json,content_sha256,object_key)
      VALUES (?,?,?,?,?,?,?,?,?)`).bind(payload.source_run_id, payload.schema_version, payload.producer, null, payload.as_of, payload.complete ? 1 : 0, '{}', digest, objectKey),
    db.prepare("INSERT INTO portfolio_strategy_snapshots(source_run_id,producer,payload_json) VALUES (?,?,?)")
      .bind(payload.source_run_id, payload.producer, JSON.stringify(payload)),
  ]);
  return { duplicate: false, object_key: objectKey };
}

export async function storeAllocationProjection(env, payload, bytes) {
  const db = requireDatabase(env);
  const archive = requirePrivateArchive(env);
  const digest = await sha256Hex(bytes);
  const objectKey = `portfolio/allocation/${payload.account_alias}/${payload.as_of.slice(0, 10)}/${payload.projection_id}.json`;
  const existing = await db.prepare("SELECT content_sha256 FROM portfolio_allocation_projections WHERE projection_id=?").bind(payload.projection_id).first();
  if (existing) {
    if (existing.content_sha256 !== digest) throw new TypeError("projection_id reused with different content");
    return { duplicate: true, object_key: objectKey };
  }
  const source = await db.prepare("SELECT account_alias,completeness_json FROM portfolio_source_runs WHERE source_run_id=? AND source='ibkr' AND complete=1").bind(payload.source_run_id).first();
  if (!source || source.account_alias !== payload.account_alias) throw new TypeError("projection does not reference a matching complete broker snapshot");
  const current = await db.prepare("SELECT source_run_id,completeness_json FROM portfolio_source_runs WHERE source='ibkr' AND complete=1 AND account_alias=? ORDER BY as_of DESC, received_at DESC, rowid DESC LIMIT 1").bind(payload.account_alias).first();
  if (parseCompleteness(current?.completeness_json).ownership_required && current.source_run_id !== payload.source_run_id) {
    throw new TypeError("Older allocation projection cannot replace verified lot ownership");
  }
  if (parseCompleteness(source.completeness_json).ownership_required) {
    return { duplicate: true, ownership: "atomic_snapshot_projection" };
  }
  const brokerCount = await db.prepare("SELECT COUNT(*) AS count FROM portfolio_positions WHERE source_run_id=?").bind(payload.source_run_id).first();
  if (Number(brokerCount?.count || 0) > 0 && payload.allocations.length === 0) {
    throw new TypeError("non-empty broker snapshot cannot publish an empty allocation projection");
  }
  await archive.put(objectKey, bytes, { httpMetadata: { contentType: "application/json" }, customMetadata: { schema: payload.schema_version, sha256: digest } });
  const statements = [
    db.prepare("DELETE FROM portfolio_allocations WHERE account_alias=?").bind(payload.account_alias),
    db.prepare("DELETE FROM portfolio_cash_events WHERE account_alias=?").bind(payload.account_alias),
    db.prepare("DELETE FROM portfolio_reconciliation_breaks WHERE source_run_id=?").bind(payload.source_run_id),
    db.prepare("INSERT INTO portfolio_allocation_projections VALUES (?,?,?,?,?,?,CURRENT_TIMESTAMP)").bind(payload.projection_id, payload.source_run_id, payload.account_alias, payload.as_of, digest, objectKey),
  ];
  for (const row of payload.allocations) statements.push(db.prepare(`INSERT INTO portfolio_allocations
    (allocation_id,account_alias,conid,model_code,owner,strategy,bucket,quantity_decimal,confidence,effective_at,ended_at)
    VALUES (?,?,?,?,?,?,?,?,?,?,?)`).bind(row.allocation_id, row.account_alias, row.conid, row.model_code || "", row.owner, row.strategy, row.bucket || null, row.quantity_decimal, row.confidence, row.effective_at, row.ended_at || null));
  for (const row of payload.cash_events) statements.push(db.prepare(`INSERT INTO portfolio_cash_events
    (event_id,account_alias,owner,strategy,currency,amount_decimal,event_type,effective_at,source,source_event_id)
    VALUES (?,?,?,?,?,?,?,?,?,?)`).bind(row.event_id, row.account_alias, row.owner, row.strategy, row.currency, row.amount_decimal, row.event_type, row.effective_at, row.source, row.source_event_id || null));
  for (const row of payload.reconciliation_breaks) statements.push(db.prepare(`INSERT INTO portfolio_reconciliation_breaks
    (break_id,source_run_id,account_alias,conid,model_code,break_type,expected_decimal,actual_decimal,severity,status,details_json,created_at,resolved_at)
    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)`).bind(row.break_id, payload.source_run_id, row.account_alias, row.conid ?? null, row.model_code || "", row.break_type, row.expected_decimal ?? null, row.actual_decimal ?? null, row.severity, row.status, JSON.stringify(row.details || {}), row.created_at, row.resolved_at || null));
  for (const row of payload.order_events) statements.push(db.prepare(`INSERT OR IGNORE INTO portfolio_order_events
    (event_id,intent_uuid,account_alias,conid,order_ref,state,event_type,payload_json,created_at) VALUES (?,?,?,?,?,?,?,?,?)`).bind(row.event_id, row.intent_uuid, row.account_alias, row.conid, row.order_ref, row.state, row.event_type, JSON.stringify(row.payload || {}), row.created_at));
  await db.batch(statements);
  return { duplicate: false, object_key: objectKey };
}

export async function storeFlexEod(env, payload, bytes) {
  const db = requireDatabase(env); const archive = requirePrivateArchive(env); const digest = await sha256Hex(bytes);
  const objectKey = `portfolio/flex/${payload.account_alias}/${payload.session_date}/${payload.source_run_id}.json`;
  const existing = await db.prepare("SELECT content_sha256 FROM portfolio_source_runs WHERE source_run_id=?").bind(payload.source_run_id).first();
  if (existing) {
    if (existing.content_sha256 !== digest) throw new TypeError("source_run_id reused with different content");
    return { duplicate: true, object_key: objectKey };
  }
  const primary = await db.prepare("SELECT source_run_id FROM portfolio_flex_sessions WHERE account_alias=? AND session_date=? AND is_primary=1").bind(payload.account_alias, payload.session_date).first();
  await archive.put(objectKey, bytes, { httpMetadata: { contentType: "application/json" }, customMetadata: { schema: payload.schema_version, sha256: digest } });
  await db.batch([
    db.prepare(`INSERT INTO portfolio_source_runs
      (source_run_id,schema_version,source,account_alias,as_of,complete,completeness_json,content_sha256,object_key)
      VALUES (?,?,?,?,?,1,'{}',?,?)`).bind(payload.source_run_id, payload.schema_version, "ibkr_flex", payload.account_alias, payload.as_of, digest, objectKey),
    db.prepare("INSERT INTO portfolio_flex_sessions VALUES (?,?,?,?,?,?)").bind(payload.source_run_id, payload.account_alias, payload.session_date, primary ? 0 : 1, primary?.source_run_id || null, JSON.stringify(payload)),
  ]);
  return { duplicate: false, restatement: Boolean(primary), restates_source_run_id: primary?.source_run_id || null, object_key: objectKey };
}

async function sleeveOwnerRows(db) {
  try {
    const payload = await db.prepare(
      "SELECT owner, ticker, sec_type, classifier_reason FROM sleeve_positions WHERE owner IN ('drew', 'michael')",
    ).all();
    if (Array.isArray(payload)) return payload;
    return payload?.results || [];
  } catch (_) {
    // Drew's sleeve table is optional for this fallback. LS Algo and SPX 0DTE
    // still drop out; a missing sleeve record must not blank Michael's book.
    return [];
  }
}

export function ownerScope(url) {
  const owner = new URL(url).searchParams.get("owner") || "all";
  if (!OWNERS.has(owner)) throw new TypeError("Invalid owner scope");
  return owner;
}

export async function loadPortfolio(env, owner = "all", { now = Date.now() } = {}) {
  const db = requireDatabase(env);
  const run = await db.prepare(`SELECT * FROM portfolio_source_runs
    WHERE source='ibkr' AND complete=1 ORDER BY as_of DESC, received_at DESC, rowid DESC LIMIT 1`).first();
  if (!run) return { schema_version: "portfolio_read_model.v1", status: "unknown", reason: "no complete broker snapshot", scope: owner, account_values: [], positions: [], reconciliation_breaks: [] };
  const completeness = parseCompleteness(run.completeness_json);
  const [values, rows, breaks, cash, openOrders, brokerPositions, allocationStatus] = await db.batch([
    db.prepare("SELECT * FROM portfolio_account_values WHERE source_run_id=? ORDER BY tag,currency").bind(run.source_run_id),
    db.prepare(`SELECT p.*, a.allocation_id, a.owner, a.strategy, a.bucket, a.quantity_decimal AS allocated_quantity_decimal, a.confidence
      FROM portfolio_positions p LEFT JOIN portfolio_allocations a
        ON a.account_alias=p.account_alias AND a.conid=p.conid AND a.model_code=p.model_code
        AND a.effective_at<=p.as_of AND (a.ended_at IS NULL OR a.ended_at>p.as_of)
        AND EXISTS (SELECT 1 FROM portfolio_allocation_projections ap
          WHERE ap.source_run_id=p.source_run_id AND ap.account_alias=p.account_alias)
      WHERE p.source_run_id=? AND (?='all' OR a.owner=?) ORDER BY p.symbol,p.conid,a.owner,a.strategy`).bind(run.source_run_id, owner, owner),
    db.prepare("SELECT * FROM portfolio_reconciliation_breaks WHERE source_run_id=? AND status='open' ORDER BY severity,created_at DESC").bind(run.source_run_id),
    db.prepare("SELECT * FROM portfolio_cash_events WHERE account_alias=? AND effective_at<=? AND (?='all' OR owner=?) ORDER BY effective_at,event_id").bind(run.account_alias, run.as_of, owner, owner),
    db.prepare("SELECT COUNT(*) AS count FROM portfolio_broker_orders WHERE source_run_id=?").bind(run.source_run_id),
    db.prepare("SELECT COUNT(*) AS count FROM portfolio_positions WHERE source_run_id=?").bind(run.source_run_id),
    // Existence, not a total: allocation_count is only ever read as `> 0` (see
    // allocationState below), and nothing downstream sees the number itself.
    // It used to be an aggregate over a LEFT JOIN on account_alias -- the only
    // column portfolio_allocations and portfolio_allocation_projections share --
    // which is a cross product: every projection row for the account paired with
    // every allocation row, aggregated, and only then cut to one row by LIMIT 1.
    // D1 bills rows scanned, so that LIMIT bounded the output and nothing else.
    // The publisher re-posts the same frozen snapshot on a timer and each post
    // adds a projection row under the same source_run_id, so the left side grew
    // every hour while the right side grew with every allocation ever written.
    // On 2026-09-09 one call read 3,458,448 rows and eight calls read 27.7M
    // against a 5,000,000/day allowance -- two page loads took the dashboard out
    // for the rest of the UTC day. EXISTS stops at the first matching allocation,
    // and migration 0017 makes the ORDER BY a one-row seek rather than a sort
    // over every projection for the run.
    db.prepare(`SELECT p.projection_id,p.as_of,
        EXISTS (SELECT 1 FROM portfolio_allocations a WHERE a.account_alias=p.account_alias) AS allocation_count
      FROM portfolio_allocation_projections p
      WHERE p.account_alias=? AND p.source_run_id=?
      ORDER BY p.as_of DESC LIMIT 1`).bind(run.account_alias, run.source_run_id),
  ]);
  let positions = [];
  const keyed = new Map();
  for (const row of rows.results || []) {
    const key = `${row.account_alias}:${row.conid}:${row.model_code}`;
    let position = keyed.get(key);
    if (!position) {
      position = { ...row, allocations: [] };
      delete position.allocation_id; delete position.owner; delete position.strategy; delete position.bucket;
      delete position.allocated_quantity_decimal; delete position.confidence;
      positions.push(position); keyed.set(key, position);
    }
    if (row.allocation_id) {
      const owned = completeness.ownership?.allocations?.find(a => a.conid === row.conid && a.model_code === row.model_code && a.owner === row.owner && a.strategy === row.strategy);
      position.allocations.push({ allocation_id: row.allocation_id, owner: row.owner, strategy: row.strategy, bucket: row.bucket,
        quantity_decimal: row.allocated_quantity_decimal, confidence: row.confidence, ...(owned ? { position: owned.position } : {}) });
    }
  }
  const brokerPositionCount = Number(brokerPositions.results?.[0]?.count || 0);
  const allocationRow = allocationStatus.results?.[0] || null;
  const allocationCount = Number(allocationRow?.allocation_count || 0);
  let allocationState = brokerPositionCount === 0 ? "not_applicable" : allocationCount > 0 ? "complete" : "upstream_absent";
  // The owner filter above is `a.owner = michael`. With no projection the join
  // matches nothing, so Michael renders as an empty book while the broker
  // count stays positive. His book is the residual of that broker book.
  // A published projection (allocationState complete) is left untouched.
  let brokerRowCache;
  const loadBrokerRows = async () => {
    if (brokerRowCache) return brokerRowCache;
    const payload = await db.prepare(
      "SELECT * FROM portfolio_positions WHERE source_run_id=? ORDER BY symbol, conid, model_code",
    ).bind(run.source_run_id).all();
    brokerRowCache = payload?.results || [];
    return brokerRowCache;
  };
  if (owner === "michael" && allocationState === "upstream_absent" && !completeness.ownership_required) {
    const brokerRows = await loadBrokerRows();
    const drewSymbols = drewSymbolsFromSleeveRows(await sleeveOwnerRows(db));
    positions = michaelResidualPositions(brokerRows, {
      lsSymbols: lsUniverseSymbols(), drewSymbols,
      // The claims the hub attributed this snapshot against; the edge cannot
      // read reverse-split's file on NY4.
      rsClaims: completeness.symbol_claims?.[RS_SYSTEM] || null,
    });
    allocationState = "residual_fallback";
  }
  positions = applyOperatorHoldPins(positions, await loadBrokerRows(), owner, {
    lsSymbols: lsUniverseSymbols(),
    asOf: run.as_of,
    rsClaims: completeness.symbol_claims?.[RS_SYSTEM] || null,
  });
  if (owner !== "all" && completeness.ownership_required) {
    positions = positions.map((position) => (
      position.allocations?.some((lot) => lot.confidence === "operator_hold_pin")
        ? position
        : scopeOwnedPosition(position, owner, completeness.ownership)
    ));
  }
  return {
    schema_version: "portfolio_read_model.v1",
    // "complete" describes the snapshot's contents, not its age. With the
    // collector disabled (2026-08-25) nothing writes new snapshots, so this
    // query keeps returning the same run forever and every figure on the page
    // would present as current. Age is stated so the page can say otherwise --
    // a feed that has stopped must not look identical to one that is live.
    status: "complete", scope: owner, snapshot: { ...run, ...snapshotFreshness(run, now) },
    account_values: values.results || [], positions, cash_events: cash.results || [],
    broker_position_count: brokerPositionCount, owner_position_count: positions.length,
    allocation_status: allocationState,
    allocation_reason: allocationState === "upstream_absent"
      ? "Broker positions exist, but no allocation projection has been published."
      : allocationState === "residual_fallback"
        ? "Owner projection is absent. Michael is the broker book minus LS Algo, SPX 0DTE, and Drew."
        : null,
    allocation_projection_as_of: allocationRow?.as_of || null,
    ownership_version: completeness.ownership?.version || null,
    ownership_review_count: (completeness.ownership?.allocations || []).filter(a => a.strategy === "ownership_review").length,
    broker_open_order_count: Number(openOrders.results?.[0]?.count || 0), reconciliation_breaks: breaks.results || [],
  };
}

function sumDecimals(values) {
  const scale = Math.max(0, ...values.map(value => String(value).split(".")[1]?.length || 0));
  const units = values.map(value => {
    const negative = String(value).startsWith("-");
    const [whole, fraction = ""] = String(value).replace(/^[+-]/, "").split(".");
    return BigInt((whole || "0") + fraction.padEnd(scale, "0")) * (negative ? -1n : 1n);
  }).reduce((a, b) => a + b, 0n);
  const sign = units < 0n ? "-" : "";
  const digits = (units < 0n ? -units : units).toString().padStart(scale + 1, "0");
  return scale ? `${sign}${digits.slice(0, -scale)}.${digits.slice(-scale)}` : sign + digits;
}

export function validateSnapshotOwnership(payload) {
  const ownership = payload.completeness?.ownership;
  if (!payload.completeness?.ownership_required && !ownership) return null;
  if (!ownership || !/^[a-f0-9]{64}$/.test(ownership.version || "") || !Array.isArray(ownership.allocations)
      || ownership.through !== payload.completeness.session_date) throw new TypeError("Invalid snapshot ownership registry");
  const positions = new Map(payload.positions.map(p => [`${p.conid}:${p.model_code || ""}`, p]));
  const groups = new Map();
  const identities = new Set();
  for (const row of ownership.allocations) {
    const key = `${row.conid}:${row.model_code || ""}`;
    const identity = `${key}:${row.owner}:${row.strategy}`;
    if (!positions.has(key) || identities.has(identity) || !["drew", "michael", "unallocated"].includes(row.owner)
        || !row.strategy || !DECIMAL.test(String(row.quantity_decimal)) || !row.position
        || row.position.quantity_decimal !== row.quantity_decimal) throw new TypeError("Invalid lot allocation");
    for (const value of Object.values(row.position)) if (value !== null && !DECIMAL.test(String(value))) throw new TypeError("Invalid lot economics");
    identities.add(identity);
    groups.set(key, [...(groups.get(key) || []), row]);
  }
  for (const [key, position] of positions) {
    const parts = groups.get(key) || [];
    const negativeQuantity = String(position.quantity).startsWith("-") ? String(position.quantity).slice(1) : `-${position.quantity}`;
    if (!parts.length || Number(sumDecimals([...parts.map(a => a.quantity_decimal), negativeQuantity])) !== 0) {
      throw new TypeError("Lot allocation quantities do not conserve broker position");
    }
    for (const [field, source] of [["market_value_native_decimal", "market_value_native"], ["market_value_base_decimal", "market_value_base"],
      ["unrealized_pnl_base_decimal", "unrealized_pnl_base"]]) {
      if (position[source] != null && parts.every(a => a.position[field] != null)
          && Math.abs(Number(sumDecimals(parts.map(a => a.position[field]))) - Number(position[source])) > 0.000001) {
        throw new TypeError("Lot economics do not conserve broker position");
      }
    }
  }
  return ownership;
}

export function scopeOwnedPosition(position, owner, ownership) {
  const parts = (ownership?.allocations || []).filter(a => a.conid === position.conid
    && (a.model_code || "") === (position.model_code || "") && a.owner === owner);
  if (!parts.length) throw new TypeError("Missing scoped ownership economics");
  const scoped = { ...position, broker_quantity_decimal: position.quantity_decimal };
  for (const field of ["quantity_decimal", "market_value_decimal", "market_value_native_decimal", "market_value_base_decimal",
    "unrealized_pnl_decimal", "unrealized_pnl_base_decimal"]) {
    scoped[field] = parts.some(a => a.position[field] == null) ? null : sumDecimals(parts.map(a => a.position[field]));
  }
  for (const field of ["average_cost_decimal", "average_cost_native_decimal"]) {
    scoped[field] = parts.length === 1 ? parts[0].position[field] : scoped.quantity_decimal && String(parts.reduce((sum, a) =>
      sum + Number(a.quantity_decimal) * Number(a.position[field]), 0) / Number(scoped.quantity_decimal));
  }
  return scoped;
}

// Sources whose rate is inferred rather than stated by IBKR. Mirrors INFERRED_FX
// in portfolio-viz.js; both exist because the same rule has to hold whether a
// number is being rendered or being summed into an exposure total.
const INFERRED_FX_SOURCES = new Set(["ibkr_portfolio_translation"]);

/**
 * The position's market value in account base currency, or null when it cannot
 * honestly be stated in base.
 *
 * Never falls back across currencies. A foreign row without a usable rate means
 * "unknown in base", not "same as native" -- reading the native figure as base
 * is what put a JPY 4,842,000 position into a USD gross-exposure total at
 * $4,842,000 and gave it 30% of the book's concentration weight.
 *
 * An inferred rate within 0.01% of parity is treated as no rate at all: it means
 * the collector divided a figure by itself because IBKR returned marketValue in
 * the contract currency. A *stated* rate near parity is fine -- EUR and CHF
 * legitimately trade there.
 */
export function baseMarketValue(row, baseCurrency) {
  const native = row?.native_currency || row?.currency || baseCurrency;
  const value = Number(row?.market_value_base_decimal ?? row?.market_value_decimal);
  if (!Number.isFinite(value)) return null;
  if (native === baseCurrency) return value;
  if (!row?.fx_source || row.fx_source === "fx_unavailable") return null;
  if (INFERRED_FX_SOURCES.has(row.fx_source)) {
    const rate = Number(row.fx_rate_to_base_decimal);
    if (!Number.isFinite(rate) || Math.abs(rate - 1) < 0.0001) return null;
  }
  return Number.isFinite(Number(row?.market_value_base_decimal)) ? Number(row.market_value_base_decimal) : null;
}


// A snapshot older than this is presented as stale rather than as current. Two
// hours is generous for a 30-second publisher and short enough that a feed which
// died overnight is obvious the next morning.
const STALE_AFTER_SECONDS = 7200;

function snapshotAge(run, now = Date.now()) {
  const asOf = Date.parse(run?.as_of || "");
  if (!Number.isFinite(asOf)) return { age_seconds: null, stale: null };
  const age = Math.max(0, Math.round((now - asOf) / 1000));
  return { age_seconds: age, stale: age > STALE_AFTER_SECONDS };
}

// An end-of-day statement is judged against the session calendar instead.
//
// Once Flex carries NetLiquidation, each session's statement is published once,
// the next morning: ls-algo fetches session D's statement ~04:20 ET on D+1
// (retried 06:00 ET) and the hub publishes it at 07:15 ET (11:15 UTC), Tuesday
// to Saturday. Nothing newer can exist until the next session's statement.
// Measured with the collector's two-hour clock it would read "stopped" about 22
// hours of every day and all weekend -- a feed working exactly as designed
// presented as a dead one. So an EOD snapshot is fresh until the next weekday
// session's statement is due, plus grace: through 14:00 UTC (10:00 ET) on the
// day after that next session, ~3h after the publish that should replace it.
// A Thursday statement is current until Saturday 14:00 UTC; a Friday statement,
// across the weekend, until Tuesday 14:00 UTC. (At the old 05:00 UTC deadline
// every snapshot read stale for the ~6h before the next morning's publish.) A
// market holiday is not modelled -- the snapshot reads stale for that day,
// which is true.
const EOD_DEADLINE_HOUR_UTC = 14;
const DAY_MS = 86_400_000;

function parseCompleteness(raw) {
  if (raw && typeof raw === "object") return raw;
  try { return JSON.parse(raw || "{}") || {}; } catch (_) { return {}; }
}

function nextWeekdayUtc(dayStartMs) {
  let next = dayStartMs + DAY_MS;
  while ([0, 6].includes(new Date(next).getUTCDay())) next += DAY_MS;
  return next;
}

/**
 * How stale this snapshot is, by the clock its own feed runs on.
 *
 * `feed` is "flex_eod" for a statement flex_ingest published (it declares
 * completeness.feed, and older Flex runs carry a session_date), else "live" --
 * the dead collector's cadence, which keeps its two-hour rule.
 *
 * An EOD statement whose session date could not be read (flex_ingest leaves it
 * null and says why in completeness.warnings) is still judged -- by the UTC date
 * it was ingested -- but never silently: session_date stays null and
 * session_date_source says "ingest_time" instead of "statement".
 */
export function snapshotFreshness(run, now = Date.now()) {
  const asOf = Date.parse(run?.as_of || "");
  const completeness = parseCompleteness(run?.completeness_json ?? run?.completeness);
  const sessionDate = /^\d{4}-\d{2}-\d{2}$/.test(String(completeness.session_date || ""))
    ? completeness.session_date : null;
  const eod = completeness.feed === "flex_eod" || sessionDate !== null;
  const sessionSource = eod ? (sessionDate ? "statement" : "ingest_time") : null;
  if (!Number.isFinite(asOf)) {
    return {
      feed: eod ? "flex_eod" : "live", session_date: sessionDate, session_date_source: sessionSource,
      age_seconds: null, stale: null, stale_after: null,
    };
  }
  const age = Math.max(0, Math.round((now - asOf) / 1000));
  if (!eod) {
    return {
      feed: "live", session_date: null, age_seconds: age, stale: age > STALE_AFTER_SECONDS,
      stale_after: new Date(asOf + STALE_AFTER_SECONDS * 1000).toISOString(),
    };
  }
  const sessionStart = sessionDate ? Date.parse(`${sessionDate}T00:00:00Z`) : Date.UTC(
    new Date(asOf).getUTCFullYear(), new Date(asOf).getUTCMonth(), new Date(asOf).getUTCDate());
  const deadline = nextWeekdayUtc(sessionStart) + DAY_MS + EOD_DEADLINE_HOUR_UTC * 3_600_000;
  return {
    feed: "flex_eod",
    session_date: sessionDate,
    session_date_source: sessionSource,
    age_seconds: age,
    stale: now > deadline,
    stale_after: new Date(deadline).toISOString(),
  };
}

export { snapshotAge, STALE_AFTER_SECONDS };
