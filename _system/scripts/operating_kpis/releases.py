"""Quarterly business measures read from companies' own results documents.

One small reader per company. Each takes the text of one document and returns
what it found; none of them opens a socket, so all are tested on saved text.
A figure keeps the growth its own document implies, because companies recast
history (S&P after its Mobility spin-off, for one) and an old release would
give the wrong comparison.

Three mistakes would look like news, so they are refused: a quarter that ended too long before its document,
a level several times the one before it, and a rate whose figure for a year earlier is not the one on file.
A document read only in part is opened again the next night.

Fiscal quarters are filed under the calendar quarter they mostly cover, and
the exact end date is kept in ``fiscal_period_end``.
"""
from __future__ import annotations

import html
import json
import re
from datetime import date, datetime, timedelta, timezone

from operating_kpis.model import LayoutError, load_ticker_store, make_point, period_end
from operating_kpis.trends import SPANS

DATE = r"((?:January|February|March|April|May|June|July|August|September|October|November|December) \d{1,2}, \d{4})"
STALE_DAYS = SPANS["quarterly"][1]
MOST_DAYS = 100     # every company here reports a quarter sooner than this. A longer gap is last year's column
JUMP = 3            # in three years no level below moved this far in a quarter. A year read as a quarter does
MOST_GROWTH = 100   # percent: no growth rate below came near it
# A document's own figure for a year earlier has to match the one stored then, or it was read from another line.
RECAST = .05        # point, for rates. All 40 checked since 2023 matched exactly, and Amex's next line is only 0.1 away
RESTATED = 1.6      # times, for amounts. A 3-for-2 split moves last year's figure a share by half. Nothing else came near
SAME = .002         # of an amount: this close to last year's figure it is last year's, unless the document says nothing changed
LAST_YEARS = "which is last year's figure"
LUMPY = {"acquisition_capital_deployed_m", "fcfa2s_m", "free_cash_flow_m", "cloud_operating_income_m", "retail_operating_income_m"}
BLANK = {"—", "–", "-", "\ufffd", "N/M", "n/m", "NM", "N/A"}


def plain(raw: str) -> str:
    """Page text with one line per table row. Inline tags vanish, so words are not split in two."""
    raw = re.sub(r"(?is)<(script|style|ix:header)\b.*?</\1>", " ", raw)
    raw = re.sub(r"(?i)</?(?:span|font|b|i|u|a|em|strong|small|sup|sub|ix:[a-z]+)\b[^>]*>", "", raw)
    raw = re.sub(r"(?is)<tr\b.*?</tr>", lambda m: re.sub(r"(?i)<br\s*/?>|</p>|</div>|\s+", " ", m.group(0)), raw)
    raw = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>|</li>", "\n", raw)
    raw = re.sub(r"(?i)</t[dh]>", " | ", raw)
    text = html.unescape(re.sub(r"<[^>]+>", " ", raw)).replace("\xa0", " ").replace("\u200b", "")
    text = "\n".join(re.sub(r"[ \t]+", " ", line).strip() for line in text.split("\n"))
    return re.sub(r"\n{2,}", "\n", text)


def _cell(text: str):
    """A number, None for a dash, or False when the cell holds something else."""
    if text in BLANK or text.rstrip("%") in BLANK:
        return None
    match = re.fullmatch(r"(\()?\$?\s*(\()?(-?[\d,]*\.?\d+)\s*%?\)?\s*%?", text)
    if not match:
        return False
    value = float(match.group(3).replace(",", ""))
    return -abs(value) if match.group(1) or match.group(2) else value       # "(-1.2)%" is one minus, not two


class Page:
    """One results document: its prose, and the numbers in its table rows."""

    def __init__(self, text: str):
        text = re.sub(r"(?<![\w%)\].])[\u2212\u2013](?=\d)", "-", text)     # a printed minus sign, not the dash of a range
        self.lines = text.split("\n")
        self.flat = re.sub(r"(?i)\b(?:negative|minus) (?=\d)", "-", re.sub(r"\s+", " ", text))

    def at(self, pattern: str, start: int = 0) -> int:
        for index in range(start, len(self.lines)):
            if re.search(pattern, self.lines[index]):
                return index
        raise LayoutError(f"heading not found: {pattern}")

    def row(self, label: str, *, after: int = 0, need: int = 2, within: int = 4000) -> list:
        """Numbers of the first row whose label matches. A dash counts as a column."""
        for line in self.lines[after:after + within]:
            cells = [c.strip() for c in line.split("|")]
            if len(cells) < 2 or not re.match(label, cells[0]):
                continue
            values = [v for v in map(_cell, cells[1:]) if v is not False]
            if len(values) >= need:
                return values
        raise LayoutError(f"row not found: {label}")

    def say(self, pattern: str, start: int = 0):
        match = re.compile(pattern).search(self.flat, start)
        if not match:
            raise LayoutError(f"sentence not found: {pattern[:80]}")
        return match

    def end(self, pattern: str = r"(?:[Qq]uarters?|[Mm]onths|[Yy]ears?|[Pp]eriods?) [Ee]nded " + DATE) -> date:
        return datetime.strptime(self.say(pattern).group(1), "%B %d, %Y").date()


