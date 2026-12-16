"""Dated Nasdaq composite options for research. No raw quotes are exported.

The feed dates the chain, not each contract. Only collect during a regular
session after the opening delay. Infer a forward from near-ATM call/put pairs
and solve the discounted European model at each observed midpoint. The model
does not account for early exercise. Reject unpriceable or ambiguous inputs.
"""
from __future__ import annotations

import math
import re
import statistics
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from collections import Counter
from threading import Event, Lock, local
from urllib.parse import urlencode

from market_sessions import NEW_YORK, is_session, session_close

TREASURY = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
            "pages/xml?data=daily_treasury_yield_curve&field_tdr_date_value={year}")
CHAIN = "https://api.nasdaq.com/api/quote/{symbol}/option-chain?"
HEADERS = {"User-Agent": "Magis research dashboard data freshness / python requests"}
MAX_QUOTE_AGE = timedelta(minutes=20)


def quote_window(now):
    local = now.astimezone(NEW_YORK)
    return (is_session(local.date()) and (local.hour,local.minute) >= (9,50)
            and local <= session_close(local.date()) + MAX_QUOTE_AGE)


def treasury_rate(today, get):
    """One-month Treasury par yield, used as a short-dated rate approximation."""
    for year in sorted({today.year, (today - timedelta(days=7)).year}, reverse=True):
        response = get(TREASURY.format(year=year), headers=HEADERS, timeout=12)
        if not response.ok or len(response.content)>2_000_000:
            continue
        points = []
        for row in ET.fromstring(response.content).findall(".//{*}properties"):
            try:
                day = date.fromisoformat(row.findtext("{*}NEW_DATE")[:10])
                rate = float(row.findtext("{*}BC_1MONTH")) / 100
            except (ValueError, TypeError):
                continue
            if 0 <= (today - day).days <= 7 and -0.05 < rate < 0.30:
                points.append((day, rate))
        if points:
            return max(points)
    return None


def normal(x):
    return 0.5 * math.erfc(-x / math.sqrt(2))


def implied(right, mid, strike, spot, forward, discount, years):
    """Return annualized implied volatility and spot delta, or abstain."""
    sign = 1 if right=="C" else -1
    if not (discount*max(0, sign*(forward-strike)) < mid <
            discount*(forward if sign==1 else strike)):
        return None
    scale = math.sqrt(years)
    m = math.log(forward / strike)
    low, high = 0.01, 5.0
    for _ in range(36):
        vol = (low+high)*0.5
        sd = vol*scale
        d1 = m/sd + sd/2
        price = discount*sign*(forward*normal(sign*d1) - strike*normal(sign*(d1-sd)))
        if price < mid:
            low = vol
        else:
            high = vol
    delta = sign * discount * forward / spot * normal(sign*d1)
    if abs(price-mid)>1e-5 or not (0.01001 < vol < 4.99999 and 0 < abs(delta) <= 1):
        return None
    return vol, delta


def number(value):
    if not isinstance(value, str) or not re.fullmatch(r"(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?",value):
        return None
    result = float(value.replace(",",""))
    return result if math.isfinite(result) else None


def side(row, prefix):
    bid,ask = number(row.get(prefix+"_Bid")),number(row.get(prefix+"_Ask"))
    if not bid or not ask or not 0<bid<=ask:
        return None
    return bid, ask, number(row.get(prefix+"_Openinterest")) or 0


def expiry_options(group, symbol, expiry, now, spot, rate):
    years = (session_close(expiry)-now).total_seconds()/(365*86400)
    discount = math.exp(-rate*years)
    forwards = []
    for strike, pair in sorted(group.items(), key=lambda p:abs(spot-p[0])):
        call, put = pair
        if not call or not put or abs(spot-strike)>spot*0.12:
            continue
        if (call[1]-call[0]+put[1]-put[0])>0.02*spot:
            continue
        forwards.append(strike+(sum(call[:2])-sum(put[:2]))/(2*discount))
        if len(forwards)==5:
            break
    if len(forwards)<2:
        return []
    forward = statistics.median(forwards)
    if not 0.95*spot < forward < 1.04*spot or statistics.median(abs(f-forward) for f in forwards)>0.0075*spot:
        return []
    return price_group(group,symbol,expiry,spot,years,forward,discount)


