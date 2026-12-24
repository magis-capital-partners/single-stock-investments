// The covered-call page: what a call is worth at its own bid, how much to cover, and why not.
import assert from "node:assert/strict";
import test from "node:test";
import { loadScripts, settle } from "./spa-harness.mjs";

const page = loadScripts(["ui-format.js", "darwin-cc-viz.js"]);
const Viz = page.window.DarwinCCViz;
const helpers = { escapeHtml: String, staleBadge: () => "" };

const call = (over) => ({ tenor: "35d", delta: 0.2, expiry: "2027-01-15", dte: 35, strike: 490, otm_pct: 4.6, premium_pct: 0.7,
  score: 4, conditions: ["low_beta", "rich_call_skew", "iv_above_forecast", "near_52w_high"], earnings_veto: false, liquid: true,
  value_bp: 30, value_mid_bp: 35, floor_price: 1.55, cover_pct: 70, blocked: null, cell_bp: 24.6, cell_t: 5.0, cell_months: 125, ...over });
const stock = (symbol, calls, over) => ({ symbol, status: "ok", next_earnings: "2027-02-09", score: 4,
  conditions: { low_beta: true, rich_call_skew: true, near_52w_high: true }, calls, vetoed_calls: 0, blocked: calls[0]?.blocked ?? null, ...over });
const scan = (names, over) => ({ schema: "darwin_cc.v2", generated_at: "2026-12-23T20:25:56Z", trading_date: "2026-12-23",
  universe: { count: 503, scored: 449, missing: [] }, score_histogram: { 4: 72, 3: 132, 2: 106 }, earnings: {},
  rule: { full_cover_bp_per_30d: 35 }, method: { conditions: {}, validation: {},
    at_bid_35d_20d: [{ score: 3, bp: -7.1, t: -0.9 }, { score: 4, bp: 24.6, t: 5.0 }] },
  names, top: names.filter((n) => n.calls?.[0]?.cover_pct > 0 && !n.outside_index).map((n) => ({ ...n.calls[0], symbol: n.symbol })), ...over });

const DOC = scan([
  stock("SPGI", [call()]),
  stock("THIN", [call({ liquid: false, value_bp: null, value_mid_bp: null, floor_price: null, cover_pct: 0, blocked: "thin" })]),
  stock("KO", [call({ score: 3, cover_pct: 0, value_bp: 10, blocked: "score" })], { score: 3 }),
  stock("V", [], { blocked: "earnings", vetoed_calls: 4, next_earnings: "2027-01-28" }),
  stock("BN", [call({ cover_pct: 100, value_bp: 45 })], { outside_index: true }),
  { symbol: "AEE", status: "no_chain", next_earnings: null },
]);

test("one stock's answer names the call and the cover, or the reason there is none", () => {
  const read = (symbol, doc = DOC) => { const s = Viz.signal(doc, symbol); return [s.state, s.cover ?? null, s.reason ?? null]; };
  assert.deepEqual(read("SPGI"), ["sell", 70, null]);
  assert.deepEqual(read("THIN"), ["none", 0, "Quote too thin"]);
  assert.deepEqual(read("KO"), ["none", 0, "3 of 4 conditions"]);
  assert.deepEqual(read("V"), ["none", 0, "Reports 2027-01-28, before expiry"]);
  assert.deepEqual(read("BN"), ["sell", 100, null]);
  assert.equal(Viz.signal(DOC, "BN").outside, true);
  assert.deepEqual(read("AEE"), ["unscored", null, "No option quotes in this scan"]);
  assert.deepEqual(read("0700.HK"), ["unscored", null, "Not scanned"]);
  assert.equal(read("SPGI", { ...DOC, schema: "darwin_cc.v1" })[0], "unscored", "an old scan has no bid value to act on");
});

test("the ranked table shows the value at the bid, the lowest price and the cover", () => {
  const html = Viz.render(DOC, helpers);
  const row = html.slice(html.indexOf("<strong>SPGI</strong>"), html.indexOf("</tr>", html.indexOf("<strong>SPGI</strong>")));
  assert.match(row, /\+0\.30%/);
  assert.match(row, /\$1\.55/);
  assert.match(row, /<strong>70%<\/strong>/);
  assert.match(html, /3 of 4<\/th><th>4 of 4/);
  assert.match(html, /−0\.07%.*\+0\.25%/s);
  assert.doesNotMatch(html, /undefined|NaN/);
});