def quarter_of(end: date) -> str:
    """The calendar quarter a three-month period mostly covers. October 31 is the third quarter."""
    middle = end - timedelta(days=45)
    return f"{middle.year}Q{(middle.month - 1) // 3 + 1}"


def level(kpi, now, before, unit="usd_m", scale=1.0):
    if now is None:
        raise LayoutError(f"{kpi}: no figure")
    return {"kpi": kpi, "value": round(now * scale, 4), "unit": unit, "basis": "ratio",
            "yoy": round(now / before - 1, 6) if before else None}


def grew(kpi, now, growth_pct, unit="usd_m", scale=1.0):
    """A level whose growth the company states rather than showing last year's figure."""
    return {"kpi": kpi, "value": round(now * scale, 4), "unit": unit, "basis": "ratio", "yoy": round(growth_pct / 100, 6)}


def rate(kpi, now, before=None, unit="pct"):
    if now is None:
        raise LayoutError(f"{kpi}: no figure")
    return {"kpi": kpi, "value": round(now, 4), "unit": unit, "basis": "percentage_points",
            "yoy": round(now - before, 4) if before is not None else None}


DOWN = re.compile(r"(?i)\b(?:decreas|declin|down\b|fell|fall|drop|reduc|contract(?:ed|ion|ing)|lower|shr[aiu]nk)")
UP = re.compile(r"(?i)\b(?:increas|up\b|gr[eo]w|ris(?:e|ing)|rose|gain|higher|climb|expan)")


def signed(number: str, word: str) -> float:
    """The change with its sign. A word that is in neither list is not guessed at."""
    if DOWN.match(word):
        return -abs(float(number))      # "a decrease of (2)%" is one decrease, not two
    if word and not UP.match(word):
        raise LayoutError(f"'{word}' says neither up nor down")
    return float(number)


# --- one reader per document -------------------------------------------------

def spgi_release(page):
    top = page.at(r"^Revenue by Type")
    ratings, total = page.row(r"Ratings$", after=top, need=9), page.row(r"Total revenue$", after=top, need=9)
    fees = page.row(r"Indices$", after=page.at(r"Asset-[Ll]inked fees", top), need=9)
    end = page.end()
    yield end, level("ratings_revenue_m", ratings[3] + ratings[6], ratings[4] + ratings[7])
    yield end, level("ratings_transaction_revenue_m", ratings[3], ratings[4])
    yield end, level("subscription_revenue_m", total[0], total[1])
    yield end, level("index_asset_fees_m", fees[0], fees[1])


def spgi_report(page):
    """The quarterly report carries two figures the release leaves out."""
    aum = page.say(r"Ending AUM for ETFs (increased|decreased) (\d+)% to \$([\d.]+) trillion compared to")
    end = page.end(r"(?:[Pp]eriod|[Yy]ear) ended " + DATE)
    yield end, grew("index_linked_aum_m", float(aum.group(3)), signed(aum.group(2), aum.group(1)), scale=1e6)
    billed = page.row(r"Total billed issuance", need=3)
    if page.lines[page.at(r"provides billed issuance levels")].find("years ended") < 0:
        yield end, level("rated_issuance_m", billed[0], billed[1], scale=1000)
    else:
        yield str(end.year), level("rated_issuance_m", billed[0], billed[1], scale=1000)


def cprt_release(page):
    end = page.end(r"[Tt]hree months ended " + DATE)
    income, sales = page.row(r"Operating income"), page.row(r"Total service revenues and vehicle sales")
    yield end, rate("operating_margin_pct", income[0] / sales[0] * 100, income[1] / sales[1] * 100)
    segments = page.row(r"Service revenues$", after=page.at(r"Three Months Ended \w+ \d+, \d{4}[\s|]+Three Months Ended"), need=6)
    yield end, level("us_service_revenue_m", segments[0], segments[3], scale=.001)
    yield end, level("international_service_revenue_m", segments[1], segments[4], scale=.001)


