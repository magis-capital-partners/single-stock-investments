// Invented pilot reports for the live trading page. Every ticker, company, price and
// result is made up. Each state is one moment in New York plus the report the program
// would have sent by then, so tests and a local preview can also run the clock forward.

const SECOND = 1000, MINUTE = 60 * SECOND, HOUR = 60 * MINUTE;
const iso = ms => new Date(ms).toISOString();
const ny = (day, time) => Date.parse(`2027-02-${day}T${time}-05:00`);
const ref = letter => "RSLIVE|" + letter.repeat(20);

const moments = {
  quiet: ny("09", "11:05:12"),
  opening: ny("10", "09:27:48"),
  filling: ny("10", "09:30:52"),
  held: ny("12", "11:20:05"),
  window: ny("17", "15:41:20"),
  overdue: ny("17", "16:08:10"),
  stale: ny("12", "10:48:55"),
  evening: ny("12", "19:40:00"),
  old: ny("09", "11:05:12"),
  "old-held": ny("12", "11:20:05"),
};
export const clockFor = state => moments[state] ?? moments.quiet;

// The program reports once a minute, forty seconds past, until shortly after the close.
const lastReport = now => Math.floor((now - 40 * SECOND) / MINUTE) * MINUTE + 40 * SECOND;

const sessions = ["2027-02-09", "2027-02-10", "2027-02-11", "2027-02-12", "2027-02-16", "2027-02-17", "2027-02-18",
  "2027-02-19", "2027-02-22", "2027-02-23", "2027-02-24", "2027-02-25", "2027-02-26", "2027-03-01", "2027-03-02", "2027-03-03"];

const checkNames = ["terms", "announcement", "repeat", "release_time", "score", "contract", "borrow_fee",
  "shares_available", "halt", "short_sale_rule", "slot", "trading_on"];
const passing = {
  terms: "Exchange notice and company filing give the same ratio and date",
  announcement: "Published four days ahead", repeat: "Two earlier splits on file",
  release_time: "Public the afternoon before", score: "Five of seven measures available",
  contract: "The broker lists the new shares", borrow_fee: "Under the limit", shares_available: "More than the order needs",
  slot: "One of two places is free", trading_on: "Permission covers this day",
};
function checks(changes = {}) {
  return checkNames.map(name => {
    const [state, detail] = changes[name] ?? (["halt", "short_sale_rule"].includes(name)
      ? ["later", "Read from the exchange in the first minute"] : ["pass", passing[name]]);
    return {name, state, detail};
  });
}

function split(now, ticker, company, day, extra) {
  return {
    ticker, company, candidate_id: "news:" + ticker.toLowerCase().padEnd(64, "0"), trading_date: day, entry_day: day,
    route: "repeat", split_number: 2, ratio: 20, score: 52.6, state: "ready", checks: checks(),
    borrow: {apr: 0.41, shares: 18500, at: iso(now - 11 * MINUTE)},
    order: {target: 1200, shares: 320, price_basis: 3.12, rule: "Sell at the best bid, one order for each stock"},
    ...extra,
  };
}

