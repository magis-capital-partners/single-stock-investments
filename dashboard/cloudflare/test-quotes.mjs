// Quotes pilot: D1-backed latest quotes, honest staleness, token-gated ingest.
import assert from "node:assert/strict";
import test from "node:test";

import { parseQuoteRow, parseSymbols } from "../functions/_lib/quotes.js";
import { onRequestGet } from "../functions/api/v1/quotes.js";
import { onRequestPost } from "../functions/api/v1/quotes/ingest.js";
import { parseStooqCsv } from "./quotes-ingest-worker.js";

const TOKEN = "q".repeat(32);

function fakeDb(rows) {
  const stored = new Map(rows.map((r) => [r.symbol, r]));
  const statement = (sql) => ({
    values: [],
    bind(...values) { this.values = values; return this; },
    async all() {
      return { results: this.values.filter((s) => stored.has(s)).map((s) => stored.get(s)) };
    },
    async run() { return { meta: { changes: 1 } }; },
    _sql: sql,
  });
  return {
    stored,
    prepare: (sql) => statement(sql),
    async batch(statements) {
      for (const stmt of statements) {
        const [symbol, price, previous_close, as_of, source, updated_at] = stmt.values;
        stored.set(symbol, { symbol, price, previous_close, as_of, source, updated_at });
      }
      return statements.map(() => ({ meta: { changes: 1 } }));
    },
  };
}

test("parseSymbols dedupes, uppercases, and rejects junk", () => {
  assert.deepEqual(parseSymbols("spy, QQQ,spy,bad symbol!,AAPL"), ["SPY", "QQQ", "AAPL"]);
  assert.equal(parseSymbols("x".repeat(60)).length <= 50, true);
});

test("parseQuoteRow computes change and staleness", () => {
  const now = Date.parse("2026-10-16T16:00:00Z");
  const fresh = parseQuoteRow({ symbol: "SPY", price: 505, previous_close: 500, as_of: "2026-10-16T15:59:00Z", source: "stooq" }, now);
  assert.equal(fresh.change_pct, 1);
  assert.equal(fresh.stale, false);
  const old = parseQuoteRow({ symbol: "SPY", price: 505, previous_close: 500, as_of: "2026-10-16T15:00:00Z", source: "stooq" }, now);
  assert.equal(old.stale, true);
  assert.equal(parseQuoteRow({ symbol: "SPY", price: 1, previous_close: 0, as_of: "bad", source: "x" }, now).stale, true);
});

test("GET serves stored quotes and reports missing symbols as stale", async () => {
  const db = fakeDb([{ symbol: "SPY", price: 505, previous_close: 500, as_of: new Date().toISOString(), source: "stooq" }]);
  const response = await onRequestGet({ request: new Request("https://dash.example/api/v1/quotes?symbols=SPY,QQQ"), env: { DB: db } });
  assert.equal(response.status, 200);
  const body = await response.json();
  assert.equal(body.quotes.length, 2);
  assert.equal(body.quotes[0].symbol, "SPY");
  assert.equal(body.quotes[1].price, null);
  assert.equal(body.quotes[1].stale, true);
});

test("ingest requires the token and upserts rows", async () => {
  const db = fakeDb([]);
  const payload = JSON.stringify({ quotes: [{ symbol: "spy", price: 505, previous_close: 500, as_of: "2026-10-16T15:59:00Z", source: "stooq" }] });
  const denied = await onRequestPost({ request: new Request("https://dash.example/api/v1/quotes/ingest", { method: "POST", body: payload }), env: { DB: db, QUOTES_INGEST_TOKEN: TOKEN } });
  assert.equal(denied.status, 401);
  const accepted = await onRequestPost({
    request: new Request("https://dash.example/api/v1/quotes/ingest", { method: "POST", body: payload, headers: { authorization: `Bearer ${TOKEN}` } }),
    env: { DB: db, QUOTES_INGEST_TOKEN: TOKEN },
  });
  assert.equal(accepted.status, 202);
  assert.equal(db.stored.get("SPY").price, 505);
});

test("worker parses Stooq CSV into quote rows", () => {
  const rows = parseStooqCsv("Symbol,Date,Time,Open,High,Low,Close,Volume\nSPY.US,2026-10-16,15:59:00,1,1,1,505,100\nBAD.US,2026-10-16,15:59:00,1,1,1,N/D,0\n");
  assert.equal(rows.length, 1);
  assert.equal(rows[0].symbol, "SPY");
  assert.equal(rows[0].price, 505);
  assert.equal(rows[0].source, "stooq");
});

import { chartQuote, nasdaqQuote, refreshPublicQuotes } from "./public-quotes.js";
import { quoteStatement } from "../functions/_lib/quotes.js";
import { DatabaseSync } from "node:sqlite";

