"""Criticality inputs shared by collection, close recovery and dashboard publication."""
UNIVERSE = {
    "SPY": {"name": "S&P 500", "scope": "market"},
    "QQQ": {"name": "Nasdaq 100", "scope": "market"},
    "IWM": {"name": "Russell 2000", "scope": "market"},
    "DIA": {"name": "Dow Jones", "scope": "market"},
    "EWJ": {"name": "Japan", "scope": "market"},
    "^N225": {"name": "Nikkei 225", "scope": "market"},
    "VXX": {"name": "Short-term VIX futures ETN", "scope": "market"},
    "HYG": {"name": "High-yield credit", "scope": "market"},
    "LQD": {"name": "Investment-grade credit", "scope": "market"},
    "TLT": {"name": "Long Treasury", "scope": "market"},
    "UUP": {"name": "US dollar", "scope": "market"},
    "EFA": {"name": "Developed markets ex-US", "scope": "market"},
    "EEM": {"name": "Emerging markets", "scope": "market"},
    "XLB": {"name": "Materials", "scope": "sector"},
    "XLC": {"name": "Communication Services", "scope": "sector"},
    "XLE": {"name": "Energy", "scope": "sector"},
    "XLF": {"name": "Financials", "scope": "sector"},
    "XLI": {"name": "Industrials", "scope": "sector"},
    "XLK": {"name": "Technology", "scope": "sector"},
    "XLP": {"name": "Consumer Staples", "scope": "sector"},
    "XLRE": {"name": "Real Estate", "scope": "sector"},
    "XLU": {"name": "Utilities", "scope": "sector"},
    "XLV": {"name": "Health Care", "scope": "sector"},
    "XLY": {"name": "Consumer Discretionary", "scope": "sector"},
}

# EWJ trades in the US. The Tokyo index itself has a separate session calendar.
US_SYMBOLS = sorted(set(UNIVERSE) - {"^N225"})


def us_close(doc):
    rows = doc.get("by_symbol") or {}
    days = [(rows.get(symbol) or {}).get("as_of") for symbol in US_SYMBOLS]
    return min(days) if all(isinstance(day, str) and day for day in days) else None
