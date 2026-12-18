import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { loadPortfolio } from "../functions/_lib/portfolio.js";
import {
  classifyPolicyPosition,
  classifyPosition,
  drewSymbolsFromSleeveRows,
  lsUniverseSymbols,
  michaelResidualPositions,
  normSym,
} from "../functions/_lib/owner_residual.js";

const canonicalUniverse = fileURLToPath(new URL("../../_system/trading/sleeves/data/etf_ls_universe.json", import.meta.url));
const stagedUniverse = fileURLToPath(new URL("../data/etf_ls_universe.json", import.meta.url));

function position(overrides) {
  return {
    account_alias: "U805366",
    conid: 1,
    model_code: "",
    symbol: "CSU",
    local_symbol: "CSU",
    description: "Constellation Software",
    sec_type: "STK",
    currency: "USD",
    native_currency: "USD",
    base_currency: "USD",
    quantity_decimal: "12",
    market_value_decimal: "1200",
    market_value_base_decimal: "1200",
    ...overrides,
  };
}

test("the staged LS universe is the sleeve universe, not a second list", () => {
  const canonical = JSON.parse(readFileSync(canonicalUniverse, "utf8"));
  const staged = JSON.parse(readFileSync(stagedUniverse, "utf8"));
  assert.deepEqual(staged.symbols, canonical.symbols);
  assert.equal(lsUniverseSymbols().has("AAPL"), true);
  assert.equal(lsUniverseSymbols().has("NVDA"), true);
  assert.equal(lsUniverseSymbols().has("APLD"), true);
  assert.equal(lsUniverseSymbols().has("CSU"), false);
  assert.equal(lsUniverseSymbols().has("GTX"), false);
  assert.equal(normSym("BRK.B"), "BRK-B");
});

test("policy matches the owner-custody exclusions", () => {
  const ls = lsUniverseSymbols();
  const drew = new Set(["IBKR"]);
  const policy = (row) => classifyPolicyPosition(row, { lsSymbols: ls, drewSymbols: drew });

  assert.deepEqual(
    policy({ symbol: "CSU", local_symbol: "CSU", sec_type: "STK" }),
    { owner: "michael", strategy: "single_stock", reason: "michael_residual_book", bucket: null },
  );
  assert.equal(policy({ symbol: "AAPL", local_symbol: "AAPL", sec_type: "STK" }).owner, "unallocated");
  assert.equal(policy({ symbol: "AAPL", local_symbol: "AAPL", sec_type: "STK" }).strategy, "letf");
  // LS universe wins over a Drew tag on the same shares.
  assert.equal(
    classifyPolicyPosition(
      { symbol: "AAPL", local_symbol: "AAPL", sec_type: "STK" },
      { lsSymbols: new Set(["AAPL"]), drewSymbols: new Set(["AAPL"]) },
    ).owner,
    "unallocated",
  );

  const spx = policy({
    symbol: "SPX", local_symbol: "SPXW  260817P05000000", sec_type: "OPT", underlying: "SPX",
  });
  assert.equal(spx.strategy, "spx_0dte");
  assert.equal(spx.owner, "unallocated");

  // Flex stores the OCC string in symbol and does not store underlyingSymbol.
  const xsp = policy({ symbol: "XSP   270129P00540000", local_symbol: "XSP   270129P00540000", sec_type: "OPT" });
  assert.deepEqual(
    { owner: xsp.owner, strategy: xsp.strategy, bucket: xsp.bucket, reason: xsp.reason },
    { owner: "unallocated", strategy: "ls_algo", bucket: "index_put_hedge", reason: "index_put_hedge" },
  );
  const spxw = policy({ symbol: "SPXW  260817P05000000", local_symbol: "SPXW  260817P05000000", sec_type: "OPT" });
  assert.equal(spxw.strategy, "spx_0dte");
  // Flex often stores the OCC local symbol and no underlying. The root is
  // supplied as `underlying`, which is the field the existing rule reads.
  // Without that, "SPX   ..." is not the symbol SPX and would stay on Michael.
  const spxOcc = policy({ symbol: "SPX   260817P05000000", local_symbol: "SPX   260817P05000000", sec_type: "OPT" });
  assert.equal(spxOcc.strategy, "spx_0dte");

  const overlay = policy({ symbol: "APLD  261009C00038000", local_symbol: "APLD  261009C00038000", sec_type: "OPT" });
  assert.equal(overlay.owner, "drew");
  assert.equal(overlay.strategy, "letf_option_overlay");
  assert.equal(overlay.reason, "ls_algo_option_overlay");

  const shares = policy({ symbol: "APLD", local_symbol: "APLD", sec_type: "STK" });
  assert.equal(shares.strategy, "letf");

  assert.equal(policy({ symbol: "IBKR", local_symbol: "IBKR", sec_type: "STK" }).owner, "drew");
  assert.equal(policy({ symbol: "GTX", local_symbol: "GTX", sec_type: "STK" }).owner, "michael");
  assert.equal(policy({ symbol: "USD", local_symbol: "USD", sec_type: "CASH" }).reason, "michael_residual_book");

  // The allocation policy does not pass openDateTime, so an undated or dated
  // folded 3905.T stays Michael unless the ticker is in drew_symbols.
  const dated = policy({ symbol: "3905.T", local_symbol: "3905.T", sec_type: "STK", openDateTime: "20260913;211246" });
  assert.equal(dated.owner, "michael");
  const tagged = classifyPosition(
    { symbol: "3905.T", secType: "STK", openDateTime: "20260913;211246" },
    { etfLsSymbols: [], drewSymbols: [] },
  );
  assert.equal(tagged.bucket, "drew");
});

