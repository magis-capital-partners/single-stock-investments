"""Fixture tests for issuer operating KPIs. No network."""
from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import threading
import unittest
import zipfile
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "_system" / "scripts"))

import fetch_operating_kpis  # noqa: E402
from build_kpi_trends import apply_display_cap  # noqa: E402
from ci_rebuild_profile import PROFILES, step_policy  # noqa: E402
from operating_kpis.cboe import parse_cboe_xlsx  # noqa: E402
from operating_kpis.cme import parse_cme_release  # noqa: E402
from operating_kpis.filings import parse_filing  # noqa: E402
from operating_kpis.ice import parse_ice_release  # noqa: E402
from operating_kpis import disclosures, miax, psk, releases  # noqa: E402
from operating_kpis.http_util import PLAIN_AGENT  # noqa: E402
from operating_kpis.miax import parse_miax_text  # noqa: E402
from operating_kpis.model import LayoutError, attach_yoy, make_point, period_end  # noqa: E402
from operating_kpis.occ import parse_occ_csv, points_from_months  # noqa: E402
from operating_kpis.registry import ADAPTERS  # noqa: E402
from operating_kpis.trends import LABELS, _format_level, change_text, own_measure, select_shard_series  # noqa: E402
from scaffold_industry_kpi_ledgers import merge_template_kpis  # noqa: E402

FIXTURE = ROOT / "_system" / "scripts" / "tests" / "fixtures" / "operating_kpis" / "miax_2026_layout.txt"
CBOE_OCT_2026 = FIXTURE.parent / "cboe_october_2026_sheet.tsv"
FETCHED = "2026-10-20T00:00:00Z"


def _by_kpi(points: list[dict]) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {}
    for point in points:
        out.setdefault(point["kpi"], {})[point["period"]] = point["value"]
    return out


class MiaxLayoutTests(unittest.TestCase):
    def test_september_levels_and_december_excludes_year_to_date(self) -> None:
        text = FIXTURE.read_text(encoding="utf-8")
        points = parse_miax_text(
            text,
            source_url="https://ir.miaxglobal.com/image/MIH_Volume_and_RPC_Report_10062026.pdf",
            doc="MIH_Volume_and_RPC_Report_10062026.pdf",
            fetched_at=FETCHED,
        )
        values = _by_kpi(points)
        self.assertEqual(values["options_adv"]["2026-09"], 10_712_000)
        self.assertEqual(values["options_industry_adv"]["2026-09"], 64_239_000)
        self.assertEqual(values["options_share"]["2026-09"], 16.7)
        self.assertEqual(values["options_rpc"]["2026-09"], 0.098)
        self.assertEqual(values["equities_adv"]["2026-09"], 103_000_000)
        self.assertEqual(values["equities_share"]["2026-09"], 0.6)
        self.assertEqual(values["equities_capture"]["2026-09"], 0.010)
        self.assertEqual(values["futures_ag_adv"]["2026-09"], 8036)
        self.assertEqual(values["futures_ag_rpc"]["2026-09"], 2.323)
        self.assertEqual(values["futures_financial_adv"]["2026-09"], 2226)
        self.assertEqual(values["futures_financial_rpc"]["2026-09"], -1.432)
        self.assertNotIn("2026-10", values["options_adv"])
        self.assertNotIn("2026-12", values["options_adv"])
        # Year-to-date industry ADV is 64,327 thousand. It must not land on December.
        self.assertNotIn(64_327_000, values["options_industry_adv"].values())
        share = next(point for point in points if point["kpi"] == "options_share")
        self.assertEqual(share["unit"], "share_pct")
        self.assertEqual(share["yoy_basis"], "percentage_points")

    def test_missing_header_is_a_layout_error(self) -> None:
        with self.assertRaises(LayoutError):
            parse_miax_text("no table here\n", source_url="u", doc="d", fetched_at=FETCHED)


class YoyTests(unittest.TestCase):
    def test_share_yoy_is_percentage_points_and_prose_yoy_is_kept(self) -> None:
        points = [
            make_point(
                ticker="MIAX", kpi="options_share", period="2025-09", value=17.6,
                unit="share_pct", source_url="u", doc="d", fetched_at=FETCHED,
                yoy_basis="percentage_points",
            ),
            make_point(
                ticker="MIAX", kpi="options_share", period="2026-09", value=16.7,
                unit="share_pct", source_url="u", doc="d", fetched_at=FETCHED,
                yoy_basis="percentage_points",
            ),
            make_point(
                ticker="CME", kpi="total_adv", period="2026-09", value=31_800_000,
                unit="contracts_per_day", source_url="u", doc="d", fetched_at=FETCHED,
            ),
        ]
        points[-1]["yoy"] = 0.22
        attached = {(row["ticker"], row["period"]): row for row in attach_yoy(points)}
        share = attached[("MIAX", "2026-09")]
        self.assertEqual(share["yoy_basis"], "percentage_points")
        self.assertEqual(share["yoy"], -0.9)
        self.assertEqual(attached[("CME", "2026-09")]["yoy"], 0.22)


def _xlsx(rows: list[list[str]], *, sheet_name: str = "2026") -> bytes:
    def col_name(index: int) -> str:
        name = ""
        index += 1
        while index:
            index, remainder = divmod(index - 1, 26)
            name = chr(65 + remainder) + name
        return name

    sheet_rows = []
    for row_index, row in enumerate(rows, start=1):
        cells = []
        for col_index, value in enumerate(row):
            if value == "":
                continue
            ref = f"{col_name(col_index)}{row_index}"
            escaped = (
                value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            )
            cells.append(
                f'<c r="{ref}" t="inlineStr"><is><t>{escaped}</t></is></c>'
            )
        sheet_rows.append(f'<row r="{row_index}">{"".join(cells)}</row>')
    sheet = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"<sheetData>{''.join(sheet_rows)}</sheetData></worksheet>"
    )
    workbook = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<sheets><sheet name="{sheet_name}" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        'Target="worksheets/sheet1.xml"/></Relationships>'
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/></Relationships>'
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        "</Types>"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as book:
        book.writestr("[Content_Types].xml", content_types)
        book.writestr("_rels/.rels", root_rels)
        book.writestr("xl/workbook.xml", workbook)
        book.writestr("xl/_rels/workbook.xml.rels", rels)
        book.writestr("xl/worksheets/sheet1.xml", sheet)
    return buffer.getvalue()


