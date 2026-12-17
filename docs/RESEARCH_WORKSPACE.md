# Stock Research

Start at `#/research/coverage`. Overview and Changes share the same company list, search, filters, selection and page. Choose the company set first, then change the columns. Open a value to inspect its calculation, a financial change to inspect the two periods and their sources, or a stock name to read the brief.

## Find a company

| Previous destination | Where to find it |
| --- | --- |
| All coverage | Overview includes close, base value per share, forward IRR, filing date and model status. The stock menu has the two portfolio note shortcuts. |
| What changed? | Changes switches between a quarter and trailing twelve months, and between levels and year-over-year changes. Pick a business profile for industry-specific measures. |
| Valuations and Model coverage | `#/research/valuation` opens Overview with extra valuation fields. The count above the list opens the status breakdown. |
| Quality compounders and serial acquirers | Select either roster, their union or their intersection. Business group, entry at a 12% hurdle and share reduction are available columns. Specialist research retains the comparison methodology and owner study. |
| Decision queue, alerts and evidence tasks | Needs review groups work by stock. Filter by status, due date, stage and priority. Open the count for task details. |
| Company screener | Filters accepts metric thresholds and saved screens. Columns includes latest reported figures. Select rows to compare or to save a watchlist. Saved views keep rules, columns, filters and ordering. |
| Owned and ideas | Choose the corresponding list. New ideas still enter through Ideas. Dashboard health lives in Data Atlas and Data status. |

Use a column heading to sort. Shift-click another heading for a second key or choose Sort. An unavailable sort key falls back to the filing date. The list orders all matching rows before paging in groups of 50. Export CSV uses that same full order. It includes currency, publication dates, calculation ID, status context and units for changes. Missing results sort last in either direction. Amounts in different currencies or units stay in separate groups.

## Read a stock

The header follows the selected listing. Next and Previous follow the filtered order, including across page boundaries. Use Arrange tabs to reorder the four sections. Arrow keys, Home and End operate the tab bar. Back returns to the list or the originating dashboard view.

| Section | Contents | Compatible section names |
| --- | --- | --- |
| Brief | Business and price history, total return, thesis and counterargument, monitoring triggers, recent changes, essential reading, ownership and technical history | `overview`, `brief`, `summary` |
| Financials | Report comparisons and evidence, drivers, operating KPIs, historical financials, segments, capital allocation, buybacks, FICO monitoring, peers and actuals versus expectations | `financials`, `business`, `buyback` |
| Valuation | Shared forecast, source assumptions, cash flows, entry prices, components, NAV, claims and separation economics, earnings models, sensitivities and dated calculations | `valuation`, `models` |
| Evidence | Filings, research, risks, events, earnings calls, letters, ownership and activist context, alerts, specialist reports, company files and decision history | `sources`, `evidence`, `updates`, `risks` |

Example links include `#/research/changes/CPRT?section=financials&metric=operating_income&window=quarter` and `#/research/compounders/BRK.B?section=valuation`. Earlier ticker archives retain their issuer and date restrictions. Only identical source versions combine. The event table remains available when a company library fails to load.

## Valuation and reviews

`valuation_forecast.attach_forecast` publishes the decision. `research-data.js` reads it for the list, reader, filters, queue and export. An available forecast needs a verified, unexpired close and complete base value and return. The detailed calculation must reconcile with that decision, its listing, currency, quote, dates, share basis and output cases. The calculation ID includes the share basis. The model hash is the fallback identifier only for older publications that lack a calculation ID.

A discrepancy withdraws active values and keeps the dated material in history. The display does not change underwriting, research approval or publication policy. The base value is present value per share. Entry at a 12% hurdle is a separate price from the same schedule. Personal scenarios and restricted owner studies remain separate. Earlier reports may describe values that were current when written.

Save review snapshot records a personal comparison. Opening a company never acknowledges a task. Deltas require matching currency and a verified share basis. Change attribution remains unspecified when a model revision has no reconciled attribution. Preferences use the existing research workspace store. The tab order and most recent column layout also persist on the current browser.

## Verification and release

Run from the repository root with Node and Python available.

```sh
node --test _system/scripts/tests/test_research_list.cjs _system/scripts/tests/test_stock_one_pager.cjs _system/scripts/tests/test_research_workspace.cjs
python -m pytest -q _system/scripts/tests/test_shared_valuation_forecast.py _system/scripts/tests/test_financial_changes.py _system/scripts/tests/test_research_list_browser.py
```

The browser regression uses local Chromium with Playwright. All network requests are intercepted and no authenticated data is required. It exercises the actual dashboard shell, including the denial path for private studies. The standard dashboard workflow publishes the assets and rebuilds research inputs. `?researchLayout=classic#/research/coverage` re-enables the prior list renderer while keeping the shared valuation gate and four-section reader. No research data needs to be rewritten to switch lists.