def googl_release(page):
    """Alphabet prints last year's column first."""
    end = page.end()
    search, cloud = page.row(r"Google Search & other"), page.row(r"Google Cloud$")
    profit = page.row(r"Google Cloud$", after=page.at(r"^Operating income \(loss\):"))
    capex = page.row(r"Purchases of property and equipment")
    yield end, level("search_revenue_m", search[1], search[0])
    yield end, level("cloud_revenue_m", cloud[1], cloud[0])
    yield end, level("cloud_operating_income_m", profit[1], profit[0])
    yield end, level("capital_spending_m", -capex[1], -capex[0])


def googl_report(page):
    found = page.say(r"As of " + DATE + r", we had \$([\d.]+) billion of remaining performance obligations")
    yield datetime.strptime(found.group(1), "%B %d, %Y").date(), level("cloud_backlog_m", float(found.group(2)), None, scale=1000)


def amzn_release(page):
    """Amazon prints last year's column first too."""
    end = page.end()
    top = page.at(r"^Segment Information")
    found = {}
    for name in ("North America", "International", "AWS"):
        start = page.at(rf"^{name}\s*\|?[\s|]*$", top)
        found[name] = page.row(r"Net sales$", after=start, within=8), page.row(r"Operating income", after=start, within=8)
    sales, profit = found["AWS"]
    shops = [a + b for a, b in zip(found["North America"][1], found["International"][1])]
    capex = page.row(r"Purchases of property and equipment")
    yield end, level("aws_revenue_m", sales[1], sales[0])
    yield end, level("aws_operating_income_m", profit[1], profit[0])
    yield end, level("retail_operating_income_m", shops[1], shops[0])
    yield end, level("capital_spending_m", -capex[1], -capex[0])


def amzn_report(page):
    found = page.say(r"commitments not yet recognized were (?:estimated to be )?approximately \$([\d.]+) billion as of " + DATE)
    yield datetime.strptime(found.group(2), "%B %d, %Y").date(), level("cloud_backlog_m", float(found.group(1)), None, scale=1000)


def bn_release(page):
    end = page.end()
    share = page.row(r".*Per Brookfield share", after=page.at(r"^Distributable earnings before realizations"), within=2)     # the next one counts gains
    yield end, level("distributable_earnings_per_share", share[0], share[1], unit="USD_per_share")
    # Some releases state its growth over a year, some since December. The year's change is worked out from the stored levels.
    capital = page.say(r"[Ff]ee-bearing capital (?:increased |grew |rose |decreased |declined |fell )?(?:by \d+% )?(?:to|of) \$([\d.]+) billion")
    yield end, level("fee_bearing_capital_m", float(capital.group(1)), None, scale=1000)
    fees = re.search(r"(?:(\d+)% (\w+) in fee-related earnings|[Ff]ee-related earnings (\w+) (?:by )?(\d+)%) (?:from|compared to) (?:the )?prior[- ]year quarter", page.flat)
    if fees:
        yield end, rate("fee_related_earnings_growth_pct", signed(fees.group(1) or fees.group(4), fees.group(2) or fees.group(3)))
    elif not re.search(r"\d+% \w+ in fee-related earnings .{0,40}for the year", page.flat):      # all the year-end release gives
        raise LayoutError("no growth in fee-related earnings")


def ma_release(page):
    top = page.say(r"Q([1-4]) (\d{4}) Key Business Drivers")
    end = period_end(f"{top.group(2)}Q{top.group(1)}")
    drivers = page.say(r"(up|down) (\d+)%[\s|]+(up|down) (\d+)%[\s|]+(up|down) (\d+)%", top.start())
    if drivers.start() - top.start() > 400:
        raise LayoutError("Mastercard's three drivers no longer follow their heading")
    for kpi, at in (("payments_volume_growth_pct", 1), ("cross_border_volume_growth_pct", 3), ("processed_transactions_growth_pct", 5)):
        yield end, rate(kpi, signed(drivers.group(at + 1), drivers.group(at)))
    # The same two sentences follow for the year so far. They must not stand in for the quarter's.
    rest = page.flat[top.start():]
    to_date = re.search(r"(?:Year-to-date|Full[- ]Year) Results", rest)
    if not to_date and top.group(1) != "1":
        raise LayoutError("Mastercard's year so far no longer has a heading of its own")
    quarter = Page(rest[:to_date.start()] if to_date else rest)
    paid = quarter.say(r"rebates and incentives (increased|decreased) (\d+)%")
    yield end, rate("client_incentives_growth_pct", signed(paid.group(2), paid.group(1)))
    services = quarter.say(r"[Vv]alue-added services and solutions net revenue (increased|decreased) (\d+)%")
    yield end, rate("services_revenue_growth_pct", signed(services.group(2), services.group(1)))


