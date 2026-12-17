# SPAC tracker

Open **Warrants & SPACs → SPAC tracker** in the dashboard. The view shows rights and warrant listings, trust per share, deadlines, hedge scenarios, and recent SEC events. Expand a ticker to inspect the accession and filing for each fact group. Prices come from delayed public data. The feed sets `research_only` to `true` and `trade_authority` to `false`.

## Daily refresh

Market Close checks for a missing completed session at 16:43 New York time on weekdays and at 06:13 Tuesday through Saturday. It runs `python -m spac.refresh daily --dashboard-close YYYY-MM-DD` for a missing date. The dashboard uses the session close as its filing cutoff and records the actual retrieval time. A delayed run never creates historical trades. This public refresh uses no manual borrow files. The local command below remains the way to seal a paper vintage.

From the repository root, using Python 3.10 or later:

```powershell
python -m pip install -r spac/requirements.txt
python -m spac.refresh daily
```

A run starting at least 15 minutes after the US equity session closes seals that day's vintage. The filing cutoff is the session close in New York. The refresh uses the NYSE session calendar, including early closes. An earlier, offline, limited, or explicitly requested preview writes the current tracker without sealing a vintage. A limited preview leaves the dashboard feed alone. Use `--output` for a separate local preview and `--no-publish` to leave the dashboard feed alone from any run.

| Artifact | Contents |
| --- | --- |
| `dashboard/data/spac_tracker.json` | Dashboard copy of the schema-validated tracker feed |
| `spac/spac_tracker.json` and `.csv` | The same JSON feed and a flat export |
| `spac/history.json` | Filing-confirmed outcome seed in `spac_history.v1`. It can extend a seed already present. |
| `spac/daily_snapshots/YYYY-MM-DD.json` | Immutable prices, filing evidence, applied config, and replay inputs |
| `spac/ledger/paper_ledger.jsonl` | Paper decisions and later closes sharing the original signal ID |
| `spac/digest/YYYY-MM-DD.md` | Local draft with one line per material filing or price move |

```powershell
python -m spac.refresh replay 2026-12-10
python -m spac.refresh daily --correction 1
python -m spac.refresh replay 2026-12-10 --correction 1
python -m spac.refresh correct 2026-12-10 2 spac/inputs/reviewed_snapshot.json
```

A same-day rerun uses the sealed inputs. A same-day correction re-runs the collector and updates the published feed by default. The correct command can import a reviewed vintage for an earlier day. It checks the original filing cutoff and writes a separate numbered snapshot. The original snapshot and paper ledger retain the inputs used at the time. Replay accepts a correction explicitly. Digest changes use stable alert IDs. SEC accession numbers link to the associated filing, and the delayed price move alerts include a separate quote source.

### Manual borrow input

Place the export in `spac/inputs/borrow/ibkr_shortable_YYYY-MM-DD.csv`. The input accepts case-insensitive Unicode CSV headers `symbol`, `currency`, `shortable_qty` (or `available`), `fee_rate` (or `indicative_rate`), `lenders` and `as_of`. Fees are annual percentage points, such as `5` or `5%` for 5%. Timestamped rows require a UTC offset. The optional `recalled` column accepts `true` or `false`. Missing or stale availability produces `borrow_unknown`. A malformed export stops the refresh with its filename and row number.

`config.yaml` holds the S1 timing variant, thresholds, sizing caps, borrow age and the S5 holding windows. Sponsor grouping accepts name-series, prospectus-sponsor, or manual CIK-to-group mappings in the sponsor groups table. The paper ledger records unit-size scenarios when caps are unset and records the sizing status. Each S5 holding window is an independent paper position. The ledger uses delayed marks, and the S1 trust-cover and rights-expiry outcomes are modeled assumptions.

### Source coverage

The two public listing directories identify listed securities. SEC submissions, prospectuses, filings, and XBRL provide the terms and the deal timeline. The HTTP cache follows the SEC fair-access policy with a declared contact and an eight-request-per-second ceiling across SEC hosts. The options chain stays unknown when Nasdaq returns an error. An absent date, price, term or confirmed outcome remains null or unknown. [SEC fair access](https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data)

The close-probability prior in `config.yaml` is the study base rate cited in the brief. The model records that source alongside every adjustment and treats the estimated probability as inference. [Intro-act report](https://www.intro-act.com/uploads/allnewsletter/20260811150417419223610.pdf)

A future licensed cross-check adapter can take `(spac_id, as_of, fact_group)` and return a provider, source timestamp, source URL and independently observed value. Store those values as cross-checks alongside the filing-backed facts. The default configuration uses public inputs.

## Historical study

```powershell
python -m spac.backtest
python -m spac.backtest --reuse-census --prices spac/inputs/prices/history.csv
```

The first command scans EDGAR quarterly indexes from 2010, checks 424B4 IPO documents, and retains confirmed SPACs across their observed outcomes. It populates `spac/backtest/census.json` and may take time on a cold cache. `--census-limit 20` provides a labeled pilot across vintage years. A daily refresh can use the census to seed sponsor outcomes. Both rights study starts (2017 and 2021) and the de-SPAC start (2010) appear in each report.

A price CSV needs `spac_id,role,ticker,date,price,available_at,source_url`. Use unadjusted USD closing prices and the timestamp when the observation was available, with a UTC offset. The optional columns are `volume,bid,ask`. A `role` is `common`, `right`, `warrant`, `unit`, `despac`, or `despac_warrant`. A sealed snapshot can also supply prices observed on that session. The historical price reader accepts same-session close observations with a source and retains issuers with missing tape in the coverage denominator.

Reports at `spac/backtest/report_YYYY-MM-DD.md` and `results_YYYY-MM-DD.json` include coverage and outcome counts, historical borrow scenarios, delivery-loss sensitivity, and results against the unfiltered, sponsor-blind and random-date baselines when priced positions exist. Observed and assumed borrow are labeled in the reports. A failed right with a known entry premium has a zero exit mark. An unpriced entry has unknown P&L. A coverage-only report leaves unavailable results null.

## Verification

```powershell
python -m unittest discover -s spac/tests -v
ruff check spac _system/scripts/sec_client.py
node --check dashboard/spac-tracker.js
```

Fixtures preserve short excerpts and SEC accessions from real IPO prospectuses. The tests also cover filing acceptance cutoffs, quote vintage cutoffs, append-only snapshots, same-day retries, deduplicated alerts, schema validation, borrow CSV errors, and representative S1, S2 and S5 paths.
