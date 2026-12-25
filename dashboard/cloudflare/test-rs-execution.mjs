import assert from "node:assert/strict";
import { createHmac } from "node:crypto";
import { readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { test } from "node:test";
import { runInNewContext } from "node:vm";
import { onRequestPost } from "../functions/api/v2/portfolio/ingest.js";
import { onRequestGet } from "../functions/api/v2/portfolio/rs-execution.js";
import { publicPilotStatus } from "../functions/api/v2/portfolio/rs-pilot.js";
import { clockFor, reportFor } from "./fixtures/rs-live-reports.mjs";
import { FakeClock, loadScripts } from "./spa-harness.mjs";

const key = "paper-test-key".repeat(4);
const id = "a".repeat(32);
const url = "https://ssi.invalid/api/v2/portfolio";
const domain = "rs_execution_paper";
const ref = "RSPAPER|" + "b".repeat(20);

function database(raw) {
  return {prepare(sql) {
    const statement = raw.prepare(sql);
    function query(args) {
      return {
        first: async () => statement.get(...args),
        all: async () => ({results: statement.all(...args)}),
        run: async () => ({meta: statement.run(...args)}),
      };
    }
    return {...query([]), bind: (...args) => query(args)};
  }};
}

function request(body, { signingKey = key, purpose = domain } = {}) {
  const bytes = JSON.stringify(body);
  const ts = String(Math.floor(Date.now() / 1000));
  const nonce = "c".repeat(32);
  return new Request(url + "/ingest", {method: "POST", body: bytes, headers: {
    "x-ssi-ingest-purpose": purpose,
    "x-portfolio-timestamp": ts,
    "x-portfolio-nonce": nonce,
    "x-portfolio-signature": createHmac("sha256", signingKey).update(`${domain}\n${ts}\n${nonce}\n${bytes}`).digest("hex"),
  }});
}

test("paper ingestion is domain-separated, replay-safe, paper-scoped and owner-readable", async () => {
  const raw = new DatabaseSync(":memory:");
  raw.exec(readFileSync(new URL("./migrations/0028_reverse_split_execution.sql", import.meta.url), "utf8"));
  const portfolioKey = "unrelated-portfolio-key".repeat(3);
  const env = {DB: database(raw), PORTFOLIO_INGEST_TOKEN: portfolioKey, RS_EXECUTION_PUBLISH_KEY: key};
  const clock = Date.now();
  const at = n => new Date(clock + n).toISOString();
  const send = req => onRequestPost({env, request: req});
  const body = {
    schema: "rs_execution.v1", mode: "paper", session_id: id, observed_at: at(0), ended: false,
    orders: [{ref}], fills: [], events: [{ref}], positions: [], pnl: {currency: "USD"},
  };
  const probe = await send(request({schema: "rs_execution_probe.v1"}));
  assert.deepEqual(await probe.json(), {available: true});
  assert.equal(raw.prepare("SELECT count(*) AS n FROM rs_execution_paper").get().n, 0);
  assert.equal((await send(request(body, {signingKey: portfolioKey}))).status, 401);
  assert.equal((await send(request(body, {purpose: ""}))).status, 401);
  assert.equal((await send(request({...body, mode: "live"}))).status, 422);
  assert.equal((await send(request({...body, observed_at: at(-31_000)}))).status, 422);
  assert.equal((await send(request({...body, orders: [{ref: ref.replace("PAPER", "LIVE")}]}))).status, 422);
  assert.equal((await (await send(request(body))).json()).stored, true);
  assert.equal((await (await send(request(body))).json()).stored, false);
  assert.equal((await (await send(request({...body, events: [], observed_at: at(1)}))).json()).stored, false);
  const quality = {schema: "rs_execution_quality.v1", entry: {filled_shares: 1}, cover: {filled_shares: 0}};
  const closed = {...body, ended: true, fills: [{ref}], execution_quality: quality, observed_at: at(2)};
  assert.equal((await (await send(request(closed))).json()).stored, true);
  assert.equal((await (await send(request({...closed, ended: false, observed_at: at(3)}))).json()).stored, false);

  const read = new Request(url + "/rs-execution");
  assert.equal((await onRequestGet({request: read, env, data: {}})).status, 401);
  assert.equal((await onRequestGet({request: read, env, data: {humanViewer: {role: "reader"}}})).status, 403);
  const res = await onRequestGet({request: read, env, data: {humanViewer: {role: "owner"}}});
  assert.equal(res.headers.get("cache-control"), "no-store, private");
  const payload = await res.json();
  assert.equal(payload.mode, "paper");
  assert.equal(payload.snapshot.ended, true);
  assert.equal(payload.snapshot.fills.length, 1);
  assert.deepEqual(payload.snapshot.execution_quality, quality);
  raw.close();
});

test("pilot distinguishes idle gates, missing and unrun checks, and watchdog from broker recovery", async () => {
  const elements = new Map(), window = {};
  const host = {isConnected: true, closest: () => null, matches: () => true, querySelector(selector) {
    if (!elements.has(selector)) elements.set(selector, {dataset: {}, options: [], handlers: {},
      querySelectorAll: () => [], setAttribute() {}, addEventListener(k, fn) { this.handlers[k] = fn; }});
    return elements.get(selector);
  }};
  const snapshot = {observed_at: new Date().toISOString(), feed: {fresh: true}, watchdog_current: true,
    watchdog_state: "idle", broker_recovery_enabled: false, claims_directory_present: true,
    ticket: {orders: [], fills: [], events: [], journal_status: "current"},
    candidates: [{ticker: "INEO", outcome: "audit_only", reason: "Previously completed split"}]};
  const fetch = async url => ({ok: true, json: async () => url.includes("rs-execution")
    ? {mode: "paper", sessions: [], snapshot: null} : {mode: "live_pilot", snapshot}});
  runInNewContext(readFileSync(new URL("../reverse-split-execution.js", import.meta.url), "utf8"),
    {window, document: {}, fetch, AbortController, setTimeout: () => 0, clearTimeout() {}});
  window.ReverseSplitExecutionViz.attach(host);
  await new Promise(resolve => setImmediate(resolve));
  const html = () => host.querySelector("[data-rse-pilot-content]").innerHTML;
  assert.match(html(), /No entry window/);
  assert.match(html(), /No active candidate contract/);
  assert.match(html(), /Shared-account safeguards<\/span><strong>Healthy/);
  assert.match(html(), /Watchdog idle<br>Broker recovery disabled by policy/);
  assert.match(html(), /same-session pilot/);
  Object.assign(snapshot, {entry_method: "split_open", hold_sessions: 5, watchdog_state: "holding",
    planned_cover_at: "2026-12-24T17:59:00Z"});
  snapshot.ticket.shares_short = 17;
  await host.querySelector("[data-rse-pilot-refresh]").handlers.click();
  assert.match(html(), /split day through session five/);
  assert.match(html(), /Target cover/);
  assert.doesNotMatch(html(), /same-session pilot|same-day round trip/);
  assert.match(html(), /Watchdog holding/);
  snapshot.candidates.push({ticker: "TEST", identity_check: "pass", halt_check: "stale",
    ssr_check: "missing", borrow_check: "not_run", reason: "Eligibility incomplete"});
  snapshot.ticket.halted = true;
  await host.querySelector("[data-rse-pilot-refresh]").handlers.click();
  assert.match(html(), /TEST · stale/);
  assert.match(html(), /TEST · missing/);
  assert.match(html(), /TEST · Not run · Eligibility incomplete/);
  assert.match(html(), /Shared-account safeguards<\/span><strong>Blocked/);
  assert.match(html(), /Journal halt/);
  assert.doesNotMatch(html(), /Skip confirmed restrictions/);
  snapshot.unknown_ssr_limit = "nbb_plus_cent";
  Object.assign(snapshot.candidates.at(-1), {halt_check: "pass", ssr_check: "unknown_above_bid_only",
    borrow_check: "pass"});
  await host.querySelector("[data-rse-pilot-refresh]").handlers.click();
  assert.match(html(), /Skip confirmed restrictions/);
  assert.match(html(), /SSR<\/span><strong>Conditional/);
  assert.match(html(), /TEST · Unknown · Short limit at national best bid \+ \$0\.01 only/);
  snapshot.unknown_ssr_limit = "nbb_plus_tick";
  for (const state of ["restricted", "unknown"]) {
    snapshot.candidates.at(-1).ssr_check = state + "_above_bid_only";
    await host.querySelector("[data-rse-pilot-refresh]").handlers.click();
    assert.match(html(), /SSR<\/span><strong>Conditional/);
    assert.match(html(), /one valid tick above the national best bid/i);
    assert.match(html(), new RegExp("TEST · " + state + " · One tick above", "i"));
    assert.doesNotMatch(html(), /Skip confirmed restrictions|\$0\.01 only/);
  }
});

test("paper panel renders quote coverage, a true zero cost, and older snapshots", async () => {
  const elements = new Map();
  const host = {isConnected: true, closest: () => null, matches: () => true, querySelector(selector) {
    if (!elements.has(selector)) elements.set(selector, {open: true, value: "", dataset: {}, options: [],
      innerHTML: "", handlers: {}, querySelectorAll: () => [], setAttribute() {},
      addEventListener(name, callback) { this.handlers[name] = callback; }});
    return elements.get(selector);
  }};
  const entry = {requested_shares: 10, filled_shares: 8, outstanding_shares: 2, benchmarks: {
    decision: {signed_cost_bps: 0, measured_shares: 8},
    submit: {signed_cost_bps: 4.75, measured_shares: 6},
    fill_observed: {signed_cost_bps: null, measured_shares: 0},
  }};
  const cover = {requested_shares: 0, filled_shares: 0, outstanding_shares: 0, benchmarks: {}};
  const snapshot = {mode: "paper", observed_at: new Date().toISOString(), orders: [], positions: [],
    events: [], fills: [], pnl: {}, execution_quality: {schema: "rs_execution_quality.v1", entry, cover}};
  const window = {};
  const fetch = async url => ({ok: true, json: async () => url.includes("rs-execution")
    ? {mode: "paper", sessions: [], snapshot} : {mode: "live_pilot", snapshot: null}});
  runInNewContext(readFileSync(new URL("../reverse-split-execution.js", import.meta.url), "utf8"),
    {window, document: {}, fetch, AbortController, setTimeout: () => 0, clearTimeout() {}});
  const view = window.ReverseSplitExecutionViz;
  view.attach(host);
  await new Promise(resolve => setImmediate(resolve));
  const panel = host.querySelector("[data-rse-content]");
  assert.match(panel.innerHTML, /Paper execution quality/);
  assert.match(panel.innerHTML, /0 bp<small>8 of 8 shares priced/);
  assert.match(panel.innerHTML, /\+4\.75 bp<small>6 of 8 shares priced/);
  assert.match(panel.innerHTML, /—<small>0 of 8 shares priced/);
  assert.match(panel.innerHTML, /Buy to cover/);
  if (elements.has("[data-rse-pilot-content]")) {
    assert.doesNotMatch(elements.get("[data-rse-pilot-content]").innerHTML, /Paper execution quality/);
  }
  delete snapshot.execution_quality;
  await host.querySelector("[data-rse-refresh]").handlers.click();
  assert.doesNotMatch(panel.innerHTML, /Paper execution quality/);
  assert.match(panel.innerHTML, /Marked paper P&amp;L|Marked paper P&L/);
  view.dispose(host);
});

// The live page. Snapshots pass through the real endpoint filter, so these tests see what a browser sees.
const SECOND = 1000, MINUTE = 60 * SECOND, HOUR = 60 * MINUTE;
const scripts = ["market-sessions.js", "reverse-split-execution.js"];
const {page, refreshDelay, render} = loadScripts(scripts).window.ReverseSplitExecutionViz;
const at = text => Date.parse(text);
const plain = html => html.replace(/<[^>]+>/g, " ").replace(/&#39;/g, "'").replace(/&amp;/g, "&").replace(/[\s\u202f]+/g, " ").trim();
const grey = html => [...html.matchAll(/class="[^"]*rse-old[^"]*">(.*?)<\//g)].map(match => plain(match[1]));

// The page's words for a state. `change` edits the raw report first, `later` moves the clock on without a new one.
function show(state, {change = () => {}, later = 0, now = clockFor(state) + later, link} = {}) {
  const report = reportFor(state);
  change(report);
  const view = page(publicPilotStatus(report), now, link);
  return {...view, html: view.parts, ...Object.fromEntries(Object.entries(view.parts).map(([name, html]) => [name, plain(html)]))};
}
const has = (text, ...parts) => { for (const part of parts) assert.ok(text.includes(part), `"${part}" is missing from: ${text}`); };
const lacks = (text, ...parts) => { for (const part of parts) assert.ok(!text.includes(part), `"${part}" should not be in: ${text}`); };

test("the status line answers what is on, what is open and what comes next", () => {
  const quiet = show("quiet");
  has(quiet.clock, "Last report 30 s ago", "Refreshes every 60 s", "11:05 AM in New York");
  has(quiet.status, "✓ No problems reported", "Trading ✓ On New shorts allowed through Fri, Feb 26", "Open shorts 0 of 2 Nothing open",
    "Next QPLD and WRNK can be sold short in 22 h 24 min Wed, Feb 10, 9:30 AM");
  has(quiet.now, "Nothing is open.");
  has(show("opening").status, "QPLD and WRNK can be sold short in 2 min 12 s 9:30 AM");
  has(show("filling").status, "Open shorts 1 of 2 QPLD", "WRNK entry window closes in 8 s");
  has(show("held").status, "Open shorts 1 of 2 QPLD", "QPLD buy-back window opens in 5 days Wed, Feb 17, 3:40 PM. Due by then but blocked: PLMQ");
  has(show("window").status, "Open shorts 2 of 2 QPLD and JARQ", "QPLD buy-back window closes in 18 min 40 s 4:00 PM");
  // Splits the program can't trade never count as the next event, but the ones due sooner are named.
  const later = {later: 30 * SECOND, change: report => { report.positions = []; report.ticket.orders = []; report.ticket.shares_short = 0; }};
  has(show("filling", later).status, "Next NELQ can be sold short in 7 days Thu, Feb 18, 9:30 AM. Due by then but blocked: TRZK and PLMQ");
  has(show("quiet", {change: report => { report.upcoming.rows = report.upcoming.rows.filter(row => row.ticker === "KOVX"); }}).status,
    "Next The market opens in 22 h 24 min Wed, Feb 10, 9:30 AM");
});

test("trading says why it is off, paused or limited to exits", () => {
  const cases = [
    [{armed: false, arm_reason: "arm expired"}, "Off Your permission has expired"],
    [{armed: false, arm_reason: "armed", host_approved: false}, "Off This machine is not approved to trade"],
    [{armed: false, arm_reason: "arm schema or launch mode mismatch"}, "Off Your permission belongs to the older program"],
    [{armed: false, arm_reason: "some newer reason"}, "Off Some newer reason"],
    [{armed: false, arm_reason: "practice only, no order is sent", launch_mode: "rehearsal"}, "○ Practice No order is sent"],
    [{entry_authorized_today: false, entry_arm_reason: "outside owner-authorized portfolio entry dates"}, "Exits only Today is outside the dates you approved"],
    [{entry_through: undefined}, "On New shorts allowed Open shorts"],
  ];
  for (const [change, expected] of cases) has(show("quiet", {change: report => Object.assign(report, change)}).status, expected);
  // A program whose buy-backs need no permission raises no alarm when the permission ends.
  const ended = state => show(state, {change: report => Object.assign(report, {armed: false, arm_reason: "arm expired", exits_need_permission: false})}).status;
  has(ended("held"), "✓ No problems reported", "Exits only Your permission has expired. Open shorts still close on time");
  has(ended("quiet"), "✓ No problems reported", "Off Your permission has expired");
  const stopped = show("quiet", {change: report => { report.scoreboard.stop = {state: "paused", reason: "Three losses in a row"}; }});
  has(stopped.status, "! A stop rule has fired Three losses in a row", "Paused Three losses in a row");
  has(stopped.health, "Stop rule ! Fired. New shorts are paused Three losses in a row");
  has(show("quiet", {change: report => { report.scoreboard.stop = {state: "review", reason: null}; }}).health, "Fired. Waiting for your review");
  has(show("quiet", {change: report => { report.ticket.halted = true; }}).status, "New shorts are on hold", "Paused");
});

test("each open short shows its entry, price, profit, session and the way out", () => {
  has(show("held").now, "QPLD 365 shares short $3.18 Wed, Feb 10, 9:30 AM $2.94 Delayed quote, 30 s ago",
    "+$81.48 price +$87.60, borrow -$4.12, other costs -$2.00", "3 of 5", "Opens in 5 days Wed, Feb 17, 3:40 PM");
  has(show("window").now, "○ Buying back , closes in 18 min 40 s Due 4:00 PM", "150 of 365 shares bought back today", "1 of 4 tries used, last 1 min ago",
    "○ Buying back QPLD 150 of 365 shares at $2.74 or lower. Working, sent 3:40:12 PM.");
  has(show("filling").now, "○ Selling WRNK 0 of 1,140 shares at $0.88 or higher. Submitting, sent 9:30:05 AM.");
  const overdue = show("overdue");
  has(overdue.now, "✕ Overdue by 8 min Due 4:00 PM", "235 of 365 shares bought back today", "4 of 4 tries used, last 8 min ago", "Another try is due in the morning.");
  has(overdue.status, "✕ QPLD is overdue 130 shares still short 8 min after the deadline.", "Next Buy back QPLD Was due 4:00 PM");

  const exit = change => ({change: report => Object.assign(report.positions[0].exit, change)});
  has(show("held", exit({state: "attention", note: "The stock is halted"})).status, "✕ QPLD needs attention The stock is halted");
  has(show("held", exit({state: "window_open"})).now, "○ Window open");
  // Between reports the clock moves a short into its window, then past its deadline.
  has(show("held", {now: at("2027-02-17T15:40:01-05:00")}).now, "Window open , closes in 19 min 59 s");
  has(show("window", {now: at("2027-02-17T16:02:01-05:00")}).status, "✕ QPLD is not confirmed closed It was due 4:00 PM. The last report still shows 215 shares short.");
  const bare = show("held", {change: report => Object.assign(report.positions[0], {mark: null, gross: null, borrow_cost: null, net: null, exit: null, session_number: null})});
  has(bare.now, "No price", "Not given", "Due in 5 days Wed, Feb 17, 4:00 PM");
  lacks(bare.now, "$0.00", "NaN", "null");
});

test("doubt about what is open never reads as nothing open", () => {
  const none = report => { report.positions = []; report.ticket.shares_short = 0; report.ticket.orders = []; };
  const open = change => show("held", {change: report => { none(report); change(report); }});
  has(open(() => {}).status, "Open shorts 0 of 2 Nothing open");
  has(open(report => { report.ticket = {journal_present: false, journal_status: "missing", shares_short: null}; }).status, "0 of 2 Nothing open");
  const doubts = [
    [report => { report.positions = "broken"; report.ticket.shares_short = null; }, "The list of open shorts could not be read", "? Unknown"],
    [report => { report.ticket.journal_status = "unavailable"; report.ticket.shares_short = null; }, "The program can't read its trade records", "? Unknown"],
    [report => { report.ticket.shares_short = 40; }, "A short may be missing from the list", "? 40 shares"],
    [report => { report.positions = [reportFor("held").positions[0]]; report.ticket.shares_short = 400; }, "The trade records show 400 shares short. The list accounts for 365.", "? 400 shares"],
    [report => { report.ticket.orders = reportFor("filling").ticket.orders; }, "The trade records show 120 shares short. The list accounts for 0.", "? 120 shares"],
    [report => { report.positions = Array.from({length: 13}, () => reportFor("held").positions[0]); }, "1 open short not shown", "13 of 2"],
  ];
  for (const [change, problem, count] of doubts) {
    const view = open(change);
    has(view.status, "✕ ", problem, count);
    lacks(view.status + view.now, "Nothing open", "Nothing is open", "No problems reported");
  }
  // Shares bought back today for one stock never hide shares sold for another.
  const mixed = open(report => { report.ticket.orders = [...reportFor("filling").ticket.orders,
    {...reportFor("window").ticket.orders[0], conid: 990009, ticker: "HAXL", filled: 365, state: "filled"}]; });
  has(mixed.status, "? 120 shares");
});

test("every check reads as passed, failed, missing or known at the open, and a blocked name names its stoppers", () => {
  const {upcoming, html} = show("quiet");
  has(upcoming, "Tue, Feb 9 to Tue, Feb 23, list made 11:04 AM",
    "✕ Blocked by 3 checks ✕ Broker listing failed The broker still lists the shares from before the split ? Borrow fee missing No fee received this morning ? Shares to borrow missing",
    "○ Known at the open: Not halted, Short-sale rule", "✓ Passed: Split terms, Announcement, Repeat split, Release time, Score, Free slot, Trading on",
    "✓ Ready", "○ Waiting ○ Known at the open: Shares to borrow, Not halted, Short-sale rule", "Quillpad Therapeutics Holdings 2nd split, 1 for 30",
    "63.8 41% a year 18,500 shares, 11 min ago 320 shares about $998 at $3.12", "How it sells: Sell at the best bid, one order for each stock.",
    "2 more splits the program will not trade", "KOVX Thu, Feb 18, 1st split, 1 for 20. Not a repeat split: First split on record");
  assert.equal(html.upcoming.match(/<tr data-key/g).length, 6);
  const wording = {
    terms: ["Split terms", "Split terms failed", "Split terms missing"], repeat: ["Repeat split", "Not a repeat split", "Split history missing"],
    trading_volume: ["Trading volume", "Too little trading", "Trading volume missing"], halt: ["Not halted", "Halted", "Halt status missing"], slot: ["Free slot", "No free slot", "Free slots unknown"],
    trading_on: ["Trading on", "Trading off", "Trading permission unknown"], new_rule: ["New rule", "New rule failed", "New rule missing"],
  };
  for (const [name, [passed, failed, missing]] of Object.entries(wording)) {
    const one = (state, check) => show("quiet", {change: report => { report.upcoming.rows = [{...report.upcoming.rows[0], state, checks: [{name, state: check, detail: null}]}]; }}).upcoming;
    has(one("ready", "pass"), "✓ Passed: " + passed);
    has(one("waiting", "later"), "○ Known at the open: " + passed);
    has(one("blocked", "fail"), "✕ Blocked by 1 check ✕ " + failed);
    has(one("blocked", "missing"), "✕ Blocked by 1 check ? " + missing);
  }
  const odd = show("quiet", {change: report => {
    report.upcoming.rows = [{...report.upcoming.rows[0], state: "blocked", checks: []}, {...report.upcoming.rows[1], entry_day: "2027-02-09"}];
    report.upcoming.omitted = 7;
  }}).upcoming;
  has(odd, "Blocked, no reason given", "if it clears", "Sells Tue, Feb 9", "7 more splits did not fit in the report.");
  has(show("quiet", {change: report => { report.upcoming.rows = []; }}).upcoming, "No split the program could trade in these sessions.");
});

test("every decision shows its reasons, order, fill and both results", () => {
  const {decisions, html} = show("held");
  has(decisions, "Today, Fri, Feb 12 Nothing decided yet", "Wed, Feb 10 1 traded, 1 not filled",
    "QPLD ✓ Traded Every check passed at 9:29 AM 365 shares sold at $3.18 of 365 ordered, limit $3.18, 9:30:09 AM +$81.48 so far, still open Not finished sold at $3.21",
    "WRNK ○ Not filled No buyer at the limit price before the window closed 0 of 1,140 shares sold limit $0.88 No trade",
    "BRVQ – Refused No shares to borrow at 9:25 AM The gap between bid and ask was 6.1% No order No trade -16.0% sold at $1.62, bought back at $1.88",
    "ZUMQ – Not eligible First split on record", "Fri, Feb 5 No splits to decide on", "LUMQ ! Missed The program was restarting at the open",
    "Not in this report +11.6%", "What the model assumes: Sold at the first price of the day");
  // Only the newest day with names starts open.
  assert.deepEqual([...html.decisions.matchAll(/<details class="rse-day" data-key="([^"]+)"( open)?>/g)].map(match => [match[1], Boolean(match[2])]),
    [["2027-02-10", true], ["2027-02-08", false], ["2027-02-04", false]]);
  const closed = show("held", {change: report => { report.decisions.days.at(-1).rows[0].live = {exit: 4.2, net: 81.9, return_pct: 8.7}; }});
  has(closed.decisions, "+8.7% +$81.90, bought back at $4.20 +11.6%");
  has(show("held", {change: report => { report.decisions.days = []; }}).decisions, "No decisions recorded yet.");
  // An order that was only worked out never reads as one that found no buyer.
  const unsent = show("held", {change: report => { Object.assign(report.decisions.days[1].rows[1],
    {outcome: "refused", reasons: [], order: {shares: 333, limit_price: 3, state: "not_sent", filled: 0}}); }});
  has(unsent.decisions, "WRNK – Refused No reason given Not sent 333 shares at about $3.00 No trade");
  lacks(unsent.decisions, "0 of 333");
});

test("health shows each feed against its limit, the file, the version, the rehearsal and the scoreboard", () => {
  const {health} = show("quiet");
  has(health, "Program report ✓ On time 30 s of 2 min", "Announcement feed ✓ On time 45 s of 5 min", "Broker loan file ✓ On time 11 min of 30 min 19,204 stocks listed",
    "Trading file size ✓ Fits 812 KB of 2.5 MB splits.json", "Program version ✓ Current Checked 3 h ago Running a1b2c3d4", "Last rehearsal ✓ Clean Fri, Feb 5 Fifth in a row",
    "Round trips 4 of 25", "Result after costs +$61.37 +$15.34 or +1.9% a trade", "Winners 3 of 4", "Stop rule ✓ None has fired");
  lacks(health, "14 s ago"); // True when written, wrong a minute later.
  const bad = show("quiet", {change: report => {
    Object.assign(report.health.items[0], {state: "late"});
    Object.assign(report.health.items[1], {state: "down"});
    Object.assign(report.health.items[2], {at: "2027-02-09T16:00:00Z"}); // Called fine, but four minutes old when the report was written.
    Object.assign(report.health.items[3], {state: "unknown", at: null});
    Object.assign(report.health, {file: {name: "splits.json", bytes: 2_600_000, limit: 2_500_000}, rehearsal: {day: "2027-02-08", state: "failed", detail: "Stopped at the third step"}});
    Object.assign(report.health.release, {state: "behind", expected: "e5f6a7b8", checked_at: "2027-02-04T14:00:00Z"});
  }});
  has(bad.health, "Announcement feed ! Late", "Exchange notices ✕ Down", "Trading halts ! Late", "Broker loan file ? Unknown No time given",
    "Trading file size ✕ Too large 2.6 MB of 2.5 MB", "Program version ! Behind", "Running a1b2c3d4, expected e5f6a7b8", "Last rehearsal ! Failed Mon, Feb 8 Stopped at the third step");
  has(bad.status, "! Announcement feed: late Last update 11:04 AM, limit 5 min. 5 more problems", "Exchange notices: down", "Trading halts: late Last update 11:00 AM, limit 2 min 30 s.", "The trading file is over its size limit",
    "The program is running an older version", "The last rehearsal was not clean");
  assert.ok(grey(bad.html.health).some(text => text.startsWith("Checked 5 days ago")));
  has(show("quiet", {change: report => { report.health.rehearsal = null; report.health.file.bytes = 2_000_000; }}).health, "None yet", "! Nearly full 2 MB of 2.5 MB");
});

test("the most urgent problem comes first and the rest stay one click away", () => {
  const {status, voice, html} = show("overdue", {change: report => {
    report.scoreboard.stop = {state: "review", reason: "Loss limit reached"};
    report.health.items[0].state = "late";
    report.ticket.orders[0].state = "uncertain";
    report.watchdog_state = "needs_review";
  }});
  assert.equal(voice, "QPLD is overdue");
  assert.match(html.status, /^<div class="rse-verdict" data-tone="bad" data-stale="false"><p>.*QPLD is overdue/);
  has(status, "4 more problems ✕ An order for QPLD is unconfirmed");
  assert.ok(status.indexOf("The safety monitor asks for a review") < status.indexOf("A stop rule has fired"), "red before amber");
  const red = (change, text) => { const view = show("held", {change}); has(view.status, "✕ " + text); };
  red(report => { report.armed = false; report.arm_reason = "arm expired"; }, "Trading is off while a short is open Your permission has expired. The buy-back may not run.");
  red(report => { report.watchdog_state = "recovery_required"; }, "The safety monitor asks for a manual recovery");
  red(report => { Object.assign(report, {watchdog_current: false, watchdog_state: "no_current_report"}); }, "The safety monitor has not reported");
  red(report => { Object.assign(report, {watchdog_state: "needs_review", watchdog_issue: "flat_confirmation_missing"}); }, "The broker has not confirmed that the last trade is closed");
  red(report => { Object.assign(report, {watchdog_state: "needs_review", watchdog_reason: "IBKR shows 40 shares we have no record of"}); },
    "The safety monitor asks for a review IBKR shows 40 shares we have no record of.");
  has(show("quiet", {change: report => { report.watchdog_current = false; }}).status, "! The safety monitor has not reported");
  has(show("quiet", {change: report => { report.claims_directory_present = false; }}).status, "! New orders are blocked");
  has(show("quiet", {link: {error: "The dashboard took too long to answer."}}).status, "! The latest report could not be loaded The dashboard took too long to answer.");
});

test("numbers turn grey at their limits with no new report, and a stopped report is unmistakable", () => {
  const observed = at(reportFor("held").observed_at), held = seconds => show("held", {now: observed + seconds * SECOND});
  assert.equal(held(120).stale, false);
  has(held(120).status, "No problems reported");
  const stale = held(121);
  assert.equal(stale.stale, true);
  assert.equal(stale.voice, "This page is out of date");
  assert.match(stale.html.status, /^<div class="rse-verdict" data-tone="bad" data-stale="true">/);
  has(stale.status, "✕ This page is out of date The last report is from 11:19 AM, 2 min ago. One is due every minute while the market is open. Everything below is from that report.");
  has(stale.health, "Program report ✕ Late");
  has(show("stale").status, "The last report is from 10:42 AM, 6 min ago.");
  // The price was nine seconds old when the report was written, the borrow data eleven minutes.
  assert.ok(!grey(held(290).html.now).length);
  assert.deepEqual(grey(held(292).html.now), ["$2.94", "+$81.48"]);
  has(held(292).now, "over its 5 min limit");
  assert.deepEqual(grey(held(292).html.decisions), ["+$81.48"]);
  assert.deepEqual(grey(show("quiet").html.upcoming), ["142% a year"]);
  assert.deepEqual(grey(show("quiet", {later: 19 * MINUTE}).html.upcoming).length, 5);
  // A feed that was on time goes grey between reports. That is not an alarm.
  const halts = show("quiet", {change: report => { report.health.items[2].at = new Date(at(report.observed_at) - 125 * SECOND).toISOString(); }});
  has(halts.health, "Trading halts – Was on time 2 min of 2 min 30 s");
  has(halts.status, "No problems reported");
  has(show("quiet", {change: report => { report.upcoming.at = "2027-02-08T21:00:00Z"; }}).status, "The list of coming splits is old It was made Mon, Feb 8, 4:00 PM.");
  const ahead = show("quiet", {later: -10 * MINUTE});
  assert.equal(ahead.stale, true);
  has(ahead.status, "The report is dated ahead of this clock");
});

test("a finished session stays trusted overnight, over a weekend and a holiday, until reports are due again", () => {
  const closing = time => show("evening", {now: at(time)});
  for (const time of ["2027-02-12T19:40:00-05:00", "2027-02-13T12:00:00-05:00", "2027-02-15T11:00:00-05:00", "2027-02-16T09:24:59-05:00"]) {
    const view = closing(time); // Monday the 15th is a market holiday.
    assert.equal(view.stale, false, time);
    assert.deepEqual(grey(view.html.now), [], time);
    has(view.clock, "market closed");
  }
  const morning = closing("2027-02-16T09:25:00-05:00");
  assert.equal(morning.stale, true);
  has(morning.status, "None has arrived for the latest session.");
  const died = show("evening", {change: report => { report.observed_at = "2027-02-12T20:40:40Z"; }});
  assert.equal(died.stale, true);
  has(died.status, "The last report is from 3:40 PM", "Reports stopped before the close.");
  // The day after Thanksgiving closes at 1 PM, so silence after that is normal.
  const early = {change: report => { report.observed_at = "2027-11-26T17:59:40Z"; report.upcoming.at = report.observed_at; }};
  assert.equal(show("quiet", {...early, now: at("2027-11-26T15:00:00-05:00")}).stale, false);
  assert.equal(show("quiet", {...early, now: at("2027-11-29T10:00:00-05:00")}).stale, true);
});

test("the page asks every 15 seconds near the open, and near the close only while a short is open", () => {
  const cases = [
    ["2027-02-10T09:20:00-05:00", false, 60], ["2027-02-10T09:24:30-05:00", false, 30], ["2027-02-10T09:25:00-05:00", false, 15],
    ["2027-02-10T09:34:59-05:00", false, 15], ["2027-02-10T09:35:00-05:00", false, 60], ["2027-02-10T15:20:00-05:00", false, 60],
    ["2027-02-10T15:14:20-05:00", true, 40], ["2027-02-10T15:15:00-05:00", true, 15], ["2027-02-10T16:04:59-05:00", true, 15],
    ["2027-02-10T16:05:00-05:00", true, 60], ["2027-02-10T20:00:00-05:00", true, 60],
    ["2027-07-07T09:25:00-04:00", false, 15], ["2027-07-07T09:24:00-04:00", false, 60], // Summer time.
    ["2027-11-26T12:15:00-05:00", true, 15], ["2027-11-26T13:05:00-05:00", true, 60], ["2027-11-26T15:30:00-05:00", true, 60], // Early close.
    ["2027-02-15T09:30:00-05:00", true, 60], ["2027-02-13T09:30:00-05:00", true, 60], // Holiday, Saturday.
  ];
  for (const [time, holding, wait] of cases) assert.equal(refreshDelay(at(time), holding), wait * SECOND, `${time} ${holding ? "holding" : "flat"}`);
  has(show("window").clock, "Refreshes every 15 s");
});

// The page in a fake browser: a clock the test drives, one panel, and a scripted endpoint.
function open(start, answer = now => ({mode: "live_pilot", snapshot: publicPilotStatus(reportFor("quiet", now))})) {
  const clock = new FakeClock(at(start)), calls = [], nodes = new Map(), panel = {on: true, classList: {contains: () => panel.on}};
  const app = loadScripts(scripts, {clock, routes: (url, init) => { if (url.includes("rs-pilot")) { calls.push(clock.now); return answer(clock.now, init); } return {mode: "paper", sessions: []}; }});
  const host = {isConnected: true, matches: () => true, closest: () => panel, querySelector(selector) {
    if (!nodes.has(selector)) nodes.set(selector, {dataset: {}, innerHTML: "", handlers: {}, options: [], querySelectorAll: () => [], setAttribute() {},
      addEventListener(name, run) { this.handlers[name] = run; }});
    return nodes.get(selector);
  }};
  app.window.ReverseSplitExecutionViz.attach(host);
  let counted = 0;
  return {app, clock, calls, panel, host, part: name => plain(host.querySelector(`[data-rse-part="${name}"]`).innerHTML),
    find: name => host.querySelector(`[data-rse-${name}]`),
    // Let time pass, and say how many requests went out since the last look.
    async run(ms) { await clock.advance(ms); const sent = calls.length - counted; counted = calls.length; return sent; }};
}

test("polling follows the clock, stops while hidden, and asks at once when shown again", async () => {
  const view = open("2027-02-10T09:23:00-05:00");
  assert.equal(await view.run(0), 1);
  assert.equal(await view.run(2 * MINUTE), 2);
  assert.equal(view.calls.at(-1), at("2027-02-10T09:25:00-05:00"));
  assert.equal(await view.run(10 * MINUTE), 40);
  assert.equal(await view.run(3 * MINUTE), 3);

  view.app.setHidden(true);
  assert.equal(await view.run(30 * MINUTE), 0);
  view.app.setHidden(false);
  assert.equal(await view.run(0), 1);
  // Another dashboard tab hides the panel without hiding the browser tab.
  view.panel.on = false;
  assert.equal(await view.run(3 * MINUTE), 0);
  view.panel.on = true;
  assert.equal(await view.run(SECOND), 1);
  // Someone puts the computer's clock back an hour. Real timers run on, so these move with it.
  view.clock.now -= HOUR;
  for (const timer of view.clock.timers) timer.at -= HOUR;
  assert.equal(await view.run(SECOND), 1);

  await view.find("pilot-refresh").handlers.click();
  assert.equal(await view.run(0), 1);
  view.app.window.ReverseSplitExecutionViz.dispose(view.host);
  assert.equal(await view.run(HOUR), 0);
  view.app.setHidden(false);
  assert.equal(await view.run(HOUR), 0);
});

test("near the close it stays fast until the short is bought back", async () => {
  const bought = at("2027-02-17T15:35:00-05:00");
  const view = open("2027-02-17T15:30:00-05:00", now => ({mode: "live_pilot", snapshot: publicPilotStatus(reportFor(now < bought ? "window" : "quiet", now))}));
  await view.run(0);
  assert.equal(await view.run(4 * MINUTE), 16);
  await view.run(2 * MINUTE);
  has(view.part("status"), "0 of 2");
  assert.equal(await view.run(5 * MINUTE), 5);
});

test("with no new report the open page greys by itself, and a failed request keeps the last numbers", async () => {
  let mode = "frozen";
  const frozen = {mode: "live_pilot", snapshot: publicPilotStatus(reportFor("held"))};
  const answers = {frozen: () => frozen, broken: () => ({__status: 503, __body: {error: "The NY4 report is unreadable. <b>"}}),
    signedout: () => ({__status: 401, __body: {error: "Owner access required."}}), away: () => { throw new TypeError("Failed to fetch"); },
    stuck: (now, init) => new Promise((_, reject) => init.signal.addEventListener("abort", () => reject(new Error("aborted"))))};
  const view = open("2027-02-12T11:20:05-05:00", (now, init) => answers[mode](now, init));
  await view.run(0);
  assert.equal(view.find("live").dataset.stale, "false");
  has(view.part("now"), "$2.94 Delayed quote, 30 s ago");
  await view.run(95 * SECOND);
  assert.equal(view.find("live").dataset.stale, "false");
  await view.run(2 * SECOND);
  assert.equal(view.find("live").dataset.stale, "true");
  has(view.find("voice").innerHTML, "This page is out of date");

  for (const [next, text] of [["broken", "The NY4 report is unreadable. &lt;b&gt;"], ["signedout", "Only the owner can see this."],
    ["away", "The dashboard could not be reached. If this lasts, reload the page to sign in again."]]) {
    mode = next;
    await view.run(MINUTE);
    has(view.part("status"), "This page is out of date", text);
    has(view.part("now"), "QPLD 365 shares short");
  }
  mode = "stuck";
  const asked = view.calls.length;
  await view.run(MINUTE + 13 * SECOND);
  has(view.part("status"), "The dashboard took too long to answer.");
  mode = "frozen";
  assert.ok(await view.run(MINUTE) >= 1 && view.calls.length > asked, "it keeps asking after a request that never answered");
});

test("coming back to an old page asks first and raises the alarm only if the answer is old too", async () => {
  let release = () => {};
  const fresh = now => ({mode: "live_pilot", snapshot: publicPilotStatus(reportFor("held", now))});
  let slow = false;
  const view = open("2027-02-12T11:20:05-05:00", now => slow ? new Promise(done => { release = () => done(fresh(now)); }) : fresh(now));
  await view.run(0);
  view.app.setHidden(true);
  await view.run(20 * MINUTE);
  slow = true;
  view.app.setHidden(false);
  await view.run(2 * SECOND);
  has(view.part("status"), "○ Getting the latest report");
  assert.equal(view.find("live").dataset.stale, "true"); // Still grey while it asks.
  release();
  await view.run(SECOND);
  has(view.part("status"), "✓ No problems reported");
  assert.equal(view.find("live").dataset.stale, "false");
});

test("a computer clock that is wrong is corrected from the server's answer", async () => {
  const real = at("2027-02-12T11:20:05-05:00");
  for (const off of [-25 * MINUTE, 40 * MINUTE]) {
    const start = real + off, clock = now => now - off;
    const view = open(new Date(start).toISOString(), now => ({__headers: {date: new Date(clock(now)).toUTCString()},
      __body: {mode: "live_pilot", snapshot: publicPilotStatus(reportFor("held", clock(now)))}}));
    await view.run(0);
    has(view.part("clock"), "11:20 AM in New York");
    has(view.part("status"), "No problems reported");
  }
});

test("an older report still renders, says what is missing once, and keeps its detail", async () => {
  const old = show("old"), held = show("old-held");
  has(old.status, "– Off Your permission has expired", "0 of 2 Nothing open", "This report is from the older program.");
  has(held.status, "✓ On", "? 365 shares This report does not name them", "Planned buy-back in 5 days Wed, Feb 17, 3:59 PM");
  has(held.now, "365 shares short. Buy-back planned Wed, Feb 17, 3:59 PM, in 5 days. Price and profit are not in this report.");
  has(old.health, "Program report ✓ On time", "Announcement feed ✓ On time 1 min of 4 min");
  for (const view of [old, held]) {
    assert.equal(view.upcoming + view.decisions, "");
    lacks(Object.values(view.parts).join(""), "Not in this report", "Scoreboard", "undefined", "NaN");
  }
  has(show("old", {change: report => { report.feed.fresh = false; report.sources_behind = [{source: "sec_filings", reason: "No answer"}]; }}).status,
    "The announcement feed is late", "Sec filings: behind No answer");
  const view = open("2027-02-09T11:05:12-05:00", now => ({mode: "live_pilot", snapshot: publicPilotStatus(reportFor("old", now))}));
  await view.run(0);
  has(plain(view.find("pilot-content").innerHTML), "Announcement feed Fresh", "Feed timing", "Detected announcements", "Terrazone Energy", "Live orders");
  assert.match(render(), /<details class="rse-fold"><summary>Full detail/); // Closed until asked for.
});

test("a missing, unreadable or undrawable part says so and leaves the others standing", () => {
  const titles = {upcoming: "Next ten sessions", decisions: "Decisions", health: "Health", scoreboard: "Scoreboard"};
  for (const [name, title] of Object.entries(titles)) {
    const place = name === "scoreboard" ? "health" : name;
    const missing = show("held", {change: report => { delete report[name]; }}), broken = show("held", {change: report => { report[name] = "oops"; }});
    has(missing[place], title, "Not in this report.");
    has(missing.status, "No problems reported");
    has(broken[place], title, "This part of the report could not be read. The rest is shown.");
    has(broken.status, "! The ", "part of the report could not be read");
    for (const view of [missing, broken]) has(view.now, "QPLD 365 shares short");
  }
  // The endpoint rejects shapes like these. If one ever got through, it must cost one part, not the page.
  const snapshot = {...publicPilotStatus(reportFor("held")), decisions: {days: [{day: "2027-02-10", rows: null}]}};
  const view = page(snapshot, clockFor("held"));
  has(plain(view.parts.decisions), "This part of the report could not be shown.");
  has(plain(view.parts.now), "QPLD 365 shares short");
  has(plain(page({...snapshot, positions: [null]}, clockFor("held")).parts.status), "✕ This page can't read the report Check the broker account");
  const now = clockFor("quiet");
  has(plain(page(undefined, now).parts.status), "Loading the latest report");
  has(plain(page(null, now, {loaded: true}).parts.status), "No report yet");
  has(plain(page(undefined, now, {error: "The dashboard answered with error 500."}).parts.status), "The program's state can't be shown The dashboard answered with error 500.");
});

// Written by the NY4 program itself in its own tests, with an invented stock. As long as these read
// right, the program and this page agree on every name and word between them.
const program = JSON.parse(readFileSync(new URL("./fixtures/rs-program-reports.json", import.meta.url), "utf8"));
function told(name) {
  const view = page(publicPilotStatus(program[name]), at(program[name].observed_at) + 5 * SECOND);
  return Object.fromEntries(Object.entries(view.parts).map(([part, html]) => [part, plain(html)]));
}

test("the program's own reports read right from the morning list to the result", () => {
  const morning = told("morning");
  has(morning.status, "✓ No problems reported", "✓ On New shorts allowed through Thu, Dec 31", "0 of 2 Nothing open", "ZZZT can be sold short in 55 s 9:30 AM");
  has(morning.upcoming, "Tue, Dec 22 Today ZZZT Zeta Test Ltd 2nd split, 1 for 30 ✓ Ready ○ Known at the open: Broker listing, Shares to borrow",
    "✓ Passed: Split terms, Announcement, Repeat split, Release time, Score, Trading volume, Borrow fee, Not halted, Short-sale rule, Free slot, Trading on",
    "20% a year 1,000,000 shares, 5 min ago 333 shares about $999 at $3.00");
  has(morning.health, "Exchange notices ✓ On time", "IBKR loan file ✓ On time 5 min of 30 min", "Trading file size ✓ Fits 1 MB of 2 MB trading.json",
    "Last rehearsal – None yet", "Round trips 0 of 30", "Next step One live trade of $500 or less, watched from start to finish");
  const sold = told("sold");
  has(sold.status, "✓ No problems reported", "1 of 2 ZZZT", "ZZZT buy-back window opens in 7 days Tue, Dec 29, 3:30 PM");
  has(sold.now, "ZZZT 327 shares short $3.05 9:31 AM $3.00 Public price, 5 s ago +$15.35 price +$16.35, borrow $0.00, other costs -$1.00 1 of 5 Opens in 7 days");
  has(sold.decisions, "ZZZT ✓ Traded Every check passed 327 shares sold at $3.05 of 327 ordered, limit $3.05, 9:31:00 AM +$15.35 so far, still open");
  const closed = told("closed");
  has(closed.status, "✓ No problems reported", "0 of 2 Nothing open");
  has(closed.decisions, "Tue, Dec 22 1 traded", "-2.4% -$23.44, bought back at $3.10");
  has(closed.health, "Round trips 1 of 30", "Result after costs -$23.44", "Clean in a row 1", "9 more clean trades in a row, then entries on buy-back days");
});

test("the program's own reports read right in practice, after a stop rule and when a short is left open", () => {
  const practice = told("practice");
  has(practice.status, "✓ No problems reported", "Trading ○ Practice No order is sent");
  has(practice.decisions, "1 practiced", "ZZZT ○ Practiced Practice only, so no real order was sent Not sent 327 shares at about $3.05 No trade");
  has(practice.health, "Last rehearsal ✓ Clean Tue, Dec 22 1 in a row, 5 needed");
  has(told("stopped").status, "! A stop rule has fired ZZZT was not bought back by the close", "! Paused ZZZT was not bought back by the close");
  const review = told("review");
  has(review.status, "✕ ZZZT is overdue 327 shares still short 6 min after the deadline.",
    "✕ The safety monitor asks for a review ZZZT is still open after its last day. No buy-back connection ran.", "Next Buy back ZZZT Was due 4:00 PM");
  has(review.now, "5 of 5 ✕ Overdue by 6 min Due 4:00 PM 0 of 327 shares bought back today");
});

test("the full detail describes the repeat program by its own rules", async () => {
  const elements = new Map(), window = {};
  const host = {isConnected: true, closest: () => null, matches: () => true, querySelector(selector) {
    if (!elements.has(selector)) elements.set(selector, {dataset: {}, options: [], handlers: {},
      querySelectorAll: () => [], setAttribute() {}, addEventListener(k, fn) { this.handlers[k] = fn; }});
    return elements.get(selector);
  }};
  const fetch = async url => ({ok: true, json: async () => url.includes("rs-execution")
    ? {mode: "paper", sessions: [], snapshot: null} : {mode: "live_pilot", snapshot: publicPilotStatus(program.morning)}});
  runInNewContext(readFileSync(new URL("../reverse-split-execution.js", import.meta.url), "utf8"),
    {window, document: {}, fetch, AbortController, setTimeout: () => 0, clearTimeout() {}});
  window.ReverseSplitExecutionViz.attach(host);
  await new Promise(resolve => setImmediate(resolve));
  const text = plain(host.querySelector("[data-rse-pilot-content]").innerHTML);
  has(text, "NY4 · repeat splits, up to 2 names at a time One limit order after the stock's first trade on its split day",
    "It rests for up to 5 minutes", "up to $1,000 a name", "Buying back runs at the end of session 5, early closes included, and needs no permission.",
    "Split day only · first 5 minutes", "For each name · 2 names · five sessions", "Split-day opening",
    "ZZZT · Not run · Every check passed so far", "Shared-account safeguards Healthy Watchdog idle");
  lacks(text, "same-session", "same-day", "before 9:31", "opening minute", "last minute", "Broker recovery", "Score tiers", "undefined", "NaN");
});

test("text from the report cannot become markup", () => {
  const poison = value => typeof value === "string" ? value + "<img src=x>" : Array.isArray(value) ? value.map(poison)
    : value && typeof value === "object" ? Object.fromEntries(Object.entries(value).map(([key, item]) =>
      [key, ["schema", "at", "day", "side", "ref", "conid"].includes(key) || /_at$|_day$|_date$|^sessions$/.test(key) ? item : poison(item)])) : value;
  for (const state of ["quiet", "filling", "window", "overdue", "old-held"]) {
    const snapshot = poison(publicPilotStatus(reportFor(state)));
    for (const keepStates of [true, false]) {
      const safe = keepStates ? JSON.parse(JSON.stringify(snapshot).replace(/("(?:state|outcome|journal_status|watchdog_state|route)":"[^"<]*)<img src=x>/g, "$1")) : snapshot;
      const {parts, voice} = page(safe, clockFor(state), {error: "<img src=x>"});
      assert.doesNotMatch(Object.values(parts).join("") + voice, /<img/, state);
      assert.match(Object.values(parts).join(""), /&lt;img src=x&gt;/);
    }
  }
});
