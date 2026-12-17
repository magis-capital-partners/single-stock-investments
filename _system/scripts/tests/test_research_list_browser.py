"""Offline browser regression for the real dashboard shell, including lazy company shards."""
import csv
from pathlib import Path
from urllib.parse import urlsplit
import os

import pytest

sync_api = pytest.importorskip("playwright.sync_api")
SITE = Path(__file__).resolve().parents[3] / "dashboard"


def fixtures():
    rows, detail, report = [], {}, {}
    for i in range(57):
        ticker = f"TEST{i:02d}"
        value = dict(low=80 + i, base=100 + i, high=115 + i)
        irr = dict(low=-3, base=3 + i / 10, high=12)
        dates = dict(price_as_of="2026-12-15", financial_period="2026-09-30",
                     report_filed=f"2026-11-{(i % 25) + 1:02d}", model_as_of="2026-12-01")
        sync = dict(status="verified", valid_until="2099-12-16T16:00:00Z", basis_id=ticker)
        d = dict(value_per_share=value, forward_return_at_price_pct=irr,
                 price_per_share=91.23, quote_currency="USD", dates=dates, market_sync=sync,
                 calculation_status="available", forecast_id=ticker, model_level="screening_grade",
                 research_return_available=True, horizon_years=5, method_profile="earnings")
        f = dict(ticker=ticker, status="available", calculation_id=ticker,
                 reconciliation={"passed": True}, forward_irr_pct=irr, market_sync=sync,
                 present_value_today_per_share=value, quote=dict(value=91.23, currency="USD", as_of="2026-12-15"))
        if i == 0:
            d.update(research_return_available=False, calculation_status="sync_gap",
                     calculation_reason="new_financial_report")
            f.update(status="sync_gap")
        row = dict(ticker=ticker, company=f"Example {i} Industries", market="US",
                   valuation_decision=d, links={}, recent_files=[], classification={}, completeness=80)
        rows.append(row)
        full = dict(row, shared_forecast=f, one_line_thesis="A dated research thesis")
        if i:
            full["one_pager"] = dict(
                schema_version="stock-one-pager.v1",
                profile=dict(type="Operating company", description="Manufacturer", focus="Cash generation",
                             countercase="Lower volume", kpis=["revenue"], drivers=["Units", "Price"], chart_metrics=["revenue"]),
                financials=dict(fiscal_year_end="09-30", latest_period="2026-09-30", notes=[], series=[
                    dict(id="revenue", label="Revenue", unit="USD", statement="income", annual=[],
                         quarterly=[dict(period="2026-06-30", value=72),
                                    dict(period="2026-09-30", value=88, source=dict(ref="https://example.org/report"))])]),
                model=dict(as_of="2026-12-01", assumptions=[], components=[]),
                risks=["Volumes fall", "Supply constraints"])
        detail[f"/data/tickers/{ticker}.json"] = full
        observed = dict(status="ok", period="2026-09-30", prior_period="2025-09-30",
                        sources=[0], prior_sources=[1], value=88+i, prior=81, unit="USD")
        quarter = dict(revenue=observed, operating_income=dict(observed, value=100-i))
        report[ticker] = dict(profile="operating", company=row["company"], quarter=quarter, ttm=quarter,
                              fiscal_date="2026-09-30", peers={}, sources=["https://example.org/report", "https://example.org/prior"])
    aliases = {"OLD": "TEST56"}
    detail["/data/core.json"] = dict(tickers=rows, summary=dict(ticker_count=len(rows), markets=["US"]),
                                     generated_at="2026-12-16T13:00:00Z", ticker_aliases=aliases, watchlist=[])
    detail["/data/research-explorer/changes.json"] = dict(
        version=1, registered=list(report), profiles=dict(operating=["revenue", "operating_income"]),
        missing={}, aliases=aliases, rows=report, labels=dict(revenue="Revenue", operating_income="Operating income"))
    for slug, ids in (("compounders", [0, 1]), ("serial_acquirers", [1, 2])):
        detail[f"/data/{slug}.json"] = dict(groups=[], companies=[
            dict(ticker=rows[i]["ticker"], name=rows[i]["company"], aliases=[]) for i in ids])
    detail["/api/v1/research/summary"] = dict(
        schema="stock-summary.v1", ticker="TEST55", description=dict(text="Operating business"),
        price=dict(points=[["2026-11-12", 87], ["2026-12-15", 91.23]], currency="USD", basis="Close"))
    detail["/data/company-research/companies/TEST56.json"] = dict(
        total=1, coverage={}, categories=dict(analysis=1), pages=["records.json"],
        search_path="index.json", featured=[])
    detail["/data/company-research/records.json"] = [
        dict(id="claim", title="Pricing research", date="2026-11-10", relationship="direct",
             category="analysis", processing_status="indexed", availability="available")]
    detail["/data/company-research/index.json"] = {"pricing": ["claim"]}
    detail["/data/compounder-studies/index.json"] = {"private_snapshot": True}
    return detail


