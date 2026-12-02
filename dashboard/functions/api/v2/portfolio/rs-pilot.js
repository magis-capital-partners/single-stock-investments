import { privateJson, requireHumanViewer } from "../../../_lib/auth.js";

export const PILOT_STATUS_KEY = "pilot/ny4/status-latest.json";
const MAX_BYTES = 96_000;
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
    || report.client_id !== 60 || report.max_names !== 1
    || !Number.isFinite(report.target_notional) || report.target_notional <= 0 || report.target_notional > 2500
    || typeof report.armed !== "boolean" || typeof report.host_approved !== "boolean"
  ) return null;
  const ticket = report.ticket;
  return {
    ...pick(report, "schema observed_at session_day account client_id target_notional max_names armed host_approved arm_reason policy_hash entry_window_seconds claims_directory_present watchdog_unit_present watchdog_state watchdog_checked_at broker_recovery_enabled"),
    feed: pick(report.feed, "fresh receipt_verified generated_at state_at upload_completed_at received_at catalog_count recent_count"),
    evidence: pick(report.evidence, "approved_current borrow_current halt_clear_current ssr_clear_current"),
    candidates: safeRows(report.candidates, "ticker company published_at first_seen_at effective_date score result", 40),
    ticket: {
      ...pick(ticket, "journal_present shares_short broker_confirmed_flat halted"),
      orders: safeRows(ticket?.orders, "ref conid ticker at side shares limit_price state filled", 60)
        .filter(row => orderRef.test(row.ref ?? "")),
      fills: safeRows(ticket?.fills, "ref at shares price commission commission_source", 100)
        .filter(row => orderRef.test(row.ref ?? "")),
      events: safeRows(ticket?.events, "at label detail", 100),
    },
  };
}

export async function onRequestGet(context) {
  const viewer = await requireHumanViewer(context);
  if (viewer?.role !== "owner") {
    return privateJson({ error: "Owner access required." }, viewer ? 403 : 401);
  }
  const bucket = context.env.RS_PILOT_EVIDENCE;
  if (!bucket) return privateJson({ error: "The NY4 report store is unavailable." }, 503);
  const object = await bucket.get(PILOT_STATUS_KEY);
  if (!object) return privateJson({ mode: "live_pilot", snapshot: null });
  if (object.size > MAX_BYTES) return privateJson({ error: "The NY4 report exceeds its size limit." }, 503);
  let snapshot;
  try {
    snapshot = publicPilotStatus(await object.json());
  } catch {
    return privateJson({ error: "The NY4 report is unreadable." }, 503);
  }
  if (!snapshot) return privateJson({ error: "The NY4 report has an invalid identity." }, 503);
  return privateJson({ mode: "live_pilot", snapshot });
}
