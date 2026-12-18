# Research dashboard operating guide

## Where to start

| Page | Primary question | Evidence |
| --- | --- | --- |
| `#/strategies/reverse-split/overview` | What did the historical model earn and what can we verify live? | Hash-checked historical ledgers and owner-only dated reports |
| `#/ideas/spac-tracker` | Which announced deals, rights, warrants and deadlines merit review? | Filing terms, collection mode, latest observed price session and exceptions |
| `#/ideas/warrant-contracts` | Which listed contracts have verified terms, survival evidence and prices? | Contract registry, close pairs, event inbox and resolved cohorts |
| `#/research/valuation` | Which stocks have a current estimate, and what is missing for the rest? | The same forecast and evidence checks that the company page uses |
| `#/data-status` | Has a source actually advanced? | Observation date, owner workflow, coverage and recovery action |

## Keep the comparisons reproducible

The default backtest stays frozen. The Results tab authenticates its manifest, reads the original scenario and counts closed ledger rows. A floating point remainder after a split is insufficient to classify a modeled position as open. The marked curve and closed-trade table have different definitions when a scenario contains open positions.

Only owners can read the dated pilot history. Each page reads at most 20 dated reports from the existing evidence store. Earlier pages extend the session log up to 252 trading sessions. A journal must be current and complete. The live calculation requires a matching contract, balanced quantities, same-session fills, a flat confirmation and broker-sourced commissions. Historical costs include modeled borrow. Live figures remain before borrow until a separate borrow receipt exists. P&L divided by aggregate entry proceeds is a trade measure. It does not use account NAV.

A report gap, missing journal, partial fill, open position and unconfirmed fees all differ from a confirmed no-fill. Never sum an incomplete window into a live return. Show each window's ending date and sample size. Do not compare a backtest ending in one month with pilot activity in another as a tracking error.

### Next comparison to build

1. Retain the original study and give any new replay a separate version. Freeze the signal, timestamp policy, position limit, cutoff, execution assumptions, data revisions and exit rule before measuring it.
2. Join announcements by issuer, security, action date and stable event identifier. Persist first receipt, first eligibility, screening decision, expiry and source coverage. Repeated sightings of one announcement belong to a single opportunity.
3. Replay the pilot window and same-session cover from point-in-time observations. Exclude or label missing data. Do not infer a locate, a valid spread or an intraday fill from daily price bars. Keep a second replay using the historical exit to isolate the holding-period effect.
4. Reconcile signal to screening, eligible to submitted, submitted to filled and filled to covered. Break differences into missing notices, rejected cases, availability, size, entry and exit slippage, commissions and actual borrow. Preserve unknown values and a reason at every step.
5. Review 5, 20, 60, 120 and 252 complete sessions. Track reconciled days, distinct issuers, entry notional, hit rate, average and worst trade, net dollars, drawdown and concentration. Test changes on future sessions with issuer clustering and costs held constant. This dashboard has no execution authority.

## Valuation pipeline

The full collection owns filings, fundamentals, corporate actions, closing prices and currency conversion. Financial collection leaves the quote and FX to the market synchronization job. A routine dashboard build renders that evidence once per ticker. The compact row carries quote, calculation and model dates independently. Publication resolves historical ticker aliases and quarantines reused claims before deriving its coverage totals.

The current estimate requires the shared forecast, a publishable research return, a finite base value and an unexpired price. An editable worksheet is a sensitivity. Even a visible estimate does not constitute investment approval. Current verified cash flows take precedence over older saved inputs where the identity matches. Price or evidence failure leaves the compact estimate blank.

For reporting, count each stock once. Resolve identity, listing and share-basis issues first, then financial updates, then pure pricing gaps and other model work. The source audit can contain multiple reasons for one stock. Review priority tiers separately so that progress on the broad watchlist cannot mask missing core coverage.

## Refresh and verification

- The shared forecast workflow starts at 16:37 ET on weekdays. Market Close checks at 16:43 ET on weekdays and again at 06:13 ET Tuesday through Saturday. These are scheduled start times. Queue delays are possible.
- The exchange calendar and actual observation dates decide whether work is due. Friday remains the target on Saturday. The later technical refresh runs at 02:17 UTC Tuesday through Saturday.
- A SPAC recovery uses the actual fetch time and the completed session's filing cutoff. It cannot seal a paper day. A sealed snapshot outranks a preview for the same day. Review coverage losses and vendor errors separately from the session label.
- Listed warrant closes are updated by Market Close. The separate discovery job retains responsibility for contractual changes and structural failures. General rebuilds render the saved ledger. Do not promote unresolved evidence to a score.
- Use the existing public sources and configured private storage. The dashboard neither opens a broker session nor requests market data from a trading terminal. Dated pilot reports stay out of static assets and version control.

Run the following checks in a restored workspace. The forecast replay checks each scenario's discounted cash flows against the quote and its entry levels. For a sparse deploy, follow the existing authenticated deployment process. Never stage restored private files.

```sh
python _system/scripts/dashboard_close.py
python _system/scripts/dashboard_close.py --valuation
python _system/scripts/refresh_shared_forecasts.py --check
python _system/scripts/check_warrant_universe.py --strict
python _system/scripts/validate_dashboard_data.py
node --test dashboard/cloudflare/test-rs-results.mjs dashboard/cloudflare/test-rs-pilot-view.mjs _system/scripts/tests/test_reverse_split_strategy.cjs
python _system/scripts/validate_portfolio_private_boundary.py _cf_project/site
```

After deployment, verify the scheduled runs in Actions and inspect the served close dates. Recheck a delayed Friday, a normal weekday and a shortened session. Preserve the prior verified data on failed retrieval and keep stale or partial labels visible.
