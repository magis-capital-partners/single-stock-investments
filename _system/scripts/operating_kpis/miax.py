"""MIAX monthly Volume & RPC report.

Primary source: the PDF linked from https://ir.miaxglobal.com/volume-rpc-reports.
MIAX does not file these statistics on an 8-K. The parser takes ``pdftotext
-layout`` text so tests never need the PDF or the network.

That site has refused automated reading since October 2026. Its monthly press
release carries the same volumes and shares, so it stands in; revenue per
contract is only in the PDF.
"""
from __future__ import annotations

import html
import re
import subprocess
import tempfile
from pathlib import Path

from operating_kpis.http_util import PLAIN_AGENT, http_get
from operating_kpis.model import LayoutError, make_point, month_period, parse_number

INDEX_URL = "https://ir.miaxglobal.com/volume-rpc-reports"
RELEASES_URL = "https://www.prnewswire.com/news/miax/?page=1&pagesize=100"
RELEASE_HREF = re.compile(r'href="(/news-releases/miami-international-holdings-reports-[a-z0-9-]*trading-results[a-z0-9-]*-\d{9}\.html)"')
RELEASE_ROWS = (
    (r"U\.S\. Equity Options Industry ADV", "options_industry_adv", "contracts_per_day", 1000.0, "ratio"),
    (r"MIAX Exchange Group Options ADV", "options_adv", "contracts_per_day", 1000.0, "ratio"),
    (r"MIAX Exchange Group Options Market Share", "options_share", "share_pct", 1.0, "percentage_points"),
    (r"U\.S\. Equities Industry ADV", "equities_industry_adv", "shares_per_day", 1_000_000.0, "ratio"),
    (r"MIAX Pearl ADV", "equities_adv", "shares_per_day", 1_000_000.0, "ratio"),
    (r"MIAX Pearl Market Share", "equities_share", "share_pct", 1.0, "percentage_points"),
    (r"MIAX Futures ADV(?: . Agricultural)?$", "futures_ag_adv", "contracts_per_day", 1.0, "ratio"),
    (r"MIAX Futures ADV . Financial", "futures_financial_adv", "contracts_per_day", 1.0, "ratio"),
)
PDF_HREF = re.compile(r'href="(image/MIH_Volume_and_RPC_Report[^"]+\.pdf)"', re.I)
MONTH_TOKEN = re.compile(r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)-\d{2}\b")
STOP_TOKEN = re.compile(r"\bQ[1-4]\b|\bYear\b")
VALUE_TOKEN = re.compile(
    r"\((?:\$)?-?[\d,]+(?:\.\d+)?\)%?|(?:\$)?-?[\d,]+(?:\.\d+)?%?|\bn/a\b",
    re.I,
)


def pdf_bytes_to_text(pdf_bytes: bytes) -> str:
    with tempfile.NamedTemporaryFile(suffix=".pdf") as handle:
        handle.write(pdf_bytes)
        handle.flush()
        try:
            proc = subprocess.run(
                ["pdftotext", "-layout", handle.name, "-"],
                capture_output=True,
                check=False,
            )
        except FileNotFoundError as exc:
            raise LayoutError(
                "pdftotext is not installed. The nightly job installs poppler-utils "
                "before fetch_operating_kpis.py."
            ) from exc
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", errors="replace")[:400]
        raise LayoutError(f"pdftotext failed: {detail}")
    return proc.stdout.decode("utf-8", errors="replace")


def _month_columns(header: str) -> list[tuple[int, int, str]]:
    found = list(MONTH_TOKEN.finditer(header))
    if len(found) < 6:
        return []
    stop = None
    for match in STOP_TOKEN.finditer(header):
        if match.start() > found[-1].start():
            stop = match.start()
            break
    columns = []
    for index, match in enumerate(found):
        period = month_period(match.group())
        if not period:
            continue
        end = found[index + 1].start() if index + 1 < len(found) else (stop or match.end() + 12)
        if stop is not None:
            end = min(end, stop)
        columns.append((match.start(), end, period))
    return columns


