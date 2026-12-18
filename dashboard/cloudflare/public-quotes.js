// Only the scheduled Worker can write these public observations locally.
// The HTTP endpoint still requires its own dedicated ingest token.
import { quoteStatement, STALE_AFTER_MS } from "../functions/_lib/quotes.js";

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

const east = new Intl.DateTimeFormat("en-US", {
  timeZone: "America/New_York", year: "numeric", month: "short", day: "numeric",
  hour: "numeric", minute: "2-digit", hour12: true,
});

export function nasdaqQuote(symbol, body, now) {
  const data=body?.data, quote=data?.primaryData;
  const match=/^([A-Z][a-z]{2}) (\d{1,2}), (\d{4}) (\d{1,2}):(\d{2}) (AM|PM) ET$/.exec(quote?.lastTradeTimestamp);
  const value=/^\$((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)$/.exec(quote?.lastSalePrice);
  const price=Number(value?.[1].replaceAll(",", ""));
  if(data?.symbol!==symbol || data.assetClass!=="ETF" ||
      (quote?.currency && quote.currency!=="USD") || !match || !Number.isFinite(price) || price<=0)
    throw new Error("Invalid Nasdaq ETF quote");
  const [,month,day,year,hour,minute,period]=match;
  const index="Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(" ").indexOf(month);
  const wall=Date.UTC(+year,index,+day,(+hour%12)+(period==="PM"?12:0),+minute);
  // Nasdaq gives a New York wall time. Round-trip both offsets through the
  // exchange zone, rejecting invalid dates and the DST transition hour.
  const times=[4,5].map(offset=>wall+offset*3600000).filter(time=>{
    const parts=Object.fromEntries(east.formatToParts(time).map(({type,value})=>[type,value]));
    return parts.month===month && +parts.day===+day && parts.year===year &&
      +parts.hour===+hour && parts.minute===minute && parts.dayPeriod===period;
  });
  if(times.length!==1 || times[0]>now+60000 || now-times[0]>5*86400000)
    throw new Error("Invalid or outdated Nasdaq timestamp");
  return {symbol,price,previous_close:null,as_of:new Date(times[0]).toISOString(),source:"Nasdaq · ETF"};
}

async function fetchOne(symbol, request, now) {
  let primary;
  try {
    const url="https://query1.finance.yahoo.com/v8/finance/chart/"+symbol+"?interval=5m&range=1d";
    primary=chartQuote(symbol,await getJSON(url,request),now);
    if(now-Date.parse(primary.as_of)<=STALE_AFTER_MS)return primary;
  } catch (error) {
    warn(symbol,"chart",error);
  }
  try {
    const url="https://api.nasdaq.com/api/quote/"+symbol+"/info?assetclass=etf";
    const alternate=nasdaqQuote(symbol,await getJSON(url,request),now);
    return !primary||alternate.as_of>primary.as_of?alternate:primary;
  } catch(error) {
    warn(symbol,"nasdaq",error);
    if(primary)return primary;
    throw error;
  }
}

function warn(symbol, provider, error) {
  console.warn(JSON.stringify({event:"public_quote_unavailable",symbol,provider,
    reason:error?.httpStatus || error?.name || "Error"}));
}

async function getJSON(url,request) {
  // This Worker compatibility date supports manual redirects. The status
  // check below rejects every 3xx without following it to another origin.
  const response = await request(url, {signal: AbortSignal.timeout(9000), redirect: "manual",
    headers: {accept: "application/json", "user-agent": "MagisResearch/1.0 (public dashboard)"}});
  if (!response.ok) {
    await response.body?.cancel();
    throw Object.assign(new Error("Quote provider unavailable"),{httpStatus:response.status});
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
      throw new Error("Quote response exceeds size limit");
    }
    text += decoder.decode(value, {stream:true});
  }
  return JSON.parse(text + decoder.decode());
}

export async function refreshPublicQuotes(env, now=Date.now(), request=fetch) {
  const results = await Promise.allSettled(symbols.map(s => fetchOne(s, request, now)));
  const quotes = results.filter(r => r.status === "fulfilled").map(r => r.value);
  const missing = symbols.filter((_, index) => results[index].status === "rejected");
  const writes = quotes.length ? await env.DB.batch(quotes.map(row =>
    quoteStatement(env.DB, row, new Date(now).toISOString()))) : [];
  console.log(JSON.stringify({event:"public_quote_capture", missing, received:quotes.map(
    ({symbol, as_of, source}, i) => ({symbol, as_of, source, changed:writes[i]?.meta?.changes || 0}))}));
  if (missing.length) throw new Error("Public quote capture incomplete for " + missing.join(", "));
}