test("only the configured Drew hold can override LS routing for TPL", () => {
  const etfLsSymbols = ["TPL", "TPLX"];
  const stock = { symbol: "TPL", secType: "STK", orderRef: "ETF_LS|MANUAL|BUY|TPL" };
  const put = { symbol: "TPL", underlying: "TPL", secType: "OPT" };
  const scoped = { etfLsSymbols, drewSymbols: ["TPL"] };

  assert.equal(classifyPosition(stock, scoped).reason, "operator_hold");
  assert.equal(classifyPosition(put, scoped).reason, "operator_hold");
  assert.equal(classifyPosition(stock, { etfLsSymbols }).bucket, "etf_ls");
  assert.equal(classifyPosition({ symbol: "TPLX", secType: "STK" }, scoped).bucket, "etf_ls");
});

test("drew symbols are sleeve stock holdings, and a shared name stays untagged", () => {
  const symbols = drewSymbolsFromSleeveRows([
    { owner: "drew", ticker: "IBKR", sec_type: "STK", classifier_reason: "drew_new" },
    { owner: "drew", ticker: "3905.T", sec_type: "STK", classifier_reason: "drew_new" },
    { owner: "michael", ticker: "3905.T", sec_type: "STK", classifier_reason: "residual" },
    { owner: "drew", ticker: "APLD", sec_type: "OPT", classifier_reason: "ls_algo_option_overlay" },
  ]);
  assert.deepEqual([...symbols], ["IBKR"]);
});

test("residual rows keep broker market value by allocating the full quantity", () => {
  const rows = michaelResidualPositions([
    position({ conid: 1, symbol: "CSU", local_symbol: "CSU", quantity_decimal: "12", market_value_base_decimal: "1200" }),
    position({ conid: 2, symbol: "AAPL", local_symbol: "AAPL", quantity_decimal: "4", market_value_base_decimal: "800" }),
    position({
      conid: 3, symbol: "SPXW  260817P05000000", local_symbol: "SPXW  260817P05000000",
      sec_type: "OPT", quantity_decimal: "-1", market_value_base_decimal: "-100",
    }),
  ], { drewSymbols: [] });
  assert.deepEqual(rows.map((row) => row.symbol), ["CSU"]);
  assert.equal(rows[0].allocations[0].owner, "michael");
  assert.equal(rows[0].allocations[0].quantity_decimal, "12");
  const brokerQty = Number(rows[0].quantity_decimal);
  const allocated = Number(rows[0].allocations[0].quantity_decimal);
  const base = Number(rows[0].market_value_base_decimal);
  assert.equal(base * allocated / brokerQty, 1200);
});