def price_group(group,symbol,expiry,spot,years,forward,discount):
    result=[]
    for strike, pair in group.items():
        for right, prices in zip("CP",pair):
            if not prices:
                continue
            bid,ask,oi = prices
            fit = implied(right,(bid+ask)/2,strike,spot,forward,discount,years)
            if fit:
                result.append({"option":f"{symbol}{expiry:%y%m%d}{right}{round(strike*1000):08d}",
                               "bid":bid, "ask":ask, "open_interest":oi, "iv":fit[0], "delta":fit[1]})
    return result


def parse_nasdaq(symbol, payload, now, rate_point):
    today = now.astimezone(NEW_YORK).date()
    if not quote_window(now) or (payload.get("status") or {}).get("rCode")!=200:
        return None
    data = payload.get("data") or {}
    rows = (data.get("table") or {}).get("rows") or []
    if not rows or len(rows)>1000 or str(len(rows))!=str(data.get("totalRecord")):
        return None
    trade = re.fullmatch(r"LAST TRADE:\s*\$([\d.,]+)\s+\(AS OF ([A-Z]{3} \d{1,2}, \d{4})"
                         r"(?:,? (\d{1,2}:\d\d(?::\d\d)? [AP]M) ET)?\)",data.get("lastTrade") or "",re.I)
    if not trade or datetime.strptime(trade[2],"%b %d, %Y").date()!=today:
        return None
    if trade[3]:
        fmt = "%I:%M:%S %p" if trade[3].count(":")==2 else "%I:%M %p"
        trade_at = datetime.combine(today,datetime.strptime(trade[3],fmt).time(),NEW_YORK)
        if not timedelta(seconds=-60) <= now-trade_at <= MAX_QUOTE_AGE:
            return None
    spot = number(trade[1])
    if not spot or spot<=0:
        return None
    rate_day, rate = rate_point
    if not 0 <= (today-rate_day).days <= 7 or not -0.05 < rate < 0.30:
        return None
    # Confirm both the underlying and OCC fields. Adjusted roots are excluded.
    pattern = re.compile(r"/market-activity/stocks/"+re.escape(symbol)+
                         r"/option-chain/call-put-options/"+re.escape(symbol)+r"-{0,5}(\d{6})c(\d{8})",re.I)
    groups, expiry = {}, None
    for row in rows:
        if row.get("expirygroup"):
            expiry = datetime.strptime(row["expirygroup"],"%B %d, %Y").date()
            continue
        if not expiry or not 4<=(expiry-today).days<=46 or not is_session(expiry):
            continue
        strike = number(row.get("strike"))
        identity = pattern.fullmatch(row.get("drillDownURL") or "")
        if (not strike or not identity or identity[1]!=expiry.strftime("%y%m%d") or
                abs(strike*1000-int(identity[2]))>1e-6 or
                row.get("expiryDate") not in {expiry.strftime("%b %d"),f"{expiry:%b} {expiry.day}"}):
            continue
        bucket = groups.setdefault(expiry,{})
        if strike in bucket:
            return None
        bucket[strike] = (side(row,"c"),side(row,"p"))
    options = [option for day, group in groups.items()
               for option in expiry_options(group,symbol,day,now,spot,rate)]
    if not options:
        return None
    return {"current_price":spot, "options":options, "provider":"Nasdaq",
            "observed_at":now.isoformat(),"chain_date":today.isoformat(),
            "rate_date":rate_day.isoformat(),"treasury_1m":rate}


