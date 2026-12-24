// The Quality compounders page: states, the call rule, positions and what gets drawn.
// Every company, limit and position here is invented. The real ones are private.

import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { FakeClock, loadScripts, settle } from "./spa-harness.mjs";

const NOW = "2027-03-10", SCRIPTS = ["ui-format.js", "valuation-viz.js", "research-data.js", "darwin-cc-viz.js", "portfolio-viz.js", "compounders.js", "compounder-desk.js", "compounder-desk-view.js"];
const POLICY = {
  schema: "compounder_policy.v1", hurdles: { start_pct: 11, full_pct: 14 }, sizes: [{ return_pct: 11, size_pct: 1 }, { return_pct: 12.5, size_pct: 3 }, { return_pct: 14, size_pct: 6 }],
  sell_review: { price_to_value: 3, value_return_pct: 9 }, models: { max_age_days: 150, max_price_age_days: 6 },
};
const MODEL = {
  schema: "compounder_model.v1", ticker: "AAA", name: "Example Works", status: "draft", made_on: "2027-02-01", currency: "USD", price_currency: "USD", fx: 1,
  report: { form: "10-K", period: "2026-12-31", filed: "2027-01-29", url: "https://example.org/10-k" }, shares_m: 100, shares_note: "From the cover", cash_ps: 5, net_cash_ps: 0,
  cash_lines: [{ label: "Cash from operations", m: 500, source: "https://example.org/10-k" }], net_cash_lines: [],
  cases: {
    bear: { growth: [3, 2], payout: 30, buyback: 60, exit_multiple: 13, reinvest: 10, why: "Rivals <b>cut</b> prices" },
    base: { growth: [9, 7], payout: 30, buyback: 60, exit_multiple: 20, reinvest: 10, why: "Keeps its share" },
    bull: { growth: [12, 10], payout: 30, buyback: 60, exit_multiple: 24, reinvest: 10, why: "Gains share" },
  },
  exit: { fair_multiple: 20.4, how: "Value to a buyer who wants 9% a year", own_median: 25, reason: null, median_note: "Short history" },
  breaks: ["Growth below 3% for a year"], notes: ["An invented company"],
};
const page = ({ scripts = SCRIPTS, ...options } = {}) => {
  const loaded = loadScripts(scripts, { clock: new FakeClock(Date.parse(`${NOW}T18:00:00Z`)), ...options });
  return { ...loaded, Desk: loaded.window.CompounderDesk, View: loaded.window.CompounderView };
};
const { Desk } = page();
/** The price at which the base case returns `wanted` a year. */
const priceAt = (wanted, model = MODEL) => Desk.engine.priceFor(model, model.cases.base, wanted);
const decide = (more = {}) => Desk.decide({ model: MODEL, price: priceAt(10), price_as_of: "2027-03-09", today: NOW, newest: { period: "2026-12-31", filed: "2027-01-29" },
  reports: { loaded: true, read: NOW }, policy: POLICY, treasury: 4, owned: false, weight: 0, ...more });
const plain = (value) => JSON.parse(JSON.stringify(value));

test("a model that is missing, overtaken, old or under review gives no opinion", () => {
  const reason = (more) => { const d = decide(more); assert.equal(d.state, "update"); assert.equal(d.return_pct, undefined); return d.reason; };
  assert.match(reason({ model: null }), /No model yet/);
  assert.match(reason({ model: null, last_model: "2026-08-31" }), /Last model is from Aug 31, 2026/);
  assert.match(reason({ newest: { period: "2027-03-31" } }), /New results to Mar 31, 2027.*Dec 31, 2026/);
  assert.match(reason({ model: { ...MODEL, made_on: "2026-10-01" } }), /160 days old/);
  assert.match(reason({ price_as_of: "2027-03-01" }), /Last price is from Mar 1, 2027/);
  assert.match(reason({ price: null }), /No price/);
  assert.match(reason({ review: { since: "2027-03-02", reason: "the chairman sold" } }), /Under review since Mar 2, 2027: the chairman sold/);
  assert.match(reason({ policy: null }), /Limits are not loaded/);
  assert.equal(decide().state, "wait", "the model's own report does not reopen it");
  assert.match(reason({ model: { ...MODEL, made_on: null } }), /Model has no date/); assert.match(reason({ price_as_of: "yesterday" }), /Last price/);
});

test("report dates that are missing, or were read long ago, count against a model once a report is due", () => {
  const late = { today: "2027-06-12", price_as_of: "2027-06-11" };       // 163 days after the model's last period
  assert.match(decide({ reports: {} }).reason, /Report dates have not loaded/);
  assert.equal(decide({ newest: null }).state, "wait", "no report date on file, but none is due yet");
  assert.match(decide({ newest: null, ...late }).reason, /No later report date is on file\. The model stops at Dec 31, 2026/);
  assert.match(decide({ ...late, reports: { loaded: true, read: "2027-06-01" } }).reason, /No later report date/, "read 11 days ago");
  assert.equal(decide({ ...late, reports: { loaded: true, read: "2027-06-05" } }).state, "wait", "an annual report can take half a year");
});

test("a split, a different share count or a leap in the price stops a model, and hides figures that no longer fit", () => {
  const split = (date, ratio) => decide({ split: { date, ratio } });
  assert.deepEqual([split("2027-02-20", 4).reason, split("2027-02-20", 4).wrong], ["4-for-1 split on Feb 20, 2027, after the results the model starts from", true]);
  assert.match(split("2027-02-20", .1).reason, /^1-for-10 reverse split on/); assert.equal(split("2026-12-20", 4).state, "wait", "the results already count it");
  const under = decide({ split: { date: "2027-02-20", ratio: 4 }, review: { since: "2027-03-02", reason: "a new chief" } });
  assert.match(under.reason, /Under review/); assert.equal(under.wrong, true, "whatever the state says first");
  assert.match(decide({ filed_shares: 400 }).reason, /The model counts 100m shares and the latest report 400m/); assert.equal(decide({ filed_shares: 106 }).state, "wait");
  const made = (times) => decide({ model: { ...MODEL, price_when_made: { close: priceAt(10) * times, as_of: "2027-02-01" } } });
  assert.match(made(4).reason, /The price has fallen 75% since the model was made\. Look for news or a split first/); assert.match(made(.5).reason, /risen 100%/);
  assert.equal(made(4).wrong, false, "it may only be news, so the returns stay on the page"); assert.equal(made(1.3).state, "wait");
  const other = decide({ misfit: "The price is in CAD and the model in USD" });
  assert.equal(other.state, "update"); assert.equal(other.wrong, true);
  assert.equal(decide({ filed_shares: null }).state, "wait", "a count nobody could read is not a count of zero");
  const spun = decide({ spin_off: "2027-02-20" });
  assert.match(spun.reason, /Shareholders were handed another business on Feb 20, 2027, and the model does not say it leaves that out/); assert.equal(spun.wrong, true);
  assert.equal(decide({ spin_off: "2025-12-31" }).state, "wait", "a whole year of results without it");
});

test("a spin-off part way through the model's twelve months stops it until the model says it left that business out", () => {
  // S&P handed out Mobility on July 1. Its twelve months to September 30 still count nine months of it.
  const model = { ...MODEL, report: { ...MODEL.report, period: "2026-12-31" } }, at = (spin_off, more = {}) => decide({ spin_off, price: priceAt(12), model: { ...model, ...more } });
  assert.deepEqual([at("2026-10-01").state, at("2026-01-01").state, at("2025-12-31").state], ["update", "update", "buy"]);
  assert.equal(at("2026-10-01").reason, "Shareholders were handed another business on Oct 1, 2026, and the model does not say it leaves that out");
  assert.equal(at("2026-10-01", { adjusted_for: "2026-10-01" }).state, "buy"); assert.equal(at("2026-10-01", { adjusted_for: "2026-09-30" }).state, "update");
});

test("a split or spin-off between the results and the model stops it until the model says it allows for it", () => {
  // Results to December 31, spin-off on January 20, model made on February 1: the cash still counts the business handed out.
  const event = { spin_off: "2027-01-20", split: { date: "2027-01-20", ratio: 2 } };
  for (const key of ["spin_off", "split"]) {
    const with_ = (adjusted_for, more = {}) => decide({ [key]: event[key], price: priceAt(12), model: { ...MODEL, adjusted_for }, ...more });
    assert.deepEqual([with_(undefined).state, with_(undefined).wrong], ["update", true], key);
    assert.equal(with_("2027-01-20").state, "buy", "the model names it"); assert.equal(with_("2027-01-19").state, "update", "it names an earlier one");
    for (const typed of ["2072-01-20", "yes", 20270120, {}]) assert.equal(with_(typed).state, "update", "a slip never settles it");
    const on = (day) => ({ [key]: key === "split" ? { date: day, ratio: 2 } : day });
    assert.equal(with_("2027-01-20", on("2027-02-20")).state, "update", "nor does an older one settle the next");
    assert.equal(with_("2025-03-01", on("2025-12-20")).state, "buy", "one the results already count needs no entry");
  }
  const study = (about) => decide({ model: null, other: { return_pct: 12, buy_price: 100, as_of: "2027-02-01", label: "Owner study", ...about }, spin_off: "2027-01-20" });
  for (const about of [{}, { as_of: "2027-01-10" }, { period: "2026-12-31" }]) assert.match(study(about).reason, /on Jan 20, 2027, and the owner study does not say it leaves that out/);
  const divided = (about) => decide({ model: null, other: { return_pct: 12, buy_price: 100, as_of: "2027-02-01", label: "Owner study", ...about }, split: { date: "2027-01-20", ratio: 2 } });
  assert.equal(divided().state, "buy", "a study that names no results is judged by its own date"); assert.match(divided({ as_of: "2027-01-10" }).reason, /on Jan 20, 2027, after the owner study was made/);
  assert.match(divided({ period: "2026-12-31" }).reason, /after the results the owner study starts from/);
});

