// Compute the next configured slot in the workflow's wall clock, including DST.
// No attempt to infer holiday skips, producer completions or scheduler delays.
const ny = new Intl.DateTimeFormat("en-US", {
  timeZone: "America/New_York",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});
function wall(time) {
  const x = Object.fromEntries(
    ny.formatToParts(time).map((p) => [p.type, p.value]),
  );
  return Date.UTC(+x.year, +x.month - 1, +x.day, +x.hour, +x.minute);
}
function values(field, low, high) {
  const vals = new Set();
  for (const part of field.split(",")) {
    if (!/^(?:\*|\d+(?:-\d+)?)(?:\/\d+)?$/.test(part)) return [];
    const [range, step = "1"] = part.split("/");
    const [start, end = start] =
      range === "*" ? [low, high] : range.split("-").map(Number);
    if (+step < 1 || start < low || end > high) return [];
    for (let n = start; n <= end; n += +step) vals.add(n);
  }
  return [...vals].sort((a, b) => a - b);
}
export function nextSlot([cron, zone], now) {
  const parts = cron.trim().split(/\s+/);
  if (parts.length !== 5 || !["UTC", "America/New_York"].includes(zone))
    return null;
  const [minutes, hours, days, months, weekdays] = parts.map((s, i) =>
    values(s, [0, 0, 1, 1, 0][i], [59, 23, 31, 12, 6][i]),
  );
  const local = zone === "UTC" ? now : wall(now);
  const day = 86400000;
  for (let i = 0; i <= 366; i++) {
    const midnight = Math.floor(local / day) * day + i * day,
      date = new Date(midnight);
    if (
      !months.includes(date.getUTCMonth() + 1) ||
      !days.includes(date.getUTCDate()) ||
      !weekdays.includes(date.getUTCDay())
    )
      continue;
    for (const hr of hours)
      for (const m of minutes) {
        const target = midnight + (hr * 60 + m) * 60000;
        if (target <= local) continue;
        if (zone === "UTC") return target;
        const candidate = target + target - wall(target);
        const adjusted = candidate + target - wall(candidate);
        if (wall(adjusted) === target && adjusted > now) return adjusted;
      }
  }
  return null;
}
export function plan(row, data, now) {
  const id = row.id;
  if (id.startsWith("split-feed/"))
    return {
      at: row.retry > now ? row.retry : null,
      note: row.retry > now ? "Retry eligible" : "Continuous watch",
    };
  const special = {
    "sleeve-d": "On publisher delivery",
    "sleeve-m": "On publisher delivery",
    paper: "On paper activity",
    "reverse-split-strategy": "Frozen study · manual export",
    "systematic-shorts": "Study · on publication",
    "spx-0dte": "Producer delivery",
    "ls-algo": "Producer delivery",
    "market-risk": "Signed ingest · on delivery",
    quotes: "Every 5 minutes · weekdays 13–21 UTC",
    "split-monitor": "Continuous · source backoff applies",

  };
  if (special[id]) return { note: special[id] };
  if (id === "portfolio" || id === "pilot") {
    const pilot = id === "pilot";
    const slots = pilot
      ? ["* 9-15 * * 1-5", "0-11 16 * * 1-5"]
      : ["15 7 * * 2-6"];
    const offset = pilot ? 40000 : 0;
    const times = slots
      .map((c) => nextSlot([c, "America/New_York"], now - offset))
      .filter(Boolean);
    return {
      at: times.length ? Math.min(...times) + offset : null,
      note: pilot ? "Pilot report timer" : "Flex book timer",
    };
  }
  const overrides = {
    borrow: "reverse-split-borrow-history",
    valuation: "autonomous-compounders",
    compounders: "data-pipeline",
    "serial-acquirers": "data-pipeline",
    "irr-readiness": "autonomous-compounders",
    "stock-summary": "stock-research-refresh",
    "public-funds": "public-fund-holdings",
    d1: "dashboard-pages",
    "spac-tracker": "market-close",
    "market-risk-components": "market-risk-components",
    news: "data-pipeline",
  };
  const plans = {
    "buyback-radar": ["13 15 * * 1", "19 15 * * 2-5"],
    news: ["47 */6 * * *"],
    activist: ["11 6 * * *"],
    warrants: ["13 15 * * 1"],
    "reverse-splits": ["13 15 * * 1"],
    separations: ["13 15 * * 1"],
    context: ["43 16 * * 0"],
    compounders: ["7 3 * * *", "43 16 * * 0"],
    "serial-acquirers": ["7 3 * * *", "43 16 * * 0"],
    "managers-13f": ["29 13 * * *", "29 18 21 2,5,8,11 *"],
    documents: ["23 12 * * 1,2,4,5,6", "23 10 * * 0,3", "41 14 * * *"],
    "special-situations": ["7 3 * * *", "13 15 * * 1", "19 15 * * 2-5"],
  };
  const slotsForLane = data.cadence?.[row.lane];
  const job = overrides[id] || data.lanes[row.lane];
  const technical = row.lane === "data-pipeline-technicals";
  const list = [job];
  if (technical || id === "warrants") list.push("market-close");
  if (id === "reverse-splits") list.push("reverse-split-borrow-history");
  if (id === "capitulation") list.push("forced-flow-daily");
  let best = { note: "No confirmed schedule", job };
  for (const key of list) {
    for (const slot of data.jobs[key]?.slots || []) {
      if (
        key === "data-pipeline" &&
        !(plans[id] || slotsForLane || [technical ? "17 2 * * 2-6" : "7 3 * * *"]).includes(
          slot[0],
        )
      )
        continue;
      if (id === "reverse-splits" && key === "reverse-split-borrow-history" && slot[0] !== "0 13 * * 1-5")
        continue;
      const at = nextSlot(slot, now);
      if (at && (!best.at || at < best.at))
        best = {
          at,
          job: key,
          note:
            key === "data-pipeline"
              ? "Pipeline check"
              : key === "market-close"
                ? "Completed session check"
                : key,
        };
    }
  }
  return best;
}
export function state(row, now) {
  if (row.error) return "Failed";
  if (row.status === "paused" || row.status === "catching_up")
    return "Degraded";
  if (row.exists === false || row.status === "missing") return "Missing";
  if (
    [
      "unauthorized",
      "failed",
      "failure",
      "unavailable",
      "error",
      "broken",
    ].includes(row.status)
  )
    return "Failed";
  if (row.id === "paper" && row.status === "empty") return "Empty";
  const t = Date.parse(row.stamp || "");
  if (!Number.isFinite(t) || t > now + 300000 || row.status === "unreadable")
    return "Unknown";
  if (row.id === "reverse-split-strategy") return "Frozen";
  if (row.clock === "roster") {
    const at = Date.parse(row.reviewed_at);
    if (!Number.isFinite(at) || at > now + 300000) return "Unknown";
    if (now - at > row.max_age_hours * 3600000) return "Stale";
    return row.status === "fresh" ? "Observed" : "Degraded";
  }
  if (row.clock === "us_close") {
    const expected = globalThis.MarketSessions?.completed(new Date(now - 600000));
    if (!expected) return "Unknown";
    const day = row.stamp.slice(0, 10);
    if (day > expected || !globalThis.MarketSessions.session(day)) return "Unknown";
    if (day < expected) return "Stale";
    return ["partial", "degraded"].includes(row.status) ? "Degraded" : "Current";
  }
  if (
    row.status === "stale" ||
    row.stale ||
    (row.max_age_hours > 0 && now - t > row.max_age_hours * 3600000)
  )
    return "Stale";
  if (
    [
      "degraded",
      "incomplete",
      "partial",
      "delayed",
      "warning",
      "unhealthy",
    ].includes(row.status)
  )
    return "Degraded";
  if (row.status === "empty") return "Empty";
  return row.max_age_hours > 0 || row.stale === false ? "Current" : "Observed";
}
export const extra = [
  [
    "sleeve-d",
    "Drew · sleeve book",
    "/api/v1/sleeves/book?owner=drew",
    "as_of",
    null,
  ],
  [
    "sleeve-m",
    "Michael · sleeve book",
    "/api/v1/sleeves/book?owner=michael",
    "as_of",
    null,
  ],
  [
    "paper",
    "Paper activity · visible orders",
    "/api/v2/portfolio/paper-orders",
    "updated_at",
    null,
  ],
  [
    "stock-summary",
    "Company profiles & prices",
    "/api/v1/research/summary?view=coverage",
    "as_of",
    102,
  ],
  [
    "d1",
    "D1 · latest pipeline import",
    "/api/v1/summary",
    "latest_pipeline.imported_at",
    100,
  ],
  [
    "pilot",
    "Reverse splits · live pilot",
    "/api/v2/portfolio/rs-pilot",
    "snapshot.observed_at",
    null,
  ],
  [
    "split-monitor",
    "Reverse splits · collector",
    "/api/v1/reverse-splits/health",
    "observed_at",
    null,
  ],
  [
    "quotes",
    "Quotes · SPY and QQQ sample",
    "/api/v1/quotes",
    "quotes[].as_of",
    null,
  ],
  [
    "borrow",
    "Public borrow · file vintage",
    "/api/v1/short-borrow?symbol=SPY&days=1",
    "source.as_of",
    3,
  ],
].map(([id, label, api, stamp_field, max_age_hours]) => ({
  id,
  label,
  api,
  stamp_field,
  max_age_hours,
  kind: "api",
}));

