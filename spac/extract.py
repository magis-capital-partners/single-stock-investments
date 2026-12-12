"""Conservative extraction of facts and events from SEC filing documents."""

from __future__ import annotations

import re
from datetime import datetime
from fractions import Fraction
from html.parser import HTMLParser

from .common import number

MONTH = r"Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sept?(?:ember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?"
DATE = rf"(?:(?:{MONTH})\.?\s+\d{{1,2}},?\s+20\d{{2}}|20\d{{2}}-\d{{2}}-\d{{2}})"
NUM = r"\d[\d,]*(?:\.\d+)?"
NUMBER_WORDS = {
    "zero": 0,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "twelve": 12,
    "fifteen": 15,
    "eighteen": 18,
    "twenty": 20,
    "thirty": 30,
}
DENOMINATORS = {
    "second": 2,
    "third": 3,
    "fourth": 4,
    "quarter": 4,
    "half": 2,
    "fifth": 5,
    "sixth": 6,
    "seventh": 7,
    "eighth": 8,
    "ninth": 9,
    "tenth": 10,
    "fifteenth": 15,
    "twentieth": 20,
}
WORD_FRACTION = rf"one[- ](?:{'|'.join(DENOMINATORS)})"
FRACTION = rf"(?:\d+\s*/\s*\d+(?:st|nd|rd|th)?|{WORD_FRACTION}|0\.\d+|one|1)"
AMOUNT = rf"(?P<amount>{NUM})(?:\s*(?P<scale>million|billion|thousand)\b)?"
COMBINATION = r"(?:business combination agreement|(?:agreement and plan|plan and agreement) of merger|merger agreement)"
FACT_GROUP_FORMS = {
    "10-Q",
    "10-K",
    "10-Q/A",
    "10-K/A",
    "DEFM14A",
    "PREM14A",
    "DEF 14A",
    "PRE 14A",
    "DEF 14C",
    "DEFC14A",
}
IPO_FORMS = {"424B4", "S-1", "S-1/A", "F-1", "F-1/A"}
REGISTRATION_FORMS = {"S-4", "S-4/A", "F-4", "F-4/A"}
DEFINITE_PROXY = {"DEFM14A", "DEF 14A", "DEF 14C", "DEFC14A"}


def search(pattern, text):
    return re.search(pattern, text, re.IGNORECASE)