test("a model whose dates are out of order is not used", () => {
  const late = { today: "2027-06-12", price_as_of: "2027-06-11", newest: { period: "2027-03-31" }, reports: { loaded: true, read: "2027-06-11" } };
  const typed = decide({ ...late, model: { ...MODEL, report: { ...MODEL.report, period: "2027-12-31" } } });
  assert.deepEqual([typed.state, typed.reason], ["update", "The dates in the model do not fit together"], "a year typed wrong would otherwise never be overtaken");
  assert.equal(decide({ model: { ...MODEL, made_on: "2028-02-01" } }).reason, "The dates in the model do not fit together");
  assert.equal(decide({ model: { ...MODEL, made_on: "2027-03-11" } }).state, "wait", "made this evening, when it is already tomorrow in London");
});

test("a model with a fault in it marks its own row and nothing else", () => {
  const cases = (base) => ({ ...MODEL, cases: { ...MODEL.cases, base: { ...MODEL.cases.base, ...base } } });
  for (const model of [cases({ growth: ["9", "7"] }), cases({ exit_multiple: undefined }), { ...MODEL, cases: null }, { ticker: "AAA" }, { ...MODEL, price_currency: "CAD", fx: null }]) {
    const d = decide({ model }); assert.equal(d.state, "update"); assert.equal(d.return_pct, undefined);
  }
  assert.match(decide({ model: cases({ growth: ["9", "7"] }) }).reason, /The model could not be read/);
});

test("an older study or reviewed forecast is held to the same dates as a model", () => {
  const study = (more = {}, about = {}) => decide({ model: null, other: { return_pct: 12, buy_price: 100, as_of: "2027-02-01", label: "Owner study", ...about }, ...more });
  assert.equal(study().state, "buy"); assert.match(study().reason, /Returns 12\.0% a year, needs 11%/);
  assert.match(study({ newest: { period: "2026-12-31", filed: "2027-02-10" } }).reason, /New results to Dec 31, 2026\. The owner study is from Feb 1, 2027/);
  assert.match(study({ newest: { period: "2026-12-31", filed: "2027-01-29" } }, { period: "2026-09-30" }).reason, /The owner study stops at Sep 30, 2026/);
  assert.match(study({}, { as_of: "2026-09-01", period: "2026-12-31" }).reason, /Owner study is 190 days old/);
  assert.equal(study({ split: { date: "2027-02-20", ratio: 2 } }).state, "update");
});

test("the state follows the base return, the size already held and nothing else", () => {
  const at = (wanted, more = {}) => decide({ price: priceAt(wanted), ...more });
  assert.equal(at(10.9).state, "wait"); assert.equal(at(10.9, { owned: true, weight: .02 }).state, "hold");
  assert.equal(at(11.1).state, "buy"); assert.match(at(11.1).reason, /needs 11%\. Size up to 1%$/);
  assert.equal(at(12.6).size, 3); assert.equal(at(14.1).size, 6);
  assert.match(at(12.6, { owned: true, weight: .012 }).reason, /Size up to 3%; you hold 1\.2%/);
  assert.equal(at(12.6, { owned: true, weight: .028 }).state, "buy", "below its size by any amount");
  const full = at(12.6, { owned: true, weight: .03 }); assert.equal(full.call_share, undefined);
  assert.equal(full.state, "hold"); assert.match(full.reason, /you hold 3\.0% against a 3% limit/);
  const unknown = at(12.6, { owned: true, weight: null });
  assert.equal(unknown.state, "buy", "an unknown size does not turn a buy into a hold"); assert.match(unknown.reason, /Size up to 3%; how much you hold is not known$/);
  assert.match(at(12.6, { weight: -.02 }).reason, /the broker feed shows it sold short$/);
  assert.equal(at(11.1).draft, true);
  assert.ok(Math.abs(at(9).buy_price - priceAt(11)) < 1e-6, "the buy price is the price that returns the hurdle");
});

// Invented settings: 60% of the gap to a fair return counts, and a first purchase needs 65%, which is a base case of about 11%.
const SURE = { ...POLICY, confidence: { counted: .6, error_pts: 3.1, near_sure: 55, start_sure: 65, full_sure: 83, full_size_pct: 6 } };
test("with confidence settings the state and the size follow how sure we are that the price is low", () => {
  const at = (wanted, more = {}) => decide({ price: priceAt(wanted), policy: SURE, ...more }), sure = (wanted) => Desk.engine.confidence(wanted, SURE).sure;
  assert.equal(sure(9), 50, "a fair price is as likely dear as cheap"); assert.ok(sure(13) > sure(12) && sure(4) < 20);
  assert.ok(Math.abs(sure(12.1) - 72.57) < .01, "0.6 x 3.1 points over an error of 3.1 is 0.6 standard errors");
  assert.deepEqual([at(9.2).state, at(9.2, { owned: true, weight: .02 }).state, at(9.2).reason], ["wait", "hold", "51% sure it is cheap. A buy needs 65%"]);
  const near = at(10.5);
  assert.deepEqual([near.state, near.label, near.reason], ["near", "Nearly a buy", "61% sure it is cheap. A buy needs 65%"]); assert.equal(at(10.5, { owned: true, weight: .02 }).state, "near", "owned or not");
  assert.match(at(10.95).reason, /^64% sure/, "never rounded up to a line it did not reach"); assert.equal(at(10.95).state, "near");
  const level = (percent) => at(Desk.engine.returnFor(percent, SURE)).state; assert.deepEqual([level(54), level(56), level(64), level(66)], ["wait", "near", "near", "buy"]);
  assert.deepEqual([at(11.1).state, at(11.1).reason], ["buy", "65% sure it is cheap. Size up to 2%"]);
  assert.deepEqual([11.1, 12, 13, 13.8, 14.1, 19].map((r) => at(r).size), [2, 3.5, 4.5, 5.5, 6, 6], "it grows in half points and stops at the full size");
  assert.deepEqual([68.9, 69, 82.9, 83].map((percent) => at(Desk.engine.returnFor(percent, SURE)).size), [2.5, 3, 5.5, 6], "half of the way from 55% to 83% is half the size, and the full size starts at the level the page names");
  assert.ok(Math.abs(at(9).buy_price - priceAt(Desk.engine.returnFor(65, SURE))) < 1e-6); assert.equal(at(9).buy_price > at(9).result.full_price, true);
  const { trust } = at(12);
  assert.ok(Math.abs(trust.likely - 10.8) < 1e-6 && Math.abs(trust.high - trust.low - 2 * 1.2816 * 3.1) < 1e-6 && Math.abs((trust.high + trust.low) / 2 - trust.likely) < 1e-9);
  assert.equal(decide({ price: priceAt(12) }).trust, null, "without the settings nothing changes");
});

test("a holding within a quarter point of its size is not worth a trade", () => {
  const held = (weight) => decide({ price: priceAt(12), policy: SURE, owned: true, weight });
  assert.equal(held(.012).reason, "71% sure it is cheap. Size up to 3.5%; you hold 1.2%"); assert.equal(held(.032).state, "buy");
  assert.deepEqual([held(.0335).state, held(.0335).reason], ["hold", "71% sure it is cheap, but you hold 3.4% against a 3.5% limit"]); assert.equal(held(.09).state, "hold", "never a call to trim");
  assert.match(held(null).reason, /how much you hold is not known$/); assert.equal(held(null).state, "buy");
});

test("an older study is read with the same confidence, and an egregious price still comes first", () => {
  const study = decide({ model: null, policy: SURE, other: { return_pct: 12, buy_price: 100, as_of: "2027-02-01", label: "Owner study" } });
  assert.deepEqual([study.state, study.reason], ["buy", "71% sure it is cheap. Size up to 3.5%"]);
  const high = priceAt(9) * 3.05, bull = Desk.engine.outcome(MODEL, MODEL.cases.bull, high);
  assert.equal(decide({ price: high, policy: SURE, owned: true, weight: .05, treasury: bull + 1 }).state, "sell_review");
});

// A quarter later: results to March 31 are on file and today is May 10.
const LATER = { today: "2027-05-10", price_as_of: "2027-05-07", newest: { period: "2027-03-31", filed: "2027-04-28" }, reports: { loaded: true, read: "2027-05-09" } };
const CARRY = { ...POLICY, models: { ...POLICY.models, carry: { cash_pct: 10, sales_pct: 5 } } };
const point = (period, cash_a_share, sales_a_share) => ({ period, cash_a_share, sales_a_share });
const found = (cash, sales, more = {}) => ({ period: "2027-03-31", trail: [point("2025-12-31", 4.6, 900), point("2026-03-31", 4.7, 925), point("2026-12-31", 5.1, 1000), point("2027-03-31", cash, sales)], ...more });
test("results in line with the model bring it forward, and every assumption stays", () => {
  const price = priceAt(10), go = (row, more = {}) => decide({ price, policy: CARRY, ...LATER, found: row, ...more });
  assert.match(go(found(5.25, 1028), { policy: POLICY }).reason, /^New results to Mar 31, 2027\. The model stops at Dec 31, 2026$/, "not without the setting");
  const d = go(found(5.4, 1020));
  assert.equal(d.state, "wait"); assert.equal(d.model_as_of, "2027-03-31"); assert.ok(Math.abs(d.used.cash_ps - 5 * Math.sqrt(5.4 / 5.1 * 1.02)) < 1e-9, "its own cash moves halfway between sales and cash");
  assert.deepEqual([d.carried.from, d.carried.to, d.carried.sales, d.carried.cash, d.carried.moves], ["2026-12-31", "2027-03-31", "+2.0%", "+5.9%", "+3.9%"]); assert.match(d.carried.expected, /^\+[23]\.\d%$/);
  assert.equal(go(found(5.4, 1020), { model: { ...MODEL, net_cash_ps: 2 } }).used.net_cash_ps, 2, "cash and debt on hand are not results");
  assert.equal(d.used.cases, MODEL.cases); assert.equal(MODEL.cash_ps, 5, "the model on file is left as it was"); assert.ok(d.return_pct > 10, "more cash at the same price");
  assert.equal(go(found(5.25, 1028), { price_as_of: "2027-05-10", today: "2027-08-20", newest: { period: "2027-06-30" }, reports: { loaded: true, read: "2027-08-19" }, policy: { ...CARRY, models: { ...CARRY.models, max_age_days: 300, max_price_age_days: 200 } } }).reason,
    "New results to Jun 30, 2027. The model stops at Mar 31, 2027", "the next report overtakes it again");
});