// etf-0dte: spx-0dte's SPY / QQQ / TSLA / NVDA / AMZN 0DTE executors. The port must
// route exactly as classify_positions.py / allocation_policy.py do. The live
// universe lists every root, which is why these rules run before the LS rules.
test("etf-0dte options and shares belong to no owner, ahead of the LS rules", () => {
  const ls = lsUniverseSymbols();
  assert.equal(["SPY", "QQQ", "TSLA", "NVDA", "AMZN"].every((root) => ls.has(root)), true);
  const policy = (row) => classifyPolicyPosition(row, { lsSymbols: ls, drewSymbols: new Set(["SPY", "QQQ"]) });

  for (const row of [
    { symbol: "SPY", local_symbol: "SPY   261027P00570000", sec_type: "OPT" },
    { symbol: "SPY   261027P00570000", local_symbol: "SPY   261027P00570000", sec_type: "OPT" },
    { symbol: "QQQ   271217C00500000", local_symbol: "QQQ   271217C00500000", sec_type: "OPT" },
  ]) {
    assert.deepEqual(policy(row), {
      owner: "unallocated", strategy: "etf_0dte", reason: "etf_0dte_option_exclusion", bucket: "etf_0dte",
    });
  }
  // The edge has no delivery forecast: every SPY / QQQ share is unattributed.
  assert.deepEqual(policy({ symbol: "SPY", local_symbol: "SPY", sec_type: "STK", quantity_decimal: "-100" }), {
    owner: "unallocated", strategy: "etf_0dte", reason: "etf_0dte_unattributed_shares",
    bucket: "etf_0dte_delivery_unattributed",
  });
  assert.equal(policy({ symbol: "QQQ", local_symbol: "QQQ", sec_type: "STK" }).strategy, "etf_0dte");
  // Lookalikes and index options are untouched.
  assert.equal(policy({ symbol: "SPYG", local_symbol: "SPYG", sec_type: "STK" }).owner, "michael");
  assert.equal(policy({ symbol: "SPXW  260817P05000000", local_symbol: "SPXW  260817P05000000", sec_type: "OPT" }).strategy, "spx_0dte");
  assert.equal(policy({ symbol: "XSP   270129P00540000", local_symbol: "XSP   270129P00540000", sec_type: "OPT" }).strategy, "ls_algo");
});

test("TSLA is an etf-0dte root and its wrappers are not", () => {
  const ls = lsUniverseSymbols();
  const policy = (row) => classifyPolicyPosition(row, { lsSymbols: ls, drewSymbols: new Set(["TSLA"]) });

  assert.deepEqual(policy({ symbol: "TSLA  261113P00300000", local_symbol: "TSLA  261113P00300000", sec_type: "OPT" }), {
    owner: "unallocated", strategy: "etf_0dte", reason: "etf_0dte_option_exclusion", bucket: "etf_0dte",
  });
  // ls-algo's +11 at the 2026-11-05 Flex: no owner here, like any unattributed share.
  assert.deepEqual(policy({ symbol: "TSLA", local_symbol: "TSLA", sec_type: "STK", quantity_decimal: "11" }), {
    owner: "unallocated", strategy: "etf_0dte", reason: "etf_0dte_unattributed_shares",
    bucket: "etf_0dte_delivery_unattributed",
  });
  for (const wrapper of ["TSLL", "TSLQ", "TSLT", "TSYY"]) {
    assert.equal(policy({ symbol: wrapper, local_symbol: wrapper, sec_type: "STK", quantity_decimal: "-100" }).strategy, "letf");
  }
  const stamped = classifyPosition({ symbol: "TSLA", secType: "STK", qty: 100, orderRef: "TSLA0DTE|UNWIND|x" }, { etfLsSymbols: ["TSLA"] });
  assert.deepEqual(stamped, { ticker: "TSLA", bucket: "etf_0dte_delivery", reason: "order_ref", owner: null });
});

