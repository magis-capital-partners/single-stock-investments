"""Listing-specific completed closes and a dated, replayable split ledger.

Corporate actions are an independent observation, never inferred from a price
jump. The bounded exchange calendar is also used when replaying publication.
"""
from __future__ import annotations

import math
import urllib.parse
from datetime import date, datetime, time, timedelta, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo

# Provider exchange codes, not a ticker suffix guess. An unknown exchange fails
# closed. OTC uses the US cash-equity session calendar (not a liquidity claim).
CALENDARS = {
    'NMS': 'XNYS', 'NGM': 'XNYS', 'NCM': 'XNYS', 'NYQ': 'XNYS', 'ASE': 'XNYS',
    'PCX': 'XNYS', 'BTS': 'XNYS', 'PNK': 'XNYS', 'OQB': 'XNYS', 'OQX': 'XNYS',
    'TOR': 'XTSE', 'VAN': 'XTSX', 'LSE': 'XLON', 'HKG': 'XHKG', 'JPX': 'XTKS',
    'TYO': 'XTKS', 'ASX': 'XASX', 'STO': 'XSTO', 'CPH': 'XCSE', 'HEL': 'XHEL',
    'OSL': 'XOSL', 'PAR': 'XPAR', 'AMS': 'XAMS', 'BRU': 'XBRU', 'GER': 'XETR',
    'FRA': 'XFRA', 'SWX': 'XSWX', 'EBS': 'XSWX', 'MCE': 'XMAD', 'MIL': 'XMIL',
    'WSE': 'XWAR', 'BUE': 'XBUE', 'SAO': 'BVMF', 'SES': 'XSES', 'KLS': 'XKLS',
    'TAI': 'XTAI', 'TWO': 'XTAI', 'KSC': 'XKRX', 'JNB': 'XJSE', 'NZE': 'XNZE',
    'TLV': 'XTAE', 'BSE': 'XBOM', 'NSI': 'XBOM', 'SHH': 'XSHG', 'SHZ': 'XSHG',
    'IST': 'XIST', 'LIS': 'XLIS', 'VIE': 'XWBO', 'ATH': 'ASEX', 'SET': 'XBKK',
    'MEX': 'XMEX', 'OID': 'XNYS', 'ISE': 'XDUB', 'BUD': 'XBUD',
}


@lru_cache(maxsize=128)
def exchange_calendar(name, year):
    import exchange_calendars as xc
    return xc.get_calendar(name, start=f'{year-1}-01-01', end=f'{year}-12-31')


def observation_time(as_of, now=None):
    """An explicit historic date means that day's end; today's run uses now."""
    now = now or datetime.now(timezone.utc)
    day = date.fromisoformat(as_of)
    if day > now.date():
        raise ValueError('Market observation date is in the future')
    return min(now, datetime.combine(day, time.max, timezone.utc))


def completed_close(calendar, checked_at):
    now = datetime.fromisoformat(str(checked_at).replace('Z', '+00:00'))
    if now.tzinfo is None:
        raise ValueError('Market observation needs a timezone')
    cal = exchange_calendar(calendar, now.year)
    schedule = cal.schedule.loc[(now.date()-timedelta(days=15)).isoformat():now.date().isoformat()]
    # Give the public daily bar ten minutes to settle, including early closes.
    eligible = schedule[schedule['close'] + timedelta(minutes=10) <= now]
    if eligible.empty:
        raise ValueError('No completed exchange session in calendar coverage')
    return eligible.index[-1].date().isoformat()


def close_valid_until(calendar, price_day):
    day = date.fromisoformat(price_day)
    cal = exchange_calendar(calendar, day.year)
    try:
        next_session = cal.next_session(price_day)
    except (ValueError, IndexError):
        cal = exchange_calendar(calendar, day.year+1)
        next_session = cal.next_session(price_day)
    return (cal.session_close(next_session)+timedelta(minutes=10)).isoformat()


def _single_session_close(get_json, url, listing, expected, checked, tz):
    """Try the provider's separate daily candle when its monthly series ends in null."""
    try:
        data = get_json(url)['chart']['result'][0]
        meta = data['meta']
        if meta.get('dataGranularity') != '1d' or any(
                not listing.get(key) or meta.get(key) != listing[key]
                for key in ('symbol', 'exchangeName', 'exchangeTimezoneName', 'currency')):
            return None
        stamp, = data['timestamp']
        if (datetime.fromtimestamp(stamp, tz).date().isoformat() != expected
                or stamp > datetime.fromisoformat(checked).timestamp()):
            return None
        candle, = data['indicators']['quote']
        fields = []
        for key in ('open', 'high', 'low', 'close', 'volume'):
            value, = candle[key]
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not math.isfinite(value) or value <= 0):
                return None
            fields.append(value)
        opened, high, low, close, _ = fields
        if low <= min(opened, close) <= max(opened, close) <= high:
            return close
    except (OSError, ValueError, TypeError, IndexError, KeyError, OverflowError, AttributeError):
        # Keep the original dated observation. The normal gap check will block it.
        return None
    return None