def v_release(page):
    counted = page.say(r"for the three months ended " + DATE + r", were ([\d.]+) billion, an? (\d+)% (increase|decrease)")
    end = datetime.strptime(counted.group(1), "%B %d, %Y").date()
    top = page.at(r"^Key Business Drivers")
    yield end, rate("payments_volume_growth_pct", page.row(r"Payments Volume$", after=top, need=1)[0])
    yield end, rate("cross_border_volume_growth_pct", page.row(r"Cross-Border Volume Total", after=top, need=1)[0])
    yield end, grew("processed_transactions", float(counted.group(2)), signed(counted.group(3), counted.group(4)), unit="transactions", scale=1e9)
    paid = page.row(r"Client incentives$", after=page.at(r"Three Months Ended"))
    yield end, rate("client_incentives_growth_pct", paid[1])


def mco_release(page):
    named = page.say(r"results for the (first|second|third|fourth) quarter(?: and full year)?(?: of)? (\d{4})")
    end = period_end(f"{named.group(2)}Q{('first', 'second', 'third', 'fourth').index(named.group(1)) + 1}")
    analytics, recurring = page.row(r"MA [Rr]evenue"), page.row(r"(?:Total )?MA ARR")
    yield end, level("analytics_revenue_m", analytics[0], analytics[1])
    yield end, level("analytics_recurring_revenue_m", recurring[0], recurring[1])
    try:
        ratings, deals = page.row(r"MIS Revenue"), page.row(r"MIS Transactional Revenue")
    except LayoutError:
        split = page.row(r"Total MIS$", need=6)  # releases before 2026: deals, recurring, total for each year
        ratings, deals = [split[2], split[5]], [split[0], split[3]]
    yield end, level("ratings_revenue_m", ratings[0], ratings[1])
    yield end, level("ratings_transaction_revenue_m", deals[0], deals[1])
    issued = page.row(r"Total MIS$", after=page.at(r"Rated Issuance Volume"), need=3)
    yield end, rate("rated_issuance_growth_pct", issued[2])


def msci_release(page):
    end = page.end(r"(?:[Tt]hree [Mm]onths|[Qq]uarter|[Yy]ear) [Ee]nded " + DATE)
    kept = page.row(r"Total Retention Rate")
    yield end, rate("subscription_retention_pct", kept[0], kept[1])
    top = page.at(r"^Table \d+: Run Rate")
    contracts = page.row(r"Total recurring subscriptions", after=top)
    thousands = "thousands" in " ".join(page.lines[top:top + 6]).lower()
    yield end, level("subscription_abr_m", contracts[0], contracts[1], scale=.001 if thousands else 1)
    yield end, rate("subscription_organic_growth_pct", contracts[3])
    funds = page.at(r"^Table \d+: AUM in ETFs")
    label = page.at(r"^Period-End AUM", funds)
    assets = page.row(r".*MSCI equity indexes", after=label, need=5, within=4)
    fee = page.row(r"Period-End Basis Point Fee", after=funds, need=5)
    # Five quarters, oldest first; year-to-date columns follow them.
    yield end, level("index_linked_aum_m", assets[4], assets[0], scale=1000)
    yield end, rate("index_fee_bps", fee[4], fee[0], unit="bps")


def hei_growth(page, group):
    """One group's organic growth in the quarter. Its year, its profit and the other group have figures of their own nearby."""
    this = r"in the (?:first|second|third|fourth) quarter"
    start = page.say(rf"The {group} Group's net sales (?:increased|decreased|were) [^.]*?\$[\d.,]+ million {this} of").start()
    about, quarter = page.flat[start:].split("operating income")[0], True
    for sentence in re.split(r"(?<=[\w%)])\. (?=[A-Z-])", about):
        if re.search(this, sentence):
            quarter = True
        elif re.search(r"net sales .* in the (?:first \w+ months|fiscal year)", sentence):
            quarter = False
        sentence = re.sub(r"\((\d+)(?:\)\s?%|%\))", r"-\1%", sentence.lower())       # (2)% and (2%)
        sentence = re.sub(r"negative (organic (?:net sales )?)growth", r"\1decline", sentence)
        if not quarter or not re.search(r"organic.*\d%|\d%.*organic", sentence):
            continue
        said = re.search(r"organic (?:net sales )?(\w+) of (-?\d+)%|(-?\d+)% organic (?:net sales )?(\w+)|organic net sales (\w+) (?:by )?(-?\d+)%|(-?\d+)% (\w+) in organic", sentence)
        if not said:
            raise LayoutError(f"HEICO words the organic growth of {group} in a new way")
        word, number = sorted(filter(None, said.groups()), key=lambda part: part[-1].isdigit())
        return signed(number, word)
    return None