test("NVDA and AMZN are etf-0dte roots and their wrappers are not", () => {
  const ls = lsUniverseSymbols();
  const policy = (row) => classifyPolicyPosition(row, { lsSymbols: ls, drewSymbols: new Set(["NVDA", "AMZN"]) });

  for (const root of ["NVDA", "AMZN"]) {
    const occ = `${root.padEnd(6)}261113C00200000`;
    // Until 2026-11-10 a ref-less option here was Drew's letf_option_overlay.
    assert.deepEqual(policy({ symbol: occ, local_symbol: occ, sec_type: "OPT" }), {
      owner: "unallocated", strategy: "etf_0dte", reason: "etf_0dte_option_exclusion", bucket: "etf_0dte",
    });
    // ls-algo's shares (2026-08-28 Flex): no owner here, like any unattributed share.
    assert.deepEqual(policy({ symbol: root, local_symbol: root, sec_type: "STK", quantity_decimal: "8" }), {
      owner: "unallocated", strategy: "etf_0dte", reason: "etf_0dte_unattributed_shares",
      bucket: "etf_0dte_delivery_unattributed",
    });
    const stamped = classifyPosition({ symbol: root, secType: "STK", qty: 100, orderRef: `${root}0DTE|UNWIND|x` }, { etfLsSymbols: [root] });
    assert.deepEqual(stamped, { ticker: root, bucket: "etf_0dte_delivery", reason: "order_ref", owner: null });
    const overlay = classifyPosition({ symbol: occ, secType: "OPT", underlyingSymbol: root, orderRef: `ETF_LS|MANUAL|SELLCALL|${root}` }, { etfLsSymbols: [root] });
    assert.equal(overlay.bucket, "drew");
  }
  for (const wrapper of ["NVDL", "NVDU", "NVDQ", "NVDX", "NVDG", "NVD", "AMZU", "AMZZ", "AMZY", "AMZO"]) {
    assert.equal(policy({ symbol: wrapper, local_symbol: wrapper, sec_type: "STK", quantity_decimal: "-100" }).strategy, "letf", wrapper);
  }
  // An overlay on a universe underlying that is not a root keeps Drew.
  const msft = policy({ symbol: "MSFT  261113C00400000", local_symbol: "MSFT  261113C00400000", sec_type: "OPT" });
  assert.deepEqual([msft.owner, msft.strategy], ["drew", "letf_option_overlay"]);
});

test("the port matches the Python share rule branch for branch", () => {
  const cls = (pos, opts = {}) => classifyPosition(pos, { etfLsSymbols: ["SPY", "QQQ"], ...opts });
  const shares = (qty, extra = {}) => ({ symbol: "SPY", secType: "STK", qty, ...extra });

  assert.deepEqual(cls(shares(-100), { etf0dteDelivery: { SPY: -100 } }), {
    ticker: "SPY", bucket: "etf_0dte_delivery", reason: "expected_delivery", owner: null,
  });
  assert.equal(cls(shares(40), { etf0dteDelivery: { SPY: 100 } }).bucket, "etf_0dte_delivery");
  assert.equal(cls(shares(100)).reason, "no_forecast");
  assert.equal(cls(shares(100), { etf0dteDelivery: { QQQ: 100 } }).reason, "no_forecast");
  assert.equal(cls(shares(100), { etf0dteDelivery: { SPY: 0 } }).reason, "beyond_forecast");
  assert.equal(cls(shares(100), { etf0dteDelivery: { SPY: -100 } }).reason, "beyond_forecast");
  assert.equal(cls(shares(150), { etf0dteDelivery: { SPY: 100 } }).reason, "beyond_forecast");
  assert.equal(cls({ symbol: "SPY", secType: "STK" }).reason, "quantity_unknown");
  assert.equal(cls(shares(0)).reason, "flat");
  // A known holding keeps its current bucket; shares beyond it do not.
  assert.equal(cls(shares(500), { etf0dteKnownHoldings: { SPY: 500 } }).bucket, "etf_ls");
  assert.equal(cls(shares(600), { etf0dteKnownHoldings: { SPY: 500 }, etf0dteDelivery: { SPY: 100 } }).bucket, "etf_0dte_delivery");
  // Stamps: etf-0dte's beats everything; another system's keeps its rule.
  assert.equal(cls(shares(100, { orderRef: "SPY0DTE|UNWIND|x" })).reason, "order_ref");
  assert.equal(cls({ symbol: "XSP   270129P00540000", secType: "OPT", orderRef: "QQQ0DTE|x" }).bucket, "etf_0dte");
  assert.equal(cls({ symbol: "SPY", secType: "OPT", orderRef: "ETF_LS|HEDGE|SPY" }).reason, "executed_ls_order_reference");
  assert.equal(cls(shares(100, { orderRef: "ETF_LS|ESTABLISH|SPY" })).bucket, "etf_ls");
});

test("etf-0dte rows never reach Michael's residual book", () => {
  const rows = michaelResidualPositions([
    position({ conid: 1, symbol: "CSU", local_symbol: "CSU", quantity_decimal: "12", market_value_base_decimal: "1200" }),
    position({ conid: 2, symbol: "SPY", local_symbol: "SPY", quantity_decimal: "100", market_value_base_decimal: "58000" }),
    position({
      conid: 3, symbol: "QQQ   261027C00500000", local_symbol: "QQQ   261027C00500000",
      sec_type: "OPT", quantity_decimal: "-2", market_value_base_decimal: "-300",
    }),
  ], { lsSymbols: new Set(), drewSymbols: [] });
  assert.deepEqual(rows.map((row) => row.symbol), ["CSU"]);
});

