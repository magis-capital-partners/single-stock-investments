# Repeat reverse-split dashboard

The default at `#/strategies/reverse-split/backtest` is `split_day_h5_single_base`. The [five-session method](SPLIT_OPEN_FIVE.md) uses one name, one attempt per date, score-based sizing and a $10,000 maximum. Enter at the first split-adjusted open and target the fifth session close, counting the entry day. The overview, trades, screening, comparison tables, exports and opportunity report use the same versioned study. The 54 October scenarios remain available under the two Original sizing choices. Their ledgers, definitions and checksums are archived separately.

## Selection and sizing

Use a second or later documented split for the same SEC issuer with a fresh score from 0 through 100. Missing values, future evidence, stale filings and unresolved split factors cannot admit a trade. Entry still requires clear short-sale status. The original score uses at least three supported financial signals and a period up to 200 days old. The expanded split-day pool also admits unambiguous, timely records from the pinned announcement archive. It includes 26 more scored repeats than the original scored pool. Scores and split history stay tied to their own decision times. The other timing comparisons keep their original coverage.

| Distress score | Weight | Historical equity cap | Historical entry participation | One-name ceiling | Shadow bid cap |
|---|---:|---:|---:|---:|---:|
| Below 50 | 1× | 0.25% | 1% | $5,000 | 5% |
| 50 to below 60 | 1.25× | 0.3125% | 1.25% | $6,250 | 6.25% |
| 60 to below 70 | 1.5× | 0.375% | 1.5% | $7,500 | 7.5% |
| 70 to 100 | 2× | 0.5% | 2% | $10,000 | 10% |

The historical simulation caps entry by trailing volume and recorded session volume. An extra 1% entry debit applies to shares beyond the previous 1% participation limit. Covers remain capped at 1%. Daily volume was unknown at the open. Borrow approval, queue priority and actual fills remain unverified. The additional dollar exposure explains most of the historical sizing gain.

From January 3, 2023 through October 12, 2026 the one-name default selected 230 scored candidates and entered 62 positions. It earned $9,015.29 at base costs and $7,045.98 under stress. Nineteen covers ran late. The daily high sensitivity with a 20% stop lost $6,762.55 at base costs. Daily data cannot verify intraday stop fills.

The wider three-name comparison entered 105 positions over 97 days, earning $14,336.77 at base costs and $10,837.14 under stress. Thirty-one covers ran late. The one-session comparison earned $1,599.12 at base costs and lost $655.68 under stress. Fifteen covers ran late. The live pilot retains pre-action announcements, a same-day deadline and an owner-authorized policy hash. No snapshot confers trading authority.

## Rebuild and check

Use Node 24, Python, the existing private offline research cache and the pinned archive commit referenced by `universe.cjs`. The exporter runs locally and fails on changed frozen inputs or discrepancies in the nine registered comparisons. The archived financial supplement contains aggregate scores, factor counts and freeze dates. It lacks individual financial observations for recovered candidates. Those trades show the source disclosure separately.

```powershell
node _system/scripts/reverse_split_strategy/export.cjs
node --test _system/scripts/tests/test_reverse_split_strategy.cjs dashboard/cloudflare/test-rs-results.mjs
python -m pytest -q _system/trading/tests/test_rs_live_pilot.py _system/trading/tests/test_rs_opportunity_report.py
```

Only the derived ledgers and manifests belong under `dashboard/data/reverse_split_strategy/`. Use the existing static dashboard server and run `python _system/scripts/reverse_split_strategy/browser_qa.py --base-url http://127.0.0.1:8767` to exercise the private-API fixtures, CSV download, mobile layout and historical comparisons.
