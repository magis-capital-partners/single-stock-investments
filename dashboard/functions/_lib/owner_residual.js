/**
 * Michael's book when no allocation projection is published.
 *
 * This is the owner-custody rule in
 * `_system/trading/portfolio_hub/allocation_policy.py` and
 * `_system/trading/sleeves/classify_positions.py`: Michael is every broker
 * position except LS Algo, SPX 0DTE, etf-0dte (SPY / QQQ / TSLA / NVDA / AMZN
 * 0DTE options and their delivered shares), and Drew. It is a read-model fallback only. A
 * published projection is never rewritten here.
 *
 * Flex stores an option's OCC local symbol in `symbol` and does not keep
 * `underlyingSymbol`. The classifier already reads `underlying`; for OPT/FOP
 * the OCC root is supplied as that field so the same overlay and index rules
 * fire.
 *
 * The edge has no spx-0dte delivery forecast, so every SPY / QQQ / TSLA / NVDA /
 * AMZN share here is `etf_0dte_delivery_unattributed` -- owned by nobody, like the attributed kind.
 *
 * reverse-split (RS: small-cap stock shorts, orderRef `RSLIVE|`) is excluded by
 * its stamp and by its symbol claims. The edge cannot read the claims file on
 * NY4; it gets the effective set the hub attributed against, in the snapshot's
 * `completeness.symbol_claims["reverse-split"]` ({status, source, claims:
 * [{symbol, conid, sec_type}]}). Absent means RS was not configured where the
 * snapshot was built. `status: "error"` quarantines every unproven short.
 */
import universeFile from "../../data/etf_ls_universe.json" with { type: "json" };

const CASH_SEC_TYPES = new Set(["CASH", "BILL"]);
const CASH_SYMBOLS = new Set(["USD", "EUR", "GBP", "CAD", "JPY", "BIL", "SGOV", "SHV", "TBIL", "TFLO", "VMFXX"]);
const SPX_NAMES = new Set(["SPX", "SPXW"]);
const ETF_LS_REFS = ["ETF_LS", "B5P"];
const DREW_REF = "DREW_SLEEVE";
const DREW_LOTS_OPENED_ON_OR_AFTER = { "3905.T": "20260913" };
const MICHAEL_REF = "MICHAEL_SLEEVE";
const DREW_HOLDING_REASONS = new Set(["drew_new", "drew_sleeve_holding", "sleeve_tag", "operator_hold"]);
// TPL is the configured operator hold. NVDA is Drew's covered-call package on
// the portfolio page: the shares and every NVDA option that is not a same-day
// or NVDA0DTE contract. Ref-less NVDA options still classify as etf-0dte so the
// hub's 0DTE rule is unchanged; applyOperatorHoldPins is what the Drew scope reads.
const OPERATOR_HOLDS = new Set(["TPL", "NVDA"]);
const OCC_ROOT = /^([A-Z0-9.]{1,6})\s+\d{6}[CP]\d/;
// etf-0dte: spx-0dte's SPY / QQQ / TSLA / NVDA / AMZN 0DTE executors (clients 50-54, watchdogs 130-134).
const ETF_0DTE_ROOTS = new Set(["SPY", "QQQ", "TSLA", "NVDA", "AMZN"]);
const ETF_0DTE_REF_PREFIXES = ["SPY0DTE|", "QQQ0DTE|", "TSLA0DTE|", "NVDA0DTE|", "AMZN0DTE|"];
const ETF_0DTE_OCC_ROOT = /^([A-Z0-9.]{1,6})[\s-]+\d{6}[CP]\d/;
const ETF_0DTE_POLICY_REASONS = {
  etf_0dte: "etf_0dte_option_exclusion",
  etf_0dte_delivery: "etf_0dte_expected_delivery",
  etf_0dte_delivery_unattributed: "etf_0dte_unattributed_shares",
};
// reverse-split: stamp, claim buckets and policy reasons, as in classify_positions.py
// and allocation_policy.py.
export const RS_SYSTEM = "reverse-split";
const RS_REF_PREFIXES = ["RSLIVE|"];
const RS_POLICY_REASONS = {
  order_ref: "reverse_split_order_reference",
  symbol_claim_conid: "reverse_split_symbol_claim",
  symbol_claim_symbol: "reverse_split_symbol_claim",
  symbol_claim_last_good_conid: "reverse_split_last_good_claim",
  symbol_claim_last_good_symbol: "reverse_split_last_good_claim",
};