def hei_release(page):
    end = page.end(r"(?:[Qq]uarter|[Mm]onths|[Yy]ear) ended " + DATE)
    for kpi, group in (("flight_support_organic_growth_pct", "Flight Support"), ("electronic_organic_growth_pct", "Electronic Technologies")):
        growth = hei_growth(page, group)
        if growth is not None:      # in a weak quarter it gives no figure
            yield end, rate(kpi, growth)


def wcn_release(page):
    end = page.end(r"Three months ended " + DATE)
    top = page.at(r"^Solid Waste Internal Growth")
    price, volume = page.row(r"Core Price", after=top, need=1), page.row(r"(?:Unit )?Volume", after=top, need=1)
    growth = page.row(r"Total", after=top, need=1, within=14)
    yield end, rate("price_mix_pct", price[0])
    yield end, rate("collection_volume_growth_pct", volume[0])
    yield end, rate("organic_growth_pct", growth[0])
    income, sales = page.row(r"Operating income"), page.row(r"Revenues$")  # last year's column first
    yield end, rate("operating_margin_pct", income[1] / sales[1] * 100, income[0] / sales[0] * 100)


def axp_tables(page):
    """Exhibit 99.2: five quarters, newest first."""
    name = page.say(r"Q([1-4])'(\d\d)")
    end = period_end(f"20{name.group(2)}Q{name.group(1)}")
    spent, cards = page.row(r"Billed business", need=5), page.row(r"Net card fees", need=5)
    lost = page.row(r"Net write-off rate \(principal only\)", need=5)
    yield end, level("billed_business_m", spent[0], spent[4], scale=1000)
    yield end, level("net_card_fees_m", cards[0], cards[4])
    yield end, rate("net_write_off_rate_pct", lost[0], lost[4])


def csu_release(page):
    end = page.end()
    grown = page.say(r"\((?:negative )?-?[\d.]+% organic growth, (negative |-)?([\d.]+)% after adjusting")
    yield end, rate("organic_growth_pct", float(grown.group(2)) * (-1 if grown.group(1) else 1))
    spent = page.say(r"resulting in total consideration of \$([\d,]+) million")
    yield end, level("acquisition_capital_deployed_m", float(spent.group(1).replace(",", "")), None)
    cash = page.say(r"FCFA2S.{0,4}\) (?:were|was|increased|decreased) .{0,80}?compared to \$([\d,]+) million")
    now = re.search(r"(?:to|were|was) \$([\d,]+) million", cash.group(0))
    if not now:
        raise LayoutError("Constellation's cash sentence changed")
    yield end, level("fcfa2s_m", float(now.group(1).replace(",", "")), float(cash.group(1).replace(",", "")))


def teq_release(page):
    """The opening paragraph. Its wording changes every quarter, but organic growth and the margin are always in it."""
    when = page.say(r"TEQ (?:Flash )?(?:Q([1-4]) report (20\d\d)|(20\d\d) Q([1-4])|Year-End Report (20\d\d))")
    end = period_end(f"{when.group(2) or when.group(3) or when.group(5)}Q{when.group(1) or when.group(4) or 4}")
    number, turn = r"(-?\d+(?:[.,]\d+)?)", r"(up|down|declined|decreased|fell|rose|grew|increased) (?:by )?"
    value = lambda text: float(text.replace(",", "."))  # noqa: E731
    grown = page.say(rf"[Oo]rganic sales (?:are |were )?{turn}{number}%|{turn}{number}% organically|{number}% (?:is )?organic\b(?: (growth|decline))?")
    word, change = sorted(["", *filter(None, grown.groups())], key=lambda part: part[-1:].isdigit())[-2:]
    if not word and not change.startswith("-"):     # "down 8% whereof 5% is organic": the part goes the way of the whole
        said = page.flat[:grown.start()].rsplit(". ", 1)[-1]
        whole = re.search(rf"{turn}(?:with )?{number}%", said)
        if not whole or bool(UP.search(said)) == bool(DOWN.search(said)):       # sales up and profit down in one sentence
            raise LayoutError("Teqnion does not say which way its organic sales went")
        word = whole.group(1)
    yield end, rate("organic_growth_pct", signed(value(change), word))
    margin = page.say(rf"EBITA margin [^()%\d]{{0,40}}{number}%? \({number}%?\)")
    yield end, rate("ebita_margin_pct", value(margin.group(1)), value(margin.group(2)))
    cash = re.search(rf"(?:FCF|[Ff]ree cash flow) [^()%.]{{0,60}}?{number} (?:MSEK )?\({number}\)", page.flat)
    if cash:        # some quarters give only its growth
        yield end, level("free_cash_flow_m", value(cash.group(1)), value(cash.group(2)), unit="sek_m")