test("results out of line leave the model for a person", () => {
  const go = (row, more = {}) => decide({ price: priceAt(10), policy: CARRY, ...LATER, found: row, ...more });
  assert.match(go(found(4.4, 1028)).reason, /^Cash a share changed −13\.7% in the results to Mar 31, 2027, against \+[23]\.\d% in the model$/); assert.equal(go(found(4.4, 1028)).state, "update");
  assert.match(go(found(6.1, 1028)).reason, /changed \+19\.6%/, "a leap needs a look as much as a fall");
  assert.equal(go(found(5.25, 930)).reason, "Sales a share changed −7.0% in the results to Mar 31, 2027, against a trend of +2.6%");
  const since = (...points) => go({ period: "2027-03-31", trail: [...points, point("2026-12-31", 5.1, 1000), point("2027-03-31", 5.25, 930)] });
  assert.match(since(point("2026-03-31", 4.7, 925)).reason, /against a trend of \+2\.6%$/, "nine months of sales give a trend too");
  assert.match(since(point("2026-09-30", 4.9, 970)).reason, /^Sales a share changed −7\.0% .* against \+[23]\.\d% in the model$/, "three months do not, so the model's own growth is the measure");
  for (const lost of [found(5.25, null), found(null, 1028)]) assert.match(go(lost).reason, /^New results to/, "without both figures nothing is known"); assert.match(go({ ...found(5.25, 1028), trail: [point("2027-03-31", 5.25, 1028)] }).reason, /^New results to/);
  assert.match(go(undefined).reason, /^New results to/); assert.match(go(found(-1, 1028)).reason, /^New results to/);
  assert.match(go(found(5.25, 1028), { split: { date: "2027-02-20", ratio: 2 } }).reason, /^2-for-1 split/, "the trail counts it and the model does not");
});

test("results that did not fit still wait for a person after the next report", () => {
  const go = (march) => decide({ price: priceAt(10), policy: { ...CARRY, models: { ...CARRY.models, max_age_days: 400 } }, today: "2027-08-10", price_as_of: "2027-08-10", newest: { period: "2027-06-30" }, reports: { loaded: true, read: "2027-08-10" },
    found: { period: "2027-06-30", trail: [point("2025-12-31", 4.6, 900), point("2026-12-31", 5.1, 1000), march, point("2027-06-30", 5.2, 1060)] } });
  const fits = go(point("2027-03-31", 5.2, 1028)); assert.deepEqual([fits.state, fits.model_as_of, fits.carried.cash], ["wait", "2027-06-30", "+2.0%"]);
  assert.match(go(point("2027-03-31", 4.4, 1028)).reason, /^Cash a share changed −13\.7% in the results to Mar 31, 2027/, "June alone would pass");
  assert.match(go(point("2027-03-31", 5.2, 930)).reason, /^Sales a share changed −7\.0% in the results to Mar 31, 2027/);
  assert.equal(go(point("2027-03-31", null, 1028)).model_as_of, "2027-06-30", "a quarter without cash says nothing either way");
});

test("a model brought forward still ages, and a spin-off or a leap in the price still stops it", () => {
  const go = (more) => decide({ price: priceAt(10), policy: CARRY, ...LATER, found: found(5.25, 1028), ...more });
  assert.equal(go().model_as_of, "2027-03-31");
  assert.equal(go({ today: "2027-07-05", price_as_of: "2027-07-02", reports: { loaded: true, read: "2027-07-04" } }).reason, "Model is 154 days old", "from the day it was made, not from the results");
  assert.match(go({ spin_off: "2027-04-10" }).reason, /^Shareholders were handed another business on Apr 10, 2027/);
  assert.match(go({ model: { ...MODEL, price_when_made: { close: priceAt(10) * 2, as_of: "2027-02-01" } } }).reason, /^The price has fallen 50%/);
});

test("a period end can fall a few days either side of the month's", () => {
  // A year of 52 or 53 weeks ends on another day each time.
  const go = (start, end) => decide({ price: priceAt(10), policy: CARRY, ...LATER, newest: { period: end }, found: { period: end, trail: [point("2026-01-03", 4.6, 900), point(start, 5.1, 1000), point(end, 5.25, 1028)] } });
  assert.equal(go("2027-01-02", "2027-04-03").model_as_of, "2027-04-03"); assert.match(go("2026-11-15", "2027-03-31").reason, /^New results to/, "but six weeks is another period");
  assert.match(go("2026-12-31", "2027-01-15").reason, /^New results to Jan 15, 2027/, "and two weeks are no quarter");
});

test("two quarters may move twice as far, and three are too many", () => {
  const go = (period, cash, sales, today) => decide({ price: priceAt(8), policy: { ...CARRY, models: { ...CARRY.models, max_age_days: 400 } }, today, price_as_of: today, newest: { period }, reports: { loaded: true, read: today },
    found: { period, trail: [point("2025-12-31", 4.6, 900), point("2026-12-31", 5.1, 1000), point(period, cash, sales)] } });
  assert.match(go("2027-03-31", 5.9, 1030, "2027-05-10").reason, /^Cash a share changed \+15\.7%/); assert.equal(go("2027-06-30", 5.9, 1060, "2027-08-10").state, "wait");
  assert.match(go("2027-09-30", 5.3, 1080, "2027-11-10").reason, /^New results to Sep 30, 2027/);
});

test("a price in another currency is read at the latest exchange rate", () => {
  const abroad = { ...MODEL, price_currency: "CAD", fx: 1.4 }, price = priceAt(10) * 1.4, rate = (fx, policy = CARRY) => decide({ model: abroad, price, policy, found: { period: "2026-12-31", trail: [], fx } });
  const cad = (rate, month = "2027-03") => ({ from: "USD", to: "CAD", rate, month });
  assert.ok(rate(cad(1.5)).return_pct > 10.5, "each dollar of cash buys more of the price"); assert.equal(rate(cad(1.5)).used.fx, 1.5); assert.equal(rate(cad(1.5, "2027-02")).used.fx, 1.5, "read in the month the model was made");
  for (const fx of [undefined, null, { ...cad(.9), to: "EUR" }, cad(null), cad(1.5, "2027-01"), { from: "USD", to: "CAD", rate: 1.5 }]) assert.ok(Math.abs(rate(fx).return_pct - 10) < 1e-6, "another pair, none, or one older than the model");
  assert.ok(Math.abs(rate(cad(1.5), POLICY).return_pct - 10) < 1e-6);
  for (const [slip, says] of [[14, "900%"], [.714, "49%"], [1.7, "21%"], [1.15, "18%"]]) assert.deepEqual([rate(cad(slip)).state, rate(cad(slip)).reason], ["update", `The exchange rate has moved ${says} since the model was made. Check it first`]);
  // With newer results as well, both are used, and the growth expected is the one at this price in the currency of the accounts.
  const both = decide({ model: abroad, price: priceAt(10) * 1.5, policy: CARRY, ...LATER, found: found(5.25, 1028, { fx: cad(1.5, "2027-05") }) }), home = decide({ price: priceAt(10), policy: CARRY, ...LATER, found: found(5.25, 1028) });
  assert.equal(both.used.fx, 1.5); assert.deepEqual(plain(both.carried), plain(home.carried)); assert.ok(Math.abs(both.return_pct - home.return_pct) < 1e-9);
});

test("only an egregious price asks for a sale: both tests, and an owned stock", () => {
  const value = priceAt(POLICY.sell_review.value_return_pct), high = value * 3.05;
  const bull = Desk.engine.outcome(MODEL, MODEL.cases.bull, high);
  const sold = decide({ price: high, owned: true, weight: .05, treasury: bull + 1 });
  assert.equal(sold.state, "sell_review"); assert.match(sold.reason, /less than Treasuries at .*3\.0 times value|less than Treasuries at .*3\.1 times value/);
  assert.equal(decide({ price: high, owned: true, weight: .05, treasury: bull - .5 }).state, "hold", "the bull case still beats Treasuries");
  assert.equal(decide({ price: value * 2.5, owned: true, weight: .05, treasury: 30 }).state, "hold", "under three times value");
  assert.equal(decide({ price: high, owned: true, weight: .05, treasury: null }).state, "hold", "no yield, no verdict");
  assert.equal(decide({ price: high, treasury: bull + 1 }).state, "wait");
});

