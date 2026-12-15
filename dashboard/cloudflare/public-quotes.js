// Only the scheduled Worker can write these public observations locally.
// The HTTP endpoint still requires its own dedicated ingest token.
import { quoteStatement } from "../functions/_lib/quotes.js";

const symbols = ["SPY", "QQQ"];
export function chartQuote(symbol, body, now) {
  const meta = body?.chart?.result?.[0]?.meta;
  const time = meta?.regularMarketTime * 1000;
  if (meta?.symbol !== symbol || meta.currency !== "USD" ||
      !Number.isFinite(meta.regularMarketPrice) || meta.regularMarketPrice <= 0 ||
      !Number.isFinite(time) || time <= 0 || time > now + 60_000 ||
      now - time > 5 * 86400_000) throw new Error("Invalid or outdated quote for " + symbol);
  return {
    symbol, price: meta.regularMarketPrice,
    previous_close: meta.chartPreviousClose > 0 && Number.isFinite(meta.chartPreviousClose)
      ? meta.chartPreviousClose : null,
    as_of: new Date(time).toISOString(), source: "Yahoo Finance · public chart",
  };
}

async function fetchOne(symbol, request, now) {
  const url = "https://query1.finance.yahoo.com/v8/finance/chart/" + symbol + "?interval=5m&range=1d";
  const response = await request(url, {signal: AbortSignal.timeout(9000), redirect: "error",
    headers: {accept: "application/json", "user-agent": "MagisResearch/1.0 (public dashboard)"}});
  if (!response.ok) {
    await response.body?.cancel();
    throw new Error(symbol + " chart HTTP " + response.status);
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let size = 0, text = "";
  for (;;) {
    const {done, value} = await reader.read();
    if (done) break;
    size += value.byteLength;
    if (size > 256 * 1024) {
      await reader.cancel();
      throw new Error(symbol + " chart exceeds size limit");
    }
    text += decoder.decode(value, {stream:true});
  }
  return chartQuote(symbol, JSON.parse(text + decoder.decode()), now);
}

export async function refreshPublicQuotes(env, now=Date.now(), request=fetch) {
  const results = await Promise.allSettled(symbols.map(s => fetchOne(s, request, now)));
  const quotes = results.filter(r => r.status === "fulfilled").map(r => r.value);
  const missing = symbols.filter((_, index) => results[index].status === "rejected");
  const writes = quotes.length ? await env.DB.batch(quotes.map(row =>
    quoteStatement(env.DB, row, new Date(now).toISOString()))) : [];
  console.log(JSON.stringify({event:"public_quote_capture", missing, received:quotes.map(
    ({symbol, as_of}, i) => ({symbol, as_of, changed:writes[i]?.meta?.changes || 0}))}));
  if (missing.length) throw new Error("Public quote capture incomplete for " + missing.join(", "));
}