RELEASE, REPORT = (("8-K",), "2.02"), (("10-Q", "10-K"), None)
# CIK, (forms, 8-K item), file-name pattern, reader. Only Brookfield's results 6-K comes from this filing agent with an Exhibit 99.1.
SOURCES = {
    "SPGI": [(64040, RELEASE, None, spgi_release), (64040, REPORT, r"^spgi-\d{8}\.htm$", spgi_report)],
    "CPRT": [(900075, RELEASE, None, cprt_release)],
    "GOOGL": [(1652044, RELEASE, None, googl_release), (1652044, REPORT, r"^goog-\d{8}\.htm$", googl_report)],
    "AMZN": [(1018724, RELEASE, r"991\.htm$", amzn_release), (1018724, REPORT, r"^amzn-\d{8}\.htm$", amzn_report)],
    "BN": [(1001085, (("6-K",), None), r"^exh_?991\.htm$", bn_release)],
    "MA": [(1141391, RELEASE, None, ma_release)],
    "V": [(1403161, RELEASE, None, v_release)],
    "MCO": [(1059556, RELEASE, None, mco_release)],
    "MSCI": [(1408198, RELEASE, None, msci_release)],
    "HEI": [(46619, RELEASE, None, hei_release)],
    "WCN": [(1318220, RELEASE, None, wcn_release)],
    "AXP": [(4962, RELEASE, r"992\.htm$", axp_tables)],
}
# A company's first read goes back five quarters, so each figure has the one a year before it. After that, four months.
FIRST_DAYS, NIGHTLY_DAYS = 480, 120
WINDOW = {"days": None, "reread": False}      # set by --days and --force
CSU_POSTS = "https://www.csisoftware.com/wp-json/wp/v2/posts?per_page=20&search=announces%20results&_fields=date,link,title,content"
# The file Teqnion's financial reports page draws its list from. Each address starts with the time it was posted.
TEQ_LIST = "https://ir.api.bequoted.com/web-modules/154e8810-c2ba-44cb-a4f7-5aeec9b6d088/main.js"
TEQ_LINK = re.compile(r"https://blobarenapublicprod\.blob\.core\.windows\.net/media/[\w-]+/\d+/(\d{10})\.\d+_PM_[\w-]*(?:Interim|Year-End)[\w-]*\.pdf", re.I)


def points_from(ticker: str, text: str, reader, *, url: str, doc: str, filed: str, fetched_at: str, accession=None) -> tuple[list[dict], str | None]:
    """Everything the reader found, and what stopped it if it did not finish."""
    out, stopped = [], None
    try:
        for when, found in reader(Page(text)):
            annual = isinstance(when, str)
            end = period_end(when) if annual else when
            age = (date.fromisoformat(filed) - end).days
            if not 0 <= age <= MOST_DAYS:
                raise LayoutError(f"{found['kpi']} is for a period that ended {end}, and the document is from {filed}")
            point = make_point(ticker=ticker, kpi=found["kpi"], period=when if annual else quarter_of(when), value=found["value"],
                               unit=found["unit"], source_url=url, doc=doc, accession=accession, fetched_at=fetched_at, yoy_basis=found["basis"])
            point.update(fiscal_period_end=end.isoformat(), source_as_of=filed, claim_type="fact")
            if found["yoy"] is not None:
                point.update(yoy=found["yoy"], yoy_origin="issuer_reported")
            out.append(point)
    except (LayoutError, IndexError, TypeError, ZeroDivisionError) as error:
        stopped = str(error) or type(error).__name__
    return (in_part(out) if stopped else out), stopped


def in_part(points: list[dict]) -> list[dict]:
    """Marks figures from a document that was not read to its end, so that it is opened again."""
    return [{**point, "read_in_part": True} for point in points]


def year_before(point: dict) -> float | None:
    """The figure a document gives for a year earlier, worked back from the change stored with it."""
    if point.get("yoy") is None or point["yoy_basis"] != "percentage_points" and point["yoy"] == -1:
        return None
    return point["value"] - point["yoy"] if point["yoy_basis"] == "percentage_points" else point["value"] / (1 + point["yoy"])


