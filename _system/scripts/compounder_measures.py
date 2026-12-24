#!/usr/bin/env python3
"""Quality and price measures for the compounder watchlist, read from filings.

Sources: SEC company facts (quarterly for US filers, annual for IFRS filers), SEC filing indexes for
changes of finance chief, monthly closing prices for the price range, and Yahoo's copy of the
accounts for companies that do not file with the SEC. The figures particular to each business, such as
rated issuance or cloud backlog, come from the store that fetch_operating_kpis.py fills every night.

Every measure names the period it describes and where it was read. What is not reported stays empty:
nothing is estimated or carried forward. When a company cannot be read today its last row is kept
and marked ``kept_from``. ``trail`` holds cash and sales a share at each recent period end, which the
page uses to bring a model forward to new results.

Output: dashboard/data/compounder_measures.json. It is public, and holds only filings and prices.

    python _system/scripts/compounder_measures.py --collect
    python _system/scripts/compounder_measures.py --check

``--check`` also fails on what a published file can hide: a company not read for ten days, figures that
fell behind its newest report, results documents a reader no longer understands, and results that never came.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from atomic_io import write_json_if_changed
from autonomous_compounders import ASSET_BUYERS, ASSET_PURCHASE_TAGS, SYMBOLS
from build_fundamental_series import PRIOR_CLASS, _duration_class, derive_quarters, duration_days
from compounder_desk import growth_in_price
from operating_kpis.model import STORE_DIR, load_ticker_store
from operating_kpis.trends import own_measure

ROOT = Path(__file__).resolve().parents[2]
ROSTER = ROOT / "dashboard/data/compounders.json"
REGISTRY = ROOT / "_system/portfolio/registry.json"
WATCHLIST = ROOT / "_system/reference/core_compounders.json"     # which figures matter for which company
STORE = ROOT / "_system/reference/market-data/compounders"
READERS = STORE_DIR / "_status.json"            # how the nightly read of each company's results went
OUTPUT = ROOT / "dashboard/data/compounder_measures.json"
SCHEMA = "compounder_measures.v1"
FORMS = {"10-Q", "10-K", "10-Q/A", "10-K/A", "20-F", "40-F", "20-F/A", "40-F/A"}
MIN_COVERAGE = .80
MIN_FILERS = 25     # a lost CIK would otherwise fall back to Yahoo without a word
MIN_BUSINESSES = 15 # and a lost store would empty the business figures the same way
KEEP_DAYS = 3       # how long a company's own figures stay up after the store loses them
STUCK_DAYS = 10     # a row kept longer than this needs a person
BEHIND_DAYS = 100   # figures this far behind the newest report mean a line has changed its name
WHOLE_YEAR = 380    # the same for a row that moves once a year, until its next annual report has had time to arrive
SAME_END = 20       # days: Yahoo moves a period's end to the end of the month
SMALL_COST = .01    # of operating cash: a cost below this can go unreported without changing the picture
ENDED_DAYS = 400    # a cost missing from more than a year of reports has ended
MOST_FIGURES = 8
STEADY = 2.0        # points of growth: smaller moves are called steady
CHART_YEARS = 17    # of prices, and of the splits listed with them
MOST_GROWTH = 60.0  # percent a year: faster growth in cash a share means it started near zero
TRAIL_DAYS = 800    # of period ends kept, so that a model can be brought forward to the newest one
FX_LEAP = 1.15      # times last month's exchange rate: more is a slip in the feed
PERIOD_END = "outstanding at period end, Yahoo"

FLOWS = {
    "revenue": (["RevenueFromContractWithCustomerExcludingAssessedTax", "RevenueFromContractWithCustomerIncludingAssessedTax",
                 "Revenues", "SalesRevenueNet"], ["Revenue", "RevenueFromContractsWithCustomers"]),
    "operating_income": (["OperatingIncomeLoss"], ["ProfitLossFromOperatingActivities"]),
    "pretax": (["IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
                "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments"],
               ["ProfitLossBeforeTax"]),
    "tax": (["IncomeTaxExpenseBenefit"], ["IncomeTaxExpenseContinuingOperations"]),
    "net_income": (["NetIncomeLossAvailableToCommonStockholdersBasic", "NetIncomeLoss"],
                   ["ProfitLossAttributableToOwnersOfParent", "ProfitLoss"]),
    "ocf": (["NetCashProvidedByUsedInOperatingActivities", "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"],
            ["CashFlowsFromUsedInOperatingActivities"]),
    "capex": (["PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets",
               "PaymentsForCapitalImprovements"],
              ["PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",
               "PurchaseOfPropertyPlantAndEquipmentIntangibleAssetsOtherThanGoodwillInvestmentPropertyAndOtherNoncurrentAssets"]),
    # Software some companies capitalize on a line of its own. It is added to capital spending.
    "software": (["PaymentsToAcquireSoftware", "PaymentsToDevelopSoftware", "PaymentsForSoftware"],
                 ["PurchaseOfIntangibleAssetsClassifiedAsInvestingActivities"]),
    "sbc": (["ShareBasedCompensation", "AllocatedShareBasedCompensationExpense"],
            ["AdjustmentsForSharebasedPayments", "ExpenseFromSharebasedPaymentTransactionsWithEmployees",
             "ExpenseFromSharebasedPaymentTransactionsInWhichGoodsOrServicesReceivedDidNotQualifyForRecognitionAsAssets"]),
    "da": (["DepreciationDepletionAndAmortization", "DepreciationAmortizationAndAccretionNet", "DepreciationAndAmortization", "Depreciation"],
           ["AdjustmentsForDepreciationAndAmortisationExpense", "DepreciationAndAmortisationExpense"]),
    "dividends": (["PaymentsOfDividendsCommonStock", "PaymentsOfDividends"],
                  ["DividendsPaidClassifiedAsFinancingActivities", "DividendsPaidToEquityHoldersOfParentClassifiedAsFinancingActivities"]),
    "buybacks": (["PaymentsForRepurchaseOfCommonStock"], ["PaymentsToAcquireOrRedeemEntitysShares"]),
    "acquisitions": (["PaymentsToAcquireBusinessesNetOfCashAcquired", "PaymentsToAcquireBusinessesGross"],
                     ["CashFlowsUsedInObtainingControlOfSubsidiariesOrOtherBusinessesClassifiedAsInvestingActivities"]),
    # International rules count rent on long leases as debt repaid. US filers already have it in cash from operations.
    "rent": ([], ["PaymentsOfLeaseLiabilitiesClassifiedAsFinancingActivities"]),
}
# The same line under a new name. Their year-to-date figures may be subtracted from each other.
RENAMED = {"capex"}
BALANCES = {
    "equity": (["StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", "StockholdersEquity"],
               ["Equity", "EquityAttributableToOwnersOfParent"]),
    "owners_equity": (["StockholdersEquity"], ["EquityAttributableToOwnersOfParent"]),
    "debt_long": (["LongTermDebtNoncurrent", "LongTermDebtAndCapitalLeaseObligations",
                   "LongTermDebtAndFinanceLeaseObligationsNoncurrent"], ["LongtermBorrowings", "NoncurrentPortionOfNoncurrentBorrowings"]),
    "debt_total": (["LongTermDebt", "DebtLongtermAndShorttermCombinedAmount"], ["Borrowings"]),
    "debt_current": (["DebtCurrent", "LongTermDebtCurrent", "LongTermDebtAndCapitalLeaseObligationsCurrent",
                      "LongTermDebtAndFinanceLeaseObligationsCurrent"], ["CurrentPortionOfNoncurrentBorrowings", "ShorttermBorrowings"]),
    "debt_short": (["ShortTermBorrowings", "CommercialPaper"], []),
    "cash": (["CashAndCashEquivalentsAtCarryingValue", "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"],
             ["CashAndCashEquivalents"]),
    "investments": (["ShortTermInvestments", "MarketableSecuritiesCurrent", "AvailableForSaleSecuritiesDebtSecuritiesCurrent",
                     "DebtSecuritiesHeldToMaturityAmortizedCostAfterAllowanceForCreditLoss", "AvailableForSaleSecuritiesDebtSecurities"], []),
    "stakes": (["OtherLongTermInvestments", "EquitySecuritiesWithoutReadilyDeterminableFairValueAmount"], []),
    "goodwill": (["Goodwill"], ["Goodwill"]),
    "intangibles": (["IntangibleAssetsNetExcludingGoodwill", "FiniteLivedIntangibleAssetsNet"], ["IntangibleAssetsOtherThanGoodwill"]),
}
SHARES = (["WeightedAverageNumberOfDilutedSharesOutstanding"], ["AdjustedWeightedAverageShares", "WeightedAverageShares"])
PROVIDER = {
    "revenue": "OperatingRevenue", "operating_income": "OperatingIncome", "pretax": "PretaxIncome", "tax": "TaxProvision",
    "net_income": "NetIncomeCommonStockholders", "ocf": "OperatingCashFlow", "capex": "CapitalExpenditure",
    "sbc": "StockBasedCompensation", "da": "DepreciationAndAmortization", "dividends": "CashDividendsPaid",
    "buybacks": "RepurchaseOfCapitalStock", "acquisitions": "PurchaseOfBusiness",
    "equity": "StockholdersEquity", "debt_total": "TotalDebt", "cash": "CashAndCashEquivalents", "goodwill": "Goodwill",
    "shares": "OrdinarySharesNumber", "rent_due": "CurrentCapitalLeaseObligation",
}
PAID_OUT = {"capex", "dividends", "buybacks", "acquisitions"}

PLATFORMS = {"GOOGL", "AMZN", "META"}      # most capital spending is for growth, so upkeep is held to depreciation
EARNERS = {                                # judged on net income
    "AXP": "Net income to common shareholders: funding and stock pay are already in it.",
    "DRR.AX": "Net income: Yahoo does not carry its cash flow statement.",
}
HOLDINGS = {"BRK.B", "MKL", "FRMO"}        # judged on book value a share
CLEARERS = {"CBOE"}                        # operating cash swings with money held for clearing members
SHARE_CLASS = {"BRK.B": 1500}              # its filings count Class A shares
REVENUE = {"AXP": (["RevenuesNetOfInterestExpense"], [])}
NO_CASH_MEASURE = {
    **dict.fromkeys(HOLDINGS, "A holding company. Operating cash says little; book value a share is shown instead."),
    "BN": "Its accounts consolidate funds it manages for others. See the model, which uses distributable earnings.",
}
CASH_NOTE = {
    **dict.fromkeys(PLATFORMS, "Before growth spending: only depreciation is counted as upkeep."),
    "AMZN": "Before growth spending: only depreciation is counted as upkeep. Its line for acquisitions also holds stakes in other companies.",
    **EARNERS,
    **dict.fromkeys(CLEARERS, "Net income plus depreciation less capital spending. Operating cash swings with money held for clearing members."),
    "CSU": "Before debt costs and the share that belongs to minority owners.",
    "LMN": "Preferred shares turned into common shares in 2024, so growth a share looks worse than the business.",
    "SPGI": "Includes Mobility, spun off on July 1, 2026, until four quarters without it have been reported.",
}
# A share count that leaves out units others can exchange for shares makes every per-share figure too high.
UNCLEAR_SHARES = {
    "LB": "No per-share figures: most of the company is held in Class B units that the share count leaves out.",
    "TOI.V": "No per-share figures: units held by Constellation and the Joday group exchange into shares the count leaves out.",
}


class Unusable(ValueError):
    """The accounts on file do not describe this company. Readers see the reason, and its old row goes too."""


UNREADABLE = {"8697.T": "Yahoo's copy of its accounts adds two quarters together. Read its own reports instead."}


def _day(text):
    return date.fromisoformat(str(text)[:10])


def spelled(day):
    return f"{_day(day):%B} {_day(day).day}, {_day(day).year}"


def _nearest(points, target, slack=20):
    """The period end closest to ``target``, if one lies within ``slack`` days."""
    best = min(points, key=lambda end: abs((_day(end) - target).days), default=None)
    return best if best and abs((_day(best) - target).days) <= slack else None


def _rows(facts, tag, namespace, unit):
    return (((facts.get("facts") or {}).get(namespace) or {}).get(tag) or {}).get("units", {}).get(unit) or []


def reporting_currency(facts):
    """The currency of the newest operating cash flow, or of equity when cash flow has no currency."""
    for tags in (FLOWS["ocf"], BALANCES["owners_equity"]):
        best = None
        for namespace, names in zip(("us-gaap", "ifrs-full"), tags):
            for tag in names:
                for unit, rows in ((((facts.get("facts") or {}).get(namespace) or {}).get(tag) or {}).get("units") or {}).items():
                    newest = max((r["end"] for r in rows if r.get("form") in FORMS), default=None)
                    if newest and len(unit) == 3 and (best is None or newest > best[0]):
                        best = (newest, unit)
        if best:
            return best[1]
    return None


def flow(facts, tags, unit, *, additive=True, renamed=False, since="", known_by="9999"):
    """(quarters, years) for one line: period end -> value, newest filing first.

    One tag leads: the one that reaches the latest period, then the longer one. The others fill
    periods it does not cover, so a renamed line keeps its history. When the tags are one line under
    two names, a quarter can also be the difference between one tag's nine months and another's six.
    ``since`` and ``known_by`` keep periods ending after one day and filings made by another.
    """
    found = []
    for namespace, names in zip(("us-gaap", "ifrs-full"), tags):
        for tag in names:
            classes = {name: {} for name in "qhny"}
            for row in _rows(facts, tag, namespace, unit):
                if row["end"] <= since or row["filed"] > known_by:
                    continue
                kind = _duration_class(duration_days(row.get("start"), row.get("end")))
                if kind is None or row.get("form") not in FORMS or row.get("val") is None:
                    continue
                old = classes[kind].get(row["end"])
                if old is None or row["filed"] > old["filed"]:
                    classes[kind][row["end"]] = {"period": row["end"], "value": float(row["val"]), "filed": row["filed"],
                                                 "tag": f"{namespace}:{tag}", "accession": row.get("accn"), "form": row.get("form")}
            quarters, years = derive_quarters(classes, additive=additive), classes["y"]
            if quarters or years or classes["h"] or classes["n"]:
                found.append((max(end for group in (quarters, *classes.values()) for end in group), len(quarters) + len(years), quarters, years, classes))
    found.sort(key=lambda item: item[:2], reverse=True)
    quarters, years = {}, {}
    for _, _, q, y, _ in found:
        quarters = {**q, **quarters}
        years = {**y, **years}
    if renamed and additive and len(found) > 1:
        merged = {kind: {} for kind in "qhny"}
        for item in found:
            merged = {kind: {**item[4][kind], **merged[kind]} for kind in merged}
        quarters = {**{end: p for end, p in derive_quarters(merged).items() if p["value"] >= 0}, **quarters}
    return quarters, years


def as_filed(facts, line, unit, end):
    """(quarters, years) up to ``end`` from the filings of one tag that were out when it was reported.

    One tag, because a few filings do not show which of them leads: Mastercard reports sales with and without
    rebates, Berkshire with and without insurance premiums.
    """
    namespace, name = line.split(":")
    out = min((row["filed"] for row in _rows(facts, name, namespace, unit) if row["end"] == end and row.get("form") in FORMS), default=None)
    if out is None:
        return {}, {}
    tags = ([name], []) if namespace == "us-gaap" else ([], [name])
    return flow(facts, tags, unit, since=(_day(end) - timedelta(days=500)).isoformat(), known_by=(_day(out) + timedelta(days=45)).isoformat())


def reported(facts, line, unit):
    """Every value a tag has had: (duration class, period end) -> [(filed, value), ...], first filing first."""
    namespace, name = line.split(":")
    out = {}
    for row in _rows(facts, name, namespace, unit):
        kind = _duration_class(duration_days(row.get("start"), row.get("end")))
        if kind and row.get("form") in FORMS and row.get("val") is not None:
            out.setdefault((kind, row["end"]), []).append((row["filed"], float(row["val"])))
    return {key: sorted(rows) for key, rows in out.items()}


def one_basis(points, history):
    """Whether these quarters add up: a restatement reached every figure behind them, or moved their sum by under 1%.

    After S&P spun off Mobility its filings left it out of 2025's quarters but not out of the year. A figure first
    reported after the restatement is on the new basis. One that doubled or halved was a mistake put right.
    """
    moved, kept, shift = [], [], 0.0
    for point in points:
        values, parts = history[point["tag"]], [("q", point["period"], 1)]
        if point.get("derived"):        # a longer period less the shorter one inside it
            before = point["from_periods"][0]
            parts = next(([(longer, point["period"], 1), (shorter, before, -1)] for longer, shorter in PRIOR_CLASS.items()
                          if (longer, point["period"]) in values and (shorter, before) in values), [])
        for kind, end, sign in parts:
            rows = values.get((kind, end))
            if not rows:
                continue
            first, last = rows[0][1], rows[-1][1]
            if last != first and .5 * abs(first) < abs(last) < 2 * abs(first) and first * last > 0:
                moved.append(next(filed for filed, value in rows if value != first))
                shift += sign * (last - first)
            else:
                kept.append(rows[0][0])
    return abs(shift) <= .01 * abs(sum(point["value"] for point in points)) or min(kept, default="9999") >= min(moved)


def totals(facts, unit, quarters):
    """Twelve-month totals at every quarter end.

    The newest filings lead. Where a restatement reached only some of the quarters they no longer add up, so each
    quarter counts as it was first reported.
    """
    out, ends, first = {}, sorted(quarters), {}
    history = {line: reported(facts, line, unit) for line in {point["tag"] for point in quarters.values()}}
    for end, total in trailing(quarters).items():
        window = ends[ends.index(end) - 3:ends.index(end) + 1]
        if not one_basis([quarters[e] for e in window], history):
            for e in window:
                if e not in first:
                    first[e] = as_filed(facts, quarters[e]["tag"], unit, e)[0].get(e)
            if all(first[e] for e in window):
                total = sum(first[e]["value"] for e in window)
        out[end] = total
    return out


def balance(facts, tags, unit):
    """Period end -> balance, newest filing first; tags fill each other's gaps in order."""
    out = {}
    for namespace, names in zip(("us-gaap", "ifrs-full"), tags):
        for tag in names:
            rows = {}
            for row in _rows(facts, tag, namespace, unit):
                if row.get("start") or row.get("form") not in FORMS or row.get("val") is None:
                    continue
                if row["end"] not in rows or row["filed"] > rows[row["end"]]["filed"]:
                    rows[row["end"]] = {"value": float(row["val"]), "filed": row["filed"]}
            out = {**rows, **out}
    return {end: row["value"] for end, row in out.items()}