class CboeWorkbookTests(unittest.TestCase):
    def test_scales_adv_share_and_rpc_and_skips_off_exchange(self) -> None:
        header = ["Period", "Jan-26", "Feb-26", "Mar-26", "Apr-26", "May-26", "Jun-26", "Jul-26", "Aug-26", "Sep-26"]
        rows = [
            header,
            ["ADV/ADNV"],
            ["Multiply-listed options", "1", "1", "1", "1", "1", "1", "1", "1", "15.382"],
            ["Index options", "1", "1", "1", "1", "1", "1", "1", "1", "2"],
            ["Futures - ADV", "1", "1", "1", "1", "1", "1", "1", "1", "0.4"],
            ["U.S. Equities - Exchange - ADV", "1", "1", "1", "1", "1", "1", "1", "1", "1.5"],
            ["U.S. Equities - Off-Exchange - ADV", "9", "9", "9", "9", "9", "9", "9", "9", "9"],
            ["Market Share"],
            ["Multiply-listed options", "0.1", "0.1", "0.1", "0.1", "0.1", "0.1", "0.1", "0.1", "0.167"],
            ["U.S. Equities - Exchange", "0.1", "0.1", "0.1", "0.1", "0.1", "0.1", "0.1", "0.1", "0.05"],
            ["U.S. Equities - Off-Exchange", "0.9", "0.9", "0.9", "0.9", "0.9", "0.9", "0.9", "0.9", "0.9"],
            ["Rolling Three-Month RPC"],
            ["Multiply-listed options", "0.1", "0.1", "0.1", "0.1", "0.1", "0.1", "0.1", "0.1", "0.042"],
            ["Index options", "0.2", "0.2", "0.2", "0.2", "0.2", "0.2", "0.2", "0.2", "0.55"],
            ["Futures - per contract", "1", "1", "1", "1", "1", "1", "1", "1", "1.1"],
            ["ADV for Select Products"],
            ["SPX options", "1", "1", "1", "1", "1", "1", "1", "1", "3"],
            ["Mini VIX futures", "9", "9", "9", "9", "9", "9", "9", "9", "9"],
            ["VIX futures", "1", "1", "1", "1", "1", "1", "1", "1", "0.2"],
        ]
        points = parse_cboe_xlsx(_xlsx(rows), source_url="https://cdn.cboe.com/x.xlsx", doc="x.xlsx", fetched_at=FETCHED)
        values = _by_kpi(points)
        self.assertEqual(values["options_multilist_adv"]["2026-09"], 15382)
        self.assertEqual(values["options_multilist_share"]["2026-09"], 16.7)
        self.assertEqual(values["options_multilist_rpc"]["2026-09"], 0.042)
        self.assertEqual(values["us_equities_adv"]["2026-09"], 1_500_000_000)
        self.assertEqual(values["spx_options_adv"]["2026-09"], 3000)
        self.assertEqual(values["vix_futures_adv"]["2026-09"], 200)
        self.assertNotIn(9_000, values["options_multilist_adv"].values())
        self.assertNotIn(90.0, values["us_equities_share"].values())

    def test_october_2026_layout_reads_labels_from_the_period_column(self) -> None:
        # Real "2026" sheet: Cognos lookup keys in columns A-L, the table from column M.
        rows = [line.rstrip("\n").split("\t") for line in CBOE_OCT_2026.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(rows[3][12], "Period")
        points = parse_cboe_xlsx(_xlsx(rows), source_url="https://cdn.cboe.com/x.xlsx", doc="x.xlsx", fetched_at=FETCHED)
        values = _by_kpi(points)
        self.assertEqual(values["options_multilist_adv"]["2026-10"], 14_252_668)
        self.assertEqual(values["options_multilist_adv"]["2026-09"], 15_382_323)
        self.assertEqual(values["options_index_adv"]["2026-10"], 6_889_067)
        self.assertEqual(values["options_multilist_share"]["2026-10"], 21.391252)
        self.assertEqual(values["options_multilist_rpc"]["2026-09"], 0.052279)
        self.assertNotIn("2026-10", values["options_multilist_rpc"])
        self.assertEqual(values["futures_adv"]["2026-10"], 237_451)
        self.assertEqual(values["us_equities_adv"]["2026-10"], 1_527_648_748)
        self.assertEqual(values["spx_options_adv"]["2026-10"], 5_490_637)
        self.assertEqual(values["vix_futures_adv"]["2026-10"], 231_109)
        self.assertNotIn("2026-11", values["options_multilist_adv"])
        self.assertEqual({p["period"] for p in points if p["kpi"] == "options_multilist_adv"},
                         {f"2026-{m:02d}" for m in range(1, 11)})

    def test_month_header_without_a_period_label_column_is_a_layout_error(self) -> None:
        rows = [line.rstrip("\n").split("\t") for line in CBOE_OCT_2026.read_text(encoding="utf-8").splitlines()]
        rows[3][12] = ""
        with self.assertRaises(LayoutError):
            parse_cboe_xlsx(_xlsx(rows), source_url="u", doc="d", fetched_at=FETCHED)


class RoyalGoldExhibitTests(unittest.TestCase):
    def _parse(self, name: str) -> list[dict]:
        text = (FIXTURE.parent / name).read_text(encoding="utf-8")
        return parse_filing("RGLD", text, filing={"accessionNumber": "a", "filingDate": "2026-11-04"},
                            source_url="u", fetched_at=FETCHED)

    def test_q3_2026_record_sales_volume_headline(self) -> None:
        points = self._parse("rgld_q3_2026_exhibit_head.txt")
        self.assertEqual([(p["period"], p["kpi"], p["value"], p["yoy"]) for p in points],
                         [("2026Q3", "total_geos_sold", 109_000.0, 0.4952)])

    def test_q2_2026_sales_volume_headline_is_unchanged(self) -> None:
        points = self._parse("rgld_q2_2026_exhibit_head.txt")
        self.assertEqual([(p["period"], p["kpi"], p["value"], p["yoy"]) for p in points],
                         [("2026Q2", "total_geos_sold", 100_000.0, 0.5649)])

    def test_reworded_headline_still_produces_no_points(self) -> None:
        text = (FIXTURE.parent / "rgld_q3_2026_exhibit_head.txt").read_text(encoding="utf-8")
        text = text.replace("Record sales volume of", "Record volume of")
        self.assertEqual(parse_filing("RGLD", text, filing={}, source_url="u", fetched_at=FETCHED), [])


class OccCsvTests(unittest.TestCase):
    def test_occ_totl_calls_plus_puts(self) -> None:
        text = """
ACTIVITY DATE : 09/30/2026
Calls
OCC-TOTL,456743189,0,0,0,21749675
OCC-TOTAL,999,0,0,0,999
Puts
OCC-TOTL,250190921,0,0,0,11913853
Monthly Totals
OCC-TOTAL,1400000000,0,0,0,999
"""
        parsed = parse_occ_csv(
            text, kind="equity", period="2026-09", source_url="https://marketdata.theocc.com/x", fetched_at=FETCHED
        )
        self.assertEqual(parsed["period"], "2026-09")
        self.assertEqual(parsed["contracts"], 456743189 + 250190921)
        self.assertEqual(parsed["adv"], 21749675 + 11913853)
        etf = dict(parsed)
        etf["kind"] = "etf"
        etf["adv"] = 30_000_000
        etf["contracts"] = 100
        points = points_from_months([parsed, etf], fetched_at=FETCHED)
        adv = next(point for point in points if point["kpi"] == "equity_etf_options_adv")
        self.assertEqual(adv["value"], parsed["adv"] + 30_000_000)
        self.assertEqual(adv["ticker"], "OCC")


class CmeIceTests(unittest.TestCase):
    def test_cme_prose_levels(self) -> None:
        text = (
            "CME Group reported September 2026 volume with 10.5 million contracts, up 12%. "
            "Interest Rate ADV increased 4% to 5.0 million. "
            "Metals ADV of 1.2 million."
        )
        points = parse_cme_release(text, source_url="u", doc="d", fetched_at=FETCHED)
        by_kpi = {point["kpi"]: point for point in points}
        self.assertEqual(by_kpi["total_adv"]["period"], "2026-09")
        self.assertEqual(by_kpi["total_adv"]["value"], 10_500_000)
        self.assertEqual(by_kpi["total_adv"]["yoy"], 0.12)
        self.assertEqual(by_kpi["interest_rate_adv"]["value"], 5_000_000)
        self.assertIsNone(by_kpi["metals_adv"]["yoy"])

    def test_ice_rates_without_levels_produce_no_points(self) -> None:
        text = "ICE September 2026 statistics. Total average daily volume (ADV) up 51% y/y."
        points, note = parse_ice_release(text, source_url="u", doc="d", fetched_at=FETCHED)
        self.assertEqual(points, [])
        self.assertIn("year-over-year", note or "")

    def test_ice_stated_level_is_kept(self) -> None:
        text = "September 2026. Total average daily volume (ADV) of 12.5 million."
        points, note = parse_ice_release(text, source_url="u", doc="d", fetched_at=FETCHED)
        self.assertIsNone(note)
        self.assertEqual(points[0]["kpi"], "total_adv")
        self.assertEqual(points[0]["value"], 12_500_000)


def _excerpts() -> dict[str, tuple[str, str]]:
    """Reader name -> (address, the lines of the real document that the reader uses)."""
    text = (FIXTURE.parent / "results_excerpts.txt").read_text(encoding="utf-8")
    return {name: (url, body) for name, url, body in (block.split("\n", 2) for block in text.split("=== ")[1:])}


# Reader: quarter it is filed under, exact end, and each figure with its growth (a ratio) or change (points).
RESULTS = {
    "spgi_release": ("2026Q3", "2026-09-30", {"ratings_revenue_m": (1271, .025), "ratings_transaction_revenue_m": (677, .013473),
                                              "subscription_revenue_m": (1719, .058498), "index_asset_fees_m": (375, .237624)}),
    "spgi_report": ("2026Q3", "2026-09-30", {"index_linked_aum_m": (6_517_000, .26), "rated_issuance_m": (1_227_000, .076316)}),
    "cprt_release": ("2026Q3", "2026-10-31", {"operating_margin_pct": (30.0942, -7.1943), "us_service_revenue_m": (863.462, .009267),
                                              "international_service_revenue_m": (157.42, .154859)}),
    "googl_release": ("2026Q3", "2026-09-30", {"search_revenue_m": (63350, .119911), "cloud_revenue_m": (30709, 1.026061),
                                               "cloud_operating_income_m": (11121, 2.094324), "capital_spending_m": (51355, 1.14399)}),
    "googl_report": ("2026Q3", "2026-09-30", {"cloud_backlog_m": (567700, None)}),
    "amzn_release": ("2026Q3", "2026-09-30", {"aws_revenue_m": (45984, .393201), "aws_operating_income_m": (17773, .554399),
                                              "retail_operating_income_m": (10303, .720608), "capital_spending_m": (77259, 1.201425)}),
    "amzn_report": ("2026Q3", "2026-09-30", {"cloud_backlog_m": (578000, None)}),
    "bn_release": ("2026Q3", "2026-09-30", {"distributable_earnings_per_share": (.64, .142857), "fee_bearing_capital_m": (682000, None),
                                            "fee_related_earnings_growth_pct": (15, None)}),
    "ma_release": ("2026Q3", "2026-09-30", {"payments_volume_growth_pct": (7, None), "cross_border_volume_growth_pct": (11, None),
                                            "processed_transactions_growth_pct": (9, None), "client_incentives_growth_pct": (18, None),
                                            "services_revenue_growth_pct": (19, None)}),
    "v_release": ("2026Q3", "2026-09-30", {"payments_volume_growth_pct": (9, None), "cross_border_volume_growth_pct": (14, None),
                                           "processed_transactions": (74_200_000_000, .1), "client_incentives_growth_pct": (21, None)}),
    "mco_release": ("2026Q3", "2026-09-30", {"analytics_revenue_m": (936, .029703), "analytics_recurring_revenue_m": (3688, .078994),
                                             "ratings_revenue_m": (1087, -.010018), "ratings_transaction_revenue_m": (714, -.051793),
                                             "rated_issuance_growth_pct": (-2, None)}),
    "msci_release": ("2026Q3", "2026-09-30", {"subscription_retention_pct": (95, .3), "subscription_abr_m": (2596.3, .087774),
                                              "subscription_organic_growth_pct": (8.7, None), "index_linked_aum_m": (2_905_000, .313885),
                                              "index_fee_bps": (2.28, -.13)}),
    "hei_release": ("2026Q3", "2026-10-31", {"flight_support_organic_growth_pct": (9, None), "electronic_organic_growth_pct": (25, None)}),
    "wcn_release": ("2026Q3", "2026-09-30", {"price_mix_pct": (5.5, None), "collection_volume_growth_pct": (-1.2, None),
                                             "organic_growth_pct": (4.5, None), "operating_margin_pct": (20.5356, 2.6542)}),
    "axp_tables": ("2026Q3", "2026-09-30", {"billed_business_m": (454000, .078385), "net_card_fees_m": (2969, .163857),
                                            "net_write_off_rate_pct": (1.8, -.1)}),
    "csu_release": ("2026Q3", "2026-09-30", {"organic_growth_pct": (2, None), "acquisition_capital_deployed_m": (609, None), "fcfa2s_m": (443, -.162571)}),
}


def _read(name: str, text: str, ticker: str = "TEST", url: str = "https://issuer.test/r", filed: str = "2026-11-01") -> tuple[list[dict], str | None]:
    return releases.points_from(ticker, text, getattr(releases, name), url=url, doc="r", filed=filed, fetched_at=FETCHED)


class ResultsReaderTests(unittest.TestCase):
    """Every reader against lines cut from the company's own September or October 2026 quarter."""

    def test_each_company_s_figures(self) -> None:
        excerpts = _excerpts()
        for name, (quarter, end, expected) in RESULTS.items():
            with self.subTest(name):
                url, text = excerpts[name]
                points, stopped = _read(name, text, url=url)
                self.assertIsNone(stopped)
                self.assertEqual({(p["period"], p["fiscal_period_end"]) for p in points}, {(quarter, end)})
                self.assertEqual({p["kpi"]: (p["value"], p["yoy"]) for p in points}, expected)
                self.assertTrue(all(p["source_url"] == url and p["claim_type"] == "fact" for p in points))
                # Only accounts count as primary evidence for a forecast. These describe the business.
                self.assertFalse(any("source_kind" in p for p in points))

    def test_every_reader_and_label_is_covered(self) -> None:
        used = {source[3].__name__ for sources in releases.SOURCES.values() for source in sources} | {"csu_release"}
        self.assertEqual(used, set(RESULTS))
        self.assertEqual({kpi for _, _, found in RESULTS.values() for kpi in found} - set(LABELS), set())
        listed = [ticker for ticker, _ in ADAPTERS]
        self.assertEqual(len(listed), len(set(listed)))
        self.assertLessEqual({*releases.SOURCES, "CSU", "TEQ.ST"}, set(listed))

    def test_a_changed_layout_keeps_what_was_read_and_says_what_stopped(self) -> None:
        points, stopped = _read("googl_release", _excerpts()["googl_release"][1].replace("Operating income (loss):", "Profit by segment:"))
        self.assertEqual(points, [])
        self.assertIn("Operating income", stopped)
        points, stopped = _read("wcn_release", _excerpts()["wcn_release"][1].replace("Operating income", "Profit"))
        self.assertEqual({p["kpi"] for p in points}, {"price_mix_pct", "collection_volume_growth_pct", "organic_growth_pct"})
        self.assertIn("Operating income", stopped)

    def test_s_and_p_gives_issuance_by_year_in_its_annual_report(self) -> None:
        points, stopped = _read("spgi_report", _excerpts()["spgi_report, annual"][1], filed="2026-02-11")
        self.assertIsNone(stopped)
        issued = next(p for p in points if p["kpi"] == "rated_issuance_m")
        self.assertEqual((issued["period"], issued["fiscal_period_end"]), ("2025", "2025-12-31"))
        self.assertEqual(next(p["period"] for p in points if p["kpi"] == "index_linked_aum_m"), "2025Q4")

    def test_page_text_keeps_words_whole_and_rows_on_one_line(self) -> None:
        raw = ("<div><span>Pay</span><span>ments</span> Vol&shy;ume</div><table><tr><td>Payments<br/>Volume</td><td>$</td><td>1,234</td>"
               "<td>(5</td><td>)%</td></tr></table><ix:header>hidden 99</ix:header>")
        page = releases.Page(releases.plain(raw))
        self.assertIn("Payments Vol", page.flat)
        self.assertNotIn("hidden", page.flat)
        self.assertEqual(page.row(r"Payments Volume", need=1), [1234.0, -5.0])
        self.assertEqual(releases.Page("Volume | (\u20131.2)% | (1.2)% | -1.2%").row("Volume"), [-1.2] * 3, "one minus, however it is printed")

    def test_fiscal_quarters_are_filed_under_the_calendar_quarter_they_cover(self) -> None:
        for end, quarter in ((date(2026, 10, 31), "2026Q3"), (date(2026, 9, 30), "2026Q3"), (date(2026, 1, 31), "2025Q4"), (date(2025, 12, 31), "2025Q4")):
            self.assertEqual(releases.quarter_of(end), quarter)


class WordingTests(unittest.TestCase):
    """Other quarters of the same companies. A reader must not borrow a number that belongs to something else."""

    HEICO = ("Results for the year ended October 31, 2024. The Flight Support Group's net sales increased 15% to a record $691.8 million in the fourth quarter of fiscal "
             "2024, up from $601.7 million in the fourth quarter of fiscal 2023. The Flight Support Group's net sales increased 49% to a record $2,639.4 million in the "
             "fiscal year ended October 31, 2024. The Flight Support Group's net sales increase in the fourth quarter and fiscal year ended October 31, 2024 reflects "
             "strong organic growth of 12% and 13%, respectively. The Flight Support Group's operating income increased 35%. The Electronic Technologies Group's net sales "
             "were $336.2 million in the fourth quarter of fiscal 2024, as compared to $342.5 million in the fourth quarter of fiscal 2023. {} The Electronic Technologies "
             "Group's net sales increased 3% to a record $1,263.6 million in the fiscal year ended October 31, 2024. The net sales increase reflects organic growth of 2%. "
             "The Electronic Technologies Group's operating income was $83.0 million, with organic growth of 40% in space.")

    def test_heico_s_quarter_is_never_filled_from_its_year_or_another_group(self) -> None:
        for sentence, electronic in (("The net sales decrease principally reflects lower defense net sales.", None),
                                     ("The net sales decrease reflects an organic net sales decline of 6%.", -6),
                                     ("Organic net sales fell 4%, partially offset by our acquisitions.", -4),
                                     ("The net sales increase reflects strong 11% organic growth and our acquisitions.", 11),
                                     ("The net sales decrease reflects negative organic growth of 2%.", -2),
                                     ("The net sales decrease reflects negative 2% organic growth.", -2),
                                     ("The net sales decrease reflects organic growth of (2)%.", -2),
                                     ("The net sales decrease reflects an organic net sales decrease of (2%).", -2)):
            with self.subTest(sentence):
                points, stopped = _read("hei_release", self.HEICO.format(sentence), filed="2024-12-17")
                self.assertIsNone(stopped)
                self.assertEqual({p["kpi"]: p["value"] for p in points}, {"flight_support_organic_growth_pct": 12}
                                 | ({} if electronic is None else {"electronic_organic_growth_pct": electronic}))
        first = ("Results for the three months ended January 31, 2024. The Flight Support Group's net sales increased 67% to a record $618.7 million in the first quarter of "
                 "fiscal 2024. The net sales increase reflects strong 12% organic growth. The Flight Support Group's operating income increased 63%. The Electronic "
                 "Technologies Group's net sales increased 12% to $285.9 million in the first quarter of fiscal 2024. The net sales increase is mainly attributable to the impact "
                 "from our fiscal 2023 acquisitions and increased organic net sales of our aerospace products, partially offset by lower organic net sales of our medical products. "
                 "The Electronic Technologies Group's operating income was $55.3 million in the first quarter of fiscal 2024, with organic growth of 40% in space.")
        points, stopped = _read("hei_release", first, filed="2024-02-26")
        self.assertEqual(([p["value"] for p in points], stopped), ([12], None))
        for sentence in ("Organic growth came to roughly 5% for the group.", "The net sales decrease reflects an organic net sales shift of 5%."):
            points, stopped = _read("hei_release", self.HEICO.format(sentence), filed="2024-12-17")
            self.assertEqual([p["value"] for p in points], [12])
            self.assertRegex(stopped, "new way|neither up nor down")

    def test_brookfield_s_yearly_change_comes_from_its_own_figure_a_year_before(self) -> None:
        """In November 2026 it said +13%: since December. Against a year earlier it was +17%."""
        text = _excerpts()["bn_release"][1]
        now, _ = _read("bn_release", text)
        ago, _ = _read("bn_release", text.replace("2026", "2025").replace("$682 billion", "$581 billion"), filed="2025-11-13")
        filed = {(p["kpi"], p["period"]): p["yoy"] for p in attach_yoy(ago + now)}
        self.assertAlmostEqual(filed["fee_bearing_capital_m", "2026Q3"], .1738, 4)
        # Its year-end release gives the growth in fees for the year only. That is not the quarter's.
        head = text.split("Asset Management delivered")[0].replace("September 30, 2026", "December 31, 2025")
        year = "Fee-bearing capital increased by 12% to $603 billion, supporting a 22% increase in fee-related earnings to $3.0 billion for the year."
        points, stopped = _read("bn_release", head + year, filed="2026-02-12")
        self.assertIsNone(stopped)
        self.assertEqual({p["kpi"]: p["value"] for p in points}, {"distributable_earnings_per_share": .64, "fee_bearing_capital_m": 603000})
        self.assertIn("fee-related", _read("bn_release", head + "Fee-bearing capital of $603 billion.", filed="2026-02-12")[1])

    def test_brookfield_s_figure_a_share_is_the_one_before_gains(self) -> None:
        table = "for the quarter ended September 30, 2026\nDistributable earnings before realizations3 | 1,496 | 1,333 |\n{}| 0.64 | 0.56 |\nRealized gains | 230 | 170 |\n\u2014 Per Brookfield share3,4 | 0.73 | 0.63 |\n"
        self.assertEqual(_read("bn_release", table.format("\u2014 Per Brookfield share3,4 "))[0][0]["value"], .64)
        points, stopped = _read("bn_release", table.format("\u2014 A Brookfield share "))
        self.assertEqual((points, "row not found" in stopped), ([], True), "the next one counts gains on sales")

    def test_a_change_needs_a_word_that_says_which_way(self) -> None:
        for word, value in (("increase", 5), ("up", 5), ("grew", 5), ("", 5), ("decline", -5), ("down", -5), ("fell", -5), ("reduction", -5), ("contraction", -5)):
            self.assertEqual(releases.signed("5", word), value, word)
        for word in ("change", "contracts", "including", "risk"):
            self.assertRaises(LayoutError, releases.signed, "5", word)
        text = _excerpts()["csu_release"][1]
        self.assertEqual(_read("csu_release", text.replace("2% after adjusting", "negative 2% after adjusting"))[0][0]["value"], -2)
        self.assertEqual(releases.signed("-5", "decline"), -5, "a decline of (5)% is still a decline")
        page = releases.Page("| \u22121.5% | \u20132 | 3\u20135% \u2212 7")
        self.assertEqual(page.flat, "| -1.5% | -2 | 3\u20135% \u2212 7")

    def test_mastercard_s_quarter_is_never_filled_from_its_year_so_far(self) -> None:
        """The same two sentences come back under "Year-to-date Results", with other figures."""
        text = _excerpts()["ma_release"][1]
        self.assertIn("rebates and incentives increased 21%", text)
        for old, new, read in (("rebates and incentives increased 18%", "rebates and incentives were flat", 3), ("solutions net revenue increased 19%", "solutions net revenue grew 19%", 4)):
            points, stopped = _read("ma_release", text.replace(old, new))
            self.assertEqual((len(points), stopped.split(":")[0]), (read, "sentence not found"))
        self.assertIn("heading of its own", _read("ma_release", text.replace("Year-to-date Results", "Nine months"))[1])
        first = text.replace("Q3 2026", "Q1 2026").split("Year-to-date Results")[0]
        self.assertEqual((len(_read("ma_release", first, filed="2026-04-30")[0]), _read("ma_release", first, filed="2026-04-30")[1]), (5, None), "nothing follows the first quarter")

    def test_a_quarter_too_far_from_its_document_is_refused(self) -> None:
        text = _excerpts()["ma_release"][1]
        for filed in ("2027-02-01", "2026-09-29"):
            points, stopped = _read("ma_release", text, filed=filed)
            self.assertEqual(points, [])
            self.assertIn(f"the document is from {filed}", stopped)


class NightlyTests(unittest.TestCase):
    def _run(self, *flags: str, seconds: float = 600, each: float = 240, first=None) -> tuple[int, list[tuple[str, str]], str]:
        def reworded(fetched_at):
            raise LayoutError("AAA: results no longer match the reader")

        adapters = [("AAA", first or reworded), ("BBB", lambda fetched_at: ([], [{"ticker": "BBB", "status": "current"}]))]
        said = io.StringIO()
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.multiple(fetch_operating_kpis, ADAPTERS=adapters, STORE_DIR=Path(folder), MOST_SECONDS=seconds, SOURCE_SECONDS=each), \
                mock.patch.object(sys, "argv", ["fetch", "--no-publish", *flags]), contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
            code = fetch_operating_kpis.main()
            rows = json.loads((Path(folder) / "_status.json").read_text(encoding="utf-8"))["adapters"]
        return code, [(row["ticker"], row["status"]) for row in rows], said.getvalue()

    def test_one_reworded_release_is_reported_without_stopping_the_nightly_build(self) -> None:
        both = [("AAA", "layout_error"), ("BBB", "current")]
        self.assertEqual(self._run()[:2], (1, both))
        code, rows, said = self._run("--warn-only")
        self.assertEqual((code, rows), (0, both))
        self.assertIn("::warning::AAA", said)
        used = [step for steps in PROFILES.values() for step in steps if step[0].endswith("fetch_operating_kpis.py")]
        self.assertTrue(used)
        self.assertTrue(all("--warn-only" in step for step in used))

    def test_a_slow_source_does_not_use_up_the_nightly_s_time(self) -> None:
        self.assertEqual(self._run(seconds=-1)[:2], (0, [("AAA", "skipped"), ("BBB", "skipped")]))

    def test_a_source_that_never_answers_is_left_behind(self) -> None:
        """The clearing house alone could take an hour: 63 requests of a minute each."""
        never = threading.Event()
        self.addCleanup(never.set)

        def hangs(fetched_at):
            never.wait(60)

        code, rows, said = self._run(first=hangs, each=.4)
        self.assertEqual((code, rows), (0, [("AAA", "blocked"), ("BBB", "current")]))
        self.assertIn("AAA: no answer within 0 seconds", said)
        # A source gets what is left of the whole run, not a full turn.
        code, rows, said = self._run(first=hangs, seconds=.05)
        self.assertEqual(rows[0], ("AAA", "blocked"))
        self.assertIn("AAA: no answer within 0 seconds", said)
        self.assertLess(fetch_operating_kpis.MOST_SECONDS, step_policy("_system/scripts/fetch_operating_kpis.py")[1])


class ResultsFetchTests(unittest.TestCase):
    filing = {"accessionNumber": "0000900075-26-000001", "filingDate": "2026-11-19"}

    def _fetch(self, documents, held=(), today="2026-12-24T00:00:00Z", ticker="CPRT"):
        asked = {}

        def exhibits(cik, **options):
            asked.update(options)
            yield from documents

        with mock.patch.object(disclosures, "recent_exhibits", exhibits), mock.patch.object(releases, "load_ticker_store", lambda t: {"points": list(held)}):
            points, sources = releases.fetch_release_kpis(ticker, today)
        return points, sources, asked

    def test_new_results_are_read_and_held_ones_skipped(self) -> None:
        url, text = _excerpts()["cprt_release"]
        points, sources, asked = self._fetch([(self.filing, text, url)])
        self.assertEqual(len(points), 3)
        self.assertEqual([row["status"] for row in sources], ["ok"])
        self.assertEqual((asked["skip"], asked["days"]), (set(), 480))
        again, sources, asked = self._fetch([], held=points)
        self.assertEqual((again, [row["status"] for row in sources]), ([], ["current"]))
        self.assertEqual((asked["skip"], asked["days"]), ({self.filing["accessionNumber"]}, 120))

    def test_a_document_read_in_part_is_opened_again_until_it_is_whole(self) -> None:
        url, text = _excerpts()["cprt_release"]
        points, sources, _ = self._fetch([(self.filing, text.replace("Service revenues", "Fees"), url)])
        self.assertEqual([p["kpi"] for p in points], ["operating_margin_pct"])
        self.assertEqual([(row["status"], row["as_of"]) for row in sources], [("ok", "2026-11-19"), ("partial", "2026-11-19")])
        whole, sources, asked = self._fetch([(self.filing, text, url)], held=points)
        self.assertEqual((asked["skip"], asked["days"]), (set(), 120))
        self.assertEqual((len(whole), [row["status"] for row in sources]), (3, ["ok"]))
        self.assertEqual(self._fetch([], held=whole)[2]["skip"], {self.filing["accessionNumber"]})

    def test_a_level_far_from_the_last_one_is_held_back(self) -> None:
        """Thousands read as millions, or a year read as a quarter."""
        url, text = _excerpts()["cprt_release"]
        first, _, _ = self._fetch([(self.filing, text, url)])
        held = [{**p, "period": "2026Q2", "fiscal_period_end": "2026-07-31", "accession": "0000900075-26-000000"} for p in first]
        wrong = [(self.filing, text.replace("863,462", "3,863,462"), url)]
        points, sources, _ = self._fetch(wrong, held=held)
        self.assertEqual({p["kpi"] for p in points}, {"operating_margin_pct", "international_service_revenue_m"})
        self.assertTrue(all(p["read_in_part"] for p in points))
        self.assertIn("us_service_revenue_m reads 3863.46 for 2026Q3, against 863.462 for 2026Q2", sources[-1]["note"])
        # Without a store each document is judged beside the one before it.
        older = {"accessionNumber": "0000900075-26-000000", "filingDate": "2026-09-10"}
        points, sources, _ = self._fetch([*wrong, (older, text.replace("October 31, 2026", "July 31, 2026"), url)])
        self.assertEqual({(p["kpi"], p["period"]) for p in points if p["kpi"].startswith("us_")}, {("us_service_revenue_m", "2026Q2")})
        # A person who has looked can accept it.
        with mock.patch.dict(releases.WINDOW, reread=True):
            self.assertEqual(len(self._fetch(wrong, held=held)[0]), 3)
        lumpy = {"kpi": "acquisition_capital_deployed_m", "period": "2026Q3", "value": 900, "yoy_basis": "ratio", "fiscal_period_end": "2026-09-30"}
        self.assertIsNone(releases.too_far(lumpy, [{**lumpy, "period": "2026Q2", "value": 100, "fiscal_period_end": "2026-06-30"}]))

    def test_an_amount_whose_last_year_is_not_the_one_on_file_is_held_back(self) -> None:
        """With one heading reworded, S&P's index fees read $688 million, twice the real figure, and nothing said so."""
        fees = {"kpi": "index_asset_fees_m", "period": "2026Q2", "value": 688, "yoy": .1, "yoy_basis": "ratio", "fiscal_period_end": "2026-06-30"}
        last = lambda value, **more: [{**fees, "period": "2025Q2", "value": value, "fiscal_period_end": "2025-06-30", **more}]  # noqa: E731
        self.assertEqual(releases.too_far(fees, last(309)), "index_asset_fees_m reads 688 for 2026Q2 and 625.455 for a year earlier, against 309 on file")
        for ago, refused in ((625, False), (417, False), (380, True), (938, False), (1050, True), (-625, True)):      # 417 and 938: a 3-for-2 split
            self.assertEqual(bool(releases.too_far(fees, last(ago))), refused, ago)
        lumpy = "free_cash_flow_m"
        self.assertTrue(releases.too_far({**fees, "kpi": lumpy}, last(309, kpi=lumpy)), "a lumpy flow is held to the same quarter's own figure")
        # A loss, a figure gone to nothing and one without a year before it are judged on what can be compared.
        self.assertIsNone(releases.too_far({**fees, "kpi": lumpy, "value": -50, "yoy": -1.5}, last(100, kpi=lumpy)))
        self.assertIsNone(releases.too_far({**fees, "kpi": lumpy, "value": 0, "yoy": -1}, last(100, kpi=lumpy)))
        self.assertIsNone(releases.too_far({**fees, "yoy": None}, last(309)))

    def test_last_year_s_column_is_not_taken_for_this_year_s(self) -> None:
        """With the columns changed round, 688 and 625 read as 625 and 688. The year before still looked close enough."""
        fees = {"kpi": "index_asset_fees_m", "period": "2026Q2", "value": 625, "yoy": 625 / 688 - 1, "yoy_basis": "ratio", "fiscal_period_end": "2026-06-30"}
        held = [{**fees, "period": "2025Q2", "value": 625, "fiscal_period_end": "2025-06-30"}]
        self.assertEqual(releases.too_far(fees, held), "index_asset_fees_m reads 625 for 2026Q2, which is last year's figure")
        self.assertIsNone(releases.too_far({**fees, "yoy": .0004}, held), "a year without growth")
        self.assertIsNone(releases.too_far({**fees, "value": 632, "yoy": 632 / 600 - 1}, held), "last year's figure was restated, and this one is new")
        # Moody's had restated a figure of last year. That line looks fine by itself, but the other one shows that the columns have moved.
        restated = {**fees, "kpi": "analytics_recurring_revenue_m", "value": 3418, "yoy": 3418 / 3688 - 1}
        on_file = [*held, {**restated, "period": "2025Q2", "value": 3361, "fiscal_period_end": "2025-06-30"}]
        self.assertIsNone(releases.too_far(restated, on_file))
        kept, why = releases.judged([restated, fees], None, on_file)
        self.assertEqual((kept, why), ([], "index_asset_fees_m reads 625 for 2026Q2, which is last year's figure; none of its figures was kept"))

    def test_a_figure_a_person_accepted_stays_accepted(self) -> None:
        """Constellation's posts are read again every night, so an accepted figure would be refused again the next night."""
        url, text = _excerpts()["csu_release"]
        post = lambda body, day, quarter: {"date": f"{day}T17:00:00", "link": url, "title": {"rendered": f"Constellation Announces Results for the {quarter} Quarter"},  # noqa: E731
                                           "content": {"rendered": body}}
        new, before = post(text, "2026-11-06", "Third"), post(text.replace("September 30, 2026", "September 30, 2025").replace("$443 million", "$1,900 million"), "2025-11-06", "Third")

        def night(held=()):
            with mock.patch("operating_kpis.http_util.http_get", lambda *_, **__: (200, json.dumps([new, before]).encode(), None)), \
                    mock.patch.object(releases, "load_ticker_store", lambda t: {"points": list(held)}):
                points, sources = releases.fetch_csu(FETCHED)
            return points, {(p["kpi"], p["period"]) for p in points}, [row["note"] for row in sources if row["status"] == "partial"]
        points, kept, refused = night()
        self.assertIn("fcfa2s_m reads 443 for 2026Q3 and 529 for a year earlier, against 1900 on file", refused[0])
        self.assertNotIn(("fcfa2s_m", "2026Q3"), kept)
        self.assertEqual(night(points)[1:], (kept, refused), "it is refused every night until someone looks")
        with mock.patch.dict(releases.WINDOW, reread=True):
            forced, accepted, _ = night(points)
        self.assertIn(("fcfa2s_m", "2026Q3"), accepted)
        self.assertEqual(night(forced)[1:], (accepted, []))

    def test_a_rate_that_contradicts_the_one_on_file_is_held_back(self) -> None:
        """Copart's margin read from another line gave 5.3% for the year before. On file it was 37.3%."""
        url, text = _excerpts()["cprt_release"]
        held, _, _ = self._fetch([(self.filing, text, url)])
        margin = next(p for p in held if p["kpi"] == "operating_margin_pct")
        year_ago = {**margin, "period": "2025Q3", "fiscal_period_end": "2025-10-31", "accession": "0000900075-25-000001", "value": 37.2885, "yoy": None}
        for ago in (37.2885, 37.3):      # on file to one decimal
            self.assertEqual(len(self._fetch([(self.filing, text, url)], held=[{**year_ago, "value": ago}])[0]), 3)
        points, sources, _ = self._fetch([(self.filing, text, url)], held=[{**year_ago, "value": 37.2}])
        self.assertNotIn("operating_margin_pct", {p["kpi"] for p in points})
        self.assertIn("operating_margin_pct reads 30.0942 for 2026Q3 and 37.2885 for a year earlier, against 37.2 on file", sources[-1]["note"])
        for growth, refused in ((99, False), (-101, True), (5157, True)):
            rate = {"kpi": "client_incentives_growth_pct", "period": "2026Q3", "value": growth, "yoy": None, "yoy_basis": "percentage_points", "fiscal_period_end": "2026-09-30"}
            self.assertEqual(bool(releases.too_far(rate, [])), refused, growth)

    def test_an_unreadable_results_document_fails_and_other_news_does_not(self) -> None:
        url, text = _excerpts()["cprt_release"]
        # American Express and S&P never write "quarter ended". The filing's own label says that these are results.
        for unreadable in (text.replace("Service revenues", "Fees").replace("Operating income", "Profit"), "Q3'26 highlights"):
            with self.assertRaises(LayoutError):
                self._fetch([(self.filing, unreadable, url)])
        slides = (self.filing, "Slides for the call.", url + "2")
        for order in ([(self.filing, text, url), slides], [slides, (self.filing, text, url)]):
            points, sources, _ = self._fetch(order)
            self.assertEqual((len(points), [row["status"] for row in sources]), (3, ["ok"]), "slides beside a release that was read")
        later = {"accessionNumber": "0000900075-27-000001", "filingDate": "2027-02-18"}
        points, sources, _ = self._fetch([(self.filing, text, url), (later, "Slides for the call.", url + "2")], today="2027-02-19T00:00:00Z")
        self.assertEqual((len(points), [row["status"] for row in sources]), (3, ["ok", "partial"]), "another quarter's release does not excuse them")
        # Brookfield files everything on the same form, so there the wording has to say it.
        for news, expected in (("Brookfield names a new director.", ["stale"]), ("Net income for the quarter ended September 30, 2026", None)):
            if expected:
                self.assertEqual([row["status"] for row in self._fetch([(self.filing, news, url)], ticker="BN")[1]], expected)
            else:
                self.assertRaises(LayoutError, self._fetch, [(self.filing, news, url)], ticker="BN")

    def test_a_quarter_that_never_arrives_is_called_stale(self) -> None:
        url, text = _excerpts()["cprt_release"]
        held, _, _ = self._fetch([(self.filing, text, url)])
        _, sources, _ = self._fetch([], held=held, today="2027-04-26T00:00:00Z")
        self.assertEqual([(row["status"], "2026-10-31" in row["note"]) for row in sources], [("stale", True)])
        _, sources, _ = self._fetch([], held=held, today="2027-04-23T00:00:00Z")
        self.assertEqual([row["status"] for row in sources], ["current"], "year-end results can take 170 days")

    def test_the_filing_list_honors_names_and_skips(self) -> None:
        rows = {"accessionNumber": ["1-26-1", "1-26-2"], "form": ["10-Q", "10-Q"], "filingDate": [date.today().isoformat()] * 2, "items": ["", ""],
                "primaryDocument": ["goog-20260930.htm", "other.htm"]}
        read = []

        class Client:
            def __init__(self, **unused): pass
            def get_json(self, url, timeout): return {"filings": {"recent": rows}} if "submissions" in url else {"directory": {"item": [{"name": "note.htm"}]}}
            def get_bytes(self, url, timeout): read.append(url); return b"<p>text</p>"

        with mock.patch.object(disclosures, "SecClient", Client):
            found = list(disclosures.recent_exhibits(1, forms=("10-Q",), names=r"^goog-\d{8}\.htm$"))
            self.assertEqual([url.rsplit("/", 1)[-1] for _, _, url in found], ["goog-20260930.htm"])
            self.assertEqual(list(disclosures.recent_exhibits(1, forms=("10-Q",), names=r"^goog-", skip={"1-26-1"})), [])
        self.assertEqual(len(read), 1)


class TeqnionTests(unittest.TestCase):
    """Its releases put the same figures in new words every quarter."""

    WORDINGS = (
        ("TEQ 2025 Q1 EBITA margin decreased to 8,1% (9,5%) while net sales got to 406,3 MSEK (381,8) which is up 6% but down by 2,7% organically.",
         "2025Q1", {"organic_growth_pct": (-2.7, None), "ebita_margin_pct": (8.1, -1.4)}),
        ("TEQ 2025 Q3 Clear improvements in free cash flow for the quarter. FCF amounted to 59,8 MSEK (17,7). EBITA is up to 67,8 MSEK (41,5) and EBITA "
         "margin increased to 14,9% (10,9%). Net sales got to 455,6 MSEK (381,8) which is up 19% whereof 1% is organic.",
         "2025Q3", {"organic_growth_pct": (1, None), "ebita_margin_pct": (14.9, 4), "free_cash_flow_m": (59.8, 2.378531)}),
        ("TEQ Flash Year-End Report 2025 Net sales are up 15% while organic sales declined 7% and organic EBITA climbed up 60%. The quarter's EBITA margin "
         "is 10,5% (6,3%) and the margin for the full 2025 is 11,3% (9,6%). Free cash flow is back, up 95% for the quarter.",
         "2025Q4", {"organic_growth_pct": (-7, None), "ebita_margin_pct": (10.5, 4.2)}),
        ("TEQ Flash Q2 report 2026 EBITA was 72.9 (53.7) MSEK, up 36%. Organic sales are down 3%. The Q2 EBITA margin rose to 14.1% (11.3%), free cash "
         "flow grew nearly sevenfold to 35.0 (4.5) MSEK, and EPS was up 11%.",
         "2026Q2", {"organic_growth_pct": (-3, None), "ebita_margin_pct": (14.1, 2.8), "free_cash_flow_m": (35, 6.777778)}),
        ("TEQ Flash Q3 report 2026 FCF for the quarter is 76,3 MSEK (59,8) up 28%, EBITA is up 8% to 73,2 MSEK (67,8) and EBITA margin remains at 14,9% "
         "(14,9). Net sales got to 492,2 MSEK (455,6) which is up 8%, -3% organic.",
         "2026Q3", {"organic_growth_pct": (-3, None), "ebita_margin_pct": (14.9, 0), "free_cash_flow_m": (76.3, .27592)}),
    )

    def test_every_wording(self) -> None:
        for text, quarter, expected in self.WORDINGS:
            with self.subTest(quarter):
                points, stopped = _read("teq_release", text, "TEQ.ST", filed=(period_end(quarter) + timedelta(days=30)).isoformat())
                self.assertIsNone(stopped)
                self.assertEqual({p["period"] for p in points}, {quarter})
                self.assertEqual({p["kpi"]: (p["value"], p["yoy"]) for p in points}, expected)
                self.assertLessEqual(set(expected), set(LABELS))
        self.assertIn("sentence not found", _read("teq_release", "TEQ Flash Q4 report 2027 A good quarter.", "TEQ.ST")[1])

    def test_a_decline_is_never_stored_as_growth(self) -> None:
        head = "TEQ Flash Q4 report 2026 EBITA is down 8% to 62,4 MSEK (67,8) and EBITA margin remains at 14,9% (14,9). Net sales got to 418,6 MSEK (455,6) which is "
        for said, organic in (("down 8% whereof 5% is organic.", -5), ("down 8%, \u20135% organic.", -5), ("down 8%, \u22125% organic.", -5), ("up 1%, minus 5% organic.", -5),
                              ("down 8% with 5% organic decline.", -5), ("down 2% despite 3% organic growth.", 3), ("up 9% whereof 1% is organic.", 1)):
            with self.subTest(said):
                points, stopped = _read("teq_release", head + said, "TEQ.ST", filed="2027-02-12")
                self.assertEqual((points[0]["kpi"], points[0]["value"], stopped), ("organic_growth_pct", organic, None))
        for said in ("a record. 5% is organic.", "a record. Demand is lower, 5% is organic."):
            self.assertIn("which way", _read("teq_release", head + said, "TEQ.ST", filed="2027-02-12")[1])
        # Sales up and profit down in one sentence: the part could go with either.
        both = "TEQ Flash Q4 report 2026 Net sales rose 4% to 412 MSEK (EBITA fell 3%), whereof 2% is organic. EBITA margin remains at 14,9% (14,9)."
        for said in (both, both.replace("rose 4%", "dropped 4%").replace("fell 3%", "up 12%"), both.replace("rose 4%", "are lower by 4%").replace("fell 3%", "up 12%")):
            points, stopped = _read("teq_release", said, "TEQ.ST", filed="2027-02-12")
            self.assertEqual((points, "which way" in stopped), ([], True), said)

    def test_only_reports_it_does_not_hold_are_opened(self) -> None:
        link = "https://blobarenapublicprod.blob.core.windows.net/media/{0}-a1/33892/{0}.86_PM_Interim_Report_{1}_Teqnion_AB.pdf"
        new, old = link.format(1792180741, "July_-_September_2026"), link.format(1689379032, "April_-_June_2023")
        last_year = link.format(1760428800, "July_-_September_2025")
        opened = []

        def get(url, **options):
            opened.append((url, options["agent"]))
            return 200, f'<a href="{new}">a</a><a href="{last_year}">b</a><a href="{old}">c</a>'.encode(), None

        def fetch(held=()):
            opened.clear()
            with mock.patch("operating_kpis.http_util.http_get", get), mock.patch.object(miax, "pdf_bytes_to_text", lambda raw: self.WORDINGS[1 if opened[-1][0] == last_year else -1][0]), \
                    mock.patch.object(releases, "load_ticker_store", lambda t: {"points": list(held)}):
                return releases.fetch_teq(FETCHED)

        # Accounts from another source are in the same file. They do not make this a nightly run.
        points, sources = fetch([{"source_url": "https://elsewhere.test/accounts", "fiscal_period_end": "2026-06-30"}])
        self.assertEqual([url for url, _ in opened], [releases.TEQ_LIST, last_year, new])
        self.assertNotIn("@", "".join(agent for _, agent in opened))
        newest = points[3:]
        self.assertEqual({(p["period"], p["source_as_of"], p["source_url"]) for p in newest}, {("2026Q3", "2026-10-16", new)})
        self.assertEqual({row["status"] for row in sources}, {"ok"})
        self.assertEqual(fetch(newest)[0], [], "a nightly run looks back four months")
        self.assertEqual([url for url, _ in opened], [releases.TEQ_LIST])


class SecondSourceTests(unittest.TestCase):
    MIAX_RELEASE = """<p>Average Daily Trading Volume (ADV) (1)</p><table>
<tr><td>Nov-26</td><td>Nov-25</td><td>% Chg</td><td>Oct-26</td><td>% Chg</td><td>Nov-26</td><td>Nov-25</td><td>% Chg</td></tr>
<tr><td>U.S. Equity Options Industry ADV (000's)</td><td>70,071</td><td>62,132</td><td>12.8 %</td></tr>
<tr><td>MIAX Exchange Group Options ADV (000's)</td><td>12,660</td><td>10,915</td><td>16.0 %</td></tr>
<tr><td>MIAX Exchange Group Options Market Share</td><td>18.1 %</td><td>17.6 %</td><td>2.8 %</td></tr>
<tr><td>MIAX Pearl ADV (Millions)</td><td>126</td><td>181</td><td>-30.3 %</td></tr>
<tr><td>MIAX Futures ADV &#8211; Agricultural</td><td>13,042</td><td>13,153</td><td>-0.8 %</td></tr>
<tr><td>MIAX Futures ADV &#8211; Financial (2)</td><td>5,039</td><td>n/a</td><td>n/a</td></tr></table>"""

    def test_miax_s_press_release_fills_in_when_its_site_refuses(self) -> None:
        link = "/news-releases/miami-international-holdings-reports-november-2026-trading-results-302957413.html"
        asked = []
        pages = {miax.INDEX_URL: (403, b"", "HTTP 403"), miax.RELEASES_URL: (200, f'<a href="{link}">a</a><a href="{link.replace("302957413", "302957414")}">b</a>'.encode(), None),
                 "https://www.prnewswire.com" + link: (200, self.MIAX_RELEASE.encode(), None)}
        with mock.patch.object(miax, "http_get", lambda url, **options: (asked.append((url, options.get("agent"))), pages[url])[1]):
            points, sources = miax.fetch_miax(FETCHED)
        self.assertEqual({p["kpi"]: p["value"] for p in points}, {"options_industry_adv": 70_071_000, "options_adv": 12_660_000, "options_share": 18.1,
                                                                  "equities_adv": 126_000_000, "futures_ag_adv": 13_042, "futures_financial_adv": 5_039})
        self.assertEqual({p["period"] for p in points}, {"2026-11"})
        self.assertEqual([row["status"] for row in sources], ["blocked", "ok"])
        self.assertEqual({agent for url, agent in asked if "prnewswire" in url}, {PLAIN_AGENT})
        self.assertNotIn("@", PLAIN_AGENT)

    def test_prairiesky_s_notice_leads_to_the_full_release(self) -> None:
        full = "https://www.globenewswire.com/news-release/2026/10/26/3388530/0/en/prairiesky-announces-third-quarter-2026-results.html"
        table = ("Royalty production volumes | Crude oil (bbls/d) | 14,739 | NGL (bbls/d) | 2,647 | Natural gas (MMcf/d) | 57.3 | "
                 "Royalty Production (BOE/d) | 26,936 | Royalty production revenue | 153.4")
        def notices():
            return [{"date": "2026-10-26T15:37:49", "link": "https://www.prairiesky.com/x/", "title": {"rendered": "PrairieSky Announces Third Quarter 2026 Results"},
                     "content": {"rendered": f'<a href="{full}">Read the full press release</a>'}},
                    {"date": "2026-07-20T15:00:00", "link": "https://www.prairiesky.com/y/", "title": {"rendered": "PrairieSky Announces Second Quarter 2026 Results"},
                     "content": {"rendered": table.replace("26,936", "27,479")}}]
        for reply, expected in (((200, table.encode(), None), ["ok"]), ((503, b"", "HTTP 503"), ["ok", "blocked", "partial"])):
            pages = {psk.API: (200, json.dumps(notices()).encode(), None), full: reply}
            with mock.patch.object(psk, "http_get", lambda url, **options: pages[url]):
                points, sources = psk.fetch_psk(FETCHED)
            self.assertEqual([row["status"] for row in sources], expected)
            quarters = {p["period"]: p for p in points if p["kpi"] == "total_royalty_production"}
            self.assertEqual(sorted(quarters), ["2026Q2", "2026Q3"] if len(expected) == 1 else ["2026Q2"])
        self.assertIn("2026Q3", sources[2]["note"])
        self.assertEqual(sources[2]["as_of"], "2026-10-26", "the daily check only reports a new release, so it needs the date")


class ReadableFigureTests(unittest.TestCase):
    def test_levels_and_changes_read_as_plain_figures(self) -> None:
        for value, unit, text in ((63350, "usd_m", "$63.4B"), (6_517_000, "usd_m", "$6.52T"), (955, "usd_m", "$955M"), (153.4, "cad_m", "C$153M"),
                                  (.64, "USD_per_share", "$0.64"), (.098, "usd_per_contract", "$0.098"), (34.04, "pct", "34.0%"), (2.28, "bps", "2.28 basis points"),
                                  (26936, "boe_per_day", "26,936 barrels a day"), (57.3, "mmcf_per_day", "57.3 million cubic feet a day"), (12_660_000, "contracts_per_day", "12.66 million")):
            self.assertEqual(_format_level(value, unit), text)
        self.assertEqual(change_text({"value": 26.32, "unit": "pct", "yoy": .025561, "yoy_basis": "ratio"}), "+0.7 points")
        self.assertIsNone(change_text({"value": -6.78, "unit": "USD_per_share", "yoy": -2.07, "yoy_basis": "ratio"}))

    def test_a_row_names_the_change_the_reading_before_and_its_age(self) -> None:
        def point(period, value, yoy, **more):
            return {**make_point(ticker="X", kpi="search_revenue_m", period=period, value=value, unit="usd_m", source_url="https://x.test", doc="d", fetched_at=FETCHED), "yoy": yoy, **more}
        rows = [point("2026Q3", 63350, .1199), point("2026Q2", 60000, .168), point("2025Q3", 56567, .15)]
        row = own_measure(rows, date(2026, 12, 24))
        self.assertEqual((row["label"], row["latest"], row["change"], row["before"], row["ends"], row["late"]),
                         ("Search revenue", "$63.4B", "+12.0%", "+16.8% the quarter before", "2026-09-30", False))
        self.assertTrue(own_measure(rows, date(2027, 4, 1))["late"])
        self.assertIsNone(own_measure(rows[::2], date(2026, 12, 24))["before"])     # a year ago is not the quarter before
        rates = [{**p, "unit": "pct", "yoy_basis": "percentage_points", "value": v, "yoy": y} for p, v, y in ((rows[0], 7, -2), (rows[1], 8, -1))]
        row = own_measure(rates, date(2026, 12, 24))
        self.assertEqual((row["latest"], row["change"], row["before"]), ("7.0%", "\u22122.0 points", "8.0% the quarter before"))


class VisibilityTests(unittest.TestCase):
    def test_operating_series_stay_visible_without_using_the_display_budget(self) -> None:
        metrics = [
            {
                "metric": f"options_{index}",
                "tier": "operating",
                "direction": "steady",
                "signal_type": "operating",
                "display": True,
            }
            for index in range(5)
        ]
        metrics.append(
            {
                "metric": "revenues",
                "tier": "primary",
                "direction": "accelerating",
                "signal_tier": "confirmed",
                "signal_type": "yoy",
                "strength": 2.0,
                "accel": 0.04,
                "threshold": 0.02,
            }
        )
        apply_display_cap(metrics)
        self.assertTrue(all(row["display"] for row in metrics if row["tier"] == "operating"))
        revenue = next(row for row in metrics if row["metric"] == "revenues")
        self.assertTrue(revenue["display"])

    def test_shard_keeps_every_operating_row(self) -> None:
        rows = [{"metric": f"op_{index}", "tier": "operating"} for index in range(4)]
        rows += [{"metric": f"fund_{index}", "tier": "primary"} for index in range(20)]
        selected = select_shard_series(rows)
        self.assertEqual(sum(1 for row in selected if row["tier"] == "operating"), 4)
        self.assertEqual(len(selected), 12)


class TemplateExclusionTests(unittest.TestCase):
    def test_msb_and_gyro_do_not_inherit_the_wrong_proxies(self) -> None:
        msb = {row["kpi_id"] for row in merge_template_kpis(["gold_royalty"], ticker="MSB")}
        peer = {row["kpi_id"] for row in merge_template_kpis(["gold_royalty"], ticker="FNV")}
        gyro = {row["kpi_id"] for row in merge_template_kpis(["water_surface"], ticker="GYRO")}
        water = {row["kpi_id"] for row in merge_template_kpis(["water_surface"], ticker="TPL")}
        self.assertNotIn("gold_spot_proxy", msb)
        self.assertNotIn("gold_futures_usd_oz", msb)
        self.assertNotIn("gdx_gld_ratio", msb)
        self.assertIn("gold_futures_usd_oz", peer)
        self.assertNotIn("tpl_water_revenue_m", gyro)
        self.assertIn("tpl_water_revenue_m", water)


if __name__ == "__main__":
    unittest.main()
