"""Dated monthly equity options when the composite chain cannot be priced.

Use one standard monthly expiry nearest 30 days. An observed trailing dividend
yield is a continuous carry estimate, not a forecast of the next ex-date.
Midquotes, delta targets, spread tests and vetoes use the same research model.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import json
import math
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from darwin_nasdaq import MAX_QUOTE_AGE, price_group, quote_window, treasury_rate
from market_sessions import NEW_YORK, is_session, session_close

SOURCE = "Yahoo Finance monthly"
MAX_BYTES = 3_000_000


def monthly_expiry(today):
    dates = []
    for i in range(4, 51):
        day = today+timedelta(days=i)
        if day.weekday() != 4 or not 15 <= day.day <= 21:
            continue
        for _ in range(4):
            if is_session(day):
                if 4 <= (day-today).days <= 46:
                    dates.append(day)
                break
            day -= timedelta(days=1)
    return min(dates, key=lambda d: abs((d-today).days-30), default=None)


def valid(value):
    return type(value) in (int,float) and math.isfinite(value)


def parse_monthly(symbol, payload, expiry, now, rate_point):
    if not re.fullmatch("[A-Z]{1,6}",symbol) or not quote_window(now):
        return None
    today = now.astimezone(NEW_YORK).date()
    rate_day, rate = rate_point
    if not 0 <= (today-rate_day).days <= 7 or not -0.05 < rate < .30:
        return None
    if not 4 <= (expiry-today).days <= 46 or not is_session(expiry):
        return None
    stamp = int(datetime.combine(expiry,datetime.min.time(),timezone.utc).timestamp())
    block = payload["optionChain"]
    if block.get("error") or len(block["result"]) != 1:
        return None
    data = block["result"][0]
    q = data["quote"]
    spot, clock = q.get("regularMarketPrice"), q.get("regularMarketTime")
    if (data.get("underlyingSymbol") != symbol or q.get("symbol") != symbol
            or q.get("quoteType") != "EQUITY" or q.get("currency") != "USD"
            or q.get("market") != "us_market" or not valid(spot) or spot <= 0
            or not valid(clock) or not -60 <= now.timestamp()-clock <= MAX_QUOTE_AGE.total_seconds()
            or datetime.fromtimestamp(clock,NEW_YORK).date()!=today
            or stamp not in data["expirationDates"] or len(data["options"]) != 1):
        return None
    # Require both the explicit dividend rate and its yield. Missing values
    # cannot be treated as a zero dividend, even if the stock has no history.
    carry, amount = q.get("trailingAnnualDividendYield"), q.get("trailingAnnualDividendRate")
    close = q.get("regularMarketPreviousClose")
    if (not all(valid(x) for x in (carry,amount,close)) or close <= 0 or amount < 0
            or not 0 <= carry <= .25 or (amount == 0) != (carry == 0)
            or abs(amount/close-carry) > .0005):
        return None
    rows = data["options"][0]
    if rows.get("expirationDate") != stamp or rows.get("hasMiniOptions") is not False:
        return None
    group = {}
    for index, (key,right) in enumerate((("calls","C"),("puts","P"))):
        if not isinstance(rows[key],list) or len(rows[key]) > 1500:
            return None
        for row in rows[key]:
            strike = row.get("strike")
            if not valid(strike) or not 0 < strike < 100000 or abs(strike*1000-round(strike*1000))>1e-6:
                continue
            identity = f"{symbol}{expiry:%y%m%d}{right}{round(strike*1000):08d}"
            if (row.get("contractSymbol") != identity or row.get("expiration") != stamp
                    or row.get("contractSize") != "REGULAR" or row.get("currency") != "USD"):
                continue
            bid, ask, oi = row.get("bid"), row.get("ask"), row.get("openInterest")
            if not valid(bid) or not valid(ask) or not 0 < bid <= ask:
                continue
            pair = group.setdefault(strike,[None,None])
            if pair[index] is not None:
                return None
            pair[index] = (bid,ask,oi if valid(oi) and oi>0 else 0)
    years = (session_close(expiry)-now).total_seconds()/(365*86400)
    forward = spot*math.exp((rate-carry)*years)
    discount = math.exp(-rate*years)
    options = price_group(group,symbol,expiry,spot,years,forward,discount)
    if not any(option["option"][len(symbol)+6]=="C" for option in options):
        return None
    return {"current_price":spot,"options":options,"provider":SOURCE,"observed_at":now.isoformat(),
            "chain_date":today.isoformat(),"rate_date":rate_day.isoformat(),"treasury_1m":rate,
            "spot_at":datetime.fromtimestamp(clock,timezone.utc).isoformat(),"trailing_yield":carry}


def read_monthly(symbol, stamp):
    from fetch_float_adv import _yahoo_session, UA
    opener, crumb = _yahoo_session()
    query = {"date": stamp}
    if crumb:
        query["crumb"] = crumb
    url = "https://query1.finance.yahoo.com/v7/finance/options/"+symbol+"?"+urllib.parse.urlencode(query)
    request = urllib.request.Request(url,headers={"User-Agent":UA,"Accept":"application/json"})
    with opener.open(request,timeout=10) as response:
        observed = parsedate_to_datetime(response.headers["Date"])
        raw = response.read(MAX_BYTES+1)
        if not raw or len(raw)>MAX_BYTES:
            raise ValueError("Unexpected monthly chain size")
        return observed,json.loads(raw)


def fetch_monthly(symbols, *, rate_point=None, read=read_monthly,
                  clock=lambda:datetime.now(timezone.utc), pause=time.sleep):
    now = clock()
    if not symbols or not quote_window(now):
        return {}
    today = now.astimezone(NEW_YORK).date()
    expiry = monthly_expiry(today)
    if not expiry:
        return {}
    if not rate_point:
        import requests
        try:
            rate_point = treasury_rate(today,requests.get)
        except (OSError,ValueError,SyntaxError):
            return {}
    if not rate_point:
        return {}
    stamp = int(datetime.combine(expiry,datetime.min.time(),timezone.utc).timestamp())
    output, counts = {}, Counter()
    failures = 0
    deadline = time.monotonic()+9*60
    for sym in dict.fromkeys(symbols):
        if time.monotonic()>=deadline or not quote_window(clock()) or failures>=4:
            break
        if not re.fullmatch("[A-Z]{1,6}",sym):
            continue
        start = time.monotonic()
        try:
            obtained, raw = read(sym,stamp)
            now = clock()
            if not timedelta(minutes=-1)<=now-obtained<=MAX_QUOTE_AGE:
                counts["stale"]+=1
                failures+=1
            else:
                chain = parse_monthly(sym,raw,expiry,now,rate_point)
                failures = 0
                if chain:
                    output[sym]=chain
                    counts["usable"]+=1
                else:
                    counts["rejected"]+=1
        except urllib.error.HTTPError as exc:
            counts["http_"+str(exc.code)]+=1
            if exc.code in (401,403,429):
                break
            failures+=1
        except (OSError,ValueError,TypeError,AttributeError,KeyError,IndexError,OverflowError):
            counts["invalid_or_unavailable"]+=1
            failures+=1
        wait = .85 - (time.monotonic()-start)
        if wait>0:
            pause(wait)
    print(f"  Monthly supplement {expiry}: {dict(counts)}",flush=True)
    return output