function upcoming(now, today) {
  const first = sessions.indexOf(today);
  const rows = [
    split(now, "QPLD", "Quillpad Therapeutics Holdings", "2027-02-10", {ratio: 30, score: 63.8}),
    split(now, "WRNK", "Wrenlake Robotics", "2027-02-10", {split_number: 4, score: 47.1,
      borrow: {apr: 0.875, shares: 2300, at: iso(now - 11 * MINUTE)}, order: {target: 1200, shares: 1140, price_basis: 0.877,
        rule: "Sell at the best bid, one order for each stock"}}),
    split(now, "TRZK", "Terrazone Energy", "2027-02-11", {state: "blocked", split_number: 3, ratio: 12, score: 71,
      borrow: null, order: null, checks: checks({
        contract: ["fail", "The broker still lists the shares from before the split"],
        borrow_fee: ["missing", "No fee received this morning"], shares_available: ["missing", "No share count received this morning"]})}),
    split(now, "PLMQ", "Plumequartz Mining and Royalty Company of the North Atlantic", "2027-02-16", {state: "blocked", ratio: 8.5, score: null,
      borrow: {apr: 1.42, shares: 900, at: iso(now - 52 * MINUTE)}, order: null, checks: checks({
        score: ["missing", "No financial report in the last 200 days"], borrow_fee: ["fail", "142% a year is over the limit"]})}),
    split(now, "NELQ", "Nelquist Software", "2027-02-18", {state: "waiting", score: 38.4,
      checks: checks({shares_available: ["later", "Counted again on the morning of the split"]})}),
    split(now, "KOVX", "Kovaxis Marine", "2027-02-18", {state: "excluded", route: "first", split_number: 1, entry_day: "2027-02-12",
      borrow: null, order: null, checks: checks({repeat: ["fail", "First split on record, with too few sessions before it"]})}),
    split(now, "HAXL", "Haxley Foods", "2027-02-19", {state: "excluded", route: "first", split_number: 1, entry_day: null,
      borrow: null, order: null, checks: checks({repeat: ["fail", "First split on record, with too few sessions before it"]})}),
    split(now, "DORQ", "Dorquay Shipping", "2027-02-23", {state: "blocked", ratio: 25, score: 55.9, checks: checks({
      terms: ["missing", "The notice leaves out the date"]}), order: null}),
  ].filter(row => row.trading_date >= today);
  return {schema: "rs_upcoming.v1", at: iso(now - 4 * SECOND), sessions: sessions.slice(first, first + 10), omitted: 0, rows};
}

const model = {note: "Sold at the first price of the day and held five sessions"};
function decisions(today) {
  const days = [
    {day: "2027-02-16", rows: [
      {ticker: "JARQ", candidate_id: "news:j", outcome: "traded", reasons: ["Every check passed at 9:29 AM"],
        order: {shares: 1140, limit_price: 0.88, state: "filled", filled: 1140}, fill: {shares: 1140, price: 0.88, at: iso(ny("16", "09:30:14"))},
        model: {entry: 0.885, exit: null, return_pct: null, ...model}}]},
    {day: "2027-02-10", rows: [
      {ticker: "QPLD", candidate_id: "news:q", outcome: "traded", reasons: ["Every check passed at 9:29 AM"],
        order: {shares: 365, limit_price: 3.18, state: "filled", filled: 365}, fill: {shares: 365, price: 3.18, at: iso(ny("10", "09:30:09"))},
        model: {entry: 3.21, exit: null, return_pct: null, ...model}},
      {ticker: "WRNK", candidate_id: "news:w", outcome: "not_filled", reasons: ["No buyer at the limit price before the window closed"],
        order: {shares: 1140, limit_price: 0.88, state: "cancelled", filled: 0}, fill: null,
        model: {entry: 0.874, exit: null, return_pct: null, ...model}}]},
    {day: "2027-02-08", rows: [
      {ticker: "BRVQ", candidate_id: "news:b", outcome: "refused", reasons: ["No shares to borrow at 9:25 AM", "The gap between bid and ask was 6.1%"],
        order: null, fill: null, model: {entry: 1.62, exit: 1.88, return_pct: -16, ...model}},
      {ticker: "ZUMQ", candidate_id: "news:z", outcome: "not_eligible", reasons: ["First split on record"], order: null, fill: null, model: null}]},
    {day: "2027-02-05", rows: []},
    {day: "2027-02-04", rows: [
      {ticker: "VEXQ", candidate_id: "news:v", outcome: "traded", reasons: ["Every check passed at 9:29 AM"],
        order: {shares: 210, limit_price: 4.6, state: "filled", filled: 210}, fill: {shares: 210, price: 4.6, at: iso(ny("04", "09:30:21"))},
        model: {entry: 4.66, exit: 4.12, return_pct: 11.6, ...model}},
      {ticker: "LUMQ", candidate_id: "news:l", outcome: "missed", reasons: ["The program was restarting at the open"], order: null, fill: null,
        model: {entry: 2.05, exit: 1.7, return_pct: 17.1, ...model}}]},
  ].filter(row => row.day <= today).map(row => ({...row, final: row.day !== today}));
  if (days[0]?.day !== today) days.unshift({day: today, final: false, rows: []});
  return {schema: "rs_decisions.v1", days};
}