export function normSym(symbol) {
  const raw = String(symbol || "").trim().toUpperCase();
  if (raw === "BRK.B" || raw === "BRK B") return "BRK-B";
  return raw.replace(/ /g, "-");
}

export function lsUniverseSymbols() {
  return new Set((universeFile.symbols || []).map(normSym).filter(Boolean));
}

function asSet(values) {
  return values instanceof Set ? values : new Set(values || []);
}

function occRoot(raw) {
  const match = String(raw || "").trim().toUpperCase().match(OCC_ROOT);
  return match ? match[1] : "";
}

function etfOccRoot(raw) {
  const match = String(raw || "").trim().toUpperCase().match(ETF_0DTE_OCC_ROOT);
  return match ? match[1] : "";
}

/** Port of etf_0dte_root: the root ("SPY", "QQQ", "TSLA", "NVDA", "AMZN") of a share or option row, else "". */
export function etf0dteRoot(pos) {
  const sec = String(pos.secType || pos.sec_type || "STK").trim().toUpperCase();
  let name = "";
  if (sec === "OPT" || sec === "FOP") {
    name = normSym(pos.underlyingSymbol || pos.underlying || "")
      || etfOccRoot(pos.localSymbol || pos.local_symbol)
      || etfOccRoot(pos.symbol)
      || String(pos.tradingClass || pos.trading_class || "").trim().toUpperCase()
      || normSym(pos.symbol || pos.ticker || "");
  } else if (sec === "STK") {
    name = normSym(pos.symbol || pos.ticker || pos.localSymbol || "");
  }
  return ETF_0DTE_ROOTS.has(name) ? name : "";
}

function quantityOf(pos) {
  for (const key of ["qty", "position", "quantity", "quantity_decimal"]) {
    const raw = pos[key];
    if (raw === null || raw === undefined || raw === "") continue;
    const value = Number(raw);
    return Number.isFinite(value) ? value : null;
  }
  return null;
}

function sameSignMin(value, budget) {
  if (!value || !budget || (value > 0) !== (budget > 0)) return 0;
  return Math.abs(value) <= Math.abs(budget) ? value : budget;
}

function upperKeys(values) {
  const out = {};
  for (const [key, value] of Object.entries(values || {})) {
    const number = Number(value);
    if (Number.isFinite(number)) out[normSym(key)] = number;
  }
  return out;
}

/** Port of _etf_0dte_share_classification; null = every share is a known holding. */
function etf0dteShareClassification(pos, root, delivery, knownHoldings) {
  const quantity = quantityOf(pos);
  if (quantity === null) {
    return { ticker: root, bucket: "etf_0dte_delivery_unattributed", reason: "quantity_unknown", owner: null };
  }
  const kept = sameSignMin(quantity, upperKeys(knownHoldings)[root] || 0);
  const excess = quantity - kept;
  if (!excess) {
    if (kept) return null;
    return { ticker: root, bucket: "etf_0dte_delivery_unattributed", reason: "flat", owner: null };
  }
  const forecasts = delivery == null ? null : upperKeys(delivery);
  if (!forecasts || !(root in forecasts)) {
    return { ticker: root, bucket: "etf_0dte_delivery_unattributed", reason: "no_forecast", owner: null };
  }
  const delivered = sameSignMin(excess, forecasts[root]);
  if (excess - delivered) {
    return { ticker: root, bucket: "etf_0dte_delivery_unattributed", reason: "beyond_forecast", owner: null };
  }
  return { ticker: root, bucket: "etf_0dte_delivery", reason: "expected_delivery", owner: null };
}

function conidOf(value) {
  if (value === null || value === undefined || value === "" || typeof value === "boolean") return null;
  const number = Number(String(value).trim());
  return Number.isInteger(number) && number > 0 ? number : null;
}

/**
 * Port of SymbolClaims.position_match over a snapshot's claims summary: the
 * classifier reason for a ref-less row RS claims, else "". Conid first, symbol
 * second, the claim's sec type only.
 */