function quotesClock(row, doc, now) {
  const quotes = ["SPY", "QQQ"].map(symbol => doc.quotes?.find(q => q.symbol === symbol));
  const times = quotes.map(q => Date.parse(q?.as_of));
  const missing = ["SPY", "QQQ"].filter((_, i) =>
    !(quotes[i]?.price > 0) || !Number.isFinite(times[i]) || times[i] > now + 60000);
  if (missing.length)
    return { ...row, status: "missing", detail: "No valid quote for " + missing.join(", ") };
  const oldest = Math.min(...times);
  const detail = quotes.map((q, i) => q.symbol + " " +
    Math.max(0, Math.floor((now - times[i]) / 60000)) + " min old").join(" · ");
  const sessions = globalThis.MarketSessions;
  const today = sessions?.day(new Date(now));
  const closed = sessions?.completed(new Date(now));
  if (!closed) return { ...row, stamp: new Date(oldest).toISOString(), detail, stale: doc.stale };
  const marketOpen = sessions.session(today) && wall(now) >= Date.parse(today + "T09:45:00Z") &&
    closed !== today;
  // Allow two missed five-minute captures plus a five-minute publication grace.
  const stale = marketOpen ? now - oldest > 900000 :
    wall(oldest) < Date.parse(closed + (sessions.calendar.early[closed.slice(0, 4)]
      .includes(closed.slice(5)) ? "T12:45:00Z" : "T15:45:00Z"));
  return { ...row, stamp: new Date(oldest).toISOString(), detail, stale };
}

