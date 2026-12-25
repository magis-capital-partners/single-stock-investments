import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { reportFor } from "./fixtures/rs-live-reports.mjs";
import { onRequestGet, PILOT_STATUS_KEY, publicPilotStatus } from "../functions/api/v2/portfolio/rs-pilot.js";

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

const sectionNames = ["upcoming", "positions", "decisions", "health", "scoreboard"];
const full = () => reportFor("window");
const read = async body => {
  const response = await setup(body).request("owner");
  return {status: response.status, ...await response.json()};
};
// Copy a value, letting `change` rework every object in it.
const rework = (value, change) => Array.isArray(value) ? value.map(item => rework(item, change))
  : value && typeof value === "object" ? change(Object.fromEntries(Object.entries(value).map(([key, item]) => [key, rework(item, change)]))) : value;

test("the coming splits, open shorts, decisions, health and scoreboard reach the owner unchanged", async () => {
  const body = {...full(), entry_authorized_today: false, entry_arm_reason: "outside owner-authorized portfolio entry dates",
    candidates: [{ticker: "TRZK", entry_route: "repeat"}]};
  const {snapshot} = await read(body);
  for (const name of sectionNames) assert.deepEqual(snapshot[name], body[name], name);
  assert.equal(snapshot.unreadable_sections, undefined);
  assert.equal(snapshot.entry_authorized_today, false);
  assert.equal(snapshot.entry_arm_reason, body.entry_arm_reason);
  assert.equal(snapshot.entry_through, "2027-02-26");
  assert.deepEqual(snapshot.candidates, body.candidates);
});

test("fields nobody listed are left out at every level of the new sections", async () => {
  const body = full(), expected = await read(body);
  for (const name of sectionNames) body[name] = rework(body[name], record => ({...record, internal_path: "leak", raw: {key: "leak"}}));
  const answer = await read(body);
  assert.deepEqual(answer, expected);
  assert.doesNotMatch(JSON.stringify(answer), /leak|internal_path/);
});

test("account numbers are masked in every text of the new sections", async () => {
  const body = full();
  const fixed = new Set(["schema", "day", "trading_date", "entry_day", "at", "entry_at", "due_at", "mark_at", "window_opens_at",
    "last_attempt_at", "checked_at", "state", "outcome", "name", "route"]);
  let texts = 0;
  const mark = text => { texts++; return text + " U1234567 DU7654321"; };
  for (const name of sectionNames) body[name] = rework(body[name], record => Object.fromEntries(Object.entries(record).map(([key, value]) =>
    [key, key === "reasons" ? value.map(mark) : typeof value === "string" && !fixed.has(key) ? mark(value) : value])));
  const answer = JSON.stringify(await read(body));
  assert.ok(texts > 50, `${texts} texts marked`);
  assert.doesNotMatch(answer, /1234567|7654321/);
  assert.equal(answer.split("[account]").length - 1, 2 * texts);
});

test("nothing the program sends is lost on the way to the page, except the list for the phone", () => {
  const program = JSON.parse(readFileSync(new URL("./fixtures/rs-program-reports.json", import.meta.url), "utf8"));
  const lost = new Set();
  const compare = (sent, kept, path) => {
    if (sent === null || typeof sent !== "object") { if (sent !== kept) lost.add(path); return; }
    if (kept === null || typeof kept !== "object") { lost.add(path); return; }
    if (Array.isArray(sent) && sent.length !== kept.length) lost.add(path + ".length");
    for (const [key, value] of Object.entries(sent)) compare(value, kept[key], Array.isArray(sent) ? path + "[]" : path + "." + key);
  };
  for (const report of Object.values(program)) compare(report, publicPilotStatus(report), "");
  assert.deepEqual([...lost], [".alerts"]);
});

