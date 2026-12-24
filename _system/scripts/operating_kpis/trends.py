"""Turn operating-KPI points into kpi_trends metrics and shard rows.

Operating series stay visible when they are steady. The inflection list is
still only for accelerating and decelerating series. Levels live in
``operating_latest`` on the L0 summary.
"""
from __future__ import annotations

from collections import defaultdict

from operating_kpis.model import iter_stores, period_end, period_key
from datetime import date

LABELS = {
    "options_adv": "Options ADV",
    "options_industry_adv": "Industry options ADV",
    "options_share": "Options market share",
    "options_rpc": "Options revenue per contract",
    "equities_adv": "Equities ADV",
    "equities_industry_adv": "Industry equities ADV",
    "equities_share": "Equities market share",
    "equities_capture": "Equities capture per 100 shares",
    "futures_ag_adv": "Agricultural futures ADV",
    "futures_ag_rpc": "Agricultural futures revenue per contract",
    "futures_financial_adv": "Financial futures ADV",
    "futures_financial_rpc": "Financial futures revenue per contract",
    "options_multilist_adv": "Multi-list options ADV",
    "options_index_adv": "Index options ADV",
    "options_multilist_share": "Multi-list options share",
    "options_multilist_rpc": "Multi-list options revenue per contract",
    "options_index_rpc": "Index options revenue per contract",
    "futures_adv": "Futures ADV",
    "futures_rpc": "Futures revenue per contract",
    "us_equities_adv": "U.S. equities ADV",
    "us_equities_share": "U.S. equities share",
    "spx_options_adv": "SPX options ADV",
    "vix_futures_adv": "VIX futures ADV",
    "total_adv": "Total ADV",
    "interest_rate_adv": "Interest-rate ADV",
    "equity_index_adv": "Equity-index ADV",
    "energy_adv": "Energy ADV",
    "agricultural_adv": "Agricultural ADV",
    "fx_adv": "Foreign-exchange ADV",
    "metals_adv": "Metals ADV",
    "equity_options_contracts": "Equity options contracts",
    "etf_options_contracts": "ETF options contracts",
    "index_options_contracts": "Index options contracts",
    "equity_options_adv": "Equity options ADV",
    "etf_options_adv": "ETF options ADV",
    "index_options_adv": "Index options ADV",
    "equity_etf_options_adv": "Equity and ETF options ADV",
    "adv_total": "Total ADV",
    "adv_interest_rate": "Interest-rate ADV",
    "adv_equity_index": "Equity-index ADV",
    "adv_energy": "Energy ADV",
    "adv_agricultural": "Agricultural ADV",
    "adv_metals": "Metals ADV",
    "adv_fx": "Foreign-exchange ADV",
    "adv_crypto": "Crypto ADV",
    "adv_international": "ADV from outside the U.S.",
    "rpc_total": "Revenue per contract",
    "adv_total_fo": "Futures and options ADV",
    "adv_brent": "Brent crude ADV",
    "adv_natgas": "Natural gas ADV",
    "adv_financials": "Financial futures and options ADV",
    "adv_stir": "Short-term interest-rate ADV",
    "rpc3m_energy": "Energy revenue per contract, three months",
    "rpc3m_financials": "Financials revenue per contract, three months",
    "rpc3m_interest_rates": "Interest-rate revenue per contract, three months",
    "oi_commodities": "Commodity open interest",
    "oi_financials": "Financial open interest",
    "nyse_options_adv": "NYSE options ADV",
    "nyse_options_share": "NYSE options market share",
    "geos_sold": "Gold-equivalent ounces sold",
    "net_geos_sold": "Net gold-equivalent ounces sold",
    "geo_guidance_low": "Gold-equivalent ounces guided for the year, low end",
    "geo_guidance_high": "Gold-equivalent ounces guided for the year, high end",
    "attributable_geo_production": "Gold-equivalent ounces produced",
    "stream_geos_prelim": "Gold-equivalent ounces sold from streams, early count",
    "total_geos_sold": "Gold-equivalent ounces sold",
    "oil_gas_royalty_production": "Oil and gas royalty production",
    "produced_water_royalty_volume": "Produced water paying a royalty",
    "water_sales_volume": "Water sold",
    "total_royalty_production": "Royalty production",
    "oil_royalty_production": "Oil royalty production",
    "royalty_production_revenue": "Royalty revenue",
    "fcf_per_share": "Free cash flow a share",
    "book_value_per_share": "Book value a share",
    "owner_earnings_m": "Owner earnings",
    "cash_margin_pct": "Cash margin",
    "capex_m": "Capital spending, full year",
    # Read from quarterly results by releases.py.
    "ratings_revenue_m": "Ratings revenue",
    "ratings_transaction_revenue_m": "Ratings revenue from new deals",
    "rated_issuance_m": "Debt issued with a rating fee",
    "rated_issuance_growth_pct": "Growth in debt issued with a rating",
    "subscription_revenue_m": "Subscription revenue",
    "index_asset_fees_m": "Index fees on fund assets",
    "index_linked_aum_m": "ETF assets tracking its indexes",
    "index_fee_bps": "Fee on those ETF assets",
    "analytics_revenue_m": "Analytics revenue",
    "analytics_recurring_revenue_m": "Analytics contracts, yearly value",
    "subscription_retention_pct": "Subscriptions kept",
    "subscription_abr_m": "Subscription contracts, yearly value",
    "subscription_organic_growth_pct": "Growth in subscription contracts, without deals or currency",
    "operating_margin_pct": "Operating margin",
    "us_service_revenue_m": "U.S. service revenue",
    "international_service_revenue_m": "International service revenue",
    "search_revenue_m": "Search revenue",
    "cloud_revenue_m": "Cloud revenue",
    "cloud_operating_income_m": "Cloud operating profit",
    "cloud_backlog_m": "Signed contracts not yet billed",
    "capital_spending_m": "Capital spending",
    "aws_revenue_m": "AWS revenue",
    "aws_operating_income_m": "AWS operating profit",
    "retail_operating_income_m": "Operating profit outside AWS",
    "distributable_earnings_per_share": "Distributable earnings a share, before gains on sales",
    "fee_bearing_capital_m": "Capital that pays fees",
    "fee_related_earnings_growth_pct": "Growth in fee earnings",
    "payments_volume_growth_pct": "Growth in payments volume",
    "cross_border_volume_growth_pct": "Growth in cross-border volume",
    "processed_transactions": "Transactions processed",
    "processed_transactions_growth_pct": "Growth in transactions",
    "client_incentives_growth_pct": "Growth in incentives paid to clients",
    "services_revenue_growth_pct": "Growth in services revenue",
    "flight_support_organic_growth_pct": "Flight Support growth, without deals",
    "electronic_organic_growth_pct": "Electronic Technologies growth, without deals",
    "price_mix_pct": "Price increases",
    "collection_volume_growth_pct": "Volume growth",
    "organic_growth_pct": "Growth without deals",
    "billed_business_m": "Card spending",
    "net_card_fees_m": "Card fees",
    "net_write_off_rate_pct": "Loans written off, a year",
    "acquisition_capital_deployed_m": "Spent on acquisitions",
    "fcfa2s_m": "Free cash flow available to shareholders",
    "ebita_margin_pct": "Operating margin before amortization",
    "free_cash_flow_m": "Free cash flow",
}
RATES = {"pct", "share_pct"}
MONEY = {"usd": "$", "cad": "C$", "aud": "A$", "eur": "€", "gbp": "£", "jpy": "¥", "brl": "R$", "sek": "SEK "}
VOLUME = {"oz": "ounces", "bbl_per_day": "barrels a day", "boe_per_day": "barrels a day", "kbbl_per_day": "thousand barrels a day",
          "kboe_per_day": "thousand barrels a day", "mmbbl_per_day": "million barrels a day", "mmcf_per_day": "million cubic feet a day"}