def _row_values(line: str, columns: list[tuple[int, int, str]]) -> dict[str, float]:
    values: dict[str, float] = {}
    for match in VALUE_TOKEN.finditer(line):
        number = parse_number(match.group())
        if number is None:
            continue
        for start, end, period in columns:
            if start - 1 <= match.start() < end:
                values[period] = number
                break
    return values


def _classify(line: str, section: str, subsection: str) -> tuple[str, str, float, str] | None:
    label = line.strip()
    if section == "options":
        if label.startswith("Industry ADV"):
            return "options_industry_adv", "contracts_per_day", 1000.0, "ratio"
        if label.startswith("MIH ADV"):
            return "options_adv", "contracts_per_day", 1000.0, "ratio"
        if label.startswith("MIH market share"):
            return "options_share", "share_pct", 1.0, "percentage_points"
        if "average RPC" in label:
            return "options_rpc", "usd_per_contract", 1.0, "ratio"
    if section == "equities":
        if label.startswith("Industry ADV"):
            return "equities_industry_adv", "shares_per_day", 1_000_000.0, "ratio"
        if label.startswith("MIH ADV"):
            return "equities_adv", "shares_per_day", 1_000_000.0, "ratio"
        if label.startswith("MIH market share"):
            return "equities_share", "share_pct", 1.0, "percentage_points"
        if "capture" in label.lower():
            return "equities_capture", "usd_per_100_shares", 1.0, "ratio"
    if section == "futures" and "from launch" not in label.lower():
        if subsection == "ag" and label.startswith("MIH - ADV"):
            return "futures_ag_adv", "contracts_per_day", 1.0, "ratio"
        if subsection == "ag" and "average RPC" in label:
            return "futures_ag_rpc", "usd_per_contract", 1.0, "ratio"
        if subsection == "financial" and label.startswith("MIH - ADV"):
            return "futures_financial_adv", "contracts_per_day", 1.0, "ratio"
        if subsection == "financial" and "average RPC" in label:
            return "futures_financial_rpc", "usd_per_contract", 1.0, "ratio"
    return None


def parse_miax_text(
    text: str,
    *,
    source_url: str,
    doc: str,
    fetched_at: str,
) -> list[dict]:
    lines = text.splitlines()
    columns: list[tuple[int, int, str]] = []
    for line in lines:
        found = _month_columns(line)
        if len(found) >= 6:
            columns = found
            break
    if not columns:
        raise LayoutError("MIAX volume report has no Jan-YY month header")

    section = ""
    subsection = ""
    points: list[dict] = []
    seen: set[str] = set()
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("Options (Equity"):
            section, subsection = "options", ""
            continue
        if stripped.startswith("U.S. Equities"):
            section, subsection = "equities", ""
            continue
        if stripped.startswith("Futures"):
            section, subsection = "futures", ""
            continue
        if section == "futures" and stripped.startswith("Agricultural"):
            subsection = "ag"
            continue
        if section == "futures" and stripped.startswith("Financial"):
            subsection = "financial"
            continue
        spec = _classify(line, section, subsection)
        if spec is None:
            continue
        kpi, unit, scale, basis = spec
        values = _row_values(line, columns)
        if not values:
            raise LayoutError(f"MIAX row {kpi} matched a label but no month columns")
        seen.add(kpi)
        for period, raw in values.items():
            points.append(
                make_point(
                    ticker="MIAX",
                    kpi=kpi,
                    period=period,
                    value=round(raw * scale, 6),
                    unit=unit,
                    source_url=source_url,
                    doc=doc,
                    fetched_at=fetched_at,
                    yoy_basis=basis,
                )
            )
    if "options_adv" not in seen or "options_share" not in seen:
        raise LayoutError(
            "MIAX volume report is missing options ADV or market share. "
            f"Parsed rows: {sorted(seen) or 'none'}."
        )
    return points


def discover_pdf_urls(index_html: str) -> list[str]:
    urls = []
    for match in PDF_HREF.finditer(index_html):
        href = match.group(1)
        if href.startswith("http"):
            urls.append(href)
        else:
            urls.append("https://ir.miaxglobal.com/" + href.lstrip("/"))
    # Preserve order, drop duplicates.
    seen: set[str] = set()
    out = []
    for url in urls:
        if url not in seen:
            seen.add(url)
            out.append(url)
    return out


