import { privateJson, requireHumanViewer } from "../../../_lib/auth.js";

export const PILOT_STATUS_KEY = "pilot/ny4/status-latest.json";
const MAX_BYTES = 96_000;
const MAX_PILOT_TARGET_NOTIONAL = 10_000;
const MAX_PILOT_NAMES = 4;
const orderRef = /^RSLIVE\|[a-f0-9]{20}$/;
const pick = (value, keys) => Object.fromEntries(keys.split(" ").flatMap(key => {
  const field = value?.[key];
  if (typeof field === "string") return [[key, field.slice(0, 512).replace(/\b(?:U|DU)\d{4,}\b/g, "[account]")]];
  if (typeof field === "boolean" || Number.isFinite(field) || field === null) return [[key, field]];
  return [];
}));
const safeRows = (rows, keys, limit) => (
  Array.isArray(rows) ? rows.slice(0, limit).map(row => pick(row, keys)) : []
);

export function publicPilotStatus(report) {
  if (
    report?.schema !== "rs_pilot_status.v1"
    || !Number.isFinite(Date.parse(report.observed_at))
    || !/^\d{4}-\d{2}-\d{2}$/.test(report.session_day ?? "")
    || !/^U\*\*\*\d{4}$/.test(report.account ?? "")
    || report.client_id !== 60
    || !Number.isInteger(report.max_names) || report.max_names < 1 || report.max_names > MAX_PILOT_NAMES
    || !Number.isFinite(report.target_notional) || report.target_notional <= 0
    || report.target_notional > MAX_PILOT_TARGET_NOTIONAL
    || typeof report.armed !== "boolean" || typeof report.host_approved !== "boolean"
  ) return null;
  const ticket = report.ticket;
  return {
    ...pick(report, "schema observed_at session_day account client_id target_notional sizing_mode max_names armed host_approved arm_reason policy_hash entry_method hold_sessions unknown_ssr_limit planned_cover_at entry_window_seconds premarket_entry_window_seconds entry_cutoff_et allow_overnight_entries claims_directory_present watchdog_unit_present watchdog_state watchdog_current watchdog_issue watchdog_checked_at broker_recovery_enabled candidates_omitted post_close_review"),
    feed: pick(report.feed, "fresh max_age_seconds receipt_verified generated_at state_at upload_completed_at received_at catalog_count recent_count"),
    evidence: pick(report.evidence, "approved_current borrow_current halt_clear_current ssr_clear_current"),
    candidates: safeRows(report.candidates, "ticker ticket_id company published_at first_seen_at first_analysis_at analyzed_at effective_date score score_multiplier target_ceiling result window opens_at entry_deadline outcome reason review_due_at qualified_at identity_check borrow_check halt_check ssr_check late_stage first_scored_at first_pass_at pilot_received_at pilot_pass_received_at", 80),
    ...(Array.isArray(report.sources_behind) ? {sources_behind: safeRows(report.sources_behind, "source last_success reason", 30)} : {}),
    ...(Array.isArray(report.watchlist) ? {watchlist: safeRows(report.watchlist, "ticker financial_status financial_period financial_checked_at verified_prior_splits identity_ready", 20)} : {}),
    ...(Array.isArray(report.reconciliation) ? {reconciliation: report.reconciliation.slice(0, 3).map(row => ({
      ...pick(row, "day matched_candidates sec_index_status receipt_scope_truncated unmatched_count"),
      seen_by: pick(row.seen_by, "issuer sec exchange"),
      unmatched: safeRows(row.unmatched, "ticker source title received_at action_day reason", 20),
    }))} : {}),
    ticket: {
      ...pick(ticket, "journal_present journal_status shares_short broker_confirmed_flat halted"),
      orders: safeRows(ticket?.orders, "ref conid ticker at side shares limit_price state filled", 60)
        .filter(row => orderRef.test(row.ref ?? "")),
      fills: safeRows(ticket?.fills, "ref at shares price commission commission_source", 100)
        .filter(row => orderRef.test(row.ref ?? "")),
      events: safeRows(ticket?.events, "at label detail", 100),
    },
  };
}