// reverse-split: RSLIVE| small-cap stock shorts. The edge sees RS's claims only as
// the hub published them, in completeness.symbol_claims["reverse-split"].
const RS_CLAIMS = {
  schema: "ib_account_symbol_claims.v1", system: "reverse-split", status: "ok", source: "file",
  claims: [{ symbol: "ABCD", conid: 11, sec_type: "STK" }, { symbol: "WXYZ", conid: 12, sec_type: "STK" }],
};
const RS_BROKEN = {
  schema: "ib_account_symbol_claims.v1", system: "reverse-split", status: "error", source: "none",
  claims: [], error: "reverse-split.json: JSONDecodeError",
};

test("reverse-split stamps and claims belong to no owner, ahead of every other rule", () => {
  const ls = lsUniverseSymbols();
  const policy = (row, rsClaims = RS_CLAIMS) => classifyPolicyPosition(row, { lsSymbols: ls, drewSymbols: new Set(["ABCD"]), rsClaims });

  for (const [row, reason] of [
    [{ conid: 11, symbol: "ABCD", local_symbol: "ABCD", sec_type: "STK", quantity_decimal: "-500" }, "reverse_split_symbol_claim"],
    [{ conid: 99, symbol: "WXYZ", local_symbol: "WXYZ", sec_type: "STK", quantity_decimal: "-10" }, "reverse_split_symbol_claim"],
    [{ conid: 5, symbol: "AAPL", local_symbol: "AAPL", sec_type: "STK", order_ref: "RSLIVE|ENTRY|AAPL|1" }, "reverse_split_order_reference"],
  ]) {
    assert.deepEqual(policy(row), { owner: "unallocated", strategy: "reverse_split", reason, bucket: "reverse_split" });
  }
  // Without the claims the same short was Drew's (a Drew symbol).
  assert.equal(policy({ conid: 11, symbol: "ABCD", local_symbol: "ABCD", sec_type: "STK" }, null).owner, "drew");
  // An option on a claimed name, and unclaimed names, keep their rules.
  assert.equal(policy({ conid: 900, symbol: "ABCD  261218P00005000", local_symbol: "ABCD  261218P00005000", sec_type: "OPT" }).owner, "michael");
  assert.equal(policy({ conid: 7, symbol: "CSU", local_symbol: "CSU", sec_type: "STK" }).owner, "michael");
  assert.equal(policy({ conid: 8, symbol: "AAPL", local_symbol: "AAPL", sec_type: "STK" }).strategy, "letf");
  // The stamp beats etf-0dte's roots; RSPAPER| is a different system entirely.
  const spy = classifyPosition({ symbol: "SPY", secType: "STK", qty: -10, orderRef: "RSLIVE|ENTRY|SPY|1" }, { etfLsSymbols: ["SPY"] });
  assert.deepEqual(spy, { ticker: "SPY", bucket: "reverse_split", reason: "order_ref", owner: null });
  assert.equal(classifyPosition({ symbol: "CSU", secType: "STK", orderRef: "RSPAPER|ENTRY|CSU" }).bucket, "michael");
  // Conid first, then symbol; a last good copy says so in its reason.
  assert.equal(classifyPosition({ symbol: "RENAMED", conid: 11, secType: "STK" }, { rsClaims: RS_CLAIMS }).reason, "symbol_claim_conid");
  assert.equal(classifyPosition({ symbol: "ABCD", conid: 777, secType: "STK" }, { rsClaims: RS_CLAIMS }).reason, "symbol_claim_symbol");
  assert.equal(
    classifyPosition({ symbol: "ABCD", conid: 11, secType: "STK" }, { rsClaims: { ...RS_CLAIMS, status: "error", source: "last_good" } }).reason,
    "symbol_claim_last_good_conid",
  );
});

