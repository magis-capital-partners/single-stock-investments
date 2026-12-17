import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import { atlasPath, atlasRoute } from "../atlas/routes.js";
import {
  nextSlot,
  plan,
  state,
  readClock,
  splitSources,
  runsByWorkflow,
} from "../atlas/health.js";

const ny = "America/New_York";
test("close checks keep New York wall time across DST and Friday catch-up", () => {
  const close = ["43 16 * * 1-5", ny];
  assert.equal(
    nextSlot(close, Date.parse("2026-03-06T22:00Z")),
    Date.parse("2026-03-09T20:43Z"),
  );
  assert.equal(
    nextSlot(close, Date.parse("2026-10-30T22:00Z")),
    Date.parse("2026-11-02T21:43Z"),
  );
  const data = {
    jobs: { "market-close": { slots: [close, ["13 6 * * 2-6", ny]] } },
    lanes: {},
  };
  assert.equal(
    plan({ id: "spac-tracker" }, data, Date.parse("2026-12-11T22:00Z")).at,
    Date.parse("2026-12-12T11:13Z"),
  );
  assert.equal(
    plan({ id: "portfolio" }, data, Date.parse("2026-12-11T22:00Z")).at,
    Date.parse("2026-12-12T12:15Z"),
  );
  assert.equal(
    plan({ id: "pilot" }, data, Date.parse("2026-12-11T21:11:40Z")).at,
    Date.parse("2026-12-14T14:00:40Z"),
  );
});
test("borrow file uses all weekday captures while split discovery uses the opening pass", () => {
  const jobs = { "reverse-split-borrow-history": {
    slots: [["0 13 * * 1-5", "UTC"], ["5 15,17,19,21 * * 1-5", "UTC"]],
  }};
  const friday = Date.parse("2026-12-11T13:30Z");
  const next = (id) => plan({ id }, { jobs, lanes: {} }, friday).at;
  assert.equal(next("borrow"), Date.parse("2026-12-11T15:05Z"));
  assert.equal(next("reverse-splits"), Date.parse("2026-12-14T13:00Z"));
});
test("shared pipeline uses the relevant cron and skips other jobs", () => {
  const data = {
    jobs: {
      "data-pipeline": {
        slots: [
          ["7 3 * * *", "UTC"],
          ["11 6 * * *", "UTC"],
        ],
      },
    },
    lanes: { a: "data-pipeline" },
  };
  assert.equal(
    plan({ id: "activist", lane: "a" }, data, Date.parse("2026-12-10T02:55Z"))
      .at,
    Date.parse("2026-12-10T06:11Z"),
  );
  assert.equal(
    nextSlot(["3-58/5 * * * *", "UTC"], Date.parse("2026-12-13T10:03Z")),
    Date.parse("2026-12-13T10:08Z"),
  );
});
test("source clock is independent of registry build time and run result", () => {
  const now = Date.parse("2026-12-13T12:00Z");
  const r = { stamp: "2026-12-10", status: "fresh", max_age_hours: 48 };
  assert.equal(state(r, now), "Stale");
  assert.equal(state({ ...r, id: "reverse-split-strategy" }, now), "Frozen");
  assert.equal(state({ error: "HTTP 503" }, now), "Failed");
  assert.equal(state({ exists: false }, now), "Missing");
  assert.equal(state({ stamp: null }, now), "Unknown");
  assert.equal(state({ stamp: "2027-01-01" }, now), "Unknown");
  assert.equal(
    state(
      readClock(
        { id: "portfolio", stamp_field: "snapshot.as_of" },
        { snapshot: { as_of: "2026-12-13", stale: true } },
      ),
      now,
    ),
    "Stale",
  );
  const rows = splitSources({
    sources: [{ id: "sec", last_success: r.stamp, failures: 3 }],
  });
  assert.equal(rows[0].stamp, r.stamp);
  assert.equal(state(rows[0], now), "Failed");
  assert.equal(
    runsByWorkflow([
      {
        head_branch: "main",
        path: ".github/workflows/news.yml",
        id: 19,
        conclusion: "failure",
      },
    ]).news[0][3],
    "failure",
  );
});