test("a scan made before the new rule hides three-of-four calls and says why values are blank", () => {
  const old = { ...DOC, schema: "darwin_cc.v1", rule: undefined, method: { conditions: {}, validation: {} }, names: [], top: [
    { symbol: "OLD4", tenor: "21d", delta: 0.2, expiry: "2027-01-15", dte: 23, strike: 100, otm_pct: 8.5, premium_pct: 0.8, score: 4, conditions: [], ev_bp: 21.6, cell_t: 4.2 },
    { symbol: "OLD3", tenor: "21d", delta: 0.2, expiry: "2027-01-15", dte: 23, strike: 50, otm_pct: 8.5, premium_pct: 0.8, score: 3, conditions: [], ev_bp: 9, cell_t: 1.9 }] };
  const html = Viz.render(old, helpers);
  assert.match(html, /before calls were valued at their own bid/);
  assert.match(html, /OLD4/);
  assert.doesNotMatch(html, /OLD3/);
  assert.doesNotMatch(html, /undefined|NaN/);
  assert.doesNotMatch(Viz.render(DOC, helpers), /before calls were valued at their own bid/);
});

const settled = { expiry: "2027-02-19", entered: "2027-01-15", scan: "2027-01-15T15:20:00Z", status: "settled", missing: [],
  by_delta: { 0.1: { sold: { calls: 9, mean_bp: 14, called_pct: 11 }, turned_down: { calls: 300, mean_bp: 2, called_pct: 12 } },
    0.2: { sold: { calls: 8, mean_bp: 28, called_pct: 25 }, turned_down: { calls: 310, mean_bp: 8, called_pct: 22 } } },
  gap_bp: 16, suggested: { calls: 12, mean_bp: 21, called_pct: 17, per_share_covered_bp: 24 },
  rows: [{ symbol: "SPGI", delta: 0.2, strike: 500, score: 3, why: "score", cover_pct: 0, followed: true, result_bp: -120 },
    { symbol: "KO", delta: 0.1, strike: 80, score: 4, why: null, cover_pct: 60, result_bp: 20 }] };
const open = { expiry: "2027-03-19", entered: "2027-02-12", status: "open", rows: [
  { symbol: "KO", delta: 0.1, why: null, index: true }, { symbol: "KO", delta: 0.2, why: null, index: true },
  { symbol: "BN", delta: 0.2, why: null, index: false }, { symbol: "SPGI", delta: 0.2, why: "score", index: true }] };
const paperLog = { schema: "covered_call_paper.v1", months: [settled, open], next: { opens: "2027-03-15", expiry: "2027-04-16" },
  record: { months: 1, suggested: { months: 1, mean_bp: 24, t: null }, gap: { months: 1, mean_bp: 16, t: null } } };

test("the paper record puts the calls sold beside the ones turned down", () => {
  const html = Viz.paper(paperLog, String);
  assert.match(html, /After 1 month: \+0\.24% for each share covered, and \+0\.16% a call against the ones it turned down\./);
  const rows = html.split("<tr>").slice(2).map((row) => row.replace(/<[^>]*>/g, "|").replace(/\|+\s*\|*/g, "|"));
  assert.match(rows[0], /2027-03-19\|2027-02-12\|1\|Open\. Settles at the close on 2027-03-19/, "an outside name does not count, nor a second call on one stock");
  assert.match(rows[1], /2027-02-19\|2027-01-15\|12\|\+0\.24%\|17%\|610\|\+0\.16%/);
  assert.match(html, /Turned down: 3 of 4 conditions/);
  assert.doesNotMatch(html, /80 · 10Δ/, "only followed names are listed one by one");
  assert.doesNotMatch(html, /undefined|NaN/);
});

test("before the first month the page says when it opens, and a missing file changes nothing", async () => {
  const empty = { ...paperLog, months: [], record: { months: 0, suggested: { months: 0 }, gap: { months: 0 } }, next: { opens: "2027-01-15", expiry: "2027-02-19" } };
  assert.match(Viz.paper(empty, String), /No month yet\. The first is written down on 2027-01-15, for the 2027-02-19 expiry\./);
  for (const [answer, expected] of [[empty, /2027-01-15/], [{ __status: 404, __body: {} }, /^before$/], [{ schema: "other" }, /^before$/]]) {
    const own = loadScripts(["ui-format.js", "darwin-cc-viz.js"], { routes: () => answer });
    const record = { innerHTML: "before" };
    own.window.DarwinCCViz.bind({ querySelector: (selector) => selector === "[data-paper]" ? record : null }, DOC, helpers);
    await settle();
    assert.match(record.innerHTML, expected);
    assert.deepEqual(own.fetches, ["data/covered_call_paper.json"]);
  }
});