export function rsClaimReason(pos, rsClaims) {
  if (!rsClaims || !Array.isArray(rsClaims.claims)) return "";
  const sec = String(pos.secType || pos.sec_type || "STK").trim().toUpperCase();
  const claims = rsClaims.claims.filter((claim) => String(claim.sec_type || "STK").toUpperCase() === sec);
  const prefix = rsClaims.source === "last_good" ? "symbol_claim_last_good_" : "symbol_claim_";
  const conid = conidOf(pos.conid ?? pos.conId ?? pos.con_id);
  if (conid !== null && claims.some((claim) => conidOf(claim.conid) === conid)) return `${prefix}conid`;
  const symbol = normSym(pos.symbol || pos.ticker || pos.localSymbol || pos.local_symbol || "");
  if (symbol && claims.some((claim) => normSym(claim.symbol) === symbol)) return `${prefix}symbol`;
  return "";
}

function withOptionUnderlying(row) {
  const sec = String(row.sec_type || row.secType || "STK").trim().toUpperCase();
  const underlying = row.underlying || row.underlyingSymbol || row.underlying_symbol || "";
  if (underlying || (sec !== "OPT" && sec !== "FOP")) return row;
  const root = occRoot(row.local_symbol || row.localSymbol) || occRoot(row.symbol);
  return root ? { ...row, underlying: root } : row;
}

/**
 * Port of classify_position. blacklist_family stays empty on the policy path;
 * the argument is here so the branch order matches the Python function.
 */