const SIGNAL = { state: "sell", cover: 40, call: { expiry: "2027-04-16", strike: 120 }, as_of: "2027-03-09" };
const call = (more = {}) => Desk.callPlan({ state: "hold", signal: SIGNAL, holding: { shares: 1000, options: [] }, owned: true, price: 100, currency: "USD", today: NOW, stale: false, ...more });
test("a call is sold only on a holding, never into a buy or an old model, and never past the signal's cover", () => {
  assert.deepEqual(plain((({ action, lots, cover }) => ({ action, lots, cover }))(call())), { action: "sell", lots: 4, cover: 40 });
  assert.match(call().text, /^Sell 4 × Apr 16, 2027 \$120 call$/);
  assert.equal(call({ state: "buy" }).action, "none"); assert.match(call({ state: "buy" }).text, /this is a buy/);
  assert.equal(call({ state: "update" }).action, "none");
  assert.equal(call({ stale: true }).action, "none"); assert.match(call({ stale: true }).text, /positions are out of date/);
  assert.match(call({ holding: { shares: 99, options: [] } }).text, /Fewer than 100 shares/);
  assert.match(call({ holding: { shares: 200, options: [] } }).text, /40% of your shares is less than one contract/);
  assert.equal(call({ holding: null, owned: false }).text, "");
  assert.match(call({ signal: { state: "none", reason: "Reports 2027-04-01, before expiry" } }).text, /^No call: reports 2027-04-01/);
  assert.match(call({ signal: { state: "unscored", reason: "Not scanned" } }).text, /No call: not scanned/);
  const unseen = call({ holding: { shares: 0, options: [] } });
  assert.equal(unseen.action, "signal"); assert.match(unseen.text, /Share count is not in the broker feed/);
  assert.match(call({ holding: { shares: 0, options: [] }, stale: true }).text, /No call: positions are out of date/, "one may have been sold since");
  const blank = { unread: true, contracts: -5 };
  for (const shares of [0, 1000]) assert.match(call({ holding: { shares, options: [blank] } }).text, /No call: an option on this stock could not be read/);
  assert.equal(call({ holding: { shares: 1000, options: [{ ...blank, other: "AAA.B" }] } }).lots, 4, "on another class it covers other shares");
  assert.match(call({ holding: null }).text, /No call: positions are unavailable/, "calls may already be open");
  assert.match(call({ holding: { shares: -500, options: [] } }).text, /No call: the broker feed shows a short position/);
  assert.match(call({ holding: { shares: 0, options: [], other: ["AAA.B"] } }).text, /No call: you hold AAA\.B, which the scan does not read/);
});

test("the closer a stock is to a buy, the less of it a call may cap", () => {
  assert.equal(call({ call_share: 1 }).lots, 4); assert.deepEqual([call({ state: "near", call_share: .8 }).cover, call({ state: "near", call_share: .8 }).lots], [30, 3]);
  assert.match(call({ state: "near", call_share: .3, holding: { shares: 500, options: [] } }).text, /No call: 10% of your shares is less than one contract/);
  assert.equal(call({ state: "near", call_share: .2 }).text, "No call: this is nearly a buy");
  const cheap = decide({ price: priceAt(12), policy: SURE, owned: true, weight: .05 });
  assert.deepEqual([cheap.state, call({ state: cheap.state, call_share: cheap.call_share }).text], ["hold", "No call: the price is low enough to buy"], "even when the position is full");
  const share = (wanted) => decide({ price: priceAt(wanted), policy: SURE }).call_share;
  assert.ok(Math.abs(share(Desk.engine.returnFor(60, SURE)) - .5) < 1e-6, "half way between the two lines"); assert.equal(share(9), undefined); assert.ok(share(10.95) < .1);
});

test("a call from an old scan is not sold: it may have expired, or the price may have passed it", () => {
  const signal = (more) => call({ signal: { ...SIGNAL, ...more } });
  assert.equal(signal({ as_of: "2027-03-06" }).action, "sell", "a long weekend"); assert.match(signal({ as_of: "2027-03-05" }).text, /No call: the last scan is from Mar 5, 2027/);
  assert.match(signal({ as_of: undefined }).text, /the scan has no date/);
  assert.match(signal({ call: { expiry: NOW, strike: 120 } }).text, /the one in the last scan has expired/);
  assert.match(call({ price: 120 }).text, /the price has passed the \$120 strike/); assert.match(call({ price: null }).text, /no price/);
  assert.match(call({ currency: "CAD" }).text, /only calls in dollars are scanned/);
});

test("calls already sold count against the cover, and one about to be assigned is flagged", () => {
  const options = [{ expiry: "2027-04-16", right: "C", strike: 130, contracts: -3 }, { expiry: "2027-03-12", right: "C", strike: 95, contracts: -1 },
    { expiry: "2027-03-05", right: "C", strike: 90, contracts: -5 }, { expiry: "2027-04-16", right: "P", strike: 80, contracts: -2 }, { expiry: "2027-04-16", right: "C", strike: 140, contracts: 1 }];
  const plan = call({ holding: { shares: 1000, options } });
  assert.deepEqual(plain(plan.open.map((o) => [o.expiry, o.sold, o.in_the_money, o.buy_back])), [["2027-03-12", 1, true, true], ["2027-04-16", 3, false, false]], "expired calls, puts and bought calls are not counted");
  assert.equal(plan.action, "none"); assert.match(plan.text, /Already covered: the signal supports 4/);
  assert.equal(call({ holding: { shares: 1000, options: options.slice(0, 1) } }).lots, 1);
  const lots = (option) => call({ holding: { shares: 1000, options: [{ ...options[0], ...option }] } }).lots;
  assert.equal(lots({ multiplier: 10 }), 3, "three contracts on ten shares each use up 30 of the 400"); assert.equal(lots({ contracts: -2, multiplier: 150 }), 1, "and two on 150 use up 300");
  assert.equal(lots({ other: "AAA.B" }), 4, "calls on another class cover other shares");
});

test("open calls are shown, and flagged, even where the shares are out of sight", () => {
  const near = { expiry: "2027-03-12", right: "C", strike: 95, contracts: -2 }, only = (more, holding = {}) => call({ holding: { shares: 0, options: [{ ...near, ...more }], ...holding }, owned: false });
  const plan = only();
  assert.equal(plan.open[0].buy_back, true); assert.equal(plan.action, "none"); assert.match(plan.text, /No new call: the shares are not in the broker feed/);
  assert.match(call({ holding: { shares: 0, options: [near] } }).text, /No new call: some are already sold, and the share count is not in the broker feed/);
  for (const more of [{ adjusted: true }, { other: "AAA.B" }, { currency: "CAD" }]) assert.deepEqual([only(more).open[0].in_the_money, only(more).open[0].buy_back], [null, false], "its strike is not on the same terms as this price");
});

const row = (symbol, type, quantity, value, more = {}) => ({ symbol, local_symbol: more.local || symbol, sec_type: type, conid: 1, quantity_decimal: String(quantity), market_value_decimal: String(value),
  market_value_base_decimal: String(value), currency: "USD", native_currency: "USD", base_currency: "USD", allocations: [{ owner: "drew", quantity_decimal: String(more.mine ?? quantity) }] });
const book = () => ({ status: "complete", ownership_version: "v1", snapshot: { session_date: "2027-03-09", stale: false }, positions: [
  row("AAA", "STK", 400, 40000), row("EEE", "STK", 100, 20000, { mine: 50 }), row("ETF", "STK", -100, -50000),
  row("AAA", "OPT", -2, -600, { local: "AAA   270416C00120000" }), row("CCC B", "OPT", -1, -50, { local: "CCCB  270416P00055500" })] });
const routes = (answers) => (url) => answers[Object.keys(answers).find((key) => url.startsWith(key))] ?? { __status: 404, __body: {} };

test("holdings come from the Portfolio page's own book, by owner, with option contracts read", async () => {
  const p = page({ routes: routes({ "/api/v2/portfolio/book?owner=drew": book(), "/api/v1/sleeves/book?owner=drew": { positions: [] } }) });
  const h = await p.window.PortfolioViz.drewHoldings();
  assert.equal(h.as_of, "2027-03-09"); assert.equal(h.stale, false);
  assert.equal(h.gross, 40000 + 10000 + 50000 + 600 + 50);
  const of = (symbol) => plain(h.held.find((r) => r.symbol === symbol)), aaa = of("AAA");
  assert.equal(aaa.shares, 400); assert.equal(aaa.currency, "USD"); assert.ok(Math.abs(aaa.weight - 40000 / 100650) < 1e-9);
  assert.deepEqual(aaa.options, [{ expiry: "2027-04-16", right: "C", strike: 120, adjusted: false, contracts: -2, multiplier: 100 }]);
  assert.equal(of("EEE").shares, 50, "only this owner's half");
  assert.deepEqual(of("CCCB").options, [{ expiry: "2027-04-16", right: "P", strike: 55.5, adjusted: false, contracts: -1, multiplier: 100 }]);
  const silent = page({ routes: routes({ "/api/v2/portfolio/book?owner=drew": { status: "complete", positions: [], snapshot: { session_date: "2027-03-09" } } }) });
  const quiet = await silent.window.PortfolioViz.drewHoldings();
  assert.equal(quiet.stale, true, "a book that does not say it is fresh is treated as stale"); assert.deepEqual(plain(quiet.held), [], "a finished book with nothing in it");
  for (const more of [{ allocation_status: "upstream_absent" }, { status: "unknown" }]) {
    const p = page({ routes: routes({ "/api/v2/portfolio/book?owner=drew": { status: "complete", positions: [], snapshot: { session_date: "2027-03-09" }, ...more } }) });
    assert.equal((await p.window.PortfolioViz.drewHoldings()).held, null, "an account not yet divided between its owners is not an empty one");
  }
  // The server knows weekdays, not holidays: on the Monday after Good Friday it expects a statement for the Friday.
  const at = async (now, session_date, stale = true, scripts = ["market-sessions.js", ...SCRIPTS]) => {
    const p = page({ scripts, clock: new FakeClock(Date.parse(now)), routes: routes({ "/api/v2/portfolio/book?owner=drew": { ...book(), snapshot: { session_date, stale } } }) });
    return (await p.window.PortfolioViz.drewHoldings()).stale;
  };
  assert.equal(await at("2027-03-29T14:00:00Z", "2027-03-25"), false, "no session has closed since");
  assert.equal(await at("2027-03-29T22:00:00Z", "2027-03-25"), false, "Monday has closed, and its statement comes in the morning");
  assert.equal(await at("2027-03-30T14:00:00Z", "2027-03-25"), true, "it did not come"); assert.equal(await at("2027-03-29T14:00:00Z", "2027-03-24"), true, "Thursday is missing");
  assert.equal(await at("2027-12-27T15:00:00Z", "2027-12-23"), false, "nor on the Monday after a Christmas kept on the Friday");
  assert.equal(await at("2027-03-29T14:00:00Z", null), true, "a statement without a date"); assert.equal(await at("2027-03-29T14:00:00Z", "2027-03-25", true, SCRIPTS), true, "no calendar");
  assert.equal(await at("2027-03-30T14:00:00Z", "2027-03-25", false), false, "the server allows a statement a day to arrive");
  const pinned = row("TPL", "STK", 300, 90000); pinned.allocations[0].confidence = "operator_hold_pin";
  const known = async (more) => (await page({ routes: routes({ "/api/v2/portfolio/book?owner=drew": { ...book(), positions: [pinned], ...more } }) }).window.PortfolioViz.drewHoldings()).held;
  assert.equal(await known({ allocation_status: "upstream_absent" }), null, "a name the server always gives this owner does not show the rest was divided");
  assert.equal((await known({ allocation_status: "complete" })).length, 1); assert.equal((await known({ allocation_status: "upstream_absent", positions: [pinned, row("AAA", "STK", 10, 100)] })).length, 2);
});

