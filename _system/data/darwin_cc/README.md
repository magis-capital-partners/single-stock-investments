# Darwin Covered Call: evidence table and followed names

`lookup_v2.json` holds the historical evidence behind the Darwin Covered Call page
(`#/strategies/darwin`, built by `_system/scripts/build_darwin_covered_call.py`).

Each cell covers one tenor bucket (7/14/21/35/42 days), call delta (10-50) and
condition score (0-4). Results are what a stock holder kept from selling one covered
call: the premium, less a $0.65 commission, less intrinsic owed at expiry, in basis
points of the stock price. Calls whose window contained an earnings report are
excluded: earnings is a veto on the page, not a cell.

| Field | Meaning |
| --- | --- |
| `bid_bp`, `bid_t` | average result when sold at the bid, and its t-statistic (one observation a month) |
| `ev_bp`, `t` | the same, sold a quarter of the spread below the midpoint (the v1 measure, unchanged) |
| `owed_share` | average owed at expiry divided by the average midpoint |

## How a live call is valued

    value at the bid = bid - owed_share x midpoint - commission
    lowest price     = owed_share x midpoint + commission

The page once showed a cell's average as the value of every call in it. Two calls with
very different quotes then looked the same, and a stale quote looked as good as a real
one. A call's own price carries information: walk-forward 2019-2026, the top third by
this value beat the bottom third by 9, 15 and 32 bp at 7, 14 and 21 days (t 2.1, 1.9,
2.9). At 35 days the gap was 5 bp and not significant.

A call is suggested only when all of these hold: all four conditions, no report before
expiry, a cell with `bid_t` of at least 2, at least 500 contracts open, a spread of at
most 25% of the midpoint, and a positive value at the bid. If some days of the earnings
calendar could not be read, a stock with no known report date is only shown calls that end
before the first of those days. Three conditions are not
enough: 35-day 20-delta calls sold at the bid averaged -47, -22, -14, -7 and +25 bp for
scores 0 to 4.

The cells also count quotes wider than the rule accepts. On quotes within 25% of the
midpoint, 35-day calls that met all four earned +24 bp at 10 delta (95% range 15 to 31,
415 calls) and +28 bp at 20 delta (12 to 41, 756 calls), with errors grouped by month.
Counting every month equally instead, 20 delta drops to +17 bp and is not clear of zero
(t 1.4), because some months hold one or two such calls. Treat 20 delta as the less
certain of the two.

Cover rises from 0% to 100% of the position with the value at the bid, reaching 100% at
35 bp per 30 days. Scaling it that way did not clearly beat covering everything that
passed the gates (30.3 against 30.0 bp per covered share at 35 days). It limits how many
shares ride on a marginal call.

## The rule on paper

`covered_call_paper.py` runs after each scan and keeps `dashboard/data/covered_call_paper.json`.
Once a month, 30 to 35 days before the monthly expiry, it writes down the 10- and 20-delta call
on every scored stock: sold at its bid, or turned down and why. After the expiry it settles each
one at the stock's close, on the share basis of the entry day.

When a day of the earnings calendar before the expiry could not be read, the rule turns down every
call, which says nothing about the rule. The month then waits for the next session in its window.
On the last one it opens anyway, and the record says that nothing was sold.

The figure to watch is the gap between the calls sold and the calls turned down in the same month
at the same delta. Thin quotes, calls with a report due and names outside the index are left out
of it. A month settles only when at least 90% of its stocks have a close. Bids are stored rounded
to 5 bp of the stock price, never as quoted.

## Followed names

`extra_names.json` lists names outside the S&P 500 that the dashboard follows and that
have US-listed options. They are scored against the index medians and tagged as outside
the index, because all the evidence comes from index members. They never enter the
ranked list. Edit it by hand and check the listing: `CSU` was a different company on a
US exchange.

## Where the evidence comes from

- 698,668 calls on point-in-time S&P 500 members, 128 monthly entry dates,
  January 2016 to August 2026.
- Quotes: ThetaData end-of-day option chains pulled through NY4's terminal after
  hours for research. Only these aggregates are stored here; raw quotes are not
  published (`_system/trading/portfolio_hub/MARKET_DATA_SOURCES.md`).
- Conditions were kept only if their sign held in both 2016-20 and 2021-26. A
  walk-forward check (cell averages from earlier years applied to each year,
  2019-2026) ranked calls correctly out of sample; the deciles are in the file's
  `validation` block. Expect about half the in-sample edge.

## Refreshing it

The cells change slowly and are rebuilt by hand from the research pipeline
(`_external/darwin_vol_research/work/cc_build.py`, `cc_analysis.py`, `cc_lookup.py`
on the research workstation, outside the repository). Re-derive it once a year, or
if the live page's ranked calls stop resembling the validation deciles.