export function classifyPosition(pos, {
  blacklistFamily = [],
  etfLsSymbols = [],
  drewSymbols = [],
  etf0dteDelivery = null,
  etf0dteKnownHoldings = {},
  rsClaims = null,
} = {}) {
  const under = normSym(pos.underlyingSymbol || pos.underlying || "");
  const ticker = normSym(pos.symbol || pos.ticker || pos.localSymbol || "");
  const sec = String(pos.secType || pos.sec_type || "STK").trim().toUpperCase();
  const tclass = String(pos.tradingClass || pos.trading_class || "").trim().toUpperCase();
  const ref = String(pos.orderRef || pos.order_ref || "").trim().toUpperCase();
  const family = asSet([...blacklistFamily].map(normSym));
  const letf = asSet([...etfLsSymbols].map(normSym));
  const drew = asSet([...drewSymbols].map(normSym));
  const indexName = under || ticker || tclass;
  const option = sec === "OPT" || sec === "FOP";
  const etfRoot = etf0dteRoot(pos);

  // reverse-split's stamp beats every rule below, etf-0dte's included; a
  // ref-less row its claims name is RS's before any symbol or owner rule.
  if (RS_REF_PREFIXES.some((prefix) => ref.startsWith(prefix))) {
    return { ticker: option ? (under || ticker) : ticker, bucket: "reverse_split", reason: "order_ref", owner: null };
  }
  const claimed = ref ? "" : rsClaimReason(pos, rsClaims);
  if (claimed) return { ticker, bucket: "reverse_split", reason: claimed, owner: null };

  // etf-0dte's own stamp beats every symbol rule below.
  if (ETF_0DTE_REF_PREFIXES.some((prefix) => ref.startsWith(prefix))) {
    if (option) return { ticker: etfRoot || under || ticker, bucket: "etf_0dte", reason: "order_ref", owner: null };
    return { ticker: etfRoot || ticker, bucket: "etf_0dte_delivery", reason: "order_ref", owner: null };
  }

  if (option) {
    const local = String(pos.localSymbol || pos.symbol || "").toUpperCase();
    if (indexName === "XSP" || local.startsWith("XSP")) {
      return { ticker: "XSP", bucket: "index_put_hedge", reason: "index_put_hedge", owner: null };
    }
    if (SPX_NAMES.has(indexName) || local.includes("SPXW")) {
      return { ticker: indexName || "SPX", bucket: "spx_0dte", reason: "spxw_option", owner: null };
    }
    // Ref-less SPY / QQQ / TSLA / NVDA / AMZN options are etf-0dte's, before the LS overlay rule.
    if (etfRoot && !ref) {
      return { ticker: etfRoot, bucket: "etf_0dte", reason: "etf_0dte_root", owner: null };
    }
  }

  // Ref-less SPY / QQQ / TSLA / NVDA / AMZN shares are etf-0dte's deliveries unless
  // another book is known to hold them, before the universe and owner rules.
  if (etfRoot && sec === "STK" && !ref) {
    const found = etf0dteShareClassification(pos, etfRoot, etf0dteDelivery, etf0dteKnownHoldings);
    if (found) return found;
  }

  const strategyName = option ? (under || ticker) : ticker;
  const pinned = strategyName || ticker;
  if (OPERATOR_HOLDS.has(pinned) && drew.has(pinned)) {
    return { ticker: pinned, bucket: "drew", reason: "operator_hold", owner: "drew" };
  }
  if ((ref.startsWith('ETF_LS|') || ref.startsWith('B5P|'))
      && !(option && /^ETF_LS\|MANUAL\|SELL(?:PUT|CALL)\|/.test(ref))) {
    return { ticker: strategyName || ticker, bucket: 'etf_ls', reason: 'executed_ls_order_reference', owner: null };
  }
  if (option && (ETF_LS_REFS.some((tag) => ref.includes(tag)) || letf.has(strategyName))) {
    return { ticker: strategyName || ticker, bucket: "drew", reason: "ls_algo_option_overlay", owner: "drew" };
  }
  if (ETF_LS_REFS.some((tag) => ref.includes(tag))) {
    return { ticker: under || ticker, bucket: "etf_ls", reason: "order_ref", owner: null };
  }
  if (letf.has(strategyName)) {
    return { ticker: strategyName, bucket: "etf_ls", reason: "etf_ls_universe", owner: null };
  }

  const opened = String(pos.openDateTime || pos.open_date_time || "");
  const cutoff = DREW_LOTS_OPENED_ON_OR_AFTER[ticker];
  if (cutoff && !option && opened >= cutoff) {
    return { ticker, bucket: "drew", reason: "drew_new", owner: "drew" };
  }
  if (ref.includes(DREW_REF) || drew.has(ticker)) {
    return { ticker, bucket: "drew", reason: "drew_new", owner: "drew" };
  }
  if (family.has(ticker)) {
    return { ticker, bucket: "michael", reason: "blacklist_family", owner: "michael" };
  }
  if (option) {
    const name = under || ticker;
    if (family.has(name)) return { ticker: name, bucket: "michael", reason: "blacklist_family", owner: "michael" };
    if (ref.includes(MICHAEL_REF)) return { ticker: name || ticker, bucket: "michael", reason: "michael_new", owner: "michael" };
    if (name) return { ticker: name, bucket: "michael", reason: "residual", owner: "michael" };
    return { ticker, bucket: "ignored", reason: "option_not_stock", owner: null };
  }
  if (ref.includes(MICHAEL_REF)) return { ticker, bucket: "michael", reason: "michael_new", owner: "michael" };
  if (CASH_SEC_TYPES.has(sec) || CASH_SYMBOLS.has(ticker)) {
    return { ticker, bucket: "michael", reason: "cash", owner: "michael" };
  }
  if (!ticker) return { ticker: "", bucket: "ignored", reason: "missing_symbol", owner: null };
  // Unreadable RS claims: a short STK row with no other evidence is not proven
  // anyone's but RS's, so it is quarantined rather than left on Michael.
  if (rsClaims?.status === "error" && sec === "STK" && !ref) {
    const quantity = quantityOf(pos);
    if (quantity === null || quantity < 0) {
      return { ticker, bucket: "reverse_split_unverified", reason: "symbol_claims_unreadable", owner: null };
    }
  }
  return { ticker, bucket: "michael", reason: "residual", owner: "michael" };
}