test("unreadable reverse-split claims quarantine every unproven short", () => {
  const policy = (row) => classifyPolicyPosition(row, { lsSymbols: new Set(), drewSymbols: new Set(["IBKR"]), rsClaims: RS_BROKEN });
  assert.deepEqual(policy({ conid: 31, symbol: "NEWX", local_symbol: "NEWX", sec_type: "STK", quantity_decimal: "-100" }), {
    owner: "unallocated", strategy: "ownership_review", reason: "reverse_split_claims_unreadable", bucket: "reverse_split_unverified",
  });
  assert.equal(policy({ conid: 7, symbol: "CSU", local_symbol: "CSU", sec_type: "STK", quantity_decimal: "12" }).owner, "michael");
  assert.equal(policy({ conid: 6, symbol: "IBKR", local_symbol: "IBKR", sec_type: "STK", quantity_decimal: "-9" }).owner, "drew");
});

test("reverse-split rows never reach Michael's residual book", async () => {
  const rows = michaelResidualPositions([
    position({ conid: 1, symbol: "CSU", local_symbol: "CSU", quantity_decimal: "12" }),
    position({ conid: 11, symbol: "ABCD", local_symbol: "ABCD", quantity_decimal: "-500" }),
  ], { lsSymbols: new Set(), drewSymbols: [], rsClaims: RS_CLAIMS });
  assert.deepEqual(rows.map((row) => row.symbol), ["CSU"]);

  const brokerRows = [
    ...brokerBook(),
    position({ conid: 11, symbol: "ABCD", local_symbol: "ABCD", quantity_decimal: "-500", market_value_base_decimal: "-1500" }),
    position({ conid: 31, symbol: "NEWX", local_symbol: "NEWX", quantity_decimal: "-200", market_value_base_decimal: "-400" }),
  ];
  const claimed = await loadPortfolio(portfolioDb({
    brokerRows, completeness: { feed: "flex_eod", session_date: "2026-10-07", symbol_claims: { "reverse-split": RS_CLAIMS } },
  }).env, "michael");
  assert.deepEqual(claimed.positions.map((row) => row.symbol), ["CSU", "IBKR", "GTX", "3905.T", "NEWX"]);
  const broken = await loadPortfolio(portfolioDb({
    brokerRows, completeness: { feed: "flex_eod", session_date: "2026-10-07", symbol_claims: { "reverse-split": RS_BROKEN } },
  }).env, "michael");
  assert.deepEqual(broken.positions.map((row) => row.symbol), ["CSU", "IBKR", "GTX", "3905.T"]);
  // A snapshot from a host without claims is read exactly as before.
  const plain = await loadPortfolio(portfolioDb({ brokerRows }).env, "michael");
  assert.ok(plain.positions.some((row) => row.symbol === "ABCD"));
});

function portfolioDb({
  ownerJoinRows = [],
  brokerRows = [],
  sleeveRows = [],
  allocationCount = 0,
  sleeveThrows = false,
  completeness = { feed: "flex_eod", session_date: "2026-10-07" },
}) {
  const queries = [];
  const run = {
    source_run_id: "run-flex",
    account_alias: "U805366",
    as_of: "2026-10-07T22:15:14Z",
    completeness_json: JSON.stringify(completeness),
  };
  const db = {
    prepare(sql) {
      queries.push(sql);
      return {
        bind() { return this; },
        async first() { return run; },
        async all() {
          if (sql.includes("sleeve_positions")) {
            if (sleeveThrows) throw new Error("no sleeve table");
            return { results: sleeveRows };
          }
          if (sql.startsWith("SELECT * FROM portfolio_positions")) return { results: brokerRows };
          throw new Error(`unexpected all(): ${sql}`);
        },
      };
    },
    async batch() {
      return [
        { results: [{ tag: "NetLiquidation", value_decimal: "12469181.49" }] },
        { results: ownerJoinRows },
        { results: [] },
        { results: [] },
        { results: [{ count: 0 }] },
        { results: [{ count: brokerRows.length }] },
        { results: allocationCount > 0 ? [{ allocation_count: allocationCount, projection_id: "p1", as_of: run.as_of }] : [] },
      ];
    },
  };
  return { env: { DB: db }, queries };
}