def date_value(raw):
    if not raw:
        return None
    raw = raw.replace(".", "").replace(",", "").replace("Sept ", "Sep ")
    for fmt in ("%B %d %Y", "%b %d %Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw, fmt).date().isoformat()  # noqa: DTZ007
        except ValueError:
            continue
    return None


def fraction(raw):
    if not raw:
        return None
    raw = raw.lower().replace(" ", "")
    if raw == "one":
        return 1.0
    for suffix, denominator in DENOMINATORS.items():
        if raw in {f"one{suffix}", f"one-{suffix}"}:
            return 1 / denominator
    try:
        value = float(Fraction(re.sub(r"(?<=\d)(?:st|nd|rd|th)$", "", raw)))
        return value if 0 < value <= 1 else None
    except (ValueError, ZeroDivisionError):
        return None


def amount(match):
    if not match:
        return None
    scale = (match["scale"] or "").lower()
    return (
        number(match["amount"])
        * {"": 1, "thousand": 1000, "million": 1e6, "billion": 1e9}[scale]
    )


class FilingHTML(HTMLParser):
    """Extract readable sections and tagged cover-page security pairs."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.text = []
        self.hidden = []
        self.tag = None
        self.tagged = {}

    def handle_starttag(self, tag, attrs):
        if tag in {"head", "script", "style", "ix:hidden", "ix:header"}:
            self.hidden.append(tag)
        if self.hidden:
            return
        if tag in {"p", "div", "td", "tr", "br", "li"}:
            self.text.append(" ")
        if tag in {"ix:nonnumeric", "ix:nonfraction"}:
            props = dict(attrs)
            key = (props.get("name", "").lower(), props.get("contextref"))
            self.tag = (
                key if key[0] in {"dei:tradingsymbol", "dei:security12btitle"} else None
            )

    def handle_endtag(self, tag):
        if self.hidden:
            if tag == self.hidden[-1]:
                self.hidden.pop()
            return
        if tag in {"ix:nonnumeric", "ix:nonfraction"}:
            self.tag = None
        if tag in {"p", "div", "td", "tr", "li"}:
            self.text.append(" ")

    def handle_data(self, data):
        if not self.hidden:
            self.text.append(data)
            if self.tag:
                self.tagged.setdefault(self.tag, []).append(data)


def clean(text):
    text = re.sub("[\u200b\u200c\u200d\ufeff\u00ad]", "", text)
    text = text.translate(
        str.maketrans(
            {"’": "'", "‘": "'", "“": '"', "”": '"', "–": "-", "—": "-", "⁄": "/"}
        )
    )
    return " ".join(text.split())


def document(raw: str) -> tuple[str, dict]:
    parser = FilingHTML()
    parser.feed(raw)
    securities = {}
    for (name, context), parts in parser.tagged.items():
        if name != "dei:tradingsymbol":
            continue
        title = clean(
            "".join(parser.tagged.get(("dei:security12btitle", context), []))
        ).lower()
        kind = (
            "unit"
            if title.startswith("unit")
            else "right"
            if title.startswith("right")
            else "warrant"
            if "warrant" in title
            else "common"
            if "share" in title or "stock" in title
            else None
        )
        symbol = clean("".join(parts))
        if kind and re.fullmatch(r"[A-Z0-9][A-Z0-9.-]{0,10}", symbol):
            securities[kind] = symbol
    return clean("".join(parser.text)), securities


SHARE = r"(?:of (?:one |an? )?)?(?:class [a-z] )?(?:ordinary |common )?share\b"
RATIO = rf"(?P<ratio>{FRACTION})\s*(?:(?:of\s+)?\({FRACTION}\)\s*)?"

RIGHT_TERMS = (
    rf"\beach (?:one |public |whole |share )*right\b[^.;]{{0,130}}?\b(?:receive|acquire|converted into|convert into|represents(?: the right to receive)?|exchange[d]? for)\s+(?:an? )?{RATIO}{SHARE}",
    rf"\b(?:one|a|each) (?:public |share )?right\s+(?:to (?:receive|acquire)|(?:that entitles|entitling) (?:its|the) holder(?: thereof)? to (?:receive|acquire))\s+{RATIO}{SHARE}",
    r"\b(?:each|every|for each)\s+(?P<count>\d+|four|five|six|eight|ten|twenty)\s+(?:public )?rights\b[^.;]{0,70}?(?:receive|convert(?:ed)? into|for)\s+(?:one|1)\s+(?:class [a-z] )?(?:ordinary |common )?share",
)


def terms(text: str, filings_symbols: dict) -> dict:
    # The cover and the offering summary are more reliable than boilerplate later in a filing.
    lead = text[:65000]
    is_blank_check = bool(
        search(
            r"\b(?:we are|the company is|is)\s+(?:a |an )?(?:newly[- ]organized )?blank check (?:company|corporation)\b|\bformed for the purpose of (?:effecting|completing) a merger\b",
            lead,
        )
    )
    matches = []
    for pattern in RIGHT_TERMS:
        for match in re.finditer(pattern, lead, re.IGNORECASE):
            if "count" in match.groupdict():
                raw = match["count"].lower()
                count = int(raw) if raw.isdecimal() else NUMBER_WORDS[raw]
                ratio = 1 / count if count > 0 else None
            else:
                ratio = fraction(match["ratio"])
            if ratio is not None:
                matches.append((match.start(), ratio))
    # Prefer the cover. Later language can refer to placement rights or to a prior issuer.
    ratio = min(matches, default=(0, None))[1]
    conflict = len({value for start, value in matches if start < 14000}) > 1
    unit = search(
        r"\beach unit (?:consists|consisting|is comprised) of\b(.{8,380}?)(?:\b(?:Each|We|The) |\.(?:\s+[A-Z]|$)|$)",
        lead,
    )
    components = unit[1] if unit else ""
    right_count = search(
        rf"\b({FRACTION})\s*(?:\({FRACTION}\))?\s*(?:of (?:one |a )?)?(?:public |share )?right\b",
        components,
    )
    rights_per_unit = fraction(right_count[1]) if right_count else None
    warrants_per_unit = search(
        rf"\b({FRACTION})\s*(?:\({FRACTION}\))?\s*(?:of (?:one |a )?)?(?:redeemable |public |whole )*warrant\b",
        components,
    )
    warrant_clause = search(
        rf"\beach (?:whole |public |redeemable )*warrant\b.{0, 165}?\b(?:purchase|buy|acquire)\s+({FRACTION})\s*(?:\({FRACTION}\))?\s*(?:of (?:one |a )?)?(?:class [a-z] )?(?:ordinary |common )?share\b.{0, 120}?(?:exercise price of|at a price of|at)\s*(?:US\s*)?\$\s*({NUM})",
        lead,
    )
    warrant_present = bool(
        warrants_per_unit or filings_symbols.get("warrant") or warrant_clause
    )
    strike = (
        search(
            rf"\b(?:exercise price|purchase one[^.;]{{0,75}}? (?:at a price of|at))\s*(?:of\s*)?(?:US\s*)?\$\s*({NUM})",
            lead,
        )
        if warrant_present
        else None
    )
    term = (
        search(
            r"\b(?:warrants?|warrants will)\b[^.;]{0,80}?\bexpire\s+(?:on the date that is )?(five|ten|[0-9]+)\s*(?:\(\d+\))?\s*years?\s+after\b",
            text,
        )
        if warrant_present
        else None
    )
    triggers = []
    if warrant_present:
        trigger_pattern = rf"(?:equals? or exceeds?|equals? or exceeds? the equivalent of|at least|is equal to or greater than)\s*\$\s*({NUM})[^.;]{{0,170}}?(\d+)\s+trading days?\s+(?:within|out of|during|in)\s+(?:any |a )?(\d+)(?:[- ]trading[- ]day)?(?:\s+trading days?)?"
        for match in re.finditer(trigger_pattern, text, re.IGNORECASE):
            nearby = text[max(0, match.start() - 1100) : match.end() + 85]
            if not search(r"\bredem(?:ption|e?m)|redeem\b", nearby):
                continue
            kind = "cashless" if search(r"\bcashless\b", nearby[-560:]) else "unknown"
            trigger = {
                "price": number(match[1]),
                "n_days": int(match[2]),
                "of_days": int(match[3]),
                "kind": kind,
            }
            if trigger["n_days"] <= trigger["of_days"] and not any(
                (t["price"], t["n_days"], t["of_days"])
                == (trigger["price"], trigger["n_days"], trigger["of_days"])
                for t in triggers
            ):
                triggers.append(trigger)
    redeem_price = (
        search(
            rf"\b(?:at a price of|redemption price of)\s*\$\s*({NUM})\s+per(?: public)? warrant\b",
            text,
        )
        if warrant_present
        else None
    )
    exercisable = (
        search(
            r"\bwarrants\b[^.;]{0,100}?\b(?:become exercisable|are exercisable)\b[^.;]{0,105}?\b(\d+)\s+days? after\b[^.;]{0,60}?\bbusiness combination\b",
            text,
        )
        if warrant_present
        else None
    )
    ipo_exercise = (
        search(
            r"\bexercisable\b[^.;]{0,250}?\b(\d+|twelve)\s+months\s+(?:from|after)\s+(?:the closing of|completion of)\s+(?:this|the|our) (?:initial public )?offering\b",
            text,
        )
        if warrant_present
        else None
    )
    sponsor = None
    for pattern in (
        r"\bour sponsor,\s*([A-Z][^,;.]{2,100}?(?:,?\s+(?:LLC|L\.L\.C\.?|LP|L\.P\.?|Ltd\.?|Limited|Inc\.?|Corporation)))\b",
        r"\b([A-Z][A-Za-z0-9&' -]{2,90}?(?:,?\s+(?:LLC|L\.L\.C\.?|LP|L\.P\.?|Ltd\.?|Limited|Inc\.?)))\s*(?:\(\s*['\"]?our sponsor\b|,\s+our sponsor\b)",
        r"\bour sponsor\s+is\s+([^,;]{2,100}?)\s*(?:,|\.| a (?:Cayman|Delaware))",
    ):
        if (match := search(pattern, lead)) and not search(
            r"^(?:the company|a |an |we |our )", match[1]
        ):
            sponsor = match[1].strip(", .")
            break
    months = search(
        r"\b(?:within|have) (?:a period of )?(\d{1,2}|twelve|fifteen|eighteen|twenty)\s*(?:\(\d+\))?\s+months\s+(?:from|after|following)\s+(?:the )?(?:closing|consummation)\b",
        lead,
    )
    ipo_trust = search(
        rf"\$\s*({NUM})\s+(?:per (?:unit|public share)|of each unit)[^.;]{{0,130}}?\b(?:placed|deposited|held)\s+in\s+(?:a |the )?trust account",
        lead,
    )
    units = search(rf"\b({NUM})\s+units?\s+(?:at|at a price of)\s+\$\s*({NUM})", lead)
    ipo_units = units[1] if units else None
    if not ipo_units:
        cover = search(
            rf"\b({NUM})\s+Units\b(?=.{{0,480}}?(?:Initial Public Offering|Class A|Ordinary Share|Common Stock))",
            lead[:4500],
        )
        ipo_units = cover[1] if cover else None
    price = search(rf"\$\s*({NUM})\s+per unit\b", lead[:20000])
    quoted_symbols = {}
    for role, pattern in {
        "unit": r"units?",
        "common": r"(?:class a )?(?:ordinary shares|common stock)",
        "right": r"(?:public )?rights",
        "warrant": r"(?:public |redeemable )?warrants",
    }.items():
        match = search(
            rf"\b{pattern}\b(?: will| are| to be)?[^.;]{{0,65}}?\bunder (?:the )?symbols?\s*['\"]\s*([A-Z][A-Z0-9.-]{{1,9}})\s*['\"]",
            lead[:24000],
        )
        if match and match[1] == match[1].upper():
            quoted_symbols[role] = match[1]
    symbols = re.search(
        r"(?:under (?:the )?symbols?|trade[d]? under)\s*['\"]([A-Z][A-Z0-9.-]+)['\"]\s*,\s*['\"]([A-Z][A-Z0-9.-]+)['\"](?:\s*,?\s*and\s*['\"]([A-Z][A-Z0-9.-]+)['\"])?\s*,?\s*respectively",
        lead[:30000],
    )
    if symbols:
        for ticker in (value for value in symbols.groups() if value):
            role = (
                "right"
                if ticker.endswith(("R", "RT"))
                else "warrant"
                if ticker.endswith(("W", "WS", "WT"))
                else None
            )
            if role:
                quoted_symbols.setdefault(role, ticker)
    present = (
        ratio is not None
        or bool(right_count)
        or bool(filings_symbols.get("right"))
        or bool(
            search(
                r"\beach (?:public )?right (?:entitles?|will (?:receive|be converted))\b",
                lead,
            )
        )
    )
    rounding = search(
        r"(?:no fractional shares will be issued[^.;]*|fractional shares?[^.;]{0,65}?(?:rounded (?:down|up)|forfeit(?:ed)?)[^.;]{0,55})",
        lead,
    )
    action = search(
        r"\b(?:holder(?:s)? of (?:the |our |public )?rights? (?:must|will be required to) (?:affirmatively|elect|convert|deliver)|rights? will (?:not automatically|only) convert)\b",
        lead,
    )
    auto = search(
        r"\b(?:each (?:public )?right[^.;]{0,75}?automatically (?:receive|convert)|rights? (?:will |shall )?(?:be )?automatically convert|no additional action (?:is|will be) required[^.;]{0,55}right)",
        lead,
    )
    no_exercise_cash = bool(
        search(
            r"\bno additional (?:consideration|payment|amount)\b[^.;]{0,140}?\b(?:rights?|shares?)\b",
            lead,
        )
    )
    return {
        "is_blank_check": is_blank_check,
        "has_right": present,
        "has_warrant": warrant_present,
        "right_fraction": None if conflict else ratio,
        "terms_conflict": conflict,
        "rights_per_unit": rights_per_unit,
        "conversion_automatic": False if action else True if auto else None,
        "conversion_requires_action": True if action else False if auto else None,
        "conversion_no_additional_cash": True if no_exercise_cash else None,
        "fractional_rounding": rounding[0] if rounding else None,
        "sponsor": sponsor,
        "months_to_close": (NUMBER_WORDS.get(months[1].lower()) or int(months[1]))
        if months
        else None,
        "ipo_units": number(ipo_units),
        "unit_price": number(units[2] if units else price[1] if price else None),
        "ipo_trust_per_unit": number(ipo_trust[1]) if ipo_trust else None,
        "warrants_per_unit": fraction(warrants_per_unit[1])
        if warrants_per_unit
        else None,
        "warrant_strike": number(warrant_clause[2])
        if warrant_clause
        else number(strike[1])
        if strike
        else None,
        "shares_per_warrant": fraction(warrant_clause[1]) if warrant_clause else None,
        "warrant_term": float(NUMBER_WORDS.get(term[1].lower()) or int(term[1]))
        if term
        else None,
        "triggers": triggers,
        "warrant_redemption_price": number(redeem_price[1]) if redeem_price else None,
        "warrant_exercise_days_after_close": int(exercisable[1])
        if exercisable
        else None,
        "warrant_exercise_months_after_ipo": (
            12 if ipo_exercise[1].lower() == "twelve" else int(ipo_exercise[1])
        )
        if ipo_exercise
        else None,
        "tickers": {**quoted_symbols, **filings_symbols},
    }


def trust_and_deadline(text: str, period: str | None):
    asset_match = None
    balance_end = None
    for total in re.finditer(r"\btotal assets\b", text[:55000], re.IGNORECASE):
        found = list(
            re.finditer(
                rf"\b(?:cash(?: and marketable securities)?|investments|marketable securities)"
                rf"\s+(?:and investments\s+)?(?:held |remaining )?in\s+(?:the |our )?trust account"
                rf"\s*(?:\([0-9a-z ,.-]+\))?\s*\$?\s*({NUM})",
                text[max(0, total.start() - 4200) : total.start()],
                re.IGNORECASE,
            )
        )
        if found:
            asset_match, balance_end = found[-1], total.end()
            break
    assets = number(asset_match[1]) if asset_match else None
    balance = text[
        max(0, (balance_end or 0) - 100) : (balance_end + 4400)
        if balance_end
        else 32500
    ]
    counts = (
        rf"\bshares subject to (?:possible )?redemption\b[^;.]{{0,38}}?(?:,\s*|\(\s*)(?P<cnt>{NUM})(?:\s+and\s+(?:{NUM}|no))?\s+(?:class a |ordinary |common |public )*shares\b",
        rf"\b(?P<cnt>{NUM})(?:\s+and\s+(?:{NUM}|no))?\s+(?:class a |ordinary |common |public )*shares\s*(?:(?:and\s+(?:{NUM}|no)\s+shares|issued and outstanding|were|classified as)[ ,]+)*subject to (?:possible )?redemption\b",
        rf"\b(?P<cnt>{NUM})(?:\s+and\s+(?:{NUM}|no))?\s+shares[ ,]+(?:issued and outstanding[ ,]+)?at\s+(?:(?:a |an )?(?:initial )?redemption (?:value|price)\b|\$\s*{NUM}(?:\s+and\s+\$\s*{NUM})?\s+per share redemption)",
    )
    public_shares = None
    for pattern in counts:
        for match in re.finditer(pattern, balance, re.IGNORECASE):
            before = balance[max(0, match.start() - 32) : match.start()]
            if search(r"\b(?:exclud(?:ing|es)|including|par value)\s*$", before):
                continue
            value = number(match["cnt"])
            if value and (assets is None or 3 <= assets / value <= 40):
                public_shares = value
                break
        if public_shares is not None:
            break

    per_share = None
    basis = None
    if assets is not None and public_shares:
        per_share, basis = (
            assets / public_shares,
            "filed trust assets / filed redeemable public shares",
        )
    else:
        clauses = (
            rf"\bper[ -]share amount in (?:the |our )?trust account\s+(?:was|is|amounted to)\s+(?:approximately )?\$\s*({NUM})\b",
            rf"\bshares subject to (?:possible )?redemption[^.;]{{0,100}}?\bat\s+(?:a )?(?:redemption value of )?\$\s*({NUM})(?:\s+and\s+\$\s*{NUM})?\s+per share\b",
            rf"\b(?:shares issued and outstanding|shares) at (?:a )?redemption value of \$\s*({NUM})(?:\s+and\s+\$\s*{NUM})?\s+per share\b",
            rf"\b(?:redemption price|redemption amount|per[ -]share redemption price)\s+(?:was|is|of|amounted to)\s+(?:approximately )?\$\s*({NUM})\s+per\s+(?:public )?share\b",
        )
        for pattern in clauses:
            for match in re.finditer(pattern, text[:200000], re.IGNORECASE):
                before = text[max(0, match.start() - 90) : match.start()]
                if search(
                    r"\b(?:initially|initial redemption value|would have|assuming|at least|no less than|anticipated to be)\b",
                    before,
                ):
                    continue
                value = number(match[1])
                if value and 3 <= value <= 40:
                    per_share, basis = value, "filed per-share redemption amount"
                    break
            if per_share is not None:
                break
    trust = None
    if per_share is not None or assets is not None or public_shares is not None:
        trust = {
            "per_share": per_share,
            "basis": basis,
            "assets": assets,
            "public_shares": public_shares,
            "assets_as_of": period,
        }

    deadline = None
    funded = list(
        re.finditer(
            rf"\b(?:has been|was|has thereby been) extended\s+(?:from\s+{DATE}\s+)?to\s+(?P<date>{DATE})",
            text[:200000],
            re.IGNORECASE,
        )
    )
    deposited = list(
        re.finditer(
            rf"\b(?:deposited|paid|funded)\b[^.;]{{0,120}}?\b(?:extend|extending)\s+(?:the )?"
            rf"(?:business combination |combination )?deadline\s+(?:from\s+{DATE}\s+)?to\s+(?P<date>{DATE})",
            text[:240000],
            re.IGNORECASE,
        )
    )
    funded_dates = [
        date_value(match["date"]) for match in deposited if date_value(match["date"])
    ]
    for match in funded:
        before = text[max(0, match.start() - 200) : match.start()]
        if (
            search(
                r"\b(?:combination period|(?:effect|complete|consummate).{0,55}business combination|business combination deadline|time available)\b",
                before,
            )
            and not search(r"\b(?:may|could|if|up to)\b", before[-75:])
            and (extended := date_value(match["date"]))
        ):
            funded_dates.append(extended)
    if funded_dates:
        return trust, max(funded_dates)
    patterns = (
        rf"\b(?:has|have|had|will have) until\s+(?P<date>{DATE})(?=.{{0,200}}?\b(?:business combination|combination period|initial public offering))",
        rf"\b(?:combination period|business combination deadline)\s+(?:is|was extended to|will end on|ends on|of|:)\s+(?P<date>{DATE})",
        rf"\b(?:must|has to|deadline to)\s+(?:complete|consummate|effect)\s+(?:our |its |a |an |the )?(?:initial )?business combination\s+(?:on or )?(?:by|before)\s+(?P<date>{DATE})",
        rf"\b(?:until|by)\s+(?P<date>{DATE})\s+to (?:consummate|complete|effect) (?:its |our |an |the |a )?(?:initial )?business combination\b",
    )
    for pattern in patterns:
        for match in re.finditer(pattern, text[:200000], re.IGNORECASE):
            before = text[max(0, match.start() - 95) : match.start()]
            after = text[match.end() : match.end() + 80]
            if search(rf"^\s*,?\s*or\s+{DATE}", after) or search(
                r"\b(?:nasdaq (?:listing|rule)|maximum of|if (?:the |an )?extension (?:proposal )?is approved|up to|as late as|would)\b",
                before,
            ):
                continue
            stated = date_value(match["date"])
            if not stated or (period and stated < period):
                continue
            deadline = stated
            break
        if deadline:
            break
    return trust, deadline


def make_event(kind, source, **values):
    return {"kind": kind, "source": source, **values}


def meeting_date(text):
    match = search(
        rf"\b(?:special|extraordinary|annual) (?:general )?meeting\b[^.!?]{{0,250}}?(?:will be held|to be held|held)\b[^.!?]{{0,125}}?(?:on\s+)?({DATE})",
        text[:50000],
    )
    return date_value(match[1]) if match else None


def dated_statement(text, expression, fallback=None):
    match = search(rf"\bon\s+({DATE})(?:,| )[^.{{}}]{{0,230}}?{expression}", text)
    return date_value(match[1]) if match else fallback


LEGAL_PARTY = re.compile(
    r"(?:with\s+|among\s+|and\s+|,\s+)(?:\([ivx]+\)\s+)?"
    r"((?:[A-Z][A-Za-z0-9&'./-]*\s+){0,9}[A-Z][A-Za-z0-9&'./-]*,?\s+"
    r"(?i:Inc\.?|Corp\.?|Corporation|Limited|Ltd\.?|LLC|L\.L\.C\.|AG|plc|Co\.|Holdings))"
    r"(?=[\s,.(;]|$)"
)


def target_name(text):
    signed = search(
        rf"\b(?:entered into|signed|executed|consummated)\b[^.;]{{0,80}}?{COMBINATION}\b",
        text,
    )
    region = text[signed.end() : signed.end() + 1600] if signed else text
    matches = []
    for match in LEGAL_PARTY.finditer(region):
        name = match[1].strip(", ")
        after = region[match.end() : match.end() + 110]
        if search(
            r"\b(?:merger sub(?:sidiary)?|purchaser|sponsor|acquisition corp|acquisition company)\b",
            name,
        ):
            continue
        if search(r"^.{0,95}?['\"](?:sponsor|merger sub|purchaser)['\"]", after):
            continue
        explicit_target = bool(
            search(r"^.{0,95}?['\"](?:target(?: company)?|the company)['\"]", after)
        )
        matches.append((not explicit_target, match.start(), name))
    if not matches and signed:
        return target_name(text[: signed.start()])
    return min(matches)[2] if matches else None


def filing_events(text, filing, securities):
    src = filing["source"]
    form = src["form"]
    filed = filing["filed"]
    items = set(re.findall(r"\d+\.\d+", filing.get("items", "")))
    out = []

    def add(kind, **values):
        out.append(make_event(kind, src, **values))

    if form in REGISTRATION_FORMS and search(
        r"\b(?:business combination|merger agreement)\b", text[:90000]
    ):
        add("registration_filed", date=filed)
    if form == "EFFECT" and search(r"\b(?:S-4|F-4)\b", text):
        add("s4_effective", date=filed)
    if form in DEFINITE_PROXY:
        vote = meeting_date(text)
        cutoff = search(
            rf"\b(?:tender|deliver|submit)[^.;]{{0,185}}?(?:prior to|by|no later than|on or before)\s*(?:\d{{1,2}}:\d{{2}}\s*(?:a\.m\.|p\.m\.)[^.;,]{{0,60}},?\s*(?:on\s+)?)?({DATE})",
            text[:90000],
        )
        if vote and search(
            r"\b(?:business combination|merger|extension amendment) proposal\b",
            text[:30000],
        ):
            extended = bool(
                search(r"\bextension amendment proposal\b", text[:16000])
                and not search(r"\bbusiness combination proposal\b", text[:16000])
            )
            add(
                "extension_scheduled" if extended else "vote_scheduled",
                date=vote,
                redemption_deadline=date_value(cutoff[1]) if cutoff else None,
            )
    if form == "425":
        target = target_name(text[:17000])
        if target and search(
            rf"\b(?:signed|entered into)\s+(?:a |the )?(?:definitive )?{COMBINATION}\b",
            text[:17000],
        ):
            add("deal_communication", date=filed, target=target)
    if form in {"25-NSE", "15-12G"}:
        add("delisting_notice", date=filed)
    if form not in {"8-K", "8-K/A", "6-K"}:
        return out

    if not items:
        items = set(re.findall(r"\bItem\s+(\d+\.\d+)\b", text, re.IGNORECASE))
    bca = search(
        rf"\b(?:entered into|executed|signed)\s+(?:that certain |a |the |an )?(?:definitive |amended and restated )?{COMBINATION}\b",
        text[:40000],
    )
    if "1.01" in items and bca:
        context = text[max(0, bca.start() - 240) : bca.end() + 5500]
        if not search(
            r"\b(?:previously (?:entered|executed)|letter of intent to enter|intention to enter)\b",
            context[: context.index(bca[0]) + 1],
        ):
            min_cash = search(
                rf"\b(?:minimum (?:cash|available cash|cash balance|aggregate cash)(?: condition| requirement)?)[^.;]{{0,105}}?\$\s*{AMOUNT}",
                context,
            )
            no_minimum = search(
                r"\b(?:no|does not contain a|not subject to a) minimum cash (?:condition|requirement)\b",
                context,
            )
            outside = search(
                rf"\b(?:outside date|termination date)\b[^.;]{{0,95}}?({DATE})", context
            )
            bca_date = dated_statement(
                context, r"\b(?:entered into|executed|signed)\b", filed
            )
            add(
                "bca_signed",
                date=bca_date,
                target=target_name(context),
                min_cash=amount(min_cash) if min_cash else 0 if no_minimum else None,
                outside_date=date_value(outside[1]) if outside else None,
                amendment=bool(search(r"\bamended and restated\b", bca[0])),
            )
    if not bca and form in {"8-K", "8-K/A"}:
        loi = search(
            r"\b(?:entered into|executed|signed)\s+(?:a |the )?(?:non[- ]binding )?(?:letter of intent|term sheet)\s+with\s+([A-Z][A-Za-z0-9&' ./-]{3,90}?(?:,?\s+(?:Inc\.?|Corp\.?|LLC|Limited|Ltd\.?|Corporation)))(?=[ ,.(]|$)",
            text[:45000],
        )
        if (
            loi
            and loi[1][0].isupper()
            and not search(r"\b(?:the company|potential target|unnamed)\b", loi[1])
        ):
            add("loi", date=filed, target=loi[1].strip(", "))
    if "1.02" in items and search(
        rf"\b(?:mutually agreed to terminate|terminated|delivered (?:a )?notice of termination of)\s+(?:the |a |its )?{COMBINATION}\b|\b{COMBINATION}\s+(?:was|has been|is hereby) terminated\b",
        text[:45000],
    ):
        add(
            "bca_terminated",
            date=dated_statement(
                text[:45000], r"\b(?:terminated|termination)\b", filed
            ),
        )
    ipo = search(
        r"\b(?:consummated|completed|closed)\s+(?:its |the |our )?(?:previously announced )?initial public offering(?: \(.*?\))? of\b",
        text[:45000],
    )
    if ipo:
        ipo_date = dated_statement(
            text[: ipo.end() + 250],
            r"(?:consummated|completed|closed)\s+(?:its |the |our )?(?:previously announced )?initial public offering",
            filed,
        )
        head = text[max(0, ipo.start() - 500) : ipo.end() + 4600]
        unit_count = search(
            rf"\binitial public offering(?: \([^)]+\))? of\s+({NUM})\s+units\b", head
        )
        deposit = search(
            rf"\$\s*{AMOUNT}\b[^;]{{0,150}}?\b(?:placed|deposited)\s+(?:in|into)\s+[^;]{{0,70}}?trust account\b",
            head,
        )
        add(
            "ipo_closed",
            date=ipo_date,
            tickers=securities,
            units=number(unit_count[1]) if unit_count else None,
            deposit=amount(deposit),
        )
    close = search(
        r"\b(?:consummated|completed|closed)\s+(?:the |its |a )?(?:previously announced )?(?:business combination|merger)\b|\b(?:business combination|merger)\s+(?:was |has been )?(?:consummated|completed)\b",
        text[:45000],
    )
    close_item = (
        "5.06" in items
        or "2.01" in items
        or (form == "6-K" and close and "closing" in text[:1000].lower())
    )
    ceased_shell = "5.06" in items and search(
        r"\b(?:ceased to be|is no longer) (?:a )?shell company\b", text[:250000]
    )
    if not close and ceased_shell:
        close = (
            search(r"\b(?:was |were )?merged with and into\b", text[:45000])
            or ceased_shell
        )
    if close and close_item:
        close_date = dated_statement(
            text[: close.end() + 100],
            r"\b(?:consummated|completed|closed|merged with and into)\b",
            filing.get("period") or filed,
        )
        symbol = search(
            r"\b(?:trade|trading)\b[^.;]{0,140}?\bunder (?:the )?(?:ticker |trading )?symbol\s*['\"]([A-Z][A-Z0-9]{1,9})['\"]",
            text[:45000],
        )
        float_match = search(
            rf"(?:public(?:ly traded)? (?:float|shares outstanding after (?:closing|redemption))|public float following the closing)[^.;]{{0,90}}?(?:of|was|is|approximately)\s*(?:approximately\s*)?({NUM})\b",
            text[:90000],
        )
        lockup = search(
            rf"\b(?:sponsor|pipe)[^.;]{{0,65}}?lock[- ]?up[^.;]{{0,110}}?(?:expire|ends?|terminate)(?:s|d)?\s+(?:on\s+)?({DATE})",
            text,
        )
        add(
            "deal_closed",
            date=close_date,
            target=target_name(text[:45000]),
            post_close_ticker=securities.get("common")
            or (symbol[1] if symbol else None),
            post_close_warrant_ticker=securities.get("warrant"),
            float_shares=number(float_match[1]) if float_match else None,
            lockup_expiry=date_value(lockup[1]) if lockup else None,
        )
    if search(
        r"\b(?:will redeem all|has redeemed all|redeemed all)\b[^.;]{0,100}?\bpublic shares\b",
        text[:48000],
    ) and search(r"\b(?:liquidat(?:e|ing|ion)|wind(?:ing)? up)\b", text[:48000]):
        liquidated = search(
            rf"\b(?:redeem(?:ed)? all|liquidat(?:e|ed|ion))\b[^.;]{{0,145}}?(?:effective|on|as of)\s+({DATE})",
            text[:48000],
        )
        add("liquidated", date=date_value(liquidated[1]) if liquidated else filed)
    if "3.01" in items:
        add("delisting_notice", date=filed)
    if {"5.07", "8.01"} & items:
        extension = search(
            rf"\bextend(?:ed|ing)?\b[^.;]{{0,230}}?(?:\bfrom\s+{DATE}\s+)?\b(?:to|until)\s+({DATE})",
            text[:45000],
        )
        extension_vote = (
            "5.07" in items
            and extension
            and search(r"\b(?:approved|passed|adopted)\b", text[:45000])
        )
        redemption = search(
            rf"\b({NUM})\s+(?:class a |public |ordinary ){{0,3}}shares\b[^.;]{{0,160}}?\b(?:elected to redeem|were redeemed|exercised (?:their |the )?redemption rights|redeemed)\b",
            text[:55000],
        )
        if not redemption:
            redemption = search(
                rf"\b(?:elected to redeem|redemption of|redeemed)\s+(?:an aggregate of |approximately )?({NUM})\s+(?:class a |public |ordinary ){{0,3}}shares\b",
                text[:55000],
            )
        redeemed = number(redemption[1]) if redemption else None
        percent = search(
            rf"\b(?:redemption(?:s| rate)?|redeemed shares)[^.;]{{0,85}}?(?:representing|of|was|were)\s+(?:approximately\s+)?({NUM})\s*%\s+(?:of (?:the |its )?)?(?:public shares|shares issued in the IPO)\b",
            text[:55000],
        )
        redeemed_pct = number(percent[1]) / 100 if percent else None
        if redeemed_pct is not None and not 0 <= redeemed_pct <= 1:
            redeemed_pct = None
        dates = {
            "date": meeting_date(text) or filed,
            "redeemed_shares": redeemed,
            "redeemed_pct": redeemed_pct,
        }
        deposit = search(
            rf"\b(?:deposit(?:ed|s|ing)?|contribut(?:ed|es|ing))\s+(?:an aggregate of |approximately )?\$\s*{AMOUNT}\s+(?:into|to|in) (?:the |its )?trust account",
            text[:55000],
        )
        if extension_vote:
            context = text[max(0, extension.start() - 120) : extension.end() + 80]
            conditional = bool(
                search(
                    r"\b(?:monthly basis|up to|one month each|times, by one month|as late as|option of the sponsor|comprised of one month)\b",
                    context,
                )
            )
            months = search(
                r"\bup to\s+(\d{1,2}|twelve)\s*(?:\(\d+\))?\s*months\b", context
            )
            add(
                "extension_voted",
                **dates,
                new_deadline=None if conditional else date_value(extension[1]),
                authorized_until=date_value(extension[1]) if conditional else None,
                extension_max_months=(
                    12 if months[1].lower() == "twelve" else int(months[1])
                )
                if months
                else None,
                trust_deposit=amount(deposit),
            )
        elif extension and deposit and "8.01" in items:
            add(
                "extension_funded",
                **dates,
                new_deadline=date_value(extension[1]),
                trust_deposit=amount(deposit),
            )
        if "8.01" in items:
            monthly = search(
                r"\bdeposited\b[^.;]{0,100}?\bfor the (first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|eleventh|twelfth) month of the extension\b",
                text[:45000],
            )
            if monthly:
                ordinals = [
                    "first",
                    "second",
                    "third",
                    "fourth",
                    "fifth",
                    "sixth",
                    "seventh",
                    "eighth",
                    "ninth",
                    "tenth",
                    "eleventh",
                    "twelfth",
                ]
                add(
                    "extension_funded_month",
                    **dates,
                    funded_month=ordinals.index(monthly[1].lower()) + 1,
                )
        deal_vote = search(
            r"\b(?:approved|adopted)\s+(?:the |a )?(?:business combination|merger)(?: proposal| agreement)\b|\b(?:business combination|merger) proposal\s+(?:was |were )?approved\b",
            text[:45000],
        )
        if "5.07" in items and deal_vote:
            add("deal_approved", **dates)
        if redeemed is not None or redeemed_pct is not None:
            add(
                "redemption_results",
                **dates,
                is_deal_vote=bool(deal_vote and not extension_vote),
            )
    if "8.01" in items and search(
        r"\b(?:called for redemption|will redeem|notice of redemption)\b[^.;]{0,145}?\bwarrants\b|\bwarrants\b[^.;]{0,150}?\bcalled for redemption\b",
        text[:50000],
    ):
        price = search(
            rf"\b(?:redemption price of|at a price of)\s*\$\s*({NUM})\s+per warrant",
            text[:50000],
        )
        expiry = search(
            rf"\b(?:redemption date|exercise their warrants|warrants may be exercised)\b[^;]{{0,100}}?({DATE})",
            text[:50000],
        )
        add(
            "warrant_redemption",
            date=filed,
            redemption_price=number(price[1]) if price else None,
            redemption_deadline=date_value(expiry[1]) if expiry else None,
        )
    return out


def parse_filing(raw: str, filing: dict) -> dict:
    text, securities = document(raw)
    form = filing["source"]["form"]
    output = {
        **filing,
        "tickers": securities,
        "events": filing_events(text, filing, securities),
    }
    if form in IPO_FORMS or filing.get("agreement_type"):
        output["terms"] = terms(text, securities)
        if (
            filing.get("agreement_type") == "warrant"
            and not output["terms"]["has_warrant"]
        ):
            output["terms"] = terms(text, {**securities, "warrant": "warrant"})
            output["terms"]["tickers"] = securities
    if form in FACT_GROUP_FORMS:
        output["trust"], output["deadline"] = trust_and_deadline(
            text, filing.get("period") or filing["filed"]
        )
        output["going_concern"] = bool(
            search(
                r"\b(?:raise|raises|raised) substantial doubt\b[^.;]{0,95}?\bgoing concern\b",
                text,
            )
        )
    return output