/** Port of classify_policy_position. */
export function classifyPolicyPosition(row, { lsSymbols = [], drewSymbols = [], rsClaims = null } = {}) {
  const prepared = withOptionUnderlying(row);
  const symbol = normSym(prepared.symbol || prepared.local_symbol || prepared.localSymbol || "");
  if (!symbol) {
    return { owner: "unallocated", strategy: "other", reason: "missing_symbol_quarantine", bucket: null };
  }
  const classification = classifyPosition({
    symbol,
    conid: prepared.conid,
    localSymbol: prepared.local_symbol || prepared.localSymbol,
    secType: prepared.sec_type || prepared.secType,
    underlying: prepared.underlying,
    tradingClass: prepared.trading_class || prepared.tradingClass,
    orderRef: prepared.order_ref || prepared.orderRef,
    quantity: prepared.quantity_decimal ?? prepared.quantity,
  }, { etfLsSymbols: lsSymbols, drewSymbols, blacklistFamily: [], rsClaims });

  if (classification.bucket === "reverse_split") {
    return {
      owner: "unallocated",
      strategy: "reverse_split",
      reason: RS_POLICY_REASONS[classification.reason] || "reverse_split_symbol_claim",
      bucket: "reverse_split",
    };
  }
  if (classification.bucket === "reverse_split_unverified") {
    return {
      owner: "unallocated",
      strategy: "ownership_review",
      reason: "reverse_split_claims_unreadable",
      bucket: "reverse_split_unverified",
    };
  }
  if (Object.hasOwn(ETF_0DTE_POLICY_REASONS, classification.bucket)) {
    return {
      owner: "unallocated",
      strategy: "etf_0dte",
      reason: ETF_0DTE_POLICY_REASONS[classification.bucket],
      bucket: classification.bucket,
    };
  }
  if (classification.bucket === "index_put_hedge") {
    return { owner: "unallocated", strategy: "ls_algo", reason: "index_put_hedge", bucket: "index_put_hedge" };
  }
  if (classification.bucket === "spx_0dte") {
    return { owner: "unallocated", strategy: "spx_0dte", reason: "spx_option_strategy_exclusion", bucket: null };
  }
  if (classification.bucket === "etf_ls") {
    return { owner: "unallocated", strategy: "letf", reason: "ls_algo_universe_exclusion", bucket: null };
  }
  if (classification.bucket === "drew") {
    if (classification.reason === "ls_algo_option_overlay") {
      return { owner: "drew", strategy: "letf_option_overlay", reason: classification.reason, bucket: null };
    }
    return { owner: "drew", strategy: "single_stock", reason: "drew_sleeve_holding", bucket: null };
  }
  if (classification.bucket === "ignored") {
    return { owner: "unallocated", strategy: "other", reason: classification.reason, bucket: null };
  }
  return { owner: "michael", strategy: "single_stock", reason: "michael_residual_book", bucket: null };
}

/**
 * Drew tickers for the policy's drew_symbols argument.
 *
 * Sleeve rows are the desk record the dashboard already has (order refs are
 * not on Flex positions). Option overlays are not added: the policy routes
 * those by the LS-universe option rule, and their ticker is the underlying.
 * A symbol that Michael's sleeve also holds is left out. The broker row is
 * one folded contract, and an undated 3905.T stays Michael in classify_position
 * because the September lot split is not on this row.
 */
export function drewSymbolsFromSleeveRows(rows) {
  const michael = new Set();
  for (const row of rows || []) {
    if (String(row.owner || "").toLowerCase() !== "michael") continue;
    const ticker = normSym(row.ticker || "");
    if (ticker) michael.add(ticker);
  }
  const drew = new Set();
  for (const row of rows || []) {
    if (String(row.owner || "").toLowerCase() !== "drew") continue;
    const reason = String(row.classifier_reason || "");
    const sec = String(row.sec_type || row.secType || "STK").trim().toUpperCase();
    if (reason === "ls_algo_option_overlay" || sec === "OPT" || sec === "FOP") continue;
    if (reason && !DREW_HOLDING_REASONS.has(reason)) continue;
    const ticker = normSym(row.ticker || "");
    if (!ticker || michael.has(ticker)) continue;
    drew.add(ticker);
  }
  return drew;
}

/**
 * Broker rows whose policy owner is Michael, each carrying one allocation for
 * the full broker quantity so the positions table can scale market value.
 */
export function michaelResidualPositions(rows, { lsSymbols = lsUniverseSymbols(), drewSymbols = [], rsClaims = null } = {}) {
  const positions = [];
  for (const row of rows || []) {
    const policy = classifyPolicyPosition(row, { lsSymbols, drewSymbols, rsClaims });
    if (policy.owner !== "michael") continue;
    positions.push({
      ...row,
      allocations: [{
        allocation_id: `residual:${row.account_alias || ""}:${row.conid}:${row.model_code || ""}`,
        owner: "michael",
        strategy: policy.strategy,
        bucket: policy.bucket,
        quantity_decimal: row.quantity_decimal,
        confidence: "michael_residual_fallback",
      }],
    });
  }
  return positions;
}