# The days are how old a figure's period may be before it counts as late. Franco-Nevada's year-end results have come 166 days
# after the quarter before them, and Constellation's 160.
SPANS = {"monthly": ("month", 75), "quarterly": ("quarter", 175), "annual": ("year", 550)}


def label_for(kpi: str) -> str:
    return LABELS.get(kpi, kpi.replace("_", " ").capitalize())


def frequency(period: str) -> str:
    return "quarterly" if "Q" in period else ("annual" if len(period) == 4 else "monthly")


def _money(millions: float, sign: str) -> str:
    size, mark = next(((s, m) for s, m in ((1e6, "T"), (1e3, "B")) if abs(millions) >= s), (1, "M"))
    amount = abs(millions) / size
    return f"{'-' if millions < 0 else ''}{sign}{amount:,.{2 if amount < 10 else 1 if amount < 100 else 0}f}{mark}"


def _format_level(value: float, unit: str) -> str:
    if unit in RATES:
        return f"{value:.1f}%"
    if unit == "bps":
        return f"{value:.2f} basis points"
    code, _, kind = unit.lower().partition("_")
    if code in MONEY:
        if kind in {"m", "k"}:
            return _money(value if kind == "m" else value / 1000, MONEY[code])
        digits = 2 if kind == "per_share" or abs(value) >= 10 else 3
        return f"{'-' if value < 0 else ''}{MONEY[code]}{abs(value):,.{digits}f}"
    if abs(value) >= 1_000_000_000:
        text = f"{value / 1_000_000_000:.2f} billion"
    elif abs(value) >= 1_000_000:
        text = f"{value / 1_000_000:.2f} million"
    else:
        text = f"{value:,.0f}" if abs(value) >= 1000 else f"{round(value, 3):g}"
    return f"{text} {VOLUME[unit]}" if unit in VOLUME else text


