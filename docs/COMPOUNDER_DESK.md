# The Compounders page: states, owner models and calls

`#/research/compounders` answers two questions for each company on the watchlist. Is it cheap enough to buy? If it is owned, is a call on it worth selling?

## States

| State | Meaning |
|---|---|
| Needs update | No current model, or a reason not to trust the one on file. The next section lists the reasons. |
| Buy | The base case returns at least the first target, and the position is below the size that return supports. |
| Hold | Owned, and the return is below the first target or the position is already at its size. |
| Wait | Not owned, and the return is below the first target. |
| Sell review | Owned and egregiously overpriced: even the bull case returns less than a 10-year Treasury, and the price is a set multiple of the base value. |

There is no trim state. An outstanding company is not cut back because it is somewhat expensive.

## What stops a state

A state needs a model, a price and report dates that fit together. If one is missing, cannot be read or does not fit, the company shows Needs update and the reason:

- The company has reported since the model was made, or the model is past its age limit.
- The model's last period ended more than 135 days ago, and no later report is on file or the report dates were read more than 10 days ago.
- The price is missing, more than a few days old, or in another currency than the model.
- The shares split after the end of the results the model starts from.
- Shareholders were handed another business after that day, or in the twelve months before it. Those twelve months of cash still include the business.
- The latest report counts under 75% or over 133% of the shares the model uses.
- The dates in the model do not fit together: a period ends, then its report is filed, then the model is made. A model like that cannot be published either.
- The price has fallen by more than a third or risen by more than half since the model was made. That is usually news or a split, so the model needs a look first.
- The thesis is under review.

A model that already allows for a split or spin-off records the day as `adjusted_for`, and then keeps its state. Both dates come from the price feed's list of splits, where a spin-off is an odd ratio such as 1057 for 1000. They are read for every company, also where the accounts cannot be used. A spin-off the feed does not list is not seen.

After a split, a spin-off, a changed share count or a change of currency, the company page also hides the model's returns, because its figures a share no longer fit the price. A model that cannot be read marks its own company and no other.

The targets, the size for each return, the sell test and the age limits are the owner's. They live in the private `policy.json`. The tests use invented figures.

## An owner model

A model starts from the owner cash of the last twelve months, a share. Each of three cases makes four assumptions: how fast that cash grows, how much is paid out, how much buys back shares, and what a buyer pays for a dollar of it in year ten. The page works out the return a year, the price that would earn each target, and the growth today's price already needs.

The arithmetic lives twice, in `_system/scripts/compounder_desk.py` and `dashboard/compounder-desk.js`. `test_compounder_desk.py` runs both on the same models and fails if they differ.

A company without an owner model falls back to a current owner study, then to a current forecast that has passed its economic review. An automatic first pass never sets a state. Nor does the mechanical formula in [AUTONOMOUS_COMPOUNDER_IRRS.md](AUTONOMOUS_COMPOUNDER_IRRS.md), which is shown as a cross-check.

A state is a reading of a model at a price. It is not an order, and nothing here sends one.

## What is owned

A company counts as owned when it is on the public holdings list or in the owner's part of the broker feed, which the Portfolio page also reads. The size held comes from the broker feed only. A listed holding that the feed does not show, or shows under another currency, has a size that is "not known". It is never counted as zero.

A foreign company is matched by its home ticker, with or without the exchange's ending, and by its dollar lines in New York. Shares of another class count as the same company, but a short position in one does not. While the account has not been divided between its owners, no size is known.

## The reported figures

`_system/scripts/compounder_measures.py` reads them from SEC filings, or from Yahoo's copy of the accounts for companies outside the SEC. Owner cash is cash from operations less capital spending and stock pay.