/** What the page finds for a ticker in a book of these rows. */
async function find(positions, ticker, about) {
  const p = page({ routes: routes({ "/api/v2/portfolio/book?owner=drew": { ...book(), positions } }) });
  p.Desk.use(null, await p.window.PortfolioViz.drewHoldings());
  return plain(p.Desk.holding(ticker, about));
}
const inMoney = (currency, value, r) => ({ ...r, currency, native_currency: currency, market_value_base_decimal: value === null ? null : String(value), fx_rate_to_base_decimal: ".7", fx_source: "ibkr" });
test("a holding is found under the broker's own symbol, currency and contract names", async () => {
  const toronto = [inMoney("CAD", 4200, row("PSK", "STK", 300, 6000)), row("ETF", "STK", 100, 4200)];
  const psk = await find(toronto, "PSK.TO", { currency: "CAD" });
  assert.equal(psk.shares, 300); assert.ok(Math.abs(psk.weight - .5) < 1e-9);
  assert.equal((await find(toronto, "CSU", { currency: "CAD" })).weight, 0, "nothing held is a size of zero");
  assert.equal((await find([inMoney("CAD", 4200, row("PSK.TO", "STK", 300, 6000))], "PSK.TO", { currency: "CAD" })).shares, 300);
  const unpriced = await find([inMoney("CAD", null, row("PSK", "STK", 300, 6000)), row("ETF", "STK", 100, 4200)], "PSK.TO", { currency: "CAD" });
  assert.equal(unpriced.shares, 300); assert.equal(unpriced.weight, null, "no exchange rate, so no size. Never zero");
  const b = await find([row("BRK B", "STK", 200, 8000), row("BRKB", "OPT", -1, -9, { local: "BRKB  270416C00700000" })], "BRK.B", { aliases: ["BRK-B"], currency: "USD" });
  assert.equal(b.shares, 200); assert.equal(b.options.length, 1);
  const listed = await find([row("CNSWF", "STK", 5, 9000)], "CSU", { aliases: ["CSU.TO"], symbols: ["CNSWF"], currency: "CAD" });
  assert.equal(listed.shares, 5, "a symbol the holdings list names itself");
  const tokyo = [inMoney("JPY", 6000, row("8697.T", "STK", 1000, 900000)), row("ETF", "STK", 1, 4000)];
  assert.deepEqual([(await find(tokyo, "8697.T", { currency: "JPY" })).shares, (await find(tokyo, "8697.T", { currency: "JPY" })).weight], [1000, .6], "with the exchange left on");
});

test("other classes count toward the size, and a like-named holding elsewhere makes it unknown", async () => {
  const both = await find([row("GOOGL", "STK", 100, 3000), row("GOOG", "STK", 50, 1000), row("GOOG", "OPT", -1, 0, { local: "GOOG  270416C00300000" })], "GOOGL", { currency: "USD" });
  assert.equal(both.shares, 100, "calls are sold on this class only"); assert.equal(both.weight, 1); assert.deepEqual(both.other, ["GOOG"]); assert.equal(both.options[0].other, "GOOG");
  const short = await find([row("GOOGL", "STK", 100, 3000), row("GOOG", "STK", -100, -3000), row("ETF", "STK", 1, 4000)], "GOOGL", { currency: "USD" });
  assert.deepEqual([short.shares, short.weight, short.other], [100, .3, []], "a short in the other class does not shrink the holding");
  assert.deepEqual((({ shares, weight, other }) => ({ shares, weight, other }))(await find([row("GOOG", "STK", -100, -3000)], "GOOGL", { currency: "USD" })), { shares: 0, weight: 0, other: [] }, "nor is it one");
  const dollars = await find([row("PREKF", "STK", 100, 2500), row("ETF", "STK", 1, 7500)], "PSK.TO", { currency: "CAD" });
  assert.deepEqual([dollars.shares, dollars.weight, dollars.other], [0, .25, ["PREKF"]], "its line in dollars counts toward the size");
  const paris = await find([inMoney("EUR", 1000, row("OR", "STK", 10, 1000)), row("ETF", "STK", 1, 1000)], "OR", { currency: "USD" });
  assert.equal(paris.shares, 0); assert.equal(paris.weight, null); assert.deepEqual(paris.unsure, ["OR in EUR"]);
  assert.equal((await find([inMoney("CAD", 1000, row("OR", "STK", 10, 1000))], "OR", { currency: "USD" })).weight, 1, "the same company in Toronto");
});

test("contracts adjusted after a deal, on odd lots, or without IBKR's string are all counted", async () => {
  const option = (local, more) => ({ ...row("AAA", "OPT", -2, -10, { local }), ...more });
  const h = await find([row("AAA", "STK", 1000, 9000), option("AAA1  270416C00110000", { multiplier_decimal: "150" }), option("AAA 16APR27 125 C", { expiry: "20270416", strike_decimal: "125", right_code: "C" })], "AAA", { currency: "USD" });
  assert.deepEqual(h.options.map((o) => [o.strike, o.contracts, o.multiplier, o.adjusted]), [[110, -2, 150, true], [125, -2, 100, false]]);
  const blank = await find([row("AAA", "STK", 1000, 9000), option("AAA CALL")], "AAA", { currency: "USD" });
  assert.deepEqual(blank.options.map((o) => [o.unread, o.contracts]), [[true, -2]], "one that cannot be read is not dropped");
  // Some statements repeat the whole contract where the ticker belongs.
  const spelled = async (text, more, ticker = "AAA") => (await find([row(ticker, "STK", 1000, 9000), { ...option(text, more), symbol: text }], ticker, { currency: "USD" })).options.map((o) => [o.unread, o.strike, o.contracts]);
  for (const text of ["AAA 16APR27 190 C", "AAA APR2027 190 C", "AAA Apr16'27 190 Call", "AAA1 16APR27 190 C"]) assert.deepEqual(await spelled(text), [[true, undefined, -2]], text);
  for (const text of ["BRK B 16APR27 700 C", "BRK B APR2027 700 C"]) assert.deepEqual(await spelled(text, {}, "BRK.B"), [[true, undefined, -2]], text);
  assert.deepEqual(await spelled("AAA 16APR27 190 C", { expiry: "2027-04-16", strike_decimal: "190", right_code: "C" }), [[undefined, 190, -2]]);
});

const ROSTER = { groups: [{ id: "g", label: "Group" }], companies: ["AAA", "BBB", "CCC", "DDD"].map((ticker) => ({ ticker, name: `${ticker} Inc`, group: "g", aliases: ticker === "DDD" ? ["DDD.X"] : [] })) };
const MEASURES = { schema: "compounder_measures.v1", companies: { AAA: {
  period: "2026-12-31", currency: "USD", basis: "last twelve months", read_on: "2027-03-01", source: "https://example.org/facts", newest_report: { period: "2026-12-31", filed: "2027-01-29" },
  growth: { latest_pct: 8.2, year_ago_pct: 5, change_points: 3.2, word: "speeding up", basis: "last two quarters against the same two a year ago" },
  return_on_new_capital: { from: "2023-12-31", to: "2026-12-31", pct: 640, without_acquisitions_pct: 1500, note: null }, shares: { count_m: 100, one_year_pct: -2.4, three_year_pct_a_year: -2 },
  cash: { a_share: 5.1, three_year_pct_a_year: 9 }, uses: { dividends_m: 150, buybacks_m: 300 }, multiple: { now: 20, median: 25, low: 19, high: 31, months: 120 }, growth_in_price_pct: 7,
  warnings: [{ code: "margin", text: "Operating margin down <4> points", date: "2026-12-31" }] } },
  business: { AAA: [{ id: "cloud", label: "Cloud <revenue>", latest: "$30.7B", change: "+102.6%", before: "+81.8% the quarter before", span: "quarter", ends: "2026-12-31", source: "https://example.org/results", late: false },
    { id: "fee", label: "Fee a contract", latest: "$0.098", change: null, before: null, span: "month", ends: "2026-09-30", source: "javascript:alert(1)", late: true }] } };