def trailing(quarters):
    """Trailing twelve months at every quarter end that has four consecutive quarters behind it."""
    out, ends = {}, sorted(quarters)
    for i in range(3, len(ends)):
        window = ends[i - 3:i + 1]
        if all(80 <= (_day(b) - _day(a)).days <= 100 for a, b in zip(window, window[1:])):
            out[ends[i]] = sum(quarters[e]["value"] for e in window)
    return out


def share_events(chart):
    """(date, new shares per old, a split?) for everything Yahoo lists as a split. Spin-offs are listed as odd
    ratios such as 1057:1000; they change the price history, not the share count."""
    events = ((chart or {}).get("events") or {}).get("splits") or {}
    out = []
    for event in events.values():
        up, down = event.get("numerator") or 0, event.get("denominator") or 0
        if up and down and up != down:
            split = up == int(up) and down == int(down) and up < 200 and down < 200
            out.append((datetime.fromtimestamp(event["date"], timezone.utc).date().isoformat(), up / down, split))
    return sorted(out)


def real_splits(chart):
    """Share splits as (date, new shares per old)."""
    return [(day, ratio) for day, ratio, split in share_events(chart) if split]


def share_dates(chart):
    """The last split, and the last day shareholders were handed another business. Older results a share do not fit today's price."""
    splits = real_splits(chart)
    return {"split": {"date": splits[-1][0], "ratio": round(splits[-1][1], 4)} if splits else None,
            "spin_off": max((day for day, _, split in share_events(chart) if not split), default=None)}