function health(now) {
  const feed = (name, label, seconds, limit, detail = null) => ({name, label, state: "ok", at: iso(now - seconds * SECOND), limit_seconds: limit, detail});
  return {
    schema: "rs_health.v1",
    items: [
      feed("announcements", "Announcement feed", 14, 300, "Last item came 14 s ago"), feed("notices", "Exchange notices", 95, 900),
      feed("halts", "Trading halts", 31, 150), feed("loans", "Broker loan file", 640, 1800, "19,204 stocks listed"),
      feed("quotes", "Stock prices", 22, 120),
    ],
    file: {name: "splits.json", bytes: 812_300, limit: 2_500_000},
    release: {running: "a1b2c3d4", expected: "a1b2c3d4", checked_at: iso(now - 3 * HOUR), state: "match"},
    rehearsal: {day: "2027-02-05", state: "clean", detail: "Fifth in a row"},
  };
}

const scoreboard = () => ({
  schema: "rs_scoreboard.v1", round_trips: 4, target: 25, wins: 3, net: 61.37, average_net: 15.34, average_net_pct: 1.9,
  clean_in_a_row: 4, name_cap: 1200, stop: {state: "running", reason: null}, next_step: "Six more clean trades unlock a third open short",
});

const qpld = now => ({
  ticker: "QPLD", conid: 990001, shares: 365, entry_at: iso(ny("10", "09:30:09")), entry_price: 3.18,
  due_at: iso(ny("17", "16:00:00")), session_number: 3, sessions_total: 5,
  mark: 2.94, mark_at: iso(now - 9 * SECOND), mark_source: "delayed quote", gross: 87.6, borrow_cost: 4.12, net: 81.48,
  exit: {state: "holding", window_opens_at: iso(ny("17", "15:40:00")), attempts: 0, max_attempts: 4, last_attempt_at: null, note: null},
});
const jarq = now => ({
  ticker: "JARQ", conid: 990003, shares: 1140, entry_at: iso(ny("16", "09:30:14")), entry_price: 0.88,
  due_at: iso(ny("22", "16:00:00")), session_number: 2, sessions_total: 5,
  mark: 0.9312, mark_at: iso(now - 9 * SECOND), mark_source: "delayed quote", gross: -58.37, borrow_cost: 11.9, net: -72.27,
  exit: {state: "holding", window_opens_at: iso(ny("22", "15:40:00")), attempts: 0, max_attempts: 4, last_attempt_at: null, note: null},
});
const order = (letter, ticker, conid, side, shares, filled, state, limit_price, at) => (
  {ref: ref(letter), conid, ticker, at: iso(at), side, shares, limit_price, state, filled});

function base(now, observed) {
  const ago = seconds => iso(observed - seconds * SECOND);
  return {
    schema: "rs_pilot_status.v1", observed_at: iso(observed), session_day: iso(now - 5 * HOUR).slice(0, 10),
    account: "U***0000", client_id: 60, target_notional: 10_000, sizing_mode: "score_bands", max_names: 2,
    armed: true, host_approved: true, arm_reason: "armed", entry_authorized_today: true, entry_arm_reason: "armed",
    entry_through: "2027-02-26", entry_method: "portfolio_open", hold_sessions: 5, entry_window_seconds: 60,
    unknown_ssr_limit: "nbb_plus_tick", planned_cover_at: null, claims_directory_present: true, watchdog_unit_present: true,
    watchdog_state: "idle", watchdog_current: true, watchdog_issue: null, watchdog_checked_at: ago(6), broker_recovery_enabled: false,
    feed: {fresh: true, receipt_verified: true, max_age_seconds: 240, generated_at: ago(52), state_at: ago(54),
      upload_completed_at: ago(41), received_at: ago(14), catalog_count: 1204, recent_count: 0},
    evidence: {approved_current: 9, borrow_current: 7, halt_clear_current: 4, ssr_clear_current: 0},
    candidates: [], candidates_omitted: 0, sources_behind: [], watchlist: [], reconciliation: [], post_close_review: false,
    ticket: {journal_present: true, journal_status: "current", shares_short: 0, broker_confirmed_flat: false, halted: false, orders: [], fills: [], events: []},
  };
}