def parse_pdf_file(path: Path, *, source_url: str, fetched_at: str) -> list[dict]:
    text = pdf_bytes_to_text(path.read_bytes())
    return parse_miax_text(text, source_url=source_url, doc=path.name, fetched_at=fetched_at)


def parse_miax_release(raw: str, *, source_url: str, fetched_at: str) -> list[dict]:
    """The month's own column of the table in a press release."""
    from operating_kpis.releases import Page, plain

    page = Page(plain(raw))
    top = page.at(r"Average Daily Trading Volume")
    header = next((line for line in page.lines[top:top + 4] if len(MONTH_TOKEN.findall(line)) >= 4), "")
    period = month_period(header)
    if not period:
        raise LayoutError(f"MIAX release has no month header: {source_url}")
    points = []
    for label, kpi, unit, scale, basis in RELEASE_ROWS:
        try:
            values = page.row(label, after=top, need=1)
        except LayoutError:
            continue  # financial futures began in May 2026
        points.append(make_point(ticker="MIAX", kpi=kpi, period=period, value=round(values[0] * scale, 6), unit=unit, source_url=source_url,
                                 doc=source_url.rsplit("/", 1)[-1], fetched_at=fetched_at, yoy_basis=basis))
    if not {"options_adv", "options_share"} <= {p["kpi"] for p in points}:
        raise LayoutError(f"MIAX release lost its options rows: {source_url}")
    return points


def fetch_miax_releases(fetched_at: str, *, months: int = 4) -> tuple[list[dict], list[dict]]:
    status, body, err = http_get(RELEASES_URL, timeout=30, agent=PLAIN_AGENT)
    if status != 200:
        return [], [{"ticker": "MIAX", "status": "blocked", "source_url": RELEASES_URL, "http_status": status, "note": err}]
    links = list(dict.fromkeys(RELEASE_HREF.findall(html.unescape(body.decode("utf-8", errors="replace")))))
    if not links:
        raise LayoutError("The press wire lists no monthly MIAX releases")
    points: dict[tuple[str, str], dict] = {}
    sources = []
    for link in links[:months * 2]:  # each month is posted twice
        named = month_period(re.sub(r"-", " ", link))
        if named and ("options_adv", named) in points:
            continue
        url = "https://www.prnewswire.com" + link
        code, raw, problem = http_get(url, timeout=30, agent=PLAIN_AGENT)
        if code != 200:
            sources.append({"ticker": "MIAX", "status": "blocked", "source_url": url, "http_status": code, "note": problem})
            continue
        for point in parse_miax_release(raw.decode("utf-8", errors="replace"), source_url=url, fetched_at=fetched_at):
            points.setdefault((point["kpi"], point["period"]), point)
        sources.append({"ticker": "MIAX", "status": "ok", "source_url": url})
    return list(points.values()), sources


def fetch_miax(fetched_at: str) -> tuple[list[dict], list[dict]]:
    status, body, err = http_get(INDEX_URL)
    if status != 200:
        points, sources = fetch_miax_releases(fetched_at)
        return points, [{
            "ticker": "MIAX",
            "status": "blocked",
            "source_url": INDEX_URL,
            "http_status": status,
            "note": err or "volume-rpc index was not readable",
        }, *sources]
    urls = discover_pdf_urls(body.decode("utf-8", errors="replace"))
    if not urls:
        raise LayoutError("MIAX volume-rpc page linked no Volume and RPC PDFs")
    points: list[dict] = []
    sources = []
    for url in urls:
        pdf_status, pdf_body, pdf_err = http_get(url)
        doc = url.rsplit("/", 1)[-1]
        if pdf_status != 200 or not pdf_body.startswith(b"%PDF"):
            sources.append({
                "ticker": "MIAX",
                "status": "blocked",
                "source_url": url,
                "http_status": pdf_status,
                "note": pdf_err or "response was not a PDF",
            })
            continue
        text = pdf_bytes_to_text(pdf_body)
        points.extend(parse_miax_text(text, source_url=url, doc=doc, fetched_at=fetched_at))
        sources.append({"ticker": "MIAX", "status": "ok", "source_url": url, "doc": doc})
    if not points:
        raise LayoutError("MIAX PDFs were downloaded but produced no points")
    return points, sources