test("Atlas chapters, feed traces and old bookmarks resolve through the dashboard router", () => {
  const html = readFileSync(new URL("../index.html", import.meta.url), "utf8");
  const router = html.slice(
    html.indexOf("function parseRouteFromHashString(hash)"),
    html.indexOf("function parseRouteFromHash()"),
  );
  const parse = vm.runInNewContext(router + "\nparseRouteFromHashString");
  const nav = html.split('id="atlas-subnav"')[1].split("</nav>")[0];
  const links = [...nav.matchAll(/href="([^"]+)"/g)].map((m) => m[1]);
  const targets = ["6", "0", "1", "2", "3", "4", "5"];
  assert.deepEqual(links, targets.map(atlasPath));
  for (const target of [...targets, "1/16", "2/market-close", "3/1/rs_events"]) {
    const path = atlasPath(target);
    assert.equal(parse(path)?.view, "atlas", path);
    assert.equal(atlasRoute(path).filter((x) => x != null).join("/"), target);
  }
  assert.equal(parse("#/atlas-other"), null);
  assert.equal(atlasPath("1/https://example.org"), "#/atlas");
});

test("paper activity distinguishes a verified empty list from a denied or invalid response", () => {
  const row = { id: "paper" };
  const now = Date.parse("2026-12-15T15:30Z");
  for (const doc of [{}, {orders: "none"}, {error:"denied",orders:[]}, {orders:[{}]}])
    assert.equal(state(readClock(row, doc, now), now), "Failed");
  const empty = readClock(row, {orders:[]}, now);
  assert.equal(empty.stamp, null);
  assert.equal(state(empty, now), "Empty");
  assert.equal(Date.parse(empty.checked_at), now);
  const active = readClock(row, {orders:[{updated_at:"2026-12-13T13:00Z"}]}, now);
  assert.equal(state(active, now), "Observed");
});

test("the oldest required observation sets the clock, including Monday before open", () => {
  const window = {};
  vm.runInNewContext(readFileSync(new URL("../market-sessions.js", import.meta.url), "utf8"), {window});
  globalThis.MarketSessions = window.MarketSessions;
  try {
    const monday = Date.parse("2026-12-14T14:15Z");
    const row = {id:"market-risk", required_symbols:["SPY","XLF"]};
    const by_symbol = {SPY:{as_of:"2026-12-11"}, XLF:{as_of:"2026-12-10"}, "^N225":{as_of:"2026-12-10"}};
    assert.equal(state(readClock(row, {by_symbol}), monday), "Stale");
    by_symbol.XLF.as_of="2026-12-11";
    assert.equal(state(readClock(row, {by_symbol}), monday), "Current");
    delete by_symbol.XLF;
    assert.equal(state(readClock(row, {by_symbol}), monday), "Missing");
    const quotes = ["SPY","QQQ"].map(symbol => ({symbol, price:100, as_of:"2026-12-11T21:00:00Z"}));
    const read = now => readClock({id:"quotes"}, {quotes}, now);
    assert.equal(state(read(monday), monday), "Current");
    const open = Date.parse("2026-12-14T15:30Z");
    quotes[0].as_of = new Date(open).toISOString();
    assert.equal(state(read(open), open), "Stale");
    quotes.pop();
    assert.equal(state(read(open), open), "Missing");
  } finally { delete globalThis.MarketSessions; }
});

test("a verified roster keeps the published version and expires on a missed check", () => {
  const row = { clock:"roster", status:"fresh", stamp:"2026-10-29",
    reviewed_at:"2026-12-15T11:00:00Z", max_age_hours:240 };
  assert.equal(state(row, Date.parse("2026-12-15T14:00Z")), "Observed");
  assert.equal(state(row, Date.parse("2026-12-26T14:00Z")), "Stale");
  assert.equal(state({...row, status:"degraded"}, Date.parse("2026-12-15T14:00Z")), "Degraded");
});
