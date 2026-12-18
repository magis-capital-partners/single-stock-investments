import assert from "node:assert/strict";
import { createHmac } from "node:crypto";
import { readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { test } from "node:test";
import { runInNewContext } from "node:vm";
import { onRequestPost } from "../functions/api/v2/portfolio/ingest.js";
import { onRequestGet } from "../functions/api/v2/portfolio/rs-execution.js";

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