def test_research_browser(tmp_path):
    published = fixtures()
    errors = []

    def route(req):
        url = urlsplit(req.request.url)
        path = url.path
        if url.hostname != "test.invalid":
            return req.abort()
        if path in published:
            return req.fulfill(json=published[path])
        target = SITE / (path.lstrip("/") or "index.html")
        if target.suffix in (".js", ".css", ".html") and target.is_file() and target.resolve().is_relative_to(SITE):
            return req.fulfill(path=target)
        return req.fulfill(status=404, json={})

    with sync_api.sync_playwright() as p:
        if not Path(p.chromium.executable_path).exists():
            pytest.skip("Local Chromium unavailable")
        with p.chromium.launch() as browser:
            page = browser.new_page(viewport={"width": 1400, "height": 880}, service_workers="block")
            page.set_default_timeout(8000)
            page.on("pageerror", lambda error: errors.append(error.stack or str(error)))
            page.route("**/*", route)
            page.goto("https://test.invalid/#/research/coverage")
            try:
                _exercise(page, tmp_path)
            finally:
                print("Dashboard", page.url, page.locator("#detail").text_content()[:240], errors[:4])
                if os.getenv("RESEARCH_SHOTS"):
                    page.screenshot(path=os.environ["RESEARCH_SHOTS"] + "-last.png")
            assert not errors