def _format_yoy(yoy: float | None, basis: str) -> str:
    if yoy is None:
        return "no prior-year month"
    if basis == "percentage_points":
        return f"{yoy:+.1f} percentage points versus a year earlier"
    return f"{yoy * 100:+.1f}% versus a year earlier"


def _signed(value: float, digits: int) -> str:
    text = f"{value:+.{digits}f}"
    return text if float(text) else text[1:]


def change_text(point: dict) -> str | None:
    """Change from a year earlier. A rate moves in points, and a swing through zero has no percentage."""
    yoy, value, unit = point.get("yoy"), float(point["value"]), str(point.get("unit") or "")
    if yoy is None:
        return None
    if point.get("yoy_basis") == "percentage_points":
        return f"{_signed(yoy, 2)} basis points" if unit == "bps" else f"{_signed(yoy, 1)} points"
    if value <= 0 or yoy <= -1:
        return None
    return f"{_signed(value - value / (1 + yoy), 1)} points" if unit in RATES else f"{_signed(yoy * 100, 1)}%"


def own_measure(points: list[dict], as_of: date) -> dict | None:
    """One company measure as its page shows it: the newest figure, the change in a year, and the reading before it."""
    dated = [p for p in points if period_end(p["period"]) and p.get("value") is not None]
    if not dated:
        return None
    ended = lambda p: p.get("fiscal_period_end") or period_key(p["period"])  # noqa: E731
    last = max(dated, key=lambda p: (ended(p), len(p["period"])))
    span, limit = SPANS[frequency(last["period"])]
    gap = {"month": 32, "quarter": 100, "year": 372}[span]
    before = [p for p in dated if frequency(p["period"]) == frequency(last["period"])
              and 0 < (date.fromisoformat(ended(last)) - date.fromisoformat(ended(p))).days <= gap]
    earlier = None
    if before:
        rate = last.get("yoy_basis") == "percentage_points" or last.get("unit") in RATES
        earlier = _format_level(float(before[-1]["value"]), str(before[-1]["unit"])) if rate else change_text(before[-1])
    minus = lambda text: text.replace("-", "\u2212") if text else None  # noqa: E731
    return {"id": last["kpi"], "label": label_for(last["kpi"]), "latest": minus(_format_level(float(last["value"]), str(last.get("unit") or ""))),
            "change": minus(change_text(last)), "before": f"{minus(earlier)} the {span} before" if earlier else None,
            "span": span, "ends": ended(last), "source": last.get("source_url"),
            "late": (as_of - date.fromisoformat(ended(last))).days > limit}


def human_summary(kpi: str, point: dict) -> str:
    level = _format_level(float(point["value"]), str(point.get("unit") or ""))
    change = _format_yoy(point.get("yoy"), str(point.get("yoy_basis") or "ratio"))
    return f"{label_for(kpi)} {level} in {point['period']} ({change})."


def _direction(yoy_points: list[tuple[str, float]], basis: str) -> tuple[str, float | None]:
    if len(yoy_points) < 3:
        return "steady", None
    deltas = [b - a for (_p1, a), (_p2, b) in zip(yoy_points, yoy_points[1:])]
    latest = deltas[-1]
    floor = 0.3 if basis == "percentage_points" else 0.02
    if abs(latest) < floor:
        return "steady", latest
    return ("accelerating" if latest > 0 else "decelerating"), latest