const quote = (ticker, price, more = {}) => ({ ticker, company: `${ticker} Inc`, units: { currency: "USD" }, valuation_decision: { price_per_share: price, quote_currency: "USD", dates: { price_as_of: "2027-03-09" } }, ...more });
const DESK = { schema: "compounder-desk/1", policy: POLICY, models: { AAA: MODEL, BBB: { ...MODEL, ticker: "BBB" }, DDD: { ...MODEL, ticker: "DDD", price_currency: "CAD" } }, reviews: {},
  claims: { AAA: [{ who: "Another fund", date: "2027-02-20", doc: "Call notes", stance: "trimmed", what: "Sold half <script>" },
    { who: "A fund", date: "2027-01-15", doc: "January letter", stance: "owns", what: "Expects 10% growth", measure: "growth, % a year", value: 10 },
    ...[1, 2, 3, 4, 5].map((n) => ({ who: `Holder ${n}`, date: `2027-01-0${n}`, doc: "Letter", stance: "owns", what: `${n}% of the fund` }))] },
  estimates: { as_of: "2027-03-08", source: "A free feed", rows: { AAA: { growth_pct: 11, revenue_growth_pct: 7, change_90d_pct: -1.25, raised_30d: 1, cut_30d: 4, analysts: 12, ends: "2027-12-31" } } },
  rates: { as_of: "2027-03-09", source: "A public source", rows: [{ id: "DGS10", label: "10-year Treasury", as_of: "2027-03-09", value: 4.1, change_30d: -.2, change_1y: .3, low_1y: 3.6, high_1y: 4.6 }, { id: "NFCI", label: "Conditions", as_of: "2027-03-05", value: -.4, change_30d: 0, change_1y: null, low_1y: -.6, high_1y: -.3 }] } };
async function filled(answers = {}) {
  const p = page({ routes: routes({ "data/compounders.json": ROSTER, "data/serial_acquirers.json": { groups: [], companies: [] }, "/api/compounder-desk": DESK, "data/compounder_measures.json": MEASURES,
    "data/darwin_cc.json": { schema: "darwin_cc.v2", trading_date: "2027-03-09", names: [{ symbol: "AAA", status: "ok", score: 4, calls: [{ expiry: "2027-04-16", strike: 190, cover_pct: 50 }] }] },
    "/api/v2/portfolio/book?owner=drew": book(), "/api/v1/sleeves/book?owner=drew": { positions: [] }, ...answers }) });
  await p.window.Compounders.load(); await p.View.load(); await settle();
  return p;
}