const now = Date.parse("2026-12-14T21:10Z");
const chart = symbol => ({chart:{result:[{meta:{symbol, currency:"USD", regularMarketPrice:500,
  regularMarketTime:now/1000-600, chartPreviousClose:499}}]}});
test("observation clocks come from the matching provider record", () => {
  assert.equal(chartQuote("SPY",chart("SPY"),now).as_of, "2026-12-14T21:00:00.000Z");
  assert.throws(()=>chartQuote("SPY",chart("QQQ"),now));
  assert.throws(()=>chartQuote("SPY",chart("SPY"),now-1000000));
  assert.deepEqual(parseStooqCsv("Symbol,Date,Time,Close\nSPY.US,N/D,,532"), []);
});
test("a failed symbol cannot erase or hide its peer",async()=>{
  const db=fakeDb([]);
  await assert.rejects(refreshPublicQuotes({DB:db},now,async url=>url.includes("QQQ")
    ? new Response("",{status:503}) : Response.json(chart("SPY"))),/QQQ/);
  assert.equal(db.stored.get("SPY").price,500);
  assert.ok(!db.stored.has("QQQ"));
});
test("out-of-order writes preserve the newest observation",t=>{
  const db=new DatabaseSync(":memory:");
  t.after(()=>db.close());
  db.exec("CREATE TABLE quotes(symbol TEXT PRIMARY KEY, price REAL, previous_close REAL, as_of TEXT, source TEXT, updated_at TEXT)");
  const adapter={prepare:sql=>({bind:(...args)=>db.prepare(sql).run(...args)})};
  const quote=chartQuote("SPY",chart("SPY"),now);
  assert.equal(quoteStatement(adapter,quote,"t1").changes,1);
  assert.equal(quoteStatement(adapter,{...quote,as_of:"2026-12-13T20:00Z"},"t2").changes,0);
  assert.equal(quoteStatement(adapter,quote,"t3").changes,0);
});

const nasdaq=(time="Dec 14, 2026 4:00 PM ET")=>({data:{
  symbol:"SPY",assetClass:"ETF",primaryData:{lastSalePrice:"$501.02",lastTradeTimestamp:time},
}});

test("Nasdaq fallback records exchange time across EST and EDT, never fetch time",()=>{
  assert.equal(nasdaqQuote("SPY",nasdaq(),now).as_of,"2026-12-14T21:00:00.000Z");
  const summer=Date.parse("2026-06-15T20:05Z");
  assert.equal(nasdaqQuote("SPY",nasdaq("Jun 15, 2026 4:00 PM ET"),summer).as_of,"2026-06-15T20:00:00.000Z");
  for(const bad of ["Dec 14, 2026 4:00 PM", "Dec 14, 2026 4:59 PM ET", "Dec 00, 2026 4:00 PM ET", "12/14/26"]) {
    assert.throws(()=>nasdaqQuote("SPY",nasdaq(bad),now));
  }
  assert.throws(()=>nasdaqQuote("QQQ",nasdaq(),now));
  const other=nasdaq(); other.data.primaryData.currency="CAD";
  assert.throws(()=>nasdaqQuote("SPY",other,now));
  const invalid=nasdaq(); invalid.data.primaryData.lastSalePrice="$-4";
  assert.throws(()=>nasdaqQuote("SPY",invalid,now));
});
test("only failed or lagging symbols consult the second source",async()=>{
  for (const failed of [true,false]) {
    const db=fakeDb([]),fallback=[];
    await refreshPublicQuotes({DB:db},now, async url=>{
      if(url.includes("nasdaq.com")){fallback.push(url);return Response.json(nasdaq());}
      if(url.includes("QQQ"))return Response.json(chart("QQQ"));
      if(failed)return new Response("Unavailable",{status:503});
      const old=chart("SPY");old.chart.result[0].meta.regularMarketTime-=86400;
      return Response.json(old);
    });
    assert.equal(fallback.length,1);
    assert.match(fallback[0],/SPY/);
    assert.equal(db.stored.get("SPY").price,501.02);
    assert.equal(db.stored.get("SPY").previous_close,null);
    assert.equal(db.stored.get("QQQ").price,500);
  }
});

test("Worker uses supported manual redirects and writes nothing on 3xx",async()=>{
  const db=fakeDb([]),modes=[];
  await assert.rejects(refreshPublicQuotes({DB:db},now,async (url,init)=>{
    modes.push(init.redirect);
    return Response.redirect("https://example.invalid/",302);
  }),/SPY, QQQ/);
  assert.deepEqual(modes,["manual","manual","manual","manual"]);
  assert.equal(db.stored.size,0);
});