export function reportFor(state, now = clockFor(state)) {
  const close = ny(new Date(clockFor(state) - 5 * HOUR).toISOString().slice(8, 10), "16:11:40");
  const observed = state === "stale" ? ny("12", "10:42:40") : Math.min(lastReport(now), close);
  const report = base(now, observed), today = report.session_day;
  const hold = (...positions) => {
    Object.assign(report, {positions, watchdog_state: "holding", planned_cover_at: positions[0].due_at});
    report.ticket.shares_short = positions.reduce((sum, row) => sum + row.shares, 0);
  };
  if (state === "old" || state === "old-held") {
    for (const key of ["entry_authorized_today", "entry_arm_reason", "entry_through"]) delete report[key];
    if (state === "old") Object.assign(report, {armed: false, arm_reason: "arm expired"});
    else {
      Object.assign(report, {watchdog_state: "holding", planned_cover_at: iso(ny("17", "15:59:00"))});
      report.ticket.shares_short = 365;
    }
    report.candidates = [{ticker: "TRZK", company: "Terrazone Energy", score: 71, outcome: "blocked", reason: "Verified contract required",
      published_at: iso(ny("08", "16:31:00")), first_seen_at: iso(ny("08", "16:31:22")), first_analysis_at: iso(ny("08", "16:33:05")),
      window: "portfolio_open", entry_route: "repeat", entry_deadline: iso(ny("11", "09:31:00")), identity_check: "missing", halt_check: "not_run", ssr_check: "not_run", borrow_check: "not_run"}];
    return report;
  }
  Object.assign(report, {upcoming: upcoming(observed, today), positions: [], decisions: decisions(today), health: health(observed), scoreboard: scoreboard()});
  if (state === "filling") {
    hold({...qpld(observed), shares: 120, session_number: 1, mark: 3.16, gross: 2.4, borrow_cost: 0, net: 1.4});
    report.ticket.orders = [
      order("a", "QPLD", 990001, "SELL", 365, 120, "working", 3.18, ny("10", "09:30:04")),
      order("b", "WRNK", 990002, "SELL", 1140, 0, "submitting", 0.88, ny("10", "09:30:05"))];
    Object.assign(report.decisions.days[0], {rows: []});
  }
  if (["opening", "filling"].includes(state)) Object.assign(report.decisions.days[0], {rows: []});
  if (["held", "stale", "evening"].includes(state)) hold(qpld(state === "evening" ? ny("12", "16:00:05") : observed));
  if (["window", "overdue"].includes(state)) {
    const late = state === "overdue";
    const due = {...qpld(observed), session_number: 5, shares: late ? 130 : 215, mark: 2.71, gross: 171.55, borrow_cost: 8.35, net: 160.2,
      exit: late
        ? {state: "overdue", window_opens_at: iso(ny("17", "15:40:00")), attempts: 4, max_attempts: 4, last_attempt_at: iso(ny("17", "15:59:31")),
          note: "The last order was only partly filled. Another try is due in the morning."}
        : {state: "closing", window_opens_at: iso(ny("17", "15:40:00")), attempts: 1, max_attempts: 4, last_attempt_at: iso(observed - 26 * SECOND), note: null}};
    hold(due, jarq(observed));
    report.ticket.orders = [order("c", "QPLD", 990001, "BUY", 365, 365 - due.shares, late ? "cancelled" : "working", 2.74, ny("17", "15:40:12"))];
    report.ticket.fills = [{ref: ref("c"), at: iso(ny("17", "15:40:19")), shares: 365 - due.shares, price: 2.72, commission: 1, commission_source: "broker"}];
  }
  return report;
}