test("one row joins the state, the price to buy at, the measures, the position and the call", async () => {
  const { View } = await filled(), price = priceAt(9.5), r = { ticker: "AAA", desk: View.row(quote("AAA", price)) };
  assert.equal(r.desk.decision.state, "hold"); assert.equal(r.desk.call.action, "none"); assert.match(r.desk.call.text, /Already covered: the signal supports 2/);
  const columns = View.columns([r]), cell = (id) => columns.find((c) => c.id === id).html(r);
  assert.deepEqual(plain(columns.map((c) => c.id)), plain(View.IDS));
  assert.match(cell("cd-state"), /cd-hold">Hold<.*Returns 9\.5% a year, needs 11%.*Draft model, results to Dec 31, 2026.*Warning: operating margin down &lt;4&gt; points/s);
  assert.match(cell("cd-price"), /Buy below \$\d+\.\d\d<\/small><small>\d+(\.\d)?% lower/); assert.doesNotMatch(cell("cd-price"), /Price from/);
  assert.match(cell("cd-return"), /^9\.5%<small>−?\d+\.\d% to \d+\.\d%/);
  assert.match(cell("cd-call"), /39\.7% of the book<small>Sold 2 × Apr 16, 2027 \$120\.00 call/);
  assert.match(cell("cd-new-capital"), /^Over 100%<small>needs little capital/, "three digits of return on capital say nothing");
  assert.match(cell("cd-priced-in"), /we assume 8\.0%/);
  assert.match(cell("cd-estimates"), /^−1\.[23]%<small>1 raised, 4 cut/);
  assert.match(cell("cd-trend"), /^Speeding up<small>8\.2%, was 5\.0%/); assert.equal(cell("cd-shares"), "−2.4%");
  assert.deepEqual(plain(columns.filter((c) => c.owner).map((c) => c.id)), ["cd-state", "cd-price", "cd-return", "cd-call", "cd-priced-in", "cd-estimates"], "an export leaves these out");
  assert.equal(columns[0].html({ desk: null }), "—");
});

test("buys come first, then the closest to a buy, then names without a current model", async () => {
  const { View, window } = await filled();
  const rows = [quote("CCC", 50), quote("AAA", priceAt(8)), quote("BBB", priceAt(10.8)), { ...quote("BBB", priceAt(11.4)), ticker: "BBB" }].map((t, i) => ({ ticker: `${i}${t.ticker}`, desk: View.row(t) }));
  const state = View.columns(rows)[0], order = window.ResearchData.sort(rows, [state], [["cd-state", 1]]).map((r) => r.ticker);
  assert.deepEqual(plain(order), ["3BBB", "2BBB", "1AAA", "0CCC"]);
  const text = View.summary(rows);
  assert.match(text, /4 compounders<\/strong> · 1 to buy · 1 within 10% of a buy · 0 calls worth selling · 1 without a current model/);
  assert.match(text, /Prices Mar 9 · Estimates Mar 8 · Rates Mar 9 · Calls Mar 9 · Positions Mar 9</);
});

test("the line above the list dates every feed, marks a late one, and names who reports next", async () => {
  const scan = (more) => ({ "data/darwin_cc.json": { schema: "darwin_cc.v2", trading_date: "2027-03-09", names: [{ symbol: "AAA", status: "ok", next_earnings: "2027-04-27", earnings_estimate: true }, { symbol: "BBB", status: "ok", next_earnings: "2027-04-20" }, { symbol: "CCC", status: "ok", next_earnings: "2027-03-20" }], ...more } });
  const text = async (answers, priced = "2027-03-09") => { const { View } = await filled(answers); return View.summary(["AAA", "BBB", "CCC"].map((t) => ({ ticker: t, desk: View.row(quote(t, priceAt(10), { valuation_decision: { price_per_share: priceAt(10), quote_currency: "USD", dates: { price_as_of: priced } } })) }))); };
  const fine = await text({ ...scan(), "data/compounder_measures.json": { ...MEASURES, as_of: "2027-03-08" } });
  assert.match(fine, /Results read Mar 8 · /); assert.doesNotMatch(fine, /late|cd-warn/); assert.match(fine, /Next to report: BBB Apr 20, AAA Apr 27</, "only companies with a model, the first to come first");
  const late = await text({ ...scan({ trading_date: "2027-03-01" }), "data/compounder_measures.json": { ...MEASURES, as_of: "2026-12-30" } });
  assert.match(late, /<span class="cd-warn">Results read Dec 30, 2026, late<\/span>/, "with its year when that is not this one"); assert.match(late, /<span class="cd-warn">Calls Mar 1, late<\/span>/); assert.match(late, /· Estimates Mar 8 ·/);
  const old = await text({ "/api/compounder-desk": { ...DESK, estimates: { ...DESK.estimates, as_of: "2027-02-26" }, rates: { ...DESK.rates, rows: DESK.rates.rows.map((r) => ({ ...r, as_of: "2027-03-03" })) } }, "/api/v2/portfolio/book?owner=drew": { ...book(), snapshot: { session_date: "2027-03-05", stale: true } },
    "data/darwin_cc.json": { schema: "darwin_cc.v2", trading_date: "2027-03-09", names: [{ symbol: "AAA", status: "ok", next_earnings: "2027-03-09" }] } }, "2027-03-04");
  for (const feed of ["Prices Mar 4", "Estimates Feb 26", "Rates Mar 3", "Positions Mar 5"]) assert.match(old, new RegExp(`<span class="cd-warn">${feed}, late</span>`)); assert.doesNotMatch(old, /Next to report/, "a date that has passed is not the next one");
});

test("with confidence settings the list shows the likely range and counts what is nearly a buy", async () => {
  const { View } = await filled({ "/api/compounder-desk": { ...DESK, policy: SURE } });
  const rows = [[9.2, "AAA"], [10.5, "BBB"], [12, "BBB"]].map(([wanted, t]) => ({ ticker: t, desk: View.row(quote(t, priceAt(wanted))) })), columns = View.columns(rows), html = (id, r) => columns.find((c) => c.id === id).html(r);
  assert.match(View.summary(rows), /1 to buy · 1 nearly a buy · 0 calls/); assert.doesNotMatch(View.summary(rows), /within 10%/); assert.match(View.summary(rows), /cd-key.*Likely return above 9% a year, what a fair price gives/);
  assert.equal(columns.find((c) => c.id === "cd-return").label, "Likely return a year"); assert.match(columns[0].help, /Buy from 65%, nearly a buy from 55%, full size at 83%/);
  const cell = html("cd-return", rows[2]);
  assert.match(cell, /aria-label="Likely 6\.8% to 14\.8% a year, against 9% at a fair price"/); assert.match(cell, /<i style="left:34\.1%;width:10\.9%"><\/i><i class="cd-above" style="left:45\.0%;width:28\.9%"><\/i>/, "split at 9% on a scale to 20%");
  assert.match(cell, /cd-span">6\.8% to 14\.8%<\/span><small>Base case 12\.0%/); assert.match(html("cd-state", rows[1]), /cd-near">Nearly a buy</);
  const order = [...rows].sort((a, b) => columns[0].value(a) - columns[0].value(b)).map((r) => r.desk.decision.state); assert.deepEqual(order, ["buy", "near", "hold"]);
});

test("the page covers less of a stock that is nearly a buy, and none of one that is cheap enough to buy", async () => {
  const { View } = await filled({ "/api/compounder-desk": { ...DESK, policy: SURE } }), text = (wanted) => View.row(quote("AAA", priceAt(wanted))).call.text;
  assert.match(text(9.2), /Already covered: the signal supports 2/); assert.match(text(Desk.engine.returnFor(60, SURE)), /No call: 20% of your shares is less than one contract/); assert.equal(text(12), "No call: the price is low enough to buy");
});

test("a model that needs an update gives no price to buy at and does not say how sure we are", async () => {
  const later = (cash) => ({ ...MEASURES, companies: { AAA: { ...MEASURES.companies.AAA, period: "2027-02-28", newest_report: { period: "2027-02-28", filed: "2027-03-08" }, trail: [point("2026-12-31", 5.1, 1000), point("2027-02-28", cash, 1010)] } } });
  for (const policy of [SURE, POLICY]) {
    const shown = async (cash) => (await filled({ "/api/compounder-desk": { ...DESK, policy: { ...policy, models: { ...policy.models, carry: { cash_pct: 10, sales_pct: 5 } } } }, "data/compounder_measures.json": later(cash) })).View.sectionHTML(quote("AAA", priceAt(12)), h);
    const fits = await shown(5.2), refused = await shown(4.1), money = (label) => +new RegExp(`${label}[^<]*</dt><dd>\\$([\\d.]+)<`).exec(fits)[1];
    assert.ok(money("Full size below") < money("Buy below"), "the full size asks for a lower price");
    assert.match(refused, /Needs update.*Cash a share changed −19\.6% in the results to Feb 28, 2027/s); assert.match(refused, /Return a year<\/th>/, "its returns help to redo it"); assert.match(refused, /Growth the price needs for 9% a year/);
    assert.doesNotMatch(refused, /How sure we are|Likely return|Buy below|Full size below/);
  }
});

test("the company page says how sure we are, when results were taken in and when the next ones come", async () => {
  const measures = { ...MEASURES, companies: { AAA: { ...MEASURES.companies.AAA, period: "2027-02-28", newest_report: { period: "2027-02-28", filed: "2027-03-08" }, trail: [point("2026-12-31", 5.1, 1000), point("2027-02-28", 5.2, 1010)] } } };
  const { View } = await filled({ "/api/compounder-desk": { ...DESK, policy: { ...SURE, models: { ...SURE.models, carry: { cash_pct: 10, sales_pct: 5 } } } }, "data/compounder_measures.json": measures,
    "data/darwin_cc.json": { schema: "darwin_cc.v2", trading_date: "2027-03-09", names: [{ symbol: "AAA", status: "ok", next_earnings: "2027-05-27", earnings_estimate: true }] } });
  const html = View.sectionHTML(quote("AAA", priceAt(12)), h);
  assert.match(html, /Made Feb 1, 2027 from results to Dec 31, 2026\. Brought forward to Feb 28, 2027: sales a share changed \+1\.0% and cash a share \+2\.0%, so its cash moves \+1\.5%\. It expected \+\d\.\d%\. Next report: about May 27, 2027\./);
  assert.equal(+/How sure we are that it is cheap<\/dt><dd>(\d+)%/.exec(html)[1], Math.floor(View.row(quote("AAA", priceAt(12))).decision.trust.sure), "rounded down here too"); assert.match(html, /Buy below, where we are 65% sure/); assert.match(html, /Full size below, at 83% sure/); assert.match(html, /It counts 60% of the gap/);
  assert.match(html, /\$5\.00 of cash a share on 100m shares\. From the cover\. Brought forward to Feb 28, 2027: \$5\.07\./, "the lines above it add up to the first figure");
  assert.match(View.columns([{ desk: View.row(quote("AAA", priceAt(12))) }])[0].html({ desk: View.row(quote("AAA", priceAt(12))) }), /Draft model, brought forward to Feb 28, 2027/);
  assert.match((await filled()).View.sectionHTML(quote("AAA", priceAt(12)), h), /A description, not a signal/, "as before without the settings");
});

test("a price in another currency is never compared with the model", async () => {
  const { View } = await filled(), d = View.row(quote("DDD", 60)).decision;
  assert.equal(d.state, "update"); assert.match(d.reason, /^The price is in USD and the model in CAD$/);
  assert.equal(View.ownerRow(quote("DDD", 60)), null);
  assert.equal(View.row(quote("ZZZ", 10)), null, "not on the list and no model");
});

const h = { linkHtml: (url, label) => `<a href="${url}">${label}</a>` };
const withModel = (more) => ({ "/api/compounder-desk": { ...DESK, models: { ...DESK.models, AAA: { ...MODEL, ...more } } } });
const measured = (more, file = {}) => ({ "data/compounder_measures.json": { ...MEASURES, companies: { AAA: { ...MEASURES.companies.AAA, ...more } }, ...file } });

test("figures a share that no longer fit the price are not printed on the company page", async () => {
  const shown = async (answers, t = quote("AAA", priceAt(9.5))) => (await filled(answers)).View.sectionHTML(t, h);
  const fits = await shown({}), returns = /Return a year<\/th>/, compared = /our base case has cash a share growing/;
  assert.match(fits, returns); assert.match(fits, compared); assert.match(fits, /Buy below, for 11% a year/);
  const split = await shown(measured({}, { events: { AAA: { split: { date: "2027-02-20", ratio: 4 }, spin_off: null } } }));
  const canadian = await shown({}, quote("AAA", 90, { units: { currency: "CAD" }, valuation_decision: { price_per_share: 90, quote_currency: "CAD", dates: { price_as_of: "2027-03-09" } } }));
  for (const html of [split, canadian]) {
    assert.match(html, /Needs update/); assert.match(html, /Cash growth a year/, "the assumptions stay");
    assert.doesNotMatch(html, returns); assert.doesNotMatch(html, compared); assert.doesNotMatch(html, /Buy below/);
  }
  assert.match(split, /4-for-1 split on Feb 20, 2027/); assert.match(canadian, /The price is in CAD and the model in USD/);
});

test("a split or spin-off is seen for a company whose accounts are not published", async () => {
  const state = async (event) => (await filled(measured({}, { events: { BBB: event } }))).View.row(quote("BBB", priceAt(12))).decision;
  assert.equal((await state({ split: null, spin_off: null })).state, "buy");
  assert.match((await state({ split: { date: "2027-02-20", ratio: 2 }, spin_off: null })).reason, /^2-for-1 split on Feb 20, 2027/);
  assert.match((await state({ split: null, spin_off: "2027-02-20" })).reason, /^Shareholders were handed another business on Feb 20, 2027/);
});

test("one model that cannot be read leaves the list and its own page standing", async () => {
  const { View } = await filled(withModel({ cases: { ...MODEL.cases, base: { ...MODEL.cases.base, growth: ["9", "7"] } } }));
  const rows = ["AAA", "BBB"].map((ticker) => ({ ticker, desk: View.row(quote(ticker, priceAt(11.4))) }));
  assert.deepEqual(rows.map((r) => r.desk.decision.state), ["update", "buy"]); assert.match(View.summary(rows), /1 to buy .* · 1 needs an update \(AAA\)</, "named, because there is a fault to clear up");
  const html = View.sectionHTML(quote("AAA", 90), h);
  assert.match(html, /The model could not be read\./); assert.match(html, /<h4>Measures<\/h4>/); assert.match(html, /Another fund/); assert.equal(View.ownerRow(quote("AAA", 90)), null);
});

test("report dates that failed to load hold every state back, and are asked for again within a minute", async () => {
  let down = true;
  const all = { "data/compounders.json": ROSTER, "data/serial_acquirers.json": { groups: [], companies: [] }, "/api/compounder-desk": DESK, "/api/v2/portfolio/book?owner=drew": book(), "/api/v1/sleeves/book?owner=drew": { positions: [] },
    "data/darwin_cc.json": { schema: "darwin_cc.v2", trading_date: "2027-03-09", names: [{ symbol: "ZZZ", status: "ok" }] } };
  const p = page({ routes: (url) => url.startsWith("data/compounder_measures.json") ? down ? { __status: 503, __body: {} } : MEASURES : routes(all)(url) });
  await p.window.Compounders.load(); await p.View.load(); await settle();
  const state = () => p.View.row(quote("BBB", priceAt(12))).decision;
  assert.match(state().reason, /Report dates have not loaded/);
  down = false; await p.View.load(); assert.equal(state().state, "update", "not on every repaint");
  await p.clock.advance(61000); await p.View.load(); assert.equal(state().state, "buy");
});

test("a size nobody can see is called unknown, never zero", async () => {
  const buy = (p) => p.View.row(quote("BBB", priceAt(12))).decision.reason, wide = { "/api/v2/portfolio/book?owner=drew": { ...book(), positions: [], allocation_status: "upstream_absent" } };
  assert.match(buy(await filled()), /Size up to 1%$/, "read, and none held");
  const absent = await filled(wide);
  assert.match(buy(absent), /how much you hold is not known$/); assert.match(absent.View.summary([{ desk: absent.View.row(quote("BBB", 50)) }]), /Positions unavailable/);
  const listed = (await filled()).View.row(quote("BBB", priceAt(12), { owned: { role: "long" } }));
  assert.match(listed.decision.reason, /how much you hold is not known$/, "on the holdings list, in an account the feed does not cover");
  const down = (await filled(wide)).View.row(quote("AAA", priceAt(9), { owned: { role: "long" } }));
  assert.match(down.call.text, /positions are unavailable/);
});

test("calls already sold are shown for a stock whose shares are not in the feed", async () => {
  const near = { positions: [row("BBB", "OPT", -2, -900, { local: "BBB   270312C00050000" })] };
  const { View } = await filled({ "/api/v2/portfolio/book?owner=drew": { ...book(), ...near } }), r = { ticker: "BBB", desk: View.row(quote("BBB", priceAt(9))) };
  assert.equal(r.desk.owned, false);
  assert.match(View.columns([r]).find((c) => c.id === "cd-call").html(r), /^Not in the broker feed<small class="cd-warn">Sold 2 × Mar 12, 2027 \$50\.00 call: in the money, buy it back/);
  assert.match(View.summary([r]), /1 call to buy back/); assert.match(View.sectionHTML(quote("BBB", priceAt(9)), h), /The shares are not in the broker feed\..*Sold 2 ×.*No new call/s);
});

test("only a reviewed forecast can stand in for a model", async () => {
  const p = await filled({ "/api/compounder-desk": { ...DESK, models: {} } });
  const forecast = (status) => ({ calculation_status: "available", research_return_available: true, forecast_id: "x", value_per_share: { base: 60 }, price_per_share: 50, quote_currency: "USD", economic_review_status: status, model_level: "screening_grade",
    forward_return_at_price_pct: { base: 15 }, market_sync: { status: "verified", valid_until: "2027-03-11T00:00:00Z" }, dates: { price_as_of: "2027-03-09", model_as_of: "2027-02-10", financial_period: "2026-12-31" } });
  const state = (status) => p.View.row(quote("BBB", 50, { valuation_decision: forecast(status) })).decision;
  assert.deepEqual([state("passed").state, state("passed").source_label], ["buy", "Reviewed forecast"]);
  assert.equal(state("pending").state, "update"); assert.equal(state("pending").reason, "Only an automatic first pass, from Feb 10, 2027. No one has reviewed it");
  assert.equal(state("pending").model_as_of, "2027-02-10", "the page heading then shows this date in place of its value");
});

test("the page says when a company was not read, and when the call evidence does not cover it", async () => {
  const { View } = await filled({ ...measured({ kept_from: "2027-03-02" }), "data/darwin_cc.json": { schema: "darwin_cc.v2", trading_date: "2027-03-09", names: [{ symbol: "AAA", status: "ok", outside_index: true, score: 4, calls: [{ expiry: "2027-04-16", strike: 190, cover_pct: 100 }] }] } });
  const html = View.sectionHTML(quote("AAA", priceAt(9.5)), h);
  assert.match(html, /<span class="cd-warn">Not read since Mar 2, 2027\.<\/span>/); assert.match(html, /Sell 2 × Apr 16, 2027 \$190 call\./); assert.match(html, /It is not in the S&amp;P 500, and the evidence for the call rule comes from index members only\./);
});

test("the company section shows assumptions, outside views, what would break it, and escapes them all", async () => {
  const { View } = await filled();
  const html = View.sectionHTML(quote("AAA", priceAt(9.5)), h);
  assert.match(html, /Draft\. Not yet confirmed\. Made Feb 1, 2027 from results to Dec 31, 2026/);
  assert.match(html, /Cash growth a year, years 1 to 5<\/th><td>3%<\/td><td>9%<\/td><td>12%/); assert.match(html, /Cash paid as dividends<\/th><td>30%/);
  assert.match(html, /Letters and call notes since Jan 1, 2027: 1 trimmed\. For comparison, our base case has cash a share growing 1\d\.\d% a year for five years\./);
  assert.match(html, /A fund.*Another fund.*Holder 5.*Holder 2.*<summary>1 more<\/summary>.*Holder 1/s, "figures first, then trades, then owners, newest first");
  assert.match(html, /Growth below 3% for a year\./);
  assert.match(html, /Its own median is 25\.0× over 10 years\. In 60% of those months it was 19\.0× to 31\.0×/);
  assert.match(html, /Short history\./); assert.match(html, /400 shares, 39\.7% of the book/);
  assert.match(html, /<h4>Business figures<\/h4>.*Cloud &lt;revenue&gt;<\/th><td>\$30\.7B<\/td><td>\+102\.6%<span class="cd-narrow"> in a year<\/span><\/td><td>\+81\.8% the quarter before\. <a href="https:\/\/example\.org\/results">Quarter to Dec 31, 2026<\/a>/s);
  assert.match(html, /Fee a contract<\/th><td>\$0\.098<\/td><td>—<\/td><td>Month to Sep 30, 2026 <span class="cd-warn">Out of date<\/span>/, "an address that is not a web page is never a link");
  assert.ok(html.indexOf("What would prove this wrong") < html.indexOf("Business figures") && html.indexOf("Business figures") < html.indexOf("What other investors say"));
  assert.doesNotMatch(html, /<script>|Rivals <b>|<4>/);
  const none = View.sectionHTML(quote("CCC", 50), h);
  assert.match(none, /Where it stands.*Needs update.*No model yet/s); assert.match(none, /No reported measures on file/); assert.doesNotMatch(none, /Business figures/);
  const young = await filled({ "data/compounder_measures.json": { ...MEASURES, companies: { AAA: { ...MEASURES.companies.AAA, cash: { a_share: 5.1, five_year_pct_a_year: 42.7, stock_pay_reported: false } } } } });
  assert.match(html, /\+9\.0% a year over three years/); assert.match(young.View.sectionHTML(quote("AAA", 90), h), /\+42\.7% a year over five years\. It reports no stock pay, so none is taken off/);
  assert.doesNotMatch(html, /reports no stock pay/, "said only of a company known to report none");
});

test("someone who may not see owner models gets the public measures and a plain reason", async () => {
  const p = await filled({ "/api/compounder-desk": { __status: 403, __body: { error: "Owner access required" } }, "/api/v2/portfolio/book?owner=drew": { __status: 403, __body: {} } });
  assert.equal(p.Desk.desk, null); assert.equal(p.Desk.reason, "denied");
  const r = { ticker: "AAA", desk: p.View.row(quote("AAA", 80)) };
  assert.equal(r.desk.decision.state, "update"); assert.equal(p.View.ownerRow(quote("AAA", 80)), null);
  assert.match(p.View.summary([r]), /Owner models are private/);
  assert.match(p.View.columns([r]).find((c) => c.id === "cd-trend").html(r), /Speeding up/);
  const waiting = await filled({ "/api/compounder-desk": { __status: 404, __body: {} } });
  assert.match(waiting.View.summary([]), /Owner models have not been published yet/);
});

test("the market backdrop reads the stored rates and the page's own volatility history", async () => {
  const { View } = await filled(), day = (i) => new Date(Date.UTC(2026, 2, 10) + i * 86400000).toISOString().slice(0, 10);
  const history = Array.from({ length: 365 }, (_, i) => ({ date: day(i), vix: 20 + (i % 50) / 10, move: 80 })).concat({ date: "2027-03-10", vix: 30, move: null });
  const tickers = [-5, -21, -40, null].map((drawdown, i) => ({ ticker: `T${i}`, technicals: { as_of: "2027-03-10", measures: { drawdown_1y_pct: drawdown } } }));
  const html = View.backdropHTML({ history, tickers });
  assert.match(html, /10-year Treasury<\/th><td><strong>4\.10%<\/strong><\/td><td>−0\.20<\/td><td>\+0\.30/);
  assert.match(html, /aria-label="50% of the way from its one-year low to its high"/); assert.match(html, /Conditions <span class="cd-day">Mar 5, 2027/);
  assert.match(html, /VIX.*<strong>30\.0<\/strong>/s); assert.match(html, /<strong>67%<\/strong>.*2 of 3/s);
  assert.equal(page().View.backdropHTML({}), "");
});

test("the endpoint serves the one private file to owners, read only, and says nothing more when it fails", async () => {
  const { onRequest } = await import("../functions/api/compounder-desk.js");
  const asked = [], ask = (file, role = "owner", method = "GET") => onRequest({
    request: new Request("https://example.org/api/compounder-desk?key=../other", { method }), data: { humanViewer: { role } },
    env: { PRIVATE_ARTIFACTS: { async get(key) { asked.push(key); if (file instanceof Error) throw file; return file && { json: async () => file }; } } },
  });
  assert.equal((await ask(DESK, "reader")).status, 403); assert.equal((await ask(DESK, "owner", "POST")).status, 405);
  assert.deepEqual(asked, [], "nothing is read for either");
  assert.equal((await ask(null)).status, 404); assert.equal((await ask({ schema: "something-else" })).status, 503);
  const failed = await ask(new Error("bucket name and key")); assert.equal(failed.status, 503); assert.doesNotMatch(await failed.text(), /bucket name/);
  const ok = await ask(DESK);
  assert.equal(ok.status, 200); assert.match(ok.headers.get("cache-control"), /private|no-store/); assert.equal((await ok.json()).policy.hurdles.start_pct, 11);
  assert.deepEqual([...new Set(asked)], ["dashboard/compounder-desk/v1/desk.json"], "the request cannot choose the file");
});

test("the page loads the new files after what they read, and never stores owner data", () => {
  const index = readFileSync(new URL("../index.html", import.meta.url), "utf8"), at = (name) => index.indexOf(`<script src="${name}`);
  for (const name of ["ui-format.js", "research-data.js", "darwin-cc-viz.js", "portfolio-viz.js"]) assert.ok(at(name) > 0 && at(name) < at("compounder-desk.js"), name);
  assert.ok(at("compounder-desk.js") < at("compounder-desk-view.js") && at("compounder-desk-view.js") < at("research-list.js"));
  for (const name of ["compounder-desk.js", "compounder-desk-view.js"]) {
    const code = readFileSync(new URL(`../${name}`, import.meta.url), "utf8");
    assert.doesNotMatch(code, /localStorage|sessionStorage|indexedDB|caches\./, name);
  }
});

// test_research_list_browser.py opens the exported file itself, where a browser is installed. CI has none.
test("a file exported from the list leaves out private columns, and any filter or order that reads them", () => {
  const code = readFileSync(new URL("../research-list.js", import.meta.url), "utf8"), start = code.indexOf("function exportRows()");
  const body = code.slice(start, code.indexOf("\n  function ", start + 1));
  assert.match(body, /activeColumns\.filter\(c=>!c\.owner\)/); assert.match(body, /apply\(allRows,true\)/);
  assert.match(body, /sortKeys\(\)\.filter\(\(\[id\]\)=>!activeColumns\.find\(c=>c\.id===id\)\?\.owner\)/);
  assert.match(code, /r\.desk&&!shared\?r\.desk\.decision\.state==='buy'/, "the Buy filter falls back to the public record");
});