function brokerBook() {
  return [
    position({ conid: 1, symbol: "CSU", local_symbol: "CSU", quantity_decimal: "300", market_value_base_decimal: "665000" }),
    position({ conid: 2, symbol: "AAPL", local_symbol: "AAPL", quantity_decimal: "4", market_value_base_decimal: "800" }),
    position({
      conid: 3, symbol: "SPXW  260817P05000000", local_symbol: "SPXW  260817P05000000",
      sec_type: "OPT", quantity_decimal: "-8", market_value_base_decimal: "-2400",
    }),
    position({
      conid: 4, symbol: "XSP   270129P00540000", local_symbol: "XSP   270129P00540000",
      sec_type: "OPT", quantity_decimal: "12", market_value_base_decimal: "3090",
    }),
    position({
      conid: 5, symbol: "APLD  261009C00038000", local_symbol: "APLD  261009C00038000",
      sec_type: "OPT", quantity_decimal: "-21", market_value_base_decimal: "-1500",
    }),
    position({ conid: 6, symbol: "IBKR", local_symbol: "IBKR", quantity_decimal: "9", market_value_base_decimal: "900" }),
    position({ conid: 7, symbol: "GTX", local_symbol: "GTX", quantity_decimal: "164492", market_value_base_decimal: "4826195.28" }),
    position({ conid: 8, symbol: "3905.T", local_symbol: "3905.T", quantity_decimal: "13200", market_value_base_decimal: "129000" }),
  ];
}

test("a missing projection fills Michael from the broker residual", async () => {
  const brokerRows = brokerBook();
  const { env, queries } = portfolioDb({
    brokerRows,
    sleeveRows: [
      { owner: "drew", ticker: "IBKR", sec_type: "STK", classifier_reason: "drew_new" },
      { owner: "drew", ticker: "3905.T", sec_type: "STK", classifier_reason: "drew_new" },
      { owner: "michael", ticker: "3905.T", sec_type: "STK", classifier_reason: "residual" },
      { owner: "drew", ticker: "APLD", sec_type: "OPT", classifier_reason: "ls_algo_option_overlay" },
    ],
  });
  const book = await loadPortfolio(env, "michael");
  assert.equal(book.allocation_status, "residual_fallback");
  assert.equal(book.broker_position_count, brokerRows.length);
  assert.deepEqual(book.positions.map((row) => row.symbol), ["CSU", "GTX", "3905.T"]);
  const gtx = book.positions.find((row) => row.symbol === "GTX");
  assert.equal(gtx.market_value_base_decimal, "4826195.28");
  assert.equal(gtx.allocations[0].quantity_decimal, "164492");
  assert.equal(gtx.allocations[0].confidence, "michael_residual_fallback");
  assert.equal(book.account_values[0].value_decimal, "12469181.49");
  assert.equal(queries.some((sql) => sql.startsWith("SELECT * FROM portfolio_positions")), true);
});

test("a published projection is not replaced by the residual", async () => {
  const joined = [{
    ...position({ conid: 1, symbol: "CSU", quantity_decimal: "300", market_value_base_decimal: "665000" }),
    allocation_id: "alloc-csu",
    owner: "michael",
    strategy: "single_stock",
    bucket: null,
    allocated_quantity_decimal: "300",
    confidence: "authoritative",
  }];
  const { env, queries } = portfolioDb({
    ownerJoinRows: joined,
    brokerRows: brokerBook(),
    allocationCount: 1,
  });
  const book = await loadPortfolio(env, "michael");
  assert.equal(book.allocation_status, "complete");
  assert.deepEqual(book.positions.map((row) => row.symbol), ["CSU"]);
  assert.equal(book.positions[0].allocations[0].confidence, "authoritative");
  assert.equal(book.positions[0].allocations[0].quantity_decimal, "300");
  assert.equal(queries.some((sql) => sql.startsWith("SELECT * FROM portfolio_positions")), true);
});

test("the whole-account scope stays the full broker book when the projection is absent", async () => {
  const brokerRows = brokerBook();
  const { env } = portfolioDb({ ownerJoinRows: brokerRows, brokerRows });
  const book = await loadPortfolio(env, "all");
  assert.equal(book.allocation_status, "upstream_absent");
  assert.equal(book.positions.length, brokerRows.length);
  assert.ok(book.positions.some((row) => row.symbol === "AAPL"));
});

test("drew stays empty when the projection is absent", async () => {
  const { env, queries } = portfolioDb({ brokerRows: brokerBook() });
  const book = await loadPortfolio(env, "drew");
  assert.equal(book.allocation_status, "upstream_absent");
  assert.equal(book.positions.length, 0);
  assert.equal(queries.some((sql) => sql.startsWith("SELECT * FROM portfolio_positions")), true);
});