test("a malformed section is dropped and named, and every other part still arrives", async () => {
  const good = (await read(full())).snapshot;
  const shapes = {
    upcoming: ["soon", 7, [], {}, {...full().upcoming, schema: "rs_upcoming.v9"}, {...full().upcoming, rows: null},
      {...full().upcoming, rows: [null]}, {...full().upcoming, rows: [{ticker: "QPLD", checks: "all"}]}],
    // Half a position could hide a short, so one bad row makes the whole list unreadable.
    positions: ["none", {}, [null], [...full().positions, {ticker: "WRNK", shares: "1140"}], [{shares: 10}]],
    decisions: [true, {}, {...full().decisions, days: {}}, {...full().decisions, days: [{day: "yesterday", rows: []}]},
      {...full().decisions, days: [{day: "2027-02-10", rows: "none"}]}],
    health: ["fine", {}, {...full().health, items: null}, {...full().health, items: ["feed"]}],
    scoreboard: [[], "4 of 25", {round_trips: 4}],
  };
  for (const [name, bad] of Object.entries(shapes)) for (const shape of bad) {
    const {status, snapshot} = await read({...full(), [name]: shape});
    const {[name]: dropped, ...rest} = good;
    assert.equal(status, 200);
    assert.deepEqual(snapshot, {...rest, unreadable_sections: [name]}, `${name} as ${JSON.stringify(shape).slice(0, 60)}`);
  }
  const every = value => Object.fromEntries(sectionNames.map(name => [name, value]));
  assert.deepEqual((await read({...full(), ...every(1)})).snapshot.unreadable_sections, sectionNames);
  // Null is the program saying it has nothing, not a broken section.
  const none = (await read({...full(), ...every(null)})).snapshot;
  assert.ok([...sectionNames, "unreadable_sections"].every(name => !(name in none)));
});

test("long lists and texts are cut, and a cut list says how much is missing", () => {
  const many = (count, row) => Array.from({length: count}, () => row), body = full(), long = "x".repeat(5000);
  body.upcoming = {...body.upcoming, omitted: 3, sessions: many(14, "2027-02-17"),
    rows: many(70, {...body.upcoming.rows[0], company: long, checks: many(30, {name: "terms", state: "pass", detail: long})})};
  body.positions = many(15, body.positions[0]);
  body.decisions = {...body.decisions, days: many(12, {...body.decisions.days[0], rows: many(65, {ticker: "QPLD", outcome: "refused", reasons: many(20, long)})})};
  body.health = {...body.health, items: many(50, {...body.health.items[0], detail: long})};
  body.scoreboard = {...body.scoreboard, next_step: long};
  const snapshot = publicPilotStatus(body), {upcoming, positions, decisions, health, scoreboard} = snapshot;
  assert.deepEqual([upcoming.rows.length, upcoming.omitted, upcoming.sessions.length, upcoming.rows[0].checks.length], [60, 13, 10, 20]);
  assert.deepEqual([upcoming.rows[0].company.length, upcoming.rows[0].checks[0].detail.length], [120, 240]);
  assert.deepEqual([positions.length, snapshot.positions_omitted], [12, 3]);
  assert.deepEqual([decisions.days.length, decisions.days[0].rows.length, decisions.days[0].omitted], [10, 60, 5]);
  assert.deepEqual([decisions.days[0].rows[0].reasons.length, decisions.days[0].rows[0].reasons[0].length], [12, 240]);
  assert.deepEqual([health.items.length, health.items[0].detail.length, scoreboard.next_step.length], [40, 240, 240]);
});

test("a report over the size limit is still refused whole", async () => {
  const padded = size => {
    const body = {...full(), padding: ""};
    return {...body, padding: "x".repeat(size - JSON.stringify(body).length)};
  };
  assert.equal((await read(padded(96_000))).status, 200);
  const refused = await read(padded(96_001));
  assert.equal(refused.status, 503);
  assert.match(refused.error, /size limit/);
});

test("a closed trade can carry its live result beside the model's", async () => {
  const body = full(), live = {exit: 2.71, net: 160.2, return_pct: 13.8};
  body.decisions.days[1].rows[0].live = {...live, exec_id: "leak"};
  assert.deepEqual((await read(body)).snapshot.decisions.days[1].rows[0].live, live);
});