- **Rent is a cost.** Companies on international rules report rent on long leases as debt repaid, so their cash from operations leaves it out. It is deducted here, and the page says how much it was.
- **A new company does not inherit its parts' accounts.** When the roster gives an `issuer_effective` date, reports that end before it are not used. The page gives the reason in place of the figures.
- **Accounts that cannot be trusted show no figures.** One provider adds two quarters of a Tokyo company together, so that company has a reason on its page and no numbers.
- **A restatement must reach all four quarters.** The newest filing leads. After a spin-off, though, a company leaves the old business out of last year's quarters but not out of last year's total, and the last quarter, read as the difference, comes out too high. When that moves the total by more than 1%, each quarter counts as it was first reported. The first version of this page overstated S&P Global's yearly sales by 5% this way. Growth a year ago is the growth reported a year ago, so both halves come from one filing.
- **A missing cost is not a zero.** When a report leaves out stock pay or software spending that the company reported before, the row goes back to the last period that has it. A cost under 1% of operating cash is let through, and one missing for more than 400 days is taken to have ended. A company that reports no stock pay says so on its page.
- **A fiscal year can stand in for its quarters.** After a spin-off, one quarter often cannot be worked out until the year after. Until then the last fiscal year is used, if it is newer than any four quarters that add up.
- **The newest report is always named.** When the figures stop at an earlier one, the page gives both dates.
- **Share counts are put on today's basis after a split.** SEC filings show which basis a count is on. Yahoo restates old counts after some splits and not after others, so for the 20 companies it counts, the older ones are scaled up to the point where the count itself jumps. Until Yahoo has a count from after the split, the page shows no figures a share and says why.
- **A price reply that has lost a split is not used.** The company keeps its last row until the split is back, and after 10 days the run fails. If the feed was right to drop it, remove the company from `events` in the published file and run the collector again.

The price comes from the shared price record. When that record holds a price back as out of date, a company with an owner model uses the last close from the technical file instead, as long as both are in the same currency. London closes arrive in pence, so sterling prices are never filled in this way.

## Business figures

The table under "What would prove this wrong" shows what each business runs on: ratings issuance, cloud growth, insurance volume, organic growth. `kpi_ids` in `_system/reference/core_compounders.json` decides which figures a company shows and in what order, up to eight.

They are read from each company's own results by the nightly collector, `_system/scripts/fetch_operating_kpis.py`. The readers are in `operating_kpis/releases.py`, one for each company, with test excerpts of the real documents.

- **First read, then nightly.** A company's first read goes back 480 days, enough for a year of comparisons. After that each run looks back 120 days and skips documents it already holds. `--days` and `--force` override both.
- **A reader that finds less than it expects says so.** The run prints a warning and the store marks the company `partial` or `stale`. A quarterly or annual report, or a results release, that cannot be read at all is reported in the same way. The page marks a figure "Out of date" when a monthly one is older than 75 days, a quarterly one 175 days, or a yearly one 550 days. Year-end results can take 166 days from the end of the quarter before.
- **A document read in part is opened again** each night until its figures are complete, for up to 120 days.
- **A figure that does not fit is refused.** The period must end within 100 days of the document's date. An amount more than three times the nearest one on file, or less than a third of it, needs `--force`. So does a growth rate above 100%. A figure accepted that way stays accepted.
- **The year before has to match.** A results document also gives last year's figure. When that differs from the one stored a year ago, the reader has probably read another line, so the new figure needs `--force` too. The limit is 0.05 points for a rate and 1.6 times for an amount, which lets a 3-for-2 split through. When an amount equals last year's figure instead, the columns have changed places, and nothing from that document is kept.
- **A decline is never stored as growth.** A figure without a sign takes it from the words around it, and the reader stops when they say neither up nor down, or both.
- **One source cannot hold up the nightly rebuild.** The shared job passes `--warn-only`. Each source has four minutes and all of them together ten, and the rest wait for the next night.
- **Some do not file with the SEC.** Constellation, Teqnion and PrairieSky are read from their own published releases.
- **Two companies need a second source.** MIAX's own site refuses automated requests, so its monthly volumes come from its press releases on PR Newswire. PrairieSky sometimes files only a notice with a link, so the reader follows the link to the full release.
- **Some figures are not published.** Copart's results give no unit counts, for example, so its page shows service revenue at home and abroad and the operating margin.

## What a replay of the method found

The return is a description, not a signal. The same arithmetic was run on S&P 500 members each month from January 2016 to August 2026, 39,699 company-months in all. Owner cash was operating cash less capital spending, and growth was read off the last three years' sales, because that is all anyone had on the day.

| Test | Result |
|---|---|
| Does the return rank the next 12 months? | No. Average monthly rank correlation 0.00 (t 0.1). Free cash flow yield plus growth managed 0.02 (t 0.7). |
| Did stocks at 12% or more beat the average valued stock? | No. 0.0 points over 12 months and -0.3 points a year over three years, neither clear of zero. |
| Did egregiously overpriced stocks lag? | Not clearly. -1.0 point a year over three years (t -0.9). |
| What if growth had been known? | The return then ranked three-year results at 0.30 (t 7.9). Stocks at 12% or more beat the average by 6.4 points a year, and those under 5% lagged by 5.0. |