def metric_from_points(points: list[dict], *, evidence_ref: str) -> dict:
    rank = {"annual": 1, "quarterly": 2, "monthly": 3}
    ordered = sorted(points, key=lambda row: (period_key(row["period"]), rank[frequency(row["period"])]))
    latest = ordered[-1]
    cadence = frequency(latest["period"])
    # Keep mixed source periods in the store, but never compute acceleration
    # across a monthly observation and a quarterly/annual aggregate.
    ordered = [row for row in ordered if frequency(row["period"]) == cadence]
    basis = str(latest.get("yoy_basis") or "ratio")
    yoy_points = [(row["period"], float(row["yoy"])) for row in ordered if row.get("yoy") is not None]
    direction, accel = _direction(yoy_points, basis)
    growth = latest.get("yoy")
    end = period_end(latest["period"])
    age = (date.today() - end).days if end else None
    limit = SPANS[cadence][1]
    return {
        "metric": latest["kpi"],
        "label": label_for(latest["kpi"]),
        "source": "issuer_operating",
        "evidence_ref": evidence_ref,
        "tier": "operating",
        "basis": "yoy",
        "mode": "level",
        "direction": direction,
        "signal_tier": "operating",
        "signal_type": "operating",
        "growth_latest": growth,
        "level_latest": latest["value"],
        "latest_period": latest["period"],
        "unit": latest.get("unit"),
        "cadence": cadence,
        "yoy_basis": basis,
        "accel": accel,
        "display": True,
        "material": True,
        "series_age_days": age,
        "stale": age is None or age > limit,
        "source_url": latest.get("source_url"),
        "human_summary": human_summary(latest["kpi"], latest),
        "points": [{"period": row["period"], "value": row["value"], "yoy": row.get("yoy")} for row in ordered],
    }


def metrics_by_ticker() -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for doc in iter_stores():
        ticker = str(doc.get("ticker") or "").upper()
        grouped: dict[str, list[dict]] = defaultdict(list)
        for point in doc.get("points") or []:
            if point.get("kpi") and point.get("period") and point.get("value") is not None:
                grouped[str(point["kpi"])].append(point)
        if not grouped:
            continue
        evidence = f"_system/reference/market-data/operating_kpis/{ticker}.json"
        out[ticker] = [metric_from_points(rows, evidence_ref=evidence) for _kpi, rows in sorted(grouped.items())]
    return out


def compact_row(metric: dict) -> dict:
    return {
        "metric": metric.get("metric"),
        "label": metric.get("label"),
        "direction": metric.get("direction") or "steady",
        "signal_tier": metric.get("signal_tier") or "operating",
        "latest": metric.get("level_latest"),
        "growth_latest": metric.get("growth_latest"),
        "strength": None,
        "period": metric.get("latest_period"),
        "human_summary": metric.get("human_summary"),
        "unit": metric.get("unit"),
        "yoy_basis": metric.get("yoy_basis"),
        "source": "issuer_operating",
        "tier": "operating",
    }


def merge_operating_series(by_ticker: dict[str, list[dict]]) -> dict[str, list[dict]]:
    """Operating rows first, and they are not dropped when the series is steady."""
    operating = metrics_by_ticker()
    for ticker, metrics in operating.items():
        rows = [compact_row(metric) for metric in metrics]
        names = {row["metric"] for row in rows}
        existing = [row for row in (by_ticker.get(ticker) or []) if row.get("metric") not in names]
        by_ticker[ticker] = rows + existing
    return by_ticker


def select_shard_series(rows: list[dict], *, other_cap: int = 8) -> list[dict]:
    operating = [row for row in rows if row.get("tier") == "operating"]
    rest = [row for row in rows if row.get("tier") != "operating"]
    if not operating:
        return rows[:12]
    return operating + rest[:other_cap]


def operating_latest_rows() -> list[dict]:
    rows = []
    for doc in iter_stores():
        ticker = str(doc.get("ticker") or "").upper()
        latest: dict[str, dict] = {}
        for point in doc.get("points") or []:
            kpi = str(point.get("kpi") or "")
            period = str(point.get("period") or "")
            if not kpi or not period:
                continue
            prev = latest.get(kpi)
            if prev is None or period_key(period) > period_key(str(prev.get("period") or "")):
                latest[kpi] = point
        for kpi, point in sorted(latest.items()):
            rows.append({
                "ticker": ticker,
                "kpi": kpi,
                "label": label_for(kpi),
                "period": point.get("period"),
                "value": point.get("value"),
                "unit": point.get("unit"),
                "yoy": point.get("yoy"),
                "yoy_basis": point.get("yoy_basis"),
                "source_url": point.get("source_url"),
                "doc": point.get("doc"),
            })
    return rows