function positionIdentity(row) {
  return `${row.account_alias || ""}:${row.conid}:${row.model_code || ""}`;
}

function orderRefOf(row) {
  return String(row.order_ref || row.orderRef || "").trim().toUpperCase();
}

function contractExpiry(row) {
  const explicit = String(row.expiry || "").replace(/\D/g, "");
  if (explicit.length >= 8) return explicit.slice(0, 8);
  const raw = String(row.local_symbol || row.localSymbol || row.symbol || "").toUpperCase();
  const spaced = raw.match(/\s(\d{6})[CP]/);
  return spaced ? `20${spaced[1]}` : "";
}

function sessionDay(asOf) {
  const digits = String(asOf || "").replace(/\D/g, "");
  return digits.length >= 8 ? digits.slice(0, 8) : "";
}

/**
 * NVDA shares, and NVDA options that are not today's expiry and not stamped
 * NVDA0DTE. Same-day and stamped contracts stay with etf-0dte.
 */
function coveredCallRoot(row, asOf) {
  const sec = String(row.sec_type || row.secType || "STK").trim().toUpperCase();
  const ref = orderRefOf(row);
  if (sec === "STK") {
    const ticker = normSym(row.symbol || row.local_symbol || row.localSymbol || "");
    if (ticker !== "NVDA" || ref.startsWith("NVDA0DTE|")) return "";
    return ticker;
  }
  if (sec !== "OPT" && sec !== "FOP") return "";
  const under = normSym(row.underlying || row.underlyingSymbol || row.underlying_symbol || "")
    || occRoot(row.local_symbol || row.localSymbol)
    || occRoot(row.symbol);
  if (under !== "NVDA" || ref.startsWith("NVDA0DTE|")) return "";
  const day = sessionDay(asOf);
  const expiry = contractExpiry(row);
  if (day && expiry && day === expiry) return "";
  return under;
}

function operatorHoldTicker(row, { lsSymbols, rsClaims }) {
  const classification = classifyPosition({
    symbol: row.symbol,
    conid: row.conid,
    localSymbol: row.local_symbol || row.localSymbol,
    secType: row.sec_type || row.secType,
    underlying: row.underlying || row.underlyingSymbol || row.underlying_symbol,
    tradingClass: row.trading_class || row.tradingClass,
    orderRef: row.order_ref || row.orderRef,
    quantity: row.quantity_decimal ?? row.quantity,
    expiry: row.expiry,
  }, { etfLsSymbols: lsSymbols, drewSymbols: OPERATOR_HOLDS, blacklistFamily: [], rsClaims });
  return classification.reason === "operator_hold" ? classification.ticker : "";
}

/**
 * Display correction for Drew's operator holds and the NVDA covered-call
 * package. A published projection is otherwise left as stored. Same-day NVDA
 * options and NVDA0DTE stamps are not moved. LETF wrappers are not moved.
 */
export function applyOperatorHoldPins(positions, brokerRows, owner, {
  lsSymbols = lsUniverseSymbols(),
  asOf = null,
  rsClaims = null,
} = {}) {
  const pinned = new Map();
  for (const row of brokerRows || []) {
    const root = coveredCallRoot(row, asOf) || operatorHoldTicker(row, { lsSymbols, rsClaims });
    if (!root) continue;
    pinned.set(positionIdentity(row), row);
  }
  const rest = (positions || []).filter((row) => !pinned.has(positionIdentity(row)));
  if (owner !== "all" && owner !== "drew") return rest;
  const added = [...pinned.values()].map((row) => {
    const clean = { ...row };
    delete clean.allocation_id;
    delete clean.owner;
    delete clean.strategy;
    delete clean.bucket;
    delete clean.allocated_quantity_decimal;
    delete clean.confidence;
    const key = positionIdentity(row);
    return {
      ...clean,
      allocations: [{
        allocation_id: `operator-hold:${key}`,
        owner: "drew",
        strategy: "single_stock",
        bucket: null,
        quantity_decimal: row.quantity_decimal,
        confidence: "operator_hold_pin",
      }],
    };
  });
  return [...rest, ...added];
}