def normalize_quote_units(value, currency):
    # Yahoo denotes London pence and Tel Aviv agorot in hundredths.
    if currency in ('GBp', 'ILA'):
        return value / 100, 'GBP' if currency == 'GBp' else 'ILS'
    return value, currency


def recover_previous_close(quote, get_json):
    """Use an explicit previous close, never an intraday trade, for a missing daily bar."""
    day = quote.get('expected_close')
    if not day or (quote.get('as_of') or '') >= day:
        return quote
    try:
        checked = datetime.fromisoformat(quote['checked_at'])
        name = quote['calendar']
        cal = exchange_calendar(name, checked.year)
        following = cal.next_session(day)
        opening = cal.session_open(following).timestamp()
        closing = cal.session_close(following).timestamp()
        if not opening <= checked.timestamp() < closing:
            return quote
        base = ('https://query1.finance.yahoo.com/v8/finance/chart/'
                + urllib.parse.quote(quote['symbol'], safe=''))
        sources = []

        def series(span, interval):
            url = base + f'?range={span}&interval={interval}'
            data = get_json(url)['chart']['result'][0]
            meta = data['meta']
            if (meta.get('symbol') != quote['symbol'] or meta.get('exchangeName') != quote['exchange']
                    or CALENDARS.get(meta['exchangeName']) != name
                    or meta.get('exchangeTimezoneName') != quote['exchange_timezone']
                    or meta.get('dataGranularity') != interval
                    or normalize_quote_units(1, meta.get('currency'))[1] != quote['currency']):
                raise ValueError('Unexpected listing or interval')
            sources.append(url)
            return data

        def previous(interval, field):
            data = series('1d', interval)
            meta = data['meta']
            regular = meta['currentTradingPeriod']['regular']
            if (regular['start'] != opening or regular['end'] != closing
                    or not data['timestamp'] or not all(opening <= t <= checked.timestamp()
                                                        for t in data['timestamp'])):
                raise ValueError('Chart does not describe the following regular session')
            price = meta[field]
            if isinstance(price, bool) or not math.isfinite(price) or price <= 0:
                raise ValueError('Invalid previous close')
            return normalize_quote_units(price, meta['currency'])[0]

        value = previous('5m', 'previousClose')
        if value != previous('1d', 'chartPreviousClose'):
            return quote
        # Do not carry forward a thinly traded security through a no-trade day.
        data = series('5d', '5m')
        prior_open = cal.session_open(day).timestamp()
        prior_close = cal.session_close(day).timestamp()
        bars = data['indicators']['quote'][0]
        traded = next((stamp for stamp, volume in zip(data['timestamp'], bars['volume'])
                       if prior_open <= stamp < prior_close and type(volume) in (int, float)
                       and math.isfinite(volume) and volume > 0), None)
        if traded is None:
            return quote
        return {**quote, 'as_of': day, 'value': value, 'source_url': sources[0],
                'close_basis': 'provider_previous_close',
                'previous_close_evidence': {'price_field': 'meta.previousClose',
                                            'cross_check_field': 'meta.chartPreviousClose',
                                            'following_session_open': opening,
                                            'prior_session_volume_at': traded, 'sources': sources}}
    except (OSError, KeyError, TypeError, ValueError, OverflowError, IndexError, AttributeError):
        return quote