def lost_its_splits(found, before, as_of):
    """Yahoo's prices are on today's split basis, with the splits listed beside them. A reply that has lost one would set them against old share counts."""
    last = lambda dates: max(filter(None, ((dates.get("split") or {}).get("date"), dates.get("spin_off"))), default="")  # noqa: E731
    had, has = last(before or {}), last(found)
    if had <= f"{as_of.year - CHART_YEARS}-01-01":      # none before, or it is older than the prices asked for
        return False
    return not has or (_day(had) - _day(has)).days > 10


def plausible(shares):
    """A few filings tag thousands or millions as units. A neighbour a thousand times larger shows it."""
    typical = statistics.median(shares.values()) if shares else 0
    return {end: v for end, v in shares.items() if typical and .05 < v / typical < 20}


def share_counts(facts, splits):
    """(quarters, years) of diluted shares on today's split basis. A filing made before a split uses the old count."""
    return [{end: p["value"] * math.prod(ratio for day, ratio in splits if p["filed"] < day) for end, p in points.items()}
            for points in flow(facts, SHARES, "shares", additive=False)]


def share_series(facts, splits, annual=False):
    """The average diluted shares of each quarter, and of the whole year where its last quarter is not reported."""
    quarters, years = share_counts(facts, splits)
    return plausible(years if annual else {**years, **quarters})


def last_quarters(facts, splits):
    """The shares of each fiscal year's last quarter: four times the year's average, less the other three quarters.

    A filing gives only the whole year's average. Beside the quarters around it, that would read buybacks and new
    shares as a change in the business.
    """
    (quarters, years), out = share_counts(facts, splits), {}
    for end, average in years.items():
        others = [quarters.get(_nearest(quarters, _day(end) - timedelta(days=back))) for back in (91, 182, 273)]
        if end not in quarters and all(others) and .7 < (count := 4 * average - sum(others)) / average < 1.4:
            out[end] = count
    return out


def yahoo_counts(provider, splits):
    """Yahoo's share counts on today's split basis, or the reason there are none.

    It restated Aena's older counts after a split but not Brookfield's, where the new shares start with the quarter
    before the split: that report came out after it. So the old basis ends where the count jumps by about the split's
    own ratio. Without such a jump, and without a count from after the split, no one can tell which basis it is.
    """
    counts = {end: count for end, count in ((provider or {}).get("points", {}).get("shares") or {}).items() if count > 0}
    for day, ratio in splits:
        ends, since = sorted(counts), (_day(day) - timedelta(days=730)).isoformat()
        jumps = {end: counts[after] / counts[end] for end, after in zip(ends, ends[1:]) if end < day and after > since}
        last = min(jumps, key=lambda end: abs(math.log(jumps[end] / ratio)), default=None)
        if last and abs(math.log(jumps[last] / ratio)) < abs(math.log(jumps[last])):
            counts.update({end: counts[end] * ratio for end in ends if end <= last})
        elif ends and ends[-1] < day:
            return {}, f"No per-share figures until its next report: the shares were split on {spelled(day)}, and the last count is from before that."
    return plausible(counts), None


def price_currency(chart):
    """(currency, scale). London quotes in pence."""
    unit = ((chart or {}).get("meta") or {}).get("currency")
    return ("GBP", .01) if unit in ("GBp", "GBX") else (unit, 1.0)


def monthly_closes(chart):
    """Month -> close, on today's split basis and in whole currency units, from a monthly price series."""
    stamps = (chart or {}).get("timestamp") or []
    closes = ((((chart or {}).get("indicators") or {}).get("quote") or [{}])[0]).get("close") or []
    scale, out = price_currency(chart)[1], {}
    for stamp, close in zip(stamps, closes):
        if close and math.isfinite(close) and close > 0:
            out[(datetime.fromtimestamp(stamp, timezone.utc) + timedelta(hours=12)).strftime("%Y-%m")] = float(close) * scale
    return out