def _exercise(page, tmp_path):
    at = page.locator
    click = page.click
    at("#tbody tr").first.wait_for()
    assert at("#tbody tr").count() == 50
    assert "57 stocks" in at("#rl-stats").inner_text()
    if os.getenv("RESEARCH_SHOTS"):
        page.screenshot(path=os.environ["RESEARCH_SHOTS"] + "-list.png")
    click('[data-list-sort="base"]')
    if at("#tbody tr").first.get_attribute("data-ticker") != "TEST56":
        click('[data-list-sort="base"]')
    assert page.evaluate("ResearchList.order().at(-1)") == "TEST00"
    assert at("#tbody tr").first.get_attribute("data-ticker") == "TEST56"
    with page.expect_download() as download:
        click('[data-list-act="export"]')
    with download.value.path().open(encoding="utf-8") as f:
        exported = list(csv.reader(f))
    assert [r[0] for r in exported[1:]] == page.evaluate("ResearchList.order()")
    assert exported[-1][2] == ""
    click('#tbody tr:first-child .rl-base a')
    at('#rw-tab-valuation[aria-selected="true"]').wait_for()
    assert at('[data-rw-tab]').count() == 4
    assert "156" in at(".rl-headline").inner_text()
    if os.getenv("RESEARCH_SHOTS"):
        page.screenshot(path=os.environ["RESEARCH_SHOTS"] + "-reader.png")
    click("#rw-tab-sources")
    at('[data-cr-results] article').first.wait_for()
    assert at('[data-cr-results] article').count() == 3
    page.fill('[data-company-library="sources"] input[name=query]', "volume")
    at('[data-cr-results]:has-text("Volumes fall")').wait_for()
    page.wait_for_function("document.querySelectorAll('[data-cr-results] article').length === 1")
    click("#rw-tab-valuation")
    click('[data-neighbor="1"]')
    at('.rl-company:has-text("TEST55")').wait_for()
    assert at("#rw-tab-valuation").get_attribute("aria-selected") == "true"
    click("#rw-tab-overview")
    at("[data-rl-mark]:visible").wait_for()
    at("[data-business-chart]").select_option("revenue")
    at('.stock-price h3:has-text("Revenue")').wait_for()
    click("[data-rl-mark]:visible")
    at('#rw-panel-overview .rl-review:has-text("Since your review")').wait_for()
    assert at(".rl-headline").inner_text().count("155.00") == 1
    click("#rw-tab-sources")
    click("[data-rl-events] summary")
    click("[data-rl-events] th:last-child button")
    click("[data-detail-close]")
    click('[data-list-act="studies"]')
    at('.rl-dialog:has-text("Sign in as the owner")').wait_for()
    click('.rl-dialog form button')
    click('[data-list-act="changes"]')
    click('[data-list-sort="fc-operating_income"]')
    click('#tbody tr:first-child .rl-fc-operating_income a')
    at("#rw-panel-financials [data-rl-result] a").first.wait_for()
    assert at("[data-rl-result] a").first.get_attribute("href") == "https://example.org/report"
    click("[data-detail-close]")
    at('[data-list-field="list"]').select_option("both")
    assert page.evaluate("ResearchList.order()") == ["TEST01"]
    at('[data-list-field="list"]').select_option("either")
    assert len(page.evaluate("ResearchList.order()")) == 3
    at('[data-list-field="list"]').select_option("all")
    page.fill("#search", "OLD")
    page.wait_for_function("ResearchList.order().length === 1")
    assert page.evaluate("ResearchList.order()") == ["TEST56"]
    page.fill("#search", "")
    page.goto("https://test.invalid/#/research/coverage/TEST00?section=business")
    at('#rw-tab-financials[aria-selected="true"]').wait_for()
    assert "New report" in at(".rl-headline").inner_text()
    page.set_viewport_size({"width": 390, "height": 820})
    click("#rw-tab-sources")
    click("[data-detail-close]")
    at("#research-grid").wait_for()
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    page.goto("https://test.invalid/#/research/valuation")
    at('[data-list-sort="margin"]').wait_for()
    page.goto("https://test.invalid/#/research/serial-acquirers")
    page.wait_for_function("ResearchList.order().length === 2")
    click('[data-list-act="reset"]')
    page.wait_for_function("ResearchList.order().length === 57")
    page.set_viewport_size({"width": 1360, "height": 850})
    click('#tbody tr:first-child [data-pick]')
    click('#tbody tr:nth-child(2) [data-pick]')
    click('[data-list-act="compare"]')
    assert at("#tbody tr").count() == 2
    click('[data-list-act="compare"]')
    click('[data-list-act="needs"]')
    assert page.evaluate("ResearchList.order()") == ["TEST00"]
    click('[data-list-menu="save"] summary')
    page.fill("[data-name]", "Follow up")
    click('[data-list-act="save"]')
    page.wait_for_function("document.querySelector('[data-list-field=saved]').options.length === 2")
    click('[data-list-act="needs"]')
    if not at('[data-list-menu="save"]').evaluate('el=>el.open'):
        click('[data-list-menu="save"] summary')
    at('[data-list-field="saved"]').select_option(label="Follow up")
    assert page.evaluate("ResearchList.order()") == ["TEST00"]
    click('[data-list-act="reset"]')
    click('[data-list-menu="columns"] summary')
    page.check('[data-list-column="method"]')
    click('[data-list-menu="columns"] summary')
    click('[data-list-sort="method"]')
    click('[data-list-sort="method"]')
    assert at('th:has([data-list-sort="method"])').get_attribute("aria-sort") == "descending"
    page.goto("https://test.invalid/#/research/coverage/OLD?section=models")
    at('#rw-tab-valuation[aria-selected="true"]').wait_for()
    assert "TEST56" in at(".rl-company").inner_text()
    page.press("#rw-tab-valuation", "ArrowLeft")
    at('#rw-tab-financials[aria-selected="true"]').wait_for()
    click(".rl-settings summary")
    click('[data-tab-move="-1"]')
    assert at(".rw-tabs button").first.inner_text() == "Financials"
    page.evaluate("data.tickers.find(t=>t.ticker==='TEST56').valuation_decision.market_sync.valid_until='2000-01-01T00:00Z'; refreshForecastExpiry()")
    assert "Update price" in at(".rl-headline").inner_text()
    assert "156.00" not in at(".rl-headline").inner_text()