def too_far(point: dict, others: list[dict]) -> str | None:
    """Why a figure cannot stand beside the ones on file. A lumpy flow is held only to last year's figure, not to last quarter's."""
    ended = lambda p: date.fromisoformat(p["fiscal_period_end"])  # noqa: E731
    kin = [p for p in others if p["kpi"] == point["kpi"] and len(p["period"]) == len(point["period"])]
    reads, is_rate = f"{point['kpi']} reads {point['value']:g} for {point['period']}", point["yoy_basis"] == "percentage_points"
    if is_rate and "growth" in point["kpi"] and abs(point["value"]) > MOST_GROWTH:
        return reads
    last_year = f"{int(point['period'][:4]) - 1}{point['period'][4:]}"
    was, ago = year_before(point), next((p["value"] for p in kin if p["period"] == last_year), None)
    if was is not None and ago is not None and (abs(was - ago) > RECAST if is_rate else ago and not 1 / RESTATED <= was / ago <= RESTATED):
        return f"{reads} and {was:g} for a year earlier, against {ago:g} on file"
    if was is not None and ago and not is_rate and abs(point["value"] / ago - 1) < SAME < abs(was / ago - 1):
        return f"{reads}, {LAST_YEARS}"
    if is_rate:
        return None
    near = min(kin, key=lambda p: abs((ended(p) - ended(point)).days), default=None)
    if not near or not near["value"] or point["kpi"] in LUMPY or 1 / JUMP <= point["value"] / near["value"] <= JUMP:
        return None
    return f"{reads}, against {near['value']:g} for {near['period']}"


def judged(found: list[dict], stopped: str | None, others: list[dict]) -> tuple[list[dict], str | None]:
    """Leaves out figures that cannot stand beside the ones on file, and says why. ``--force`` accepts them, and once on file they stay accepted."""
    accepted = {(p["kpi"], p["period"], p["value"]) for p in others}
    doubts = [None if WINDOW["reread"] or (p["kpi"], p["period"], p["value"]) in accepted else too_far(p, others) for p in found]
    if not any(doubts):
        return found, stopped
    # Columns that have changed places have done so for every line, also for one whose figure a year ago was restated since.
    if any(LAST_YEARS in (why or "") for why in doubts):
        return [], "; ".join(filter(None, [stopped, *doubts, "none of its figures was kept"]))
    return in_part([point for point, why in zip(found, doubts) if not why]), "; ".join(filter(None, [stopped, *doubts]))


def partly(ticker: str, url: str, filed: str, why: str) -> dict:
    return {"ticker": ticker, "status": "partial", "source_url": url, "as_of": filed, "note": f"{url}: {why}"}


def _stale(ticker: str, points: list[dict], today: date) -> list[dict]:
    newest = max((p["fiscal_period_end"] for p in points), default=None)
    if newest and (today - date.fromisoformat(newest)).days <= STALE_DAYS:
        return []
    return [{"ticker": ticker, "status": "stale", "note": f"The newest quarter read ended {newest}." if newest else "No quarter read yet."}]