// A dated review can exist without a journal. Never turn an absent journal,
// an unmatched cover, or estimated commissions into a realized return.
export function sessionResult(raw, day) {
  const s = publicPilotStatus(raw);
  if (!s || s.session_day !== day || s.post_close_review !== true) return null;
  const t = s.ticket;
  const notices = s.candidates;
  const row = {
    day, target: s.target_notional, armed: s.armed, notices: notices.length,
    partial: s.candidates_omitted !== 0 || notices.length !== raw.candidates?.length,
    passed: notices.filter(c => c.result === "passes_screen").length,
    expired: notices.filter(c => c.outcome === "expired").length,
    review: notices.filter(c => c.result === "needs_review").length,
    blocked: notices.filter(c => c.outcome === "blocked").length,
    sourcesBehind: s.sources_behind?.length ?? null,
    state: "missing", orders: null, fills: null, symbol: null, shares: null,
    entry: null, cover: null, gross: null, fees: null, pnl: null, notional: null,
  };
  if (t.journal_present !== true || t.journal_status !== "current") return row;
  row.state = "unreconciled";
  if (t.orders.length !== raw.ticket.orders?.length || t.fills.length !== raw.ticket.fills?.length
      || t.orders.length >= 60 || t.fills.length >= 100) return row;
  row.orders = t.orders.length;
  row.fills = t.fills.length;
  const orders = new Map(t.orders.map(o => [o.ref, o]));
  if (orders.size !== t.orders.length || t.shares_short !== 0
      || t.orders.some(o => !["filled", "cancelled", "rejected"].includes(o.state)
        || !["BUY", "SELL"].includes(o.side) || !Number.isSafeInteger(o.filled) || o.filled < 0
        || (o.state === "filled" && o.shares !== o.filled))) return row;
  if (!t.fills.length && t.orders.every(o => o.filled === 0)) return {...row, state: "no_fill"};
  if (t.broker_confirmed_flat !== true || new Set(t.orders.map(o => o.conid)).size !== 1
      || new Set(t.orders.map(o => o.ticker)).size !== 1) return row;
  const filled = new Map();
  let short = 0, covered = 0, proceeds = 0, cost = 0, fees = 0;
  const et = new Intl.DateTimeFormat("sv-SE", {timeZone: "America/New_York"});
  for (const fill of t.fills) {
    const order = orders.get(fill.ref);
    if (!order || !order.ticker || !Number.isSafeInteger(order.conid) || order.conid <= 0
        || !Number.isSafeInteger(fill.shares) || fill.shares <= 0
        || !Number.isFinite(fill.price) || fill.price <= 0
        || !Number.isFinite(Date.parse(fill.at)) || et.format(new Date(fill.at)) !== day) return row;
    filled.set(fill.ref, (filled.get(fill.ref) || 0) + fill.shares);
    if (order.side === "SELL") {
      short += fill.shares;
      proceeds += fill.shares * fill.price;
    } else {
      covered += fill.shares;
      cost += fill.shares * fill.price;
    }
    if (fill.commission_source !== "broker" || !Number.isFinite(fill.commission)) fees = null;
    else if (fees !== null) fees += fill.commission;
  }
  if (!short || short !== covered || t.orders.some(o => o.filled !== (filled.get(o.ref) || 0))) return row;
  return {...row, state: fees === null ? "fees_pending" : "closed", symbol: t.orders[0].ticker,
    shares: short, entry: proceeds / short, cover: cost / short, notional: proceeds,
    gross: proceeds - cost, fees, pnl: fees === null ? null : proceeds - cost - fees};
}

async function history(bucket, before) {
  const prefix = "pilot/ny4/daily/";
  if (before !== null && !/^\d{4}-\d\d-\d\d$/.test(before)) {
    return privateJson({error: "Use a session date."}, 400);
  }
  const keys = await bucket.list({prefix, limit: 1000});
  // Never present the oldest page of a truncated listing as recent history.
  if (keys.truncated) throw new Error("Incomplete history");
  const available = keys.objects.map(o => o.key.slice(prefix.length))
    .filter(k => /^\d{4}-\d\d-\d\d\.json$/.test(k) && (!before || k.slice(0, 10) < before))
    .sort().reverse();
  const days = available.slice(0, 20);
  const sessions = [];
  for (let i = 0; i < days.length; i += 4) {
    sessions.push(...await Promise.all(days.slice(i, i + 4).map(async key => {
      const day = key.slice(0, 10);
      try {
        const object = await bucket.get(prefix + key);
        if (object && object.size <= MAX_BYTES) {
          const row = sessionResult(await object.json(), day);
          if (row) return row;
        }
      } catch { /* Retain the date as a visible coverage gap. */ }
      return {day, state: "invalid"};
    })));
  }
  return privateJson({mode: "live_history", sessions, more: available.length > days.length});
}

export async function onRequestGet(context) {
  const viewer = await requireHumanViewer(context);
  if (viewer?.role !== "owner") {
    return privateJson({ error: "Owner access required." }, viewer ? 403 : 401);
  }
  const bucket = context.env.RS_PILOT_EVIDENCE;
  if (!bucket) return privateJson({ error: "The NY4 report store is unavailable." }, 503);
  const params = new URL(context.request.url).searchParams;
  if (params.get("history") === "1") {
    try { return await history(bucket, params.get('before')); }
    catch { return privateJson({error: "Pilot history is unavailable."}, 503); }
  }
  const day = params.get("day");
  if (day !== null && !/^\d{4}-\d{2}-\d{2}$/.test(day)) return privateJson({error: "Use a session date."}, 400);
  const object = await bucket.get(day ? `pilot/ny4/daily/${day}.json` : PILOT_STATUS_KEY);
  if (!object) return privateJson({ mode: "live_pilot", snapshot: null });
  if (object.size > MAX_BYTES) return privateJson({ error: "The NY4 report exceeds its size limit." }, 503);
  let snapshot;
  try {
    snapshot = publicPilotStatus(await object.json());
  } catch {
    return privateJson({ error: "The NY4 report is unreadable." }, 503);
  }
  if (!snapshot || day && (snapshot.session_day !== day || snapshot.post_close_review !== true)) {
    return privateJson({ error: "The NY4 report has an invalid identity." }, 503);
  }
  return privateJson({ mode: "live_pilot", snapshot });
}
