# Split-day open through the fifth session

The December 16, 2026 research selection is `split_day_h5_single_base`.
The prospective quote study is `rs_split_score_5_mini.v1`. Both have
`authority=none`. The old NY4 client 60 arm authorizes only a same-session cover.
The [separate live agreement](../../trading/rs_paper_executor/NY4_SPLIT_FIVE.md)
requires the new policy and owner arm. Neither study can transmit orders.

## Decision and size

Use issuer history available before entry. Require at least two documented
splits, one identified security, verified terms and a score based on at least
three signals from a period no more than 200 days old. Require the split to
be known **strictly before 09:25 ET** for a 09:30 open. An exact adjusted
trading date is mandatory for the forward decision. An already published
announcement can qualify if a fresh local decision was recorded before the
cutoff. No backdated entries are allowed.

| Financial score | Entry weight | One-name ceiling | Equity limit | Historical entry volume | Indicative bid depth |
| --- | ---: | ---: | ---: | ---: | ---: |
| 0 to below 50 | 1× | $5,000 | 0.25% | 1% | 5% |
| 50 to below 60 | 1.25× | $6,250 | 0.3125% | 1.25% | 6.25% |
| 60 to below 70 | 1.5× | $7,500 | 0.375% | 1.5% | 7.5% |
| 70 to 100 | 2× | $10,000 | 0.5% | 2% | 10% |

The tightest applicable cap sets whole shares. One open position occupies the
entire portfolio. Each study permits one sizing attempt per trading day.
Restricted or unknown short-sale status blocks entry. An issuer filing, a
headline or a public borrow listing alone cannot prove availability.

## Comparing results

Run `node _system/scripts/reverse_split_strategy/export.cjs` with the frozen
inputs available. The exporter checks its source hashes, selected controls,
cash reconciliation and one-name bounds. Dashboard files contain the
candidate decisions and individual cash flows for each scenario. The original
multi-name and fixed-size comparisons remain available.

| Selected horizon | Trades | Base net | Stress net | Closing drawdown at base |
| --- | ---: | ---: | ---: | ---: |
| One session | 99 | $1,599.12 | −$655.68 | −$1,623.23 |
| Four sessions | 68 | $10,033.94 | $8,108.62 | −$895.49 |
| Five sessions | 62 | $9,015.29 | $7,045.98 | −$641.75 |
| Seven sessions | 56 | $11,890.22 | $9,529.32 | −$979.23 |
| Five with a 20% daily high trigger | 80 | −$6,762.55 | −$8,894.85 | −$7,547.12 |

Entry counts as session one. The fifth exchange session close is the target.
For an entry on Thursday, December 17 the target is Wednesday, December 23.
Nineteen of the 62 base trades required longer to finish. A delayed or partial
cover keeps the position open. The historical model uses recorded opens,
closes, volume and a 1% cover limit. Full-day volume is only known after the
close. The 20% sensitivity uses the daily high and adverse opening gaps.
It cannot establish stop order sequencing. Changing the exit also changes
which later signals can use the slot. This sample does not establish an
optimal horizon.

The forward study uses Databento Mini quotes from selected venues within the
opening minute. It requires evidence of unrestricted short selling, checks
security identity and keeps locate and margin verification separate. It
uses reference equity and displayed depth. The cover window starts one minute
before the scheduled close, including on early closes. A separate stop study
uses the observed ask. Quotes can be stale, absent or too small. Carry is
estimated. The indicative results cannot reproduce historical auction fills
or establish executable returns.

## Release boundary

The dashboard and collector can publish the study independently of NY4.
The current one-session exception cannot authorize holding overnight. That
requires a revised owner-approved operating contract covering overnight
risk, borrow recalls, corporate actions, unattended failures and a bounded
exit path on a later day, plus a new policy-specific arm after validation.
No scheduled Gateway sessions, polling, automatic reconnect or recovery
are introduced.