Changing the growth rule, the exit multiple or the group of companies did not change the first two answers. Past growth ranked later growth at only 0.26. So the arithmetic is sound and the growth figure decides the result. A model earns its place when someone knows more about growth than the last three years show, so spend the effort there.

The replay leaves out companies whose price history is missing, and three-year windows overlap, so read the t figures as rough.

## What other investors say

Each entry is one letter or call note: who wrote it, its date, what they did, and the growth or exit price they assume. They live in the private `claims.json`. Every entry names its document in `file`, so anyone can check it, and an entry the document does not support is left out. The list of holders is not complete.

## What is public and what is private

| Public, in this repository | Private, in owner storage |
|---|---|
| The method and the tests | Models, targets, size limits and review flags |
| `dashboard/data/compounder_measures.json`, read from filings and results | Analyst estimates, rates and credit spreads |
| `dashboard/data/darwin_cc.json`, the call scan | What outside investors assume, and where each said it |
| `dashboard/data/covered_call_paper.json`, the call rule's record on paper | Positions, which come from the portfolio service |

The page reads the private file through `/api/compounder-desk`, which answers owners only. Nothing private is written to browser storage. The CSV export leaves out the private columns, and any filter or order that uses them.

## Changing a model

Work in a folder git does not track.

```
python _system/scripts/compounder_desk_channel.py restore DIR
python _system/scripts/compounder_desk_channel.py build DIR --out DIR/preview.json
python _system/scripts/compounder_desk_channel.py publish DIR
```

`build` lists every problem it finds. `publish` stores each piece, checks that it reads back, and then replaces the page's copy. It refuses to replace a model or setting that was changed or removed elsewhere since `DIR` was last in step. Record the day's close in each model as `price_when_made`, which is what later price moves are measured from.

## What runs on its own

`compounder-desk.yml` runs after the close on weekdays. It reads the reported measures, adds the business figures the nightly collector has stored, and publishes both. Once models have been published by hand, it also adds the day's rates and one set of analyst estimates a week to the private file. It never changes a model, a claim or a setting. What it commits reaches the site with the next deploy, at the latest the daily one at 01:37 UTC.

Each reading step has its own time limit, and a part that fails does not stop the others. The run still ends as failed, and the repository's health monitor opens an issue with the reason.

Each collector checks the values, because a feed that has died can still answer normally. A run fails when it covers too few companies, when an observation is too old, or when the figures stop changing. A rate that fails keeps its last good readings with their own dates, and the other rates are saved.

`compounder_measures.py --check` then looks for what was not read. It fails the run for:

- a company whose accounts, or whose list of splits, have not been read for more than 10 days;
- accounts more than 100 days behind the newest report, or 380 days for a company shown by fiscal year while only quarterly reports have come since;
- a recent results document that its reader could not read in full;
- business figures that stop a quarter before the newest report, once that report has been out for more than 10 days;
- a company whose business figures are all out of date. A goal for the year does not count as one of those.

The check runs last and lists what it found in the log. It ends with a single error line, which names every part of the run that failed, with the reason when there is one, and every company with the kind of figure that is late. GitHub lists a run's errors newest first and keeps ten a step, and the health monitor files the run under the first one listed. One closing line therefore gives each new kind of failure an issue of its own.

When the store of business figures lacks a company the page already shows, or holds only older figures for it, the last figures stay up for three days and the log names the company. This covers the night between merging a new reader and the collector's first read. After that the figures come down, and the run fails if too few companies are left.

## Calls

The rule and the evidence behind it are in [the covered-call notes](../_system/data/darwin_cc/README.md). The page adds limits of its own. It suggests no call when:

- the stock is a buy, or its model needs an update;
- the shares are already covered by calls sold, or there are fewer than 100 of them;
- the broker feed shows a short position, or an option on the stock could not be read;
- positions are out of date, which means a trading day's statement had not come by the next morning;
- the scan is more than four days old, its call has expired, or the price has passed the strike;
- the shares trade in a currency other than dollars.

A call already sold is flagged for buying back when the price is above its strike with a week or less to go. A contract whose terms were adjusted after a deal counts toward the cover, but its strike is not compared with the price.
