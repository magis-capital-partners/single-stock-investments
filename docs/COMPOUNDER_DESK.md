# The Compounders page: states, owner models and calls

`#/research/compounders` answers two questions for each company on the watchlist. Is it cheap enough to buy? If it is owned, is a call on it worth selling?

## States

| State | Meaning |
|---|---|
| Needs update | No current model, or a reason not to trust the one on file. The next section lists the reasons. |
| Buy | We are sure enough that the stock is cheap, and the position is below the size that supports. |
| Nearly a buy | Not quite sure enough. Worth reading up on now, so that a lower price or good results find us ready. |
| Hold | Owned, and we are less sure than that, or the position is already at its size. |
| Wait | Not owned, and we are less sure than that. |
| Sell review | Owned and egregiously overpriced: even the bull case returns less than a 10-year Treasury, and the price is a set multiple of the base value. |

There is no trim state. An outstanding company is not cut back because it is somewhat expensive.

## How sure we are

A base case is an estimate, so a tenth of a point should not decide between buying and waiting. The page asks how sure we are that the price is low, and lets that set the state and the size.

A fair price returns 9% a year. When a base case says more, part of the gap is real and part of it is our own error. Two settings in `policy.json` describe that: `counted` is the part taken as real, and `error_pts` is the error left in it. From them the page works out:

- **How sure we are that the stock is cheap:** the chance that its true return is above 9% a year.
- **The likely return:** 9% plus the part of the gap that counts, with a range that holds the true figure eight times in ten. The list draws it as a bar from 0% to 20% and fills the part above 9%.

Three more settings say how sure is sure enough: `near_sure` for Nearly a buy, `start_sure` for a first purchase and `full_sure` for the full size, `full_size_pct`. The most to hold grows evenly from nothing at the first level to the full size at the last, in half points and rounded down. A holding within a quarter of a point of that size is left alone, because the difference is not worth a trade. A percentage is always rounded down, so nothing seems to reach a level it did not reach.

The levels have to say the same as the owner's return targets. `build` works out the base case that each level needs and refuses a policy where the two are more than a quarter of a point apart. Without a `confidence` block the page compares the base case with the targets and takes the size listed for each return.

### Where the two settings come from

The replay described further down was run again to see how much of each gap turned out to be real. Every stock was compared with the average stock of its month. Purchases made from 2016 to 2021 were followed for five years, and those from 2016 to 2018 for eight.

| Growth in the model | Part of the gap that was real after 5 years | After 8 years | Error left, points a year |
|---|---|---|---|
| Read off past sales | 0.16 | -0.02 | 2.0 |
| Half known: the average of past growth and the growth that followed | 0.58 | 0.42 | 2.7 |
| Known | 0.69 | 0.60 | 2.8 |

With growth half known, stocks grouped by how sure we would have been did this against the average stock over the next five years:

| How sure | Months in which the group beat the average | Points a year |
|---|---|---|
| Up to 30% | 0% | -3.4 |
| 60% to 70% | 68% | +1.3 |
| 70% to 80% | 89% | +2.4 |
| Above 80% | 98% | +4.4 |

Three limits follow from it.

- **It needs a view of growth.** The percentages hold for a model whose growth is about half right. With growth read off the past they mean nothing: groups above 80% then beat the average in 44% of months.
- **It speaks for the price, not for one stock.** Of single stocks in the upper groups, 62% beat the typical stock over five years with growth half known, and 49% with growth read off the past. The ten-year return of one company can land 10 points a year or more from the likely one.
- **It says nothing about the market.** A stock was compared with the average of its month, and 9% stands in for what that average returns.

Companies whose prices or results jump about did not deserve less trust than steady ones, so every company shares the same two settings. The part that was real changed from year to year, between 0.30 and 1.08 with growth half known, and the five-year windows overlap. Read all of these figures as rough.

## What stops a state

A state needs a model, a price and report dates that fit together. If one is missing, cannot be read or does not fit, the company shows Needs update and the reason:

- The company has reported since the model was made and the model could not be brought forward, or the model is past its age limit.
- The model's last period ended more than 135 days ago, and no later report is on file or the report dates were read more than 10 days ago.
- The price is missing, more than a few days old, or in another currency than the model.
- The shares split after the end of the results the model starts from.
- Shareholders were handed another business after that day, or in the twelve months before it. Those twelve months of cash still include the business.
- The latest report counts under 75% or over 133% of the shares the model uses.
- The dates in the model do not fit together: a period ends, then its report is filed, then the model is made. A model like that cannot be published either.
- The price has fallen by more than a third or risen by more than half since the model was made. That is usually news or a split, so the model needs a look first.
- The thesis is under review.

A model that already allows for a split or spin-off records the day as `adjusted_for`, and then keeps its state. Both dates come from the price feed's list of splits, where a spin-off is an odd ratio such as 1057 for 1000. They are read for every company, also where the accounts cannot be used. A spin-off the feed does not list is not seen.

While a company needs an update, its page gives no price to buy at and does not say how sure we are. After a split, a spin-off, a changed share count or a change of currency it also hides the model's returns, because its figures a share no longer fit the price. A model that cannot be read marks its own company and no other.

The targets, the levels of confidence, the sizes, the sell test and the age limits are the owner's. They live in the private `policy.json`. The tests use invented figures.

## Keeping a model current

A model is made by hand from one set of results. Two things in it are kept up to date without a person.

**New results.** When a newer report is on file, the model's starting cash moves halfway between the change in reported sales a share and the change in reported cash a share since the results it was made from. Every assumption stays as it was. The company page says which results it was brought forward to, and shows both changes beside the one the model expected.

The company shows Needs update instead, with the reason, in three cases:

- Cash a share landed further from the base case than `models.carry.cash_pct` in the policy allows. The limit is for each quarter gone by.
- Sales a share landed further from their own trend over the year before than `models.carry.sales_pct` allows. A company too new to have a trend is held against the growth in its model.
- More than two quarters have passed since the results the model was made from.

Every report since then counts. When one did not fit, the company keeps showing Needs update after the next one does, until someone has remade the model.

What is normal? Of 16 companies on the list with at least six years of quarters on file, one report lands within 12.6% of the three-year trend in cash a share in four cases of five, and within 3.8% of the trend in sales. Limits drawn there would stop about one report in six and catch about a quarter of the later large falls in cash. So a report that passes is not proof that all is well.

Why halfway? A test on 4,668 quarterly reports of 308 S&P 500 companies compared each change with the cash margin of the two years that followed. A change in sales counts in full. Of a change in the margin, between 0.46 and 0.69 was still there. Passing on half was within half a point of the best choice, both for models that start from reported cash and for those that smooth it over three years. The second kind matters: when a model already leaves out a bad year, cash that recovers would otherwise be counted twice.

A company without cash and sales a share in the measures file cannot be brought forward and needs a person after each report. Without a `carry` block no model is.

**The exchange rate.** When a company reports in one currency and trades in another, the newest rate in the measures file replaces the one in the model. A rate from a month before the model was made is ignored. One that is more than 15% below the model's, or 18% above it, shows Needs update, because it is a slip in the feed or a reason to look.

The age limit still applies to both, counted from the day the model was made, so every model gets a fresh look twice a year.

The line above the list gives the date of everything the list rests on: prices, results, estimates, rates, the call scan and positions. A date older than its schedule allows is marked late. The line also names the next companies to report, as far as the call scan has their dates.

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
- **Recent period ends are published too.** `trail` holds cash and sales a share over twelve months at each period end of the last 800 days, and a model is brought forward with them. Yahoo gives only the newest twelve months, so points it no longer has are kept from the last published file until a split or a change of currency. At a fiscal year end the count is the last quarter's, worked out as four times the year's average less the other three quarters. With the year's average, buybacks and new shares would look like a change in the business. `fx` is the newest exchange rate from the currency of the accounts to that of the price, with its month. A rate that leaps by more than 15% from the month before is not used, and the company keeps its last row.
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

When a stock is nearly a buy, less of it is covered: all that the signal supports at the lower level of confidence, and nothing by the time it is cheap enough to buy. That holds for a position that is already at its size as well.

A call already sold is flagged for buying back when the price is above its strike with a week or less to go. A contract whose terms were adjusted after a deal counts toward the cover, but its strike is not compared with the price.