function nvdaCall(conid, yymmdd, strike, extra = {}) {
  const occ = `NVDA  ${yymmdd}C${String(strike).padStart(8, "0")}`;
  return position({
    conid, symbol: occ, local_symbol: occ, sec_type: "OPT", quantity_decimal: "-1",
    expiry: `20${yymmdd}`, description: `NVDA ${yymmdd} call`, ...extra,
  });
}

test("NVDA shares and five short calls stay on Drew when the projection says otherwise", async () => {
  const stock = position({ conid: 4815747, symbol: "NVDA", local_symbol: "NVDA", quantity_decimal: "500", market_value_base_decimal: "90000" });
  const calls = ["270115", "270219", "270320", "270416", "270521"].map((yymmdd, index) => nvdaCall(5000 + index, yymmdd, 160000));
  const sameDay = nvdaCall(5100, "261007", 160000);
  const stamped = nvdaCall(5101, "270618", 170000, { order_ref: "NVDA0DTE|ENTRY|test" });
  const wrapper = position({ conid: 99, symbol: "NVDX", local_symbol: "NVDX", quantity_decimal: "-10", market_value_base_decimal: "-400" });
  const csu = position({ conid: 1, symbol: "CSU", local_symbol: "CSU", quantity_decimal: "12", market_value_base_decimal: "1200" });
  const brokerRows = [stock, ...calls, sameDay, stamped, wrapper, csu];
  const asMichael = (row) => ({
    ...row, allocation_id: `alloc-${row.conid}`, owner: "michael", strategy: "single_stock",
    bucket: null, allocated_quantity_decimal: row.quantity_decimal, confidence: "authoritative",
  });
  const ids = (rows) => rows.map((row) => row.conid).sort((left, right) => left - right);

  const drew = await loadPortfolio(portfolioDb({ ownerJoinRows: [], brokerRows, allocationCount: 1 }).env, "drew");
  assert.deepEqual(ids(drew.positions), [5000, 5001, 5002, 5003, 5004, 4815747]);
  assert.ok(drew.positions.every((row) => row.allocations[0].owner === "drew" && row.allocations[0].confidence === "operator_hold_pin" && row.allocations[0].strategy === "single_stock"));
  assert.equal(drew.positions.find((row) => row.conid === 4815747).allocations[0].quantity_decimal, "500");

  const michael = await loadPortfolio(portfolioDb({
    ownerJoinRows: [csu, stock, ...calls, sameDay, stamped].map(asMichael),
    brokerRows, allocationCount: 1,
  }).env, "michael");
  assert.deepEqual(ids(michael.positions), [1, 5100, 5101]);
  assert.ok(michael.positions.every((row) => row.allocations[0].confidence === "authoritative"));

  const all = await loadPortfolio(portfolioDb({
    ownerJoinRows: [
      asMichael(csu), asMichael(stock), ...calls.map(asMichael), asMichael(sameDay), asMichael(stamped),
      { ...wrapper, allocation_id: "alloc-nvdx", owner: "unallocated", strategy: "letf", bucket: null, allocated_quantity_decimal: "-10", confidence: "authoritative" },
    ],
    brokerRows, allocationCount: 1,
  }).env, "all");
  const pinned = all.positions.filter((row) => row.allocations.some((lot) => lot.confidence === "operator_hold_pin"));
  assert.deepEqual(ids(pinned), [5000, 5001, 5002, 5003, 5004, 4815747]);
  assert.ok(pinned.every((row) => row.allocations.length === 1 && row.allocations[0].owner === "drew"));
  const nvdx = all.positions.find((row) => row.symbol === "NVDX");
  assert.equal(nvdx.allocations[0].owner, "unallocated");
  assert.equal(nvdx.allocations[0].strategy, "letf");
});

test("a missing sleeve table still drops LS Algo and SPX 0DTE", async () => {
  const { env } = portfolioDb({ brokerRows: brokerBook(), sleeveThrows: true });
  const book = await loadPortfolio(env, "michael");
  assert.equal(book.allocation_status, "residual_fallback");
  const symbols = book.positions.map((row) => row.symbol);
  assert.ok(symbols.includes("CSU"));
  assert.ok(symbols.includes("GTX"));
  assert.ok(symbols.includes("IBKR"));
  assert.equal(symbols.includes("AAPL"), false);
  assert.equal(symbols.some((symbol) => symbol.startsWith("SPXW")), false);
  assert.equal(symbols.some((symbol) => symbol.startsWith("XSP")), false);
  assert.equal(symbols.some((symbol) => symbol.startsWith("APLD")), false);
});