def fetch_release_kpis(ticker: str, fetched_at: str) -> tuple[list[dict], list[dict]]:
    """New results documents only. One already in the store is not downloaded again."""
    from operating_kpis.disclosures import recent_exhibits

    held = [p for p in (load_ticker_store(ticker) or {}).get("points") or []
            if p.get("fiscal_period_end") and p.get("accession") and "/Archives/edgar/" in str(p.get("source_url"))]
    known = set() if WINDOW["reread"] else {p["accession"] for p in held} - {p["accession"] for p in held if p.get("read_in_part")}
    days = WINDOW["days"] or (NIGHTLY_DAYS if held else FIRST_DAYS)
    points, sources, read, failed = {}, [], [], None
    filings = set()     # the ones that gave a figure
    for cik, (forms, item), names, reader in SOURCES[ticker]:
        try:
            for filing, text, url in recent_exhibits(cik, forms=forms, item=item, days=days, limit=max(8, days // 8), names=names, convert=plain, skip=known):
                found, stopped = points_from(ticker, text, reader, url=url, doc=url.rsplit("/", 1)[-1], filed=filing["filingDate"],
                                             accession=filing["accessionNumber"], fetched_at=fetched_at)
                source = filing["accessionNumber"], reader
                filings |= {source} if found else set()
                # An 8-K under item 2.02, a 10-Q and a 10-K hold results, whatever their wording. Brookfield's 6-K can be anything.
                if found or stopped and (forms != ("6-K",) or looks_like_results(text)):
                    read.append((filing["filingDate"], url, found, stopped, source))
        except (OSError, TimeoutError) as error:
            sources.append({"ticker": ticker, "status": "blocked", "note": str(error)})
    for filed, url, found, stopped, source in sorted(read, key=lambda row: row[0]):      # oldest first: each is judged beside the one before it
        if not found and source in filings:     # slides or a letter beside the release that was read
            continue
        found, stopped = judged(found, stopped, [*held, *points.values()])
        points.update({(point["kpi"], point["period"]): point for point in found})
        if found:
            sources.append({"ticker": ticker, "status": "ok", "source_url": url, "as_of": filed})
        if stopped:
            failed = partly(ticker, url, filed, stopped)
            sources.append(failed)
    if failed and not points:
        raise LayoutError(f"{ticker}: results no longer match the reader. {failed['note']}")
    sources += _stale(ticker, held + list(points.values()), date.fromisoformat(fetched_at[:10]))
    return list(points.values()), sources or [{"ticker": ticker, "status": "current", "note": "No new results since the last read."}]


def looks_like_results(text: str) -> bool:
    return bool(re.search(r"(?i)(quarter|three months|year) ended", text[:20000]) and re.search(r"(?i)net (income|revenue|sales)|total revenue", text))


def parse_csu_posts(posts: list[dict], *, fetched_at: str, held=()) -> tuple[list[dict], list[dict]]:
    points, failures = {}, []
    for post in sorted(posts, key=lambda post: post["date"]):
        title = html.unescape(post["title"]["rendered"])
        if not re.search(r"Results for the \w+ Quarter", title) or "Conference Call" in title:
            continue
        found, stopped = judged(*points_from("CSU", plain(post["content"]["rendered"]), csu_release, url=post["link"], doc=title, filed=post["date"][:10],
                                             fetched_at=fetched_at), [*held, *points.values()])
        if stopped:
            failures.append(partly("CSU", post["link"], post["date"][:10], stopped))
        points.update({(point["kpi"], point["period"]): point for point in found})
    return list(points.values()), failures


def fetch_csu(fetched_at: str) -> tuple[list[dict], list[dict]]:
    """Constellation files in Canada only; its own site publishes each release as text."""
    from operating_kpis.http_util import PLAIN_AGENT, http_get

    status, raw, error = http_get(CSU_POSTS, timeout=30, agent=PLAIN_AGENT)
    if status != 200:
        return [], [{"ticker": "CSU", "status": "blocked", "source_url": CSU_POSTS, "note": error}]
    held = [p for p in (load_ticker_store("CSU") or {}).get("points") or [] if p.get("fiscal_period_end") and "csisoftware.com" in str(p.get("source_url"))]
    points, failures = parse_csu_posts(json.loads(raw), fetched_at=fetched_at, held=held)
    if not points:
        raise LayoutError(f"CSU: no results release could be read. {failures[0]['note'] if failures else ''}")
    sources = [{"ticker": "CSU", "status": "ok", "source_url": CSU_POSTS}, *failures]
    return points, sources + _stale("CSU", points, date.fromisoformat(fetched_at[:10]))


def fetch_teq(fetched_at: str) -> tuple[list[dict], list[dict]]:
    """Teqnion does not file with the SEC. Its own page links the press release of every report, as a PDF."""
    from operating_kpis.http_util import PLAIN_AGENT, http_get
    from operating_kpis.miax import pdf_bytes_to_text

    status, raw, error = http_get(TEQ_LIST, timeout=30, agent=PLAIN_AGENT)
    if status != 200:
        return [], [{"ticker": "TEQ.ST", "status": "blocked", "source_url": TEQ_LIST, "note": error}]
    # The same file also holds accounting series from elsewhere. Those do not count as reports read.
    held = [p for p in (load_ticker_store("TEQ.ST") or {}).get("points") or [] if TEQ_LINK.match(str(p.get("source_url")))]
    today = date.fromisoformat(fetched_at[:10])
    known = set() if WINDOW["reread"] else {p["source_url"] for p in held if not p.get("read_in_part")}
    since = today - timedelta(days=WINDOW["days"] or (NIGHTLY_DAYS if held else FIRST_DAYS))
    links = {m.group(0): datetime.fromtimestamp(int(m.group(1)), timezone.utc).date() for m in TEQ_LINK.finditer(raw.decode("utf-8", "replace"))}
    if not links:
        raise LayoutError("TEQ.ST: no report found on its reports page")
    points, sources = [], [{"ticker": "TEQ.ST", "status": "ok", "source_url": TEQ_LIST}]
    for url, posted in sorted(links.items(), key=lambda link: link[1]):
        if posted < since or url in known:
            continue
        status, raw, error = http_get(url, agent=PLAIN_AGENT)
        found, stopped = judged(*points_from("TEQ.ST", pdf_bytes_to_text(raw), teq_release, url=url, doc=url.rsplit("_PM_", 1)[-1], filed=posted.isoformat(),
                                             fetched_at=fetched_at), held + points) if status == 200 else ([], error)
        points += found
        if stopped:
            sources.append(partly("TEQ.ST", url, posted.isoformat(), stopped))
    return points, sources + _stale("TEQ.ST", held + points, today)
