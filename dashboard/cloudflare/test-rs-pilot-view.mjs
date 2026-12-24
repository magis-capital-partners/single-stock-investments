import assert from "node:assert/strict";
import { test } from "node:test";
import { onRequestGet, PILOT_STATUS_KEY } from "../functions/api/v2/portfolio/rs-pilot.js";

const observedAt = "2026-12-02T17:15:00.000Z";
const report = {
  schema: "rs_pilot_status.v1", observed_at: observedAt, session_day: "2026-12-02",
  account: "U***5366", client_id: 60, max_names: 1, target_notional: 2500,
  armed: false, host_approved: false,
  feed: {fresh: true, max_age_seconds: 240, receipt_verified: true, recent_count: 0},
  evidence: {ssr_clear_current: 0}, candidates: [],
  ticket: {orders: [], fills: [], events: [], shares_short: null, broker_confirmed_flat: false},
};

function setup(body = report, query = "") {
  const calls = [];
  const env = {
    get DB() { throw new Error("Pilot report must bypass D1"); },
    RS_PILOT_EVIDENCE: {async get(key) {
      calls.push(key);
      return body ? {size: JSON.stringify(body).length, async json() { return body; }} : null;
    }},
  };
  const request = role => onRequestGet({
    env, request: new Request("https://ssi.invalid/api/v2/portfolio/rs-pilot" + query),
    data: role ? {humanViewer: {role}} : {},
  });
  return {calls, request};
}

test("NY4 pilot is owner-only and uses one private object read without D1", async () => {
  const {calls, request} = setup();
  assert.equal((await request()).status, 401);
  assert.equal((await request("reader")).status, 403);
  assert.deepEqual(calls, []);
  const result = await request("owner");
  assert.equal(result.headers.get("cache-control"), "no-store, private");
  assert.deepEqual(await result.json(), {mode: "live_pilot", snapshot: report});
  assert.deepEqual(calls, [PILOT_STATUS_KEY]);
});

test("the private report preserves the pricing rule and distinct conditional SSR outcome", async () => {
  const body = {...report, entry_method: "split_open", hold_sessions: 5, unknown_ssr_limit: "nbb_plus_cent",
    candidates: [{ticker: "TEST", ssr_check: "unknown_above_bid_only"}]};
  const {snapshot} = await (await setup(body).request("owner")).json();
  assert.equal(snapshot.unknown_ssr_limit, "nbb_plus_cent");
  assert.deepEqual(snapshot.candidates, body.candidates);
});

test("a missing or foreign report cannot look like verified live status", async () => {
  const missing = await setup(null).request("owner");
  assert.deepEqual(await missing.json(), {mode: "live_pilot", snapshot: null});
  assert.equal((await setup({...report, account: "U1234567"}).request("owner")).status, 503);
  assert.equal((await setup({...report, client_id: 17}).request("owner")).status, 503);
});

test("the owner can see a $10,000 pilot report and the route rejects a higher cap", async () => {
  const approved = {...report, target_notional: 10_000};
  const response = await setup(approved).request("owner");
  assert.equal(response.status, 200);
  assert.equal((await response.json()).snapshot.target_notional, 10_000);
  assert.equal((await setup({...approved, target_notional: 10_001}).request("owner")).status, 503);
});

test("the owner sees reports for one to four names, and other limits are refused", async () => {
  for (const names of [1, 2, 4]) {
    const response = await setup({...report, max_names: names}).request("owner");
    assert.equal(response.status, 200, `${names} names`);
    assert.equal((await response.json()).snapshot.max_names, names);
  }
  for (const names of [0, 5, 1.5, "2", null]) {
    assert.equal((await setup({...report, max_names: names}).request("owner")).status, 503, `${names} names`);
  }
});

test("publisher credentials, broker account numbers and paper refs are omitted", async () => {
  const body = {
    ...report, signer_key: "secret",
    feed: {...report.feed, receipt: {authorization: "secret"}},
    ticket: {
      ...report.ticket,
      events: [{at: observedAt, label: "Example", detail: "Account U1234567"}],
      orders: [{ref: "RSPAPER|" + "b".repeat(20)}],
    },
  };
  const result = await (await setup(body).request("owner")).json();
  assert.deepEqual(result.snapshot.ticket.orders, []);
  assert.equal(result.snapshot.ticket.events[0].detail, "Account [account]");
  assert.doesNotMatch(JSON.stringify(result), /secret|U1234567/);
});

test("the owner can retrieve a dated review with candidate clocks and blockers", async () => {
  const review = {...report, premarket_entry_window_seconds:1800, post_close_review: true,
    candidates: [{ticker:"OPNW",ticket_id:"sec:0001214659-26-015043",outcome:"blocked",
      first_analysis_at:"2026-12-02T13:01:58Z",entry_deadline:"2026-12-02T15:00:00Z",reason:"Filed financial sources conflict"}]};
  const {calls,request} = setup(review,"?day=2026-12-02");
  assert.equal((await request("reader")).status,403);
  const result = await (await request("owner")).json();
  assert.deepEqual(result.snapshot.candidates,review.candidates);
  assert.equal(result.snapshot.premarket_entry_window_seconds,1800);
  assert.deepEqual(calls,["pilot/ny4/daily/2026-12-02.json"]);
  assert.equal((await setup(review,"?day=2026-12-03").request("owner")).status,503);
});