export function readClock(row, doc, now = Date.now()) {
  if (!doc || doc.error || ["unauthorized", "failed", "error"].includes(doc.status))
    return { ...row, error: "Source unavailable" };
  if (row.id === "paper") {
    if (!Array.isArray(doc.orders)) return { ...row, error: "Missing orders list" };
    if (!doc.orders.length)
      return { ...row, stamp: null, status: "empty", detail: "No visible orders",
        checked_at: new Date(now).toISOString() };
    const times = doc.orders.map(o => Date.parse(o?.updated_at));
    if (!times.every(Number.isFinite)) return { ...row, error: "Invalid order timestamp" };
    return { ...row, stamp: new Date(Math.max(...times)).toISOString(), status: "observed" };
  }
  if (row.id === "quotes") return quotesClock(row, doc, now);
  if (row.id === "market-risk") {
    const symbols = row.required_symbols || [];
    const dates = symbols.map(s => doc.by_symbol?.[s]?.as_of);
    const missing = symbols.filter((_, i) => !Number.isFinite(Date.parse(dates[i])));
    if (!dates.length || missing.length)
      return { ...row, status: "missing", detail: "Missing observations · " + missing.join(", ") };
    return { ...row, stamp: dates.sort()[0], clock: "us_close",
      detail: "Oldest of " + symbols.length + " US closes · Nikkei " + (doc.by_symbol?.["^N225"]?.as_of || "missing"),
      status: doc.by_symbol?.["^N225"]?.as_of ? "observed" : "partial" };
  }
  const stamp = row.stamp_field.split(".").reduce((o, k) => o?.[k], doc);
  const status = row.id === "d1" ? doc.latest_pipeline?.status : doc.status;
  const stale = row.id === "portfolio" ? doc.snapshot?.stale : doc.stale;
  return { ...row, stamp, status, stale };
}
export function splitSources(doc) {
  return (doc.sources || []).map((s) => ({
    id: "split-feed/" + s.id,
    label: "Split feed · " + s.id,
    api: "/api/v1/reverse-splits/health",
    kind: "api",
    stamp: s.last_success,
    stamp_field: "last_success",
    status: s.failures > 0 ? "failed" : s.coverage_gap ? "degraded" : s.status,
    stale: doc.stale || doc.status === "stale",
    retry: Number(s.next_attempt),
    lane_receipt_at: s.last_attempt,
  }));
}
export function runsByWorkflow(runs) {
  const results = {};
  for (const run of runs) {
    if (run.head_branch !== "main" || run.event === "pull_request") continue;
    const key = run.path?.match(/^\.github\/workflows\/([\w.-]+)\.yml$/)?.[1];
    if (!key || !Number.isSafeInteger(run.id)) continue;
    const list = (results[key] ??= []);
    if (list.length < 3)
      list.push([run.id, run.created_at, run.status, run.conclusion]);
  }
  return results;
}