def multiple_range(cash_ps, closes, fx, as_of, *, annual=False, years=10):
    """Price over trailing owner cash a share at each month end, using only reports already out."""
    lag = 75 if annual else 45
    known = sorted((_day(end) + timedelta(days=lag), value) for end, value in cash_ps.items())
    start = f"{as_of.year - years}-{as_of.month:02d}"
    out = []
    for month, close in sorted(closes.items()):
        if month < start:
            continue
        year, month_number = map(int, month.split("-"))
        month_end = min(date(year + month_number // 12, month_number % 12 + 1, 1) - timedelta(days=1), as_of)
        cash = [(day, v) for day, v in known if day <= month_end]
        if not cash or (month_end - cash[-1][0]).days > (400 if annual else 200) or cash[-1][1] <= 0:
            continue
        rate = 1.0 if fx is None else fx.get(month)
        if rate:
            out.append((month, close / (cash[-1][1] * rate)))
    if not out or out[-1][0] < f"{as_of.year - (as_of.month == 1)}-{(as_of.month - 2) % 12 + 1:02d}":
        return None
    values = sorted(v for _, v in out)
    # A short history has a price today but no range worth calling its own.
    if len(values) < 36:
        return {"now": out[-1][1], "median": None, "low": None, "high": None, "months": len(values)}
    pick = lambda q: values[min(len(values) - 1, int(q * len(values)))]  # noqa: E731
    return {"now": out[-1][1], "median": statistics.median(values), "low": pick(.2), "high": pick(.8), "months": len(values)}


def growth_rate(series, end, years):
    """Compound growth a year over ``years`` to ``end``; None if either end is not positive."""
    if end not in series:
        return None
    start = _nearest(series, _day(end) - timedelta(days=round(365.25 * years)), 35)
    if not start or series[start] <= 0 or series[end] <= 0:
        return None
    return ((series[end] / series[start]) ** (1 / years) - 1) * 100


def year_over_year(source, end):
    prior = _nearest(source, _day(end) - timedelta(days=365))
    return (source[end] / source[prior] - 1) * 100 if prior and source[prior] > 0 else None


def momentum(revenue_q, revenue_t, annual, then=None):
    """Year-over-year growth now against a year ago, in points. Two quarters are averaged.
    ``then`` gives the figures as filed at a period end, so last year's growth is the one reported last year."""
    source = revenue_t if annual else {e: p["value"] for e, p in revenue_q.items()}
    ends = sorted(source)
    if len(ends) < 3:
        return None
    now_ends = ends[-1:] if annual else ends[-2:]
    now = [year_over_year(source, e) for e in now_ends]
    before = []
    for prior in (_nearest(source, _day(e) - timedelta(days=365)) for e in now_ends):
        filed = then(prior) if prior and then else {}
        growth = year_over_year(filed, prior) if prior in filed else None
        before.append(year_over_year(source, prior) if prior and growth is None else growth)
    if any(v is None for v in now + before):
        return None
    return change_in_growth(statistics.fmean(now), statistics.fmean(before), ends[-1],
                            "fiscal year against the year before" if annual else "last two quarters against the same two a year ago")


def change_in_growth(latest, earlier, period, basis):
    change = latest - earlier
    word = "steady" if abs(change) < STEADY else "speeding up" if change > 0 else "slowing"
    return {"latest_pct": latest, "year_ago_pct": earlier, "change_points": change, "word": word, "period": period, "basis": basis}


def capital(balances, end, *, platform=False):
    """Money tied up in the business: equity plus debt less cash. None unless every part is reported."""
    def at(name):
        rows = balances.get(name) or {}
        found = _nearest(rows, _day(end), 10)
        return rows[found] if found else None
    equity, cash = at("equity"), at("cash")
    if equity is None or cash is None:
        return None
    long, current, short, total = at("debt_long"), at("debt_current"), at("debt_short"), at("debt_total")
    if long is not None:
        debt = long + (current or 0) + (short or 0)
    elif total is not None:
        debt = total + (short or 0)
    else:
        debt = (current or 0) + (short or 0)
    liquid = cash + (at("investments") or 0)
    whole = equity + debt - liquid - ((at("stakes") or 0) if platform else 0)
    bought = (at("goodwill") or 0) + (at("intangibles") or 0)
    return {"total": whole, "organic": whole - bought, "debt": debt, "cash": liquid, "bought": bought}


CHIEF = r"(?:chief financial officer|principal financial officer)"
LEAVE = r"(?:resign\w*|retire\w*|depart\w*|step(?:ping|ped|s)? down|terminat\w*|leav(?:e|es|ing)|ceas\w*|transition\w*)"
ARRIVE = r"(?:appoint\w*|elect\w*|nam(?:e|ed|ing)|promot\w*|succeed\w*|assum\w*|becom\w*|join\w*)"
ROLE = r"(?:as|to be|to the (?:role|position|office) of|the (?:role|position|office) of|new|next)\s+(?:[\w'’]+\s+){0,7}?"
MOVES = (rf"{LEAVE}[^.;]{{0,120}}?{ROLE}{CHIEF}", rf"{CHIEF}[^.;]{{0,80}}?\b{LEAVE}", rf"{ARRIVE}[^.;]{{0,140}}?{ROLE}{CHIEF}",
         rf"succe(?:ed|ssor)\w*[^.;]{{0,80}}?{CHIEF}")
# A new director's past jobs are not news about this company.
PAST_JOB = r"prior to|previously|earlier in|\bserved\b|\bheld\b|from (?:19|20)\d\d to"
NEWS = r"\b(?:will|effective|notified|announced|appointed|elected|resign\w*|retire\w*|terminat\w*)\b"


def names_finance_chief(raw):
    """Does item 5.02 say the finance chief is leaving or being replaced? Signature blocks do not count."""
    text = re.sub(r"<[^>]+>", " ", raw)
    text = re.sub(r"&#?\w+;", " ", text)
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"\b(Mr|Ms|Mrs|Dr|Inc|Jr|Sr|Co|Corp|[A-Z])\.", r"\1", text)
    found = re.search(r"item\s*5\.02", text, re.IGNORECASE)
    if not found:
        return False
    body = re.split(r"item\s*(?:7\.01|8\.01|9\.01)|signatures?\b", text[found.end():], flags=re.IGNORECASE)[0]
    news = [s for s in re.split(r"(?<=[.;])\s", body)
            if re.search(NEWS, s, re.IGNORECASE) or not re.search(PAST_JOB, s, re.IGNORECASE)]
    return any(re.search(move, s.replace("eputy Chief", "eputy"), re.IGNORECASE) for s in news for move in MOVES)


def finance_chief_change(submissions, read, as_of, days=365):
    """The newest 8-K of the last year that reports a finance chief leaving or arriving."""
    recent = ((submissions or {}).get("filings") or {}).get("recent") or {}
    since = (as_of - timedelta(days=days)).isoformat()
    cik = str((submissions or {}).get("cik") or "").lstrip("0")
    for i, form in enumerate(recent.get("form") or []):
        if form != "8-K" or "5.02" not in str(recent["items"][i]) or not since <= recent["filingDate"][i] <= as_of.isoformat():
            continue
        url = (f"https://www.sec.gov/Archives/edgar/data/{cik}/{recent['accessionNumber'][i].replace('-', '')}/"
               f"{recent['primaryDocument'][i]}")
        text = read(url)
        if text and names_finance_chief(text):
            return {"filed": recent["filingDate"][i], "url": url}
    return None


def newest_report(submissions, as_of):
    """The latest quarterly or annual report on file: what a model has to be at least as new as."""
    recent = ((submissions or {}).get("filings") or {}).get("recent") or {}
    rows = [(recent["reportDate"][i], recent["filingDate"][i], form) for i, form in enumerate(recent.get("form") or [])
            if form in FORMS and recent["reportDate"][i] and recent["filingDate"][i] <= as_of.isoformat()]
    period, filed, form = max(rows, default=(None, None, None))
    return {"period": period, "filed": filed, "form": form} if period else None


def rounded(value, digits=1):
    return None if value is None or not math.isfinite(value) else round(value, digits)


def with_years(found, years):
    """A year the company reported as a whole counts too when it is newer than any four quarters that add up.

    S&P's reports left Mobility out of nine months of 2026 but not out of the six before them, so the third quarter
    cannot be worked out until those six months are reported again. The annual report comes half a year sooner."""
    return {**{end: point["value"] for end, point in years.items() if end > max(found, default="")}, **found}


def from_filings(ticker, facts, chart, fx, submissions, read, as_of, provider=None):
    """All measures for one SEC filer."""
    unit = reporting_currency(facts)
    if not unit:
        return None
    tags = {**FLOWS, "revenue": REVENUE.get(ticker, FLOWS["revenue"])}
    lines = {name: flow(facts, tags[name], unit, renamed=name in RENAMED) for name in FLOWS}
    balances = {name: balance(facts, names, unit) for name, names in BALANCES.items()}
    anchor = "net_income" if ticker in {*EARNERS, *HOLDINGS} else "ocf"
    annual = len(trailing(lines[anchor][0])) < 5
    series = {name: ({e: p["value"] for e, p in years.items()} if annual else with_years(totals(facts, unit, quarters), years))
              for name, (quarters, years) in lines.items()}
    if ticker not in ASSET_BUYERS:
        series["capex"] = {e: abs(v) + abs(series["software"].get(e, 0)) for e, v in series["capex"].items()
                           if not dropped(series["software"], e, series["ocf"])}
    if ticker in ASSET_BUYERS:
        bought = [flow(facts, (names + (["PaymentsToAcquireMineralRights"] if name == "royalty_purchases" else []), []), unit)
                  for name, names in ASSET_PURCHASE_TAGS.items()]
        added = [({e: p["value"] for e, p in y.items()} if annual else trailing(q)) for q, y in bought]
        series["asset_purchases"] = {e: sum(p.get(e, 0) for p in added) for e in set().union(*added)} if any(added) else {}
    shares, share_basis = share_series(facts, real_splits(chart), annual), "diluted average"
    counted, unsure = yahoo_counts(provider, real_splits(chart))
    if not shares:
        shares, share_basis = counted, PERIOD_END
    elif ticker in HOLDINGS:
        shares = {**{e: v for e, v in counted.items() if e < min(shares)}, **shares}
    shares = {end: count * SHARE_CLASS.get(ticker, 1) for end, count in shares.items()}
    sales = lines["revenue"][annual]
    growth = momentum(lines["revenue"][0], series["revenue"], annual,
                      lambda end: {e: p["value"] for e, p in as_filed(facts, sales[end]["tag"], unit, end)[annual].items()})
    newest, later = newest_report(submissions, as_of), None
    if annual and provider and provider["currency"] == unit:
        later = newer_year(ticker, series, balances, provider)
        if later:
            growth = provider_growth(provider, growth)
            if not newest or (_day(later) - _day(newest["period"])).days > SAME_END:
                newest = {"period": later, "filed": None, "form": "interim"}
            if (near := _nearest(counted, _day(later), 10)):
                shares = {**shares, near: counted[near]}
    source = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{int(facts['cik']):010d}.json"
    row = compute(ticker, series, balances, shares, chart, fx, as_of, annual=annual and not later, currency=unit, share_basis=share_basis,
                  growth=growth, source=source, newest=newest, mixed=bool(later),
                  closing={end: count * SHARE_CLASS.get(ticker, 1) for end, count in last_quarters(facts, real_splits(chart)).items()},
                  filed=max((p["filed"] for q, y in lines.values() for p in [*q.values(), *y.values()]), default=None),
                  chief=finance_chief_change(submissions, read, as_of) if read else None,
                  no_shares=unsure if later or share_basis == PERIOD_END else None)
    if row and later:
        row["newer_source"] = "https://finance.yahoo.com/quote/" + urllib.parse.quote(SYMBOLS.get(ticker, ticker)) + "/financials/"
    return row


def newer_year(ticker, series, balances, provider):
    """Add Yahoo's last twelve months to a company whose SEC data is annual. Returns that period end, if newer."""
    last = provider["trailing"]
    end, filed = max(last.get("ocf") or {}, default=None), max(series["ocf"], default=None)
    if not end or (filed and (_day(end) - _day(filed)).days <= SAME_END):
        return None
    for name in FLOWS:
        value = (last.get(name) or {}).get(end)
        if name == "rent" and series["rent"]:                # Yahoo has no line for it, so the last full year stands in
            series["rent"] = {**series["rent"], end: series["rent"][max(series["rent"])]}
        if value is None:
            continue
        if name == "capex" and ticker in ASSET_BUYERS:       # it holds the royalties they bought
            series["asset_purchases"] = {**(series.get("asset_purchases") or {}), end: abs(value)}
            continue
        series[name] = {**series[name], end: abs(value) if name in PAID_OUT | {"sbc"} else value}
    for name in ("equity", "debt_total", "cash", "goodwill"):
        value = (provider["points"].get(name) or {}).get(end)
        if value is not None:
            balances[name] = {**balances[name], end: value}
    return end


def provider_growth(provider, yearly_growth):
    """Growth in the last quarter against the last fiscal year, for companies with too few quarters to do better."""
    quarters = provider["quarterly"].get("revenue") or {}
    quarter = max(quarters, default=None)
    if not quarter or not yearly_growth or quarter <= yearly_growth["period"]:
        return yearly_growth
    latest = year_over_year(quarters, quarter)
    if latest is None:
        return yearly_growth
    return change_in_growth(latest, yearly_growth["latest_pct"], quarter, "last quarter against the last fiscal year")


def parse_provider(payload, as_of):
    """Yahoo's copy of the accounts: field -> {period end: value}, for years, quarters and the last twelve months."""
    out = {"currency": None, "annual": {}, "trailing": {}, "quarterly": {}}
    for result in ((payload or {}).get("timeseries") or {}).get("result") or []:
        for kind in ("annual", "trailing", "quarterly"):
            for name, field in PROVIDER.items():
                for row in result.get(kind + field) or []:
                    value = ((row or {}).get("reportedValue") or {}).get("raw")
                    if not isinstance(value, (int, float)) or not row.get("asOfDate") or row["asOfDate"] > as_of.isoformat():
                        continue
                    out[kind].setdefault(name, {})[row["asOfDate"]] = float(value)
                    if name in ("ocf", "equity") and row.get("currencyCode"):
                        out["currency"] = row["currencyCode"]
    if not out["currency"]:
        return None
    out["points"] = {name: {**out["annual"].get(name, {}), **out["quarterly"].get(name, {})} for name in PROVIDER}
    return out


def from_provider(ticker, provider, chart, fx, as_of, source):
    """Measures for a company outside the SEC: fiscal years, then the last twelve months if they are newer."""
    years, last = provider["annual"], provider["trailing"]
    anchor = "net_income" if ticker in EARNERS else "ocf"
    ocf_years, ocf_last = sorted(years.get(anchor) or {}), sorted(last.get(anchor) or {})
    if not ocf_years:
        return None
    end = ocf_last[-1] if ocf_last and ocf_last[-1] > ocf_years[-1] else ocf_years[-1]
    newer = end != ocf_years[-1]
    series = {}
    for name in FLOWS:
        rows = dict(years.get(name) or {})
        if newer and end in (last.get(name) or {}):
            rows[end] = last[name][end]
        series[name] = {e: abs(v) if name in PAID_OUT else v for e, v in rows.items()}
    balances = {name: provider["points"].get(name) or {} for name in ("equity", "debt_total", "cash", "goodwill")}
    balances["owners_equity"] = balances["equity"]
    growth = provider_growth(provider, momentum({}, years.get("revenue") or {}, True))
    series["rent"] = rent_due(provider["points"].get("rent_due") or {}, series["ocf"])
    # Yahoo's capital spending includes the royalties and land these companies buy.
    if ticker in ASSET_BUYERS:
        series["asset_purchases"], series["capex"] = series["capex"], {}
    counted, unsure = yahoo_counts(provider, real_splits(chart))
    return compute(ticker, series, balances, counted, chart, fx, as_of, annual=not newer,
                   currency=provider["currency"], share_basis=PERIOD_END, growth=growth, source=source,
                   filed=None, newest={"period": end, "filed": None, "form": None}, chief=None, mixed=newer, no_shares=unsure)


def rent_due(points, ends):
    """The lease payments due within a year, from the last balance sheet up to each period end."""
    found = {end: [e for e in points if 0 <= (_day(end) - _day(e)).days <= 370] for end in ends}
    return {end: abs(points[max(dates)]) for end, dates in found.items() if dates}


def count_at(shares, end, basis):
    """Shares for a period. Yahoo's counts come once a year, so the last one before the period end will do."""
    near = _nearest(shares, _day(end), 35)
    if near:
        return shares[near]
    if basis != PERIOD_END:
        return None
    earlier = [e for e in shares if 0 <= (_day(end) - _day(e)).days <= 370]
    return shares[max(earlier)] if earlier else None


def dropped(rows, end, ocf):
    """A cost the company reported before but not for this period. It is unknown, not zero, unless it was small or has long been gone."""
    last = max((e for e in rows if e < end), default=None)
    return (end not in rows and last is not None and abs(rows[last]) > SMALL_COST * abs(ocf.get(last) or 0)
            and (_day(end) - _day(last)).days <= ENDED_DAYS)


def owner_cash(ticker, series):
    """What the owners could take out: cash from operations less upkeep, rent on long leases and stock pay."""
    if ticker in NO_CASH_MEASURE:
        return {}
    if ticker in EARNERS:
        return dict(series["net_income"])
    if ticker in CLEARERS:
        return {e: v + series["da"][e] - abs(series["capex"][e]) for e, v in series["net_income"].items() if e in series["da"] and e in series["capex"]}
    out = {}
    for e, ocf in series["ocf"].items():
        capex = series["capex"].get(e)
        if ticker in PLATFORMS and capex is not None:
            if series["da"].get(e) is None:
                continue
            capex = min(abs(capex), abs(series["da"][e]))
        if capex is None and ticker not in ASSET_BUYERS | {"PBT", "DRR.AX"}:       # trusts and royalty holders without plant
            continue
        # Stock pay is a cost paid in shares. Where none is reported the page says that none was taken off.
        if dropped(series["sbc"], e, series["ocf"]):
            continue
        out[e] = ocf - abs(capex or 0) - abs(series["sbc"].get(e, 0)) - abs((series.get("rent") or {}).get(e, 0))
    return out


def compute(ticker, series, balances, shares, chart, fx, as_of, *, annual, currency, share_basis, growth, source, filed, newest, chief, mixed=False, no_shares=None, closing=None):
    cash = owner_cash(ticker, series)
    ends = sorted(cash) or sorted(set(series["net_income"]) | set(balances.get("owners_equity") or {}))
    if not ends:
        return None
    end = ends[-1]
    # A twelve-month figure beside fiscal years has no neighbour exactly three years back.
    slack = 200 if mixed else 20
    no_shares = UNCLEAR_SHARES.get(ticker) or no_shares
    if no_shares:
        shares = {}
    share_at = {e: count for e in {*cash, end, *(balances.get("owners_equity") or {})} if (count := count_at(shares, e, share_basis))}
    per_share = {e: cash[e] / share_at[e] for e in cash if share_at.get(e)}
    now = lambda name: series[name].get(end)  # noqa: E731
    tax = now("tax") / now("pretax") if now("tax") is not None and (now("pretax") or 0) > 0 else None
    rate = min(max(tax, .10), .35) if tax is not None else .25

    def after_tax(at):
        value = series["operating_income"].get(at)
        return None if value is None else value * (1 - rate)
    judged = ticker not in NO_CASH_MEASURE and ticker not in EARNERS
    start = _nearest(series["operating_income"], _day(end) - timedelta(days=1096), slack) if judged else None
    held = capital(balances, end, platform=ticker in PLATFORMS) if judged else None
    before = capital(balances, start, platform=ticker in PLATFORMS) if start else None
    new_capital = None
    if held and before and before["total"] > 0 and after_tax(end) is not None:
        gain = after_tax(end) - after_tax(start)
        added, organic = held["total"] - before["total"], held["organic"] - before["organic"]
        small = .02 * abs(held["total"])
        new_capital = {"from": start, "to": end, "profit_added_m": gain / 1e6, "capital_added_m": added / 1e6,
                       "pct": rounded(gain / added * 100) if added > small else None,
                       "without_acquisitions_pct": rounded(gain / organic * 100) if organic > small and held["bought"] else None,
                       "note": None if added > small else "Profit rose without new capital" if gain > 0 else "Neither profit nor capital grew"}
    share_now = share_at.get(end)
    year_ago, three_ago = _nearest(shares, _day(end) - timedelta(days=365)), _nearest(shares, _day(end) - timedelta(days=1096), slack)
    three_years = (_day(end) - _day(three_ago)).days / 365.25 if three_ago else None
    paid = {name: abs(now(name)) if now(name) is not None else None for name in ("dividends", "buybacks", "acquisitions")}
    revenue = now("revenue")

    def pace(rows, years):
        if not mixed:
            return growth_rate(rows, end, years)
        begin = _nearest(rows, _day(end) - timedelta(days=round(365.25 * years)), slack)
        if end not in rows or not begin or rows[begin] <= 0 or rows[end] <= 0:
            return None
        return ((rows[end] / rows[begin]) ** (365.25 / (_day(end) - _day(begin)).days) - 1) * 100

    def pace_of_cash(years):
        rate = pace(per_share, years)
        return rate if rate is None or rate <= MOST_GROWTH else None      # it grew from next to nothing
    out = {
        "period": end, "filed": filed, "newest_report": newest, "basis": "fiscal year" if annual else "last twelve months", "currency": currency,
        "source": source,
        "growth": growth if ticker != "BN" else None,       # its revenue is mostly other people's
        "return_on_new_capital": new_capital,
        "return_on_capital_pct": rounded(after_tax(end) / held["total"] * 100) if held and held["total"] > 0 and after_tax(end) is not None else None,
        "shares": {"count_m": rounded(share_now / 1e6, 2) if share_now else None, "basis": share_basis if share_now else None,
                   "one_year_pct": rounded((share_now / shares[year_ago] - 1) * 100, 2) if share_now and year_ago else None,
                   "three_year_pct_a_year": rounded(((share_now / shares[three_ago]) ** (1 / three_years) - 1) * 100, 2) if share_now and three_ago else None},
        "cash": {"after_stock_pay_m": rounded(cash[end] / 1e6) if end in cash else None,
                 "a_share": rounded(per_share.get(end), 3),
                 "stock_pay_reported": end in series["sbc"] if judged and end in cash and ticker not in CLEARERS else None,   # net income holds it
                 "rent_m": rounded(abs(series["rent"][end]) / 1e6) if judged and end in cash and (series.get("rent") or {}).get(end) else None,
                 "three_year_pct_a_year": rounded(pace_of_cash(3)),
                 "five_year_pct_a_year": rounded(pace_of_cash(5)),
                 "stock_pay_pct_of_revenue": rounded(abs(now("sbc")) / revenue * 100) if now("sbc") is not None and revenue else None,
                 "capex_pct_of_revenue": rounded(abs(now("capex")) / revenue * 100) if now("capex") is not None and revenue else None,
                 "after_all_spending_m": rounded((series["ocf"][end] - abs(series["capex"][end]) - abs(series["sbc"].get(end, 0))) / 1e6)
                 if ticker in PLATFORMS and end in series["ocf"] and end in series["capex"] else None,
                 "note": NO_CASH_MEASURE.get(ticker) or no_shares or CASH_NOTE.get(ticker)
                 or ("Upkeep is not reported apart from purchases, so none is deducted." if ticker in ASSET_BUYERS and now("capex") is None else None)},
        "revenue": {"m": rounded(revenue / 1e6) if revenue else None,
                    "three_year_pct_a_year": rounded(pace(series["revenue"], 3)),
                    "five_year_pct_a_year": rounded(pace(series["revenue"], 5)),
                    "ten_year_pct_a_year": rounded(pace(series["revenue"], 10))},
        "margin": {"operating_pct": rounded(now("operating_income") / revenue * 100) if judged and now("operating_income") is not None and revenue else None,
                   "three_years_ago_pct": rounded(series["operating_income"][start] / series["revenue"][start] * 100)
                   if start and series["revenue"].get(start) else None},
        "uses": {**{f"{name}_m": rounded(value / 1e6) if value is not None else None for name, value in paid.items()},
                 "asset_purchases_m": rounded(series["asset_purchases"].get(end, 0) / 1e6) if series.get("asset_purchases") else None},
        "net_debt_m": rounded((held["debt"] - held["cash"]) / 1e6) if held else None,
        "multiple": multiple_range(per_share, monthly_closes(chart), fx, as_of, annual=annual or mixed),
        "book": None,
        "trail": trail(cash, series["revenue"], {e: (closing or {}).get(e) or count for e, count in share_at.items()}, end),
        "fx": {"from": currency, "to": price_currency(chart)[0], "rate": rounded(fx[max(fx)], 5), "month": max(fx)} if fx else None,
    }
    multiple = out["multiple"]
    # Cash struck before growth spending cannot be read this way: that growth has to be paid for.
    implied = growth_in_price(multiple["now"]) if multiple and ticker not in PLATFORMS else None
    out["growth_in_price_pct"] = rounded(implied)
    if ticker in HOLDINGS:
        out["book"] = book_value(balances["owners_equity"], share_at, monthly_closes(chart), as_of)
    for name in ("multiple", "growth", "return_on_new_capital"):
        if out[name]:
            out[name] = {k: rounded(v) if isinstance(v, float) else v for k, v in out[name].items()}
    out["warnings"] = warnings(out, chief)
    return out


def trail(cash, revenue, shares, end):
    """Cash and sales a share over twelve months at each recent period end, oldest first and on today's split basis."""
    ends = [e for e in sorted(cash) if shares.get(e) and e <= end and (_day(end) - _day(e)).days <= TRAIL_DAYS]
    return [{"period": e, "cash_a_share": rounded(cash[e] / shares[e], 4), "sales_a_share": rounded(revenue[e] / shares[e], 4) if e in revenue else None} for e in ends]


def keep_trail(row, before, split):
    """Add the period ends published before that this read no longer gives. Yahoo has only the last twelve months, so
    without this a company outside the SEC would lose the point its model starts from with the next report."""
    if not before or row["currency"] != before.get("currency") or split and split["date"] > (before.get("read_on") or ""):
        return row["trail"]
    have = {p["period"] for p in row["trail"]}
    kept = [p for p in before.get("trail") or [] if p["period"] < row["period"] and p["period"] not in have
            and (_day(row["period"]) - _day(p["period"])).days <= TRAIL_DAYS]
    return sorted([*row["trail"], *kept], key=lambda p: p["period"])


def book_value(equity, share_at, closes, as_of):
    """Book value a share, how fast it has grown, and what the market pays for it."""
    a_share = {e: v / share_at[e] for e, v in equity.items() if share_at.get(e) and v > 0}
    if not a_share or not closes:
        return None
    end = max(a_share)
    return {"period": end, "a_share": rounded(a_share[end], 2), "price_to_book": rounded(closes[max(closes)] / a_share[end], 2),
            "three_year_pct_a_year": rounded(growth_rate(a_share, end, 3)), "five_year_pct_a_year": rounded(growth_rate(a_share, end, 5))}


def warnings(m, chief):
    """Plain checks that investors we read say they missed. Each one is a prompt to look, not a verdict."""
    out = []
    if chief:
        out.append({"code": "finance_chief", "text": "Finance chief changing", "date": chief["filed"], "url": chief["url"]})
    margin = m["margin"]
    if margin["operating_pct"] is not None and margin["three_years_ago_pct"] is not None and margin["operating_pct"] < margin["three_years_ago_pct"] - 3:
        out.append({"code": "margin", "text": f"Operating margin down {margin['three_years_ago_pct'] - margin['operating_pct']:.0f} points in three years", "date": m["period"]})
    if (m["shares"]["one_year_pct"] or 0) > 2:
        out.append({"code": "dilution", "text": f"Share count up {m['shares']['one_year_pct']:.1f}% in a year", "date": m["period"]})
    capital_ = m["return_on_new_capital"]
    if capital_ and capital_["profit_added_m"] < 0 < capital_["capital_added_m"]:
        out.append({"code": "capital", "text": "More capital, less profit than three years ago", "date": m["period"]})
    multiple, buybacks = m["multiple"], m["uses"]["buybacks_m"]
    cash = m["cash"]["after_stock_pay_m"]
    if multiple and multiple["high"] and buybacks and cash and cash > 0 and multiple["now"] > multiple["high"] and buybacks > .5 * cash:
        out.append({"code": "dear_buybacks", "text": "Most cash spent on buybacks at a high price for this stock", "date": m["period"]})
    return out


def chart_url(symbol, as_of, years=CHART_YEARS):
    begin = int(datetime(as_of.year - years, 1, 1, tzinfo=timezone.utc).timestamp())
    stop = int(datetime.combine(as_of + timedelta(days=1), datetime.min.time(), timezone.utc).timestamp())
    # range=max would return quarterly points for a long history, so the dates are explicit.
    return (f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol, safe='')}"
            f"?period1={begin}&period2={stop}&interval=1mo&events=div%2Csplits")