def fetch_nasdaq(symbols, workers=2, *, get=None, clock=lambda:datetime.now(timezone.utc), pause=time.sleep):
    if not symbols or not quote_window(clock()):
        return {}
    if get is None:
        import requests
    today = clock().astimezone(NEW_YORK).date()
    try:
        rate = treasury_rate(today,get or requests.get)
    except (OSError, ValueError, ET.ParseError):
        rate = None
    if rate is None:
        print("::warning::Recent one-month Treasury rate unavailable")
        return {}
    params = urlencode({"assetclass":"stocks", "limit":1000,
                        "fromdate":(today+timedelta(days=4)).isoformat(),
                        "todate":(today+timedelta(days=46)).isoformat(),
                        "excode":"oprac", "callput":"callput", "money":"all", "type":"all"})
    stop = Event()
    deadline = time.monotonic()+15*60
    sessions = []
    connections = local()
    throttled = Lock()
    next_start = 0.0
    totals = Counter()
    outcome = {}

    def download(url):
        if get is not None:
            return get(url, headers=HEADERS, timeout=(5,20))
        import requests
        if not hasattr(connections,"session"):
            connections.session = requests.Session()
            sessions.append(connections.session)
        return connections.session.get(url, headers=HEADERS, timeout=(5,20))

    def one(sym):
        nonlocal next_start
        if not re.fullmatch("[A-Z]{1,6}",sym):
            return sym,None,"ineligible"
        # A shared launch rate limits total traffic regardless of worker count.
        # The pool overlaps latency on cold chains. An access denial stops the queue.
        with throttled:
            if stop.is_set() or time.monotonic()>=deadline:
                return sym,None,"unstarted"
            wait = next_start-time.monotonic()
            if wait>0:
                pause(wait)
            if stop.is_set() or time.monotonic()>=deadline or not quote_window(clock()):
                return sym,None,"unstarted"
            next_start = time.monotonic()+0.70
        try:
            response = download(CHAIN.format(symbol=sym)+params)
            if response.status_code in {401,403,429}:
                stop.set()
                print(f"::warning::Nasdaq chain HTTP {response.status_code}. Stopping requests.",flush=True)
                return sym,None,"denied"
            if not response.ok:
                return sym,None,"unavailable" if response.status_code>=500 else "rejected"
            now = clock()
            observed = parsedate_to_datetime(response.headers["Date"])
            if not timedelta(minutes=-1)<=now-observed<=MAX_QUOTE_AGE or len(response.content)>3_000_000:
                return sym,None,"expired_or_oversize"
            payload = response.json()
            chain = parse_nasdaq(sym,payload,now,rate)
            return sym,chain,"ok" if chain else "no_usable_pairs"
        except OSError:
            return sym,None,"transport"
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
            return sym,None,"malformed"

    output = {}
    def collect(batch):
        for s,chain,reason in pool.map(one,batch):
            totals[reason]+=1
            outcome[s]=reason
            if chain:
                output[s]=chain
            if len(outcome)%50==0 and len(outcome)>0 and reason!="unstarted":
                print("  Nasdaq",len(output),"usable of",len(outcome),"checked",dict(totals),flush=True)

    sample = [s for s in ("AAPL","MSFT","NVDA") if s in symbols]
    if len(sample)<3:
        sample = symbols[:3]
    try:
        with ThreadPoolExecutor(max_workers=max(1,min(workers,6))) as pool:
            collect(sample)
            transient = {"unavailable","transport","malformed"}
            if not output and not stop.is_set() and any(reason in transient for reason in outcome.values()):
                pause(3)
                collect([s for s in sample if outcome[s] in transient])
            if output and not stop.is_set():
                collect([s for s in symbols if s not in sample])
                if not stop.is_set() and time.monotonic()<deadline:
                    # A failed request cannot block the next company. Retry
                    # transient failures after all other first attempts.
                    collect([s for s in symbols if s not in sample and outcome[s] in transient])
    finally:
        for session in sessions:
            session.close()
    print("  Nasdaq attempts:",dict(totals),flush=True)
    return output