def collect_market(symbol, as_of, history_start, get_json, *, now=None):
    checked = observation_time(as_of, now).isoformat()
    base = 'https://query1.finance.yahoo.com/v8/finance/chart/' + urllib.parse.quote(symbol, safe='')
    quote_url = base + '?range=1mo&interval=1d'
    data = get_json(quote_url)['chart']['result'][0]
    meta = data['meta']
    if str(meta.get('symbol', '')).upper() != symbol.upper():
        raise ValueError('Quote symbol does not match requested listing')
    calendar = CALENDARS.get(meta.get('exchangeName'))
    if not calendar:
        raise ValueError('Unsupported listing exchange: '+str(meta.get('exchangeName')))
    expected = completed_close(calendar, checked)
    close = ((data.get('indicators') or {}).get('quote') or [{}])[0].get('close') or []
    tz = ZoneInfo(meta['exchangeTimezoneName'])
    bars = [(datetime.fromtimestamp(t, tz).date().isoformat(), v)
            for t, v in zip(data.get('timestamp') or [], close)
            if isinstance(v, (float, int)) and not isinstance(v, bool) and math.isfinite(v) and v > 0]
    rows = [(d, v) for d, v in bars if d <= expected]
    closing_evidence = None
    if not any(d == expected for d, _ in rows):
        # A daily close can remain null after the regular closing auction.
        # Accept metadata only when its regular-session tick is at the actual
        # exchange close, after the same ten-minute settlement policy above.
        # Never relabel an intraday, stale or extended-hours price as a close.
        tick, price = meta.get('regularMarketTime'), meta.get('regularMarketPrice')
        numeric = lambda value: isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
        session_close = exchange_calendar(calendar, date.fromisoformat(expected).year).session_close(expected).timestamp()
        if (numeric(tick) and numeric(price) and price > 0
                and 0 <= tick-session_close <= 120
                and tick <= datetime.fromisoformat(checked).timestamp()):
            rows.append((expected, price))
            closing_evidence = {'regular_market_time': tick, 'session_close': session_close,
                                'price_field': 'meta.regularMarketPrice', 'time_field': 'meta.regularMarketTime'}
    if not any(d == expected for d, _ in rows):
        daily_url = base + '?range=1d&interval=1d'
        daily = _single_session_close(get_json, daily_url, meta, expected, checked, tz)
        if daily is not None:
            rows.append((expected, daily))
            quote_url = daily_url
    if not rows:
        raise ValueError('No positive completed session close')
    day, value = max(rows)
    value, currency = normalize_quote_units(value, meta.get('currency'))
    quote = {'value': value, 'currency': currency, 'as_of': day, 'symbol': symbol,
             'company_name': meta.get('longName') or meta.get('shortName'),
             'source_url': quote_url, 'retrieved_at': checked, 'checked_at': checked,
             'price_type': 'completed_session_close', 'calendar': calendar,
             'exchange': meta.get('exchangeName'), 'exchange_timezone': str(tz),
             'expected_close': expected, 'claim_type': 'provider_observation'}
    quote['close_basis'] = 'provider_regular_closing_tick' if closing_evidence else 'daily_bar'
    if closing_evidence:
        quote['closing_tick_evidence'] = closing_evidence
    start = int(datetime.combine(date.fromisoformat(history_start), time.min, timezone.utc).timestamp())
    end = int(datetime.combine(date.fromisoformat(as_of)+timedelta(days=1), time.min, timezone.utc).timestamp())
    url = base + f'?period1={start}&period2={end}&interval=1mo&events=splits'
    actions_data = get_json(url)['chart']['result'][0]
    if str(actions_data['meta'].get('symbol', '')).upper() != symbol.upper():
        raise ValueError('Corporate action symbol mismatch')
    events = []
    for event in ((actions_data.get('events') or {}).get('splits') or {}).values():
        numerator, denominator = float(event['numerator']), float(event['denominator'])
        ratio = numerator/denominator
        when = datetime.fromtimestamp(event['date'], tz).date().isoformat()
        if not math.isfinite(ratio) or ratio <= 0:
            raise ValueError('Invalid corporate action')
        if when < history_start:
            continue  # Monthly event buckets can include the preceding day.
        if expected < when <= as_of:
            # Yahoo can restate yesterday's daily close as soon as today's
            # split starts trading. Wait for a close on the new share basis.
            raise ValueError('Corporate action affects an unfinished session')
        if when <= expected:
            events.append({'date': when, 'ratio': ratio, 'source_url': url,
                           'numerator': numerator, 'denominator': denominator})
    # Range parameters alone are not evidence that a server honored the range.
    first = actions_data['meta'].get('firstTradeDate')
    stamps = actions_data.get('timestamp') or []
    first_bar = datetime.fromtimestamp(min(stamps), tz).date() if stamps else None
    # Windows' CRT rejects otherwise valid negative Unix IPO timestamps.
    first_trade = (datetime(1970, 1, 1, tzinfo=timezone.utc)+timedelta(seconds=first)).astimezone(tz).date() if first is not None else None
    requested = date.fromisoformat(history_start)
    if first_bar is None or (first_bar > requested+timedelta(days=35)
                             and (first_trade is None or first_bar > first_trade+timedelta(days=35))):
        raise ValueError('Corporate action history is truncated')
    coverage_start = max(history_start, first_trade.isoformat()) if first_trade else history_start
    ledger = {'status': 'verified', 'symbol': symbol, 'currency': currency,
              'coverage_start': coverage_start, 'coverage_end': expected,
              'first_trade_date': first_trade.isoformat() if first_trade else None,
              'source_url': url, 'checked_at': checked,
              'events': sorted((e for e in events if e['date'] >= coverage_start), key=lambda e: (e['date'], e['ratio']))}
    return quote, ledger


def quote_gaps(quote, as_of, evaluated_at=None):
    try:
        clock = datetime.fromisoformat(evaluated_at.replace('Z', '+00:00')) if evaluated_at else None
        now = observation_time(as_of, clock)
        expected = completed_close(quote['calendar'], now.isoformat())
        if (quote.get('price_type') != 'completed_session_close'
                or quote.get('as_of') != expected or not quote.get('source_url')
                or not quote.get('currency') or not quote.get('symbol')
                or not isinstance(quote.get('value'), (int, float))
                or isinstance(quote.get('value'), bool)
                or not math.isfinite(quote['value']) or quote['value'] <= 0):
            return ['completed_session_quote_missing']
        return []
    except (KeyError, TypeError, ValueError, ImportError):
        return ['listing_calendar_or_completed_close_unverified']