def provider_url(symbol, as_of):
    types = ",".join(kind + field for kind in ("annual", "trailing", "quarterly") for field in PROVIDER.values())
    stop = int(datetime.combine(as_of + timedelta(days=1), datetime.min.time(), timezone.utc).timestamp())
    return ("https://query1.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/"
            f"{urllib.parse.quote(symbol, safe='')}?type={types}&period1=1262304000&period2={stop}")


def get_json(url):
    """Three tries. Yahoo needs a browser's name; nothing about us belongs in the request."""
    for attempt in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=30) as response:
                return json.load(response)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)


class Reader:
    """Fetches each address once a run. ``cache`` keeps the raw replies for tests and repeat runs."""

    def __init__(self, cache=None):
        from sec_client import SecClient
        self.sec, self.cache, self.charts = SecClient(max_attempts=3), Path(cache) if cache else None, {}

    def _through(self, name, fetch):
        path = self.cache / name if self.cache else None
        if path and path.is_file():
            return json.loads(path.read_text(encoding="utf-8"))
        value = fetch()
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(value), encoding="utf-8")
        return value

    def facts(self, ticker, cik):
        def fetch():
            try:
                return self.sec.get_json(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json")
            except urllib.error.HTTPError as exc:
                if exc.code == 404:     # registered with the SEC, but it files no figures there
                    return {}
                raise
        return self._through(f"{ticker}.facts.json", fetch)

    def submissions(self, ticker, cik):
        return self._through(f"{ticker}.subs.json", lambda: self.sec.get_json(f"https://data.sec.gov/submissions/CIK{cik:010d}.json"))

    def filing(self, url):
        name = "doc_" + re.sub(r"\W+", "_", url.split("/data/")[-1])[:120] + ".json"
        return self._through(name, lambda: self.sec.get_bytes(url).decode("utf-8", "replace"))

    def _yahoo(self, url):
        time.sleep(.2)
        return get_json(url)

    def chart(self, name, symbol, as_of):
        if name not in self.charts:
            reply = self._through(f"{name}.px.json", lambda: self._yahoo(chart_url(symbol, as_of)))
            self.charts[name] = reply["chart"]["result"][0]
        return self.charts[name]

    def provider(self, ticker, symbol, as_of):
        return parse_provider(self._through(f"{ticker}.ts.json", lambda: self._yahoo(provider_url(symbol, as_of))), as_of)

    def exchange_rate(self, reports, priced, as_of):
        """Month -> price currency per unit of the accounts' currency. None when they are the same."""
        if reports == priced:
            return None
        rates = monthly_closes(self.chart(reports + priced, f"{reports}{priced}=X", as_of))
        before, last = [None, None, *(rates[month] for month in sorted(rates))][-2:]
        if before and not 1 / FX_LEAP < last / before < FX_LEAP:
            raise ValueError(f"the {reports}{priced} rate leaps from {before:.4g} last month to {last:.4g}")
        return rates


def measure(ticker, cik, reader, as_of):
    if ticker in UNREADABLE:
        raise Unusable(UNREADABLE[ticker])
    symbol = SYMBOLS.get(ticker, ticker)
    chart = reader.chart(ticker, symbol, as_of)
    priced = price_currency(chart)[0]
    if cik:
        facts = reader.facts(ticker, cik)
        currency = reporting_currency(facts)
        if currency:
            ocf_quarters = flow(facts, FLOWS["ocf"], currency)[0]
            gaps = ticker in HOLDINGS or not any(flow(facts, SHARES, "shares", additive=False)) or len(trailing(ocf_quarters)) < 5
            return from_filings(ticker, facts, chart, reader.exchange_rate(currency, priced, as_of), reader.submissions(ticker, cik),
                                reader.filing, as_of, reader.provider(ticker, symbol, as_of) if gaps else None)
    provider = reader.provider(ticker, symbol, as_of)
    if not provider:
        return None
    return from_provider(ticker, provider, chart, reader.exchange_rate(provider["currency"], priced, as_of), as_of,
                         f"https://finance.yahoo.com/quote/{urllib.parse.quote(symbol)}/financials/")


def from_stored_report(ticker, chart, as_of):
    """Book value for FRMO, which files with neither the SEC nor Yahoo's data vendor."""
    path = STORE / f"{ticker}.json"
    facts = [f for f in (json.loads(path.read_text(encoding="utf-8")).get("facts") or [] if path.is_file() else []) if f.get("source_kind") == "primary"]
    pick = lambda field: {f["period"]: float(f["value"]) for f in facts if f["field"] == field}  # noqa: E731
    if not pick("equity") or not pick("shares"):
        return None
    empty = {name: {} for name in FLOWS}
    source = next(f["source_url"] for f in facts if f["field"] == "equity")
    return compute(ticker, {**empty, "net_income": pick("net_income")}, {"owners_equity": pick("equity")}, pick("shares"), chart, None, as_of,
                   annual=True, currency="USD", share_basis="outstanding", growth=None, source=source, filed=None,
                   newest={"period": max(pick("equity")), "filed": None, "form": None}, chief=None)


def ciks(registry):
    found = {ticker: ((row or {}).get("download") or {}).get("cik") for ticker, row in (registry.get("holdings") or {}).items()}
    return {ticker: int(cik) for ticker, cik in found.items() if cik}


def business_figures(as_of):
    """Figures only this kind of business has, in the order the watchlist lists them."""
    watched, out = json.loads(WATCHLIST.read_text(encoding="utf-8")), {}
    for ticker in watched["tickers"]:
        # Points with a source_kind come from the accounts, which the measures above already cover.
        points = [p for p in (load_ticker_store(ticker) or {}).get("points") or [] if not p.get("source_kind")]
        found = [own_measure([p for p in points if p["kpi"] == kpi], as_of) for kpi in watched["issuers"][ticker].get("kpi_ids") or []]
        if any(found):
            out[ticker] = [row for row in found if row][:MOST_FIGURES]
    return out


def business_or_last(as_of, listed, previous):
    """Each company's own figures, or the last published ones while the store lacks them or has only older ones.

    That is so for a night after a new reader is merged, until the collector has read the
    results. A store that is really lost stays short, and after KEEP_DAYS the run fails.
    """
    found, kept = business_figures(as_of), {}
    since = previous.get("business_kept") or {}
    for ticker, rows in (previous.get("business") or {}).items():
        have = {row["id"]: row["ends"] for row in found.get(ticker) or []}
        behind = not have or any(row["ends"] > have.get(row["id"], row["ends"]) for row in rows)
        day = since.get(ticker) or as_of.isoformat()
        if ticker in listed and behind and (as_of - _day(day)).days <= KEEP_DAYS:
            found[ticker], kept[ticker] = rows, day
    return found, kept


def lost_its_rent(row, before, as_of):
    """A reply that drops last time's rent would show too much cash. Believe it only after a full quarter, or when the rent was next to nothing."""
    had = (before or {}).get("cash") or {}
    if (row.get("cash") or {}).get("rent_m") or (had.get("rent_m") or 0) <= SMALL_COST * abs(had.get("after_stock_pay_m") or 0):
        return False
    return (as_of - _day(before["read_on"])).days <= 100


def collect(as_of, reader, tickers=None, previous=None):
    listed = {c["ticker"]: c for c in json.loads(ROSTER.read_text(encoding="utf-8"))["companies"]}
    known = ciks(json.loads(REGISTRY.read_text(encoding="utf-8")))
    old, old_errors, old_events = ((previous or {}).get(key) or {} for key in ("companies", "errors", "events"))
    companies, errors, events = {}, {}, {}
    for ticker, listing in listed.items():
        if tickers and ticker not in tickers:
            for was, now in ((old, companies), (old_errors, errors), (old_events, events)):
                if ticker in was:
                    now[ticker] = was[ticker]
            continue
        # Read apart from the accounts: a company whose accounts are of no use can have a model, and can split its shares.
        unread = None
        try:
            dates = share_dates(reader.chart(ticker, SYMBOLS.get(ticker, ticker), as_of))
            if lost_its_splits(dates, old_events.get(ticker), as_of):
                raise ValueError("today's prices leave out a split or spin-off they had before")
            events[ticker] = {**dates, "read_on": as_of.isoformat()}
        except Exception as exc:
            unread = exc
            if ticker in old_events:
                events[ticker] = old_events[ticker]
        try:
            row = measure(ticker, known.get(ticker), reader, as_of)
            if row is None:
                row = from_stored_report(ticker, reader.chart(ticker, SYMBOLS.get(ticker, ticker), as_of), as_of)
            if row is None:
                raise ValueError("no usable accounts")
            began = listing.get("issuer_effective")
            if began and row["period"] < began:
                raise Unusable(f"This company dates from {spelled(began)}. "
                               "Reports from before then cover only parts of it, so none of their figures are shown.")
            if unread:      # no figure a share is right without the splits
                raise unread
            if lost_its_rent(row, old.get(ticker), as_of):
                raise ValueError("today's reply leaves out its rent on long leases")
            companies[ticker] = {**row, "trail": keep_trail(row, old.get(ticker), dates["split"]), "read_on": as_of.isoformat()}
        except Unusable as exc:
            errors[ticker] = str(exc)
        except Exception as exc:  # one company must not stop the others
            errors[ticker] = f"{type(exc).__name__}: {exc}"[:160]
            if ticker in old:
                companies[ticker] = {**old[ticker], "kept_from": old[ticker].get("kept_from") or old[ticker].get("read_on")}
    business, kept = business_or_last(as_of, listed, previous or {})
    return {"schema": SCHEMA, "as_of": as_of.isoformat(), "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "roster": len(listed), "method": METHOD, "companies": companies, "errors": errors, "events": events,
            "business": business, "business_kept": kept}


METHOD = {
    "cash": "Cash from operations less capital spending and stock pay, a share, over the last twelve months. Companies on international rules leave rent on long leases out of it, so that is deducted too: from the filing, or for companies outside the SEC the payments due within a year.",
    "growth_in_price": "Growth a year for ten years, fading to 3.25% over the next fifteen, that would earn 9% a year from today's price if all cash were paid out.",
    "return_on_new_capital": "Operating profit after tax added in three years, over equity plus debt less cash added in those years.",
    "growth": "Revenue growth over the last two reported quarters against the same two a year earlier.",
    "multiple": "Price over trailing cash a share at each month end for up to ten years, using only reports already published.",
    "warnings": "Finance chief leaving, operating margin down over 3 points in three years, share count up over 2% in a year, profit down on more capital, or most cash spent on buybacks at a high price for the stock.",
}


def faults(doc):
    """What is wrong with a file before it is published."""
    out = []
    fresh = [t for t, row in (doc.get("companies") or {}).items() if not row.get("kept_from")]
    if doc.get("schema") != SCHEMA:
        out.append("wrong schema")
    if len(fresh) < MIN_COVERAGE * (doc.get("roster") or 1):
        out.append(f"only {len(fresh)} of {doc.get('roster')} companies were read")
    filers = sum("sec.gov" in str(row.get("source")) for row in (doc.get("companies") or {}).values())
    if filers < MIN_FILERS:
        out.append(f"only {filers} companies were read from SEC filings")
    if len(doc.get("business") or {}) < MIN_BUSINESSES:
        out.append(f"only {len(doc.get('business') or {})} companies have figures of their own")
    for ticker, row in (doc.get("companies") or {}).items():
        if not row.get("period") or not str(row.get("source") or "").startswith("https://"):
            out.append(f"{ticker} does not name its period and source")
        if row["period"] > doc["as_of"]:
            out.append(f"{ticker} describes a period that has not ended")
    return out


def overdue(doc, readers=()):
    """What needs a person although the file may be published: nothing else would say so. Each line starts "<ticker> <kind of figure>:"."""
    out, companies, ago = [], doc.get("companies") or {}, lambda day: (_day(doc["as_of"]) - _day(day)).days
    for ticker, row in sorted(companies.items()):
        kept, report = row.get("kept_from"), row.get("newest_report") or {}
        # Quarterly reports do not move a fiscal-year row, and a new annual one can take a few days to reach the figures.
        waits = row.get("basis") == "fiscal year" and (str(report.get("form")).startswith("10-Q") or bool(report.get("filed")) and ago(report["filed"]) <= STUCK_DAYS)
        if kept and ago(kept) > STUCK_DAYS:
            out.append(f"{ticker} accounts: not read since {kept}: {(doc.get('errors') or {}).get(ticker)}")
        elif report.get("period") and (_day(report["period"]) - _day(row["period"])).days > (WHOLE_YEAR if waits else BEHIND_DAYS):
            out.append(f"{ticker} accounts: shown to {row['period']}, and the newest report is for {report['period']}")
    for ticker in sorted(set(doc.get("errors") or {}) - set(companies)):       # no accounts, so no row above
        read = ((doc.get("events") or {}).get(ticker) or {}).get("read_on")
        if not read or ago(read) > STUCK_DAYS:
            out.append(f"{ticker} splits: not read{f' since {read}' if read else ''}")
    said = set()
    for row in readers:
        # An old release read in part only leaves a gap in the history. A new one leaves out this quarter.
        recent = row.get("as_of") and ago(row["as_of"]) <= BEHIND_DAYS
        if row.get("status") in {"layout_error", "error", "stale"} or row.get("status") == "partial" and recent:
            out.append(f"{row['ticker']} business figures: {row.get('note')}")
            said.add(row["ticker"])
    # A site that refuses us for a night is no news. Results that never came are, whatever the reason.
    for ticker, rows in sorted((doc.get("business") or {}).items()):
        rows = [row for row in rows if row.get("span") != "year"] or rows       # a goal for the year outlasts its quarters
        ends, report = max(row["ends"] for row in rows), (companies.get(ticker) or {}).get("newest_report") or {}
        # The quarterly report is out and the results that came with it were never found: a file has a new name, or another label.
        out_long = bool(report.get("period")) and (ago(report["filed"]) > STUCK_DAYS if report.get("filed") else ago(report["period"]) > BEHIND_DAYS)
        missed = out_long and (_day(report["period"]) - _day(ends)).days > 45
        if ticker not in said and (missed or all(row.get("late") for row in rows)):
            out.append(f"{ticker} business figures: the newest are for {ends}" + (f", and the newest report is for {report['period']}" if missed else ""))
    return out


def alarm(text):
    """Marks a line as an error when GitHub runs this. The log is public."""
    return f"::error::{text}" if os.environ.get("GITHUB_ACTIONS") else text


def hand_on(name, text):
    """Gives a later step of a GitHub run a value."""
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
            out.write(f"{name}={text}\n")


def headline(wrong, late, steps):
    """One line naming every part of the run that failed and every figure not read. It has to be the last error printed.

    GitHub lists a job's errors newest first, and keeps ten a step. The health supervisor files a failed run under the
    first it finds, cut to 240 characters. With the names in front, a run that fails in a new way gets an issue of its
    own, and a company that stays late does not hide it.
    """
    parts = [name.replace("_", " ") + (f" ({why})" if (why := (step.get("outputs") or {}).get("why")) else "")
             for name, step in steps.items() if step.get("outcome") == "failure"]
    names = sorted({text.split(":")[0] for text in late})
    return ". ".join(filter(None, [f"Failed: {', '.join(parts)}" if parts else "", f"Not up to date: {', '.join(names)}" if names else "", *wrong]))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--collect", action="store_true")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--tickers", default="")
    parser.add_argument("--cache", default=None, help="keep raw replies here and reuse them")
    parser.add_argument("--as-of", default=None)
    args = parser.parse_args(argv)
    previous = json.loads(OUTPUT.read_text(encoding="utf-8")) if OUTPUT.is_file() else None
    if args.collect:
        as_of = date.fromisoformat(args.as_of) if args.as_of else datetime.now(timezone.utc).date()
        doc = collect(as_of, Reader(args.cache), {t for t in args.tickers.split(",") if t}, previous)
        for ticker, text in doc["errors"].items():
            print(f"{ticker}: {text}", file=sys.stderr)
        if doc["business_kept"]:
            print(f"Business figures kept from the last run, because the store has none or older ones: {', '.join(sorted(doc['business_kept']))}", file=sys.stderr)
        found = faults(doc)
        if found and not args.tickers:
            hand_on("why", "; ".join(found)[:150])
            print(alarm("Not published: " + "; ".join(found)))
            return 1
        write_json_if_changed(OUTPUT, doc)
        print(f"{len(doc['companies'])} of {doc['roster']} companies, {len(doc['errors'])} not read today")
        return 0
    readers = json.loads(READERS.read_text(encoding="utf-8")).get("adapters") or [] if READERS.is_file() else []
    wrong, late = (faults(previous), overdue(previous, readers)) if previous else (["the file does not exist"], [])
    for text in wrong + late:       # in the log only: ten of these would push out the line that matters
        print(text)
    summary = headline(wrong, late, json.loads(os.environ.get("STEPS") or "{}"))        # set by compounder-desk.yml
    print(alarm(summary) if summary else "ok")
    return bool(summary)


if __name__ == "__main__":
    raise SystemExit(main())
