# Reverse-split market-status evaluation · December 2, 2026

**The saved records establish zero cases where buying a status feed alone would have unlocked the trade.** Five of 38 scheduled issuer/actions lack sufficient evidence to settle that question. The other 33 had a documented timing problem. Request a trial covering the actual listing venues and capture complete evidence on new candidates before committing to a recurring fee.

## What the saved opportunities show

The detailed Box R capture was produced November 22 at 20:31:07 UTC. Of 972 catalog records, 934 had a status other than scheduled. The remaining 38 resolved issuer/actions were distinct under the executor's first-record and duplicate rules. This is a retrospective, finite catalog. Results describe records in that capture and its original announcement windows, with no new market observations.

| Listing supported by a dated owner-reviewed packet | Unique scheduled actions | Another blocker observed | Downstream untested without a proven timing blocker | Status alone observed to block |
|---|---:|---:|---:|---:|
| Nasdaq | 1 | 1 | 0 | 0 |
| NYSE American | 2 | 2 | 0 | 0 |
| Unverified in the matched packets | 35 | 30 | 5 | 0 |
| **Total** | **38** | **33** | **5** | **0** |

The 33 actions had overlapping blockers. For 32, the original 15-minute publication window never reached regular trading hours. For 18, the first recorded analysis came too late. For 13, the initial receipt was already too late. Four were first received on or after the action date, and one had no precise publication clock.

DDC and TOVX were the two NYSE American actions. MTEN was the Nasdaq action. December 2 owner packets substantiate these historical listings and terms only. DDC and MTEN reached the collector after their announcement window. TOVX was first published after Friday's close. Current borrow, tradability and capital availability cannot be reconstructed from those later identity approvals.

LSTA, TOPP, MOBX, ITP and GNS had no conclusive original timing blocker in this replay. Their listing venues are unverified by the matched packets. Their real bid/ask, broker shortable quantity and exact margin checks were not proven in a dedicated broker-shadow journal. The saved catalog shows the repeat check as unknown for TOPP and MOBX at the catalog cutoff. Applying a later score, quote, identity or research-cohort result to the original decision could distort the estimate.

For these 38 actions, **zero to five** is a deliberately loose bound on records potentially worth further investigation. The upper bound requires every untested name to clear all remaining gates. Even then a passing decision might produce zero filled shares. Cost per incremental completed trade is unknown. Do not convert this catalog into an expected monthly trade count.

At 12:17:47 p.m. Eastern on December 2, a separate disarmed-pilot snapshot showed 1,192 catalog records, zero recent candidates and zero current approved identities, borrow, halt clearances or SSR clearances. That snapshot describes an instant. It cannot establish how many events occurred on December 2 or be added to November's denominator.

## What each source can establish

| Source or venue | Saved evidence | Decision |
|---|---|---|
| Nasdaq · XNAS.BASIC and XNAS.ITCH | The December 2 corrected Box R test returned an explicit live-license denial for both status subscriptions. | Seek a trial only with documented per-symbol trading and Rule 201 states, listing scope, and commercial/non-display rights. |
| NYSE American · XASE.PILLAR | Same explicit live-license denial. Two venue-matched historical actions both had a timing blocker. | Include XASE in a multi-venue trial or price it separately. These two rows do not justify buying XASE alone. |
| Other listed feeds | XCHI.PILLAR, XNYS.PILLAR, ARCX.PILLAR, XCIS.TRADESBBO, EDGX.PITCH and OCEA.MEMOIR also returned live-license denials. IEXG.TOPS was unavailable on the tested gateway. Seven other attempts failed to connect, leaving entitlement unknown. | Do not extrapolate a venue's status coverage to another listing. A catalog entry or connection failure cannot establish entitlement or the contents of actual messages. |
| EQUS.MINI / EQUS.SUMMARY | Both lacked a status schema in the recorded catalog. Mini quotes can show a bid or ask while a name is halted. | Retain quote research and measure its limits independently. |
| Public Nasdaq halt list / dated Rule 201 list | A valid fresh listing can establish a restriction. The dated restriction list does not publish a current per-symbol all-clear. The existing producer requires explicit source approval for any permitted halt clearance. | Keep as reference and corroboration. Source outage or an absent SSR entry leaves clearance unresolved. |
| Broker, borrow file and statements | Broker quotes and shortability indications, exact margin previews, and statement charges answer different questions. Public inventory and a successful preview cannot establish trading status or allocated borrow. | Use each source for its existing purpose. Do not add broker calls to investigate a historical missing clearance. |

The corrected entitlement receipt began at 10:52:13 a.m. Eastern on December 2. Its catalog included two datasets without status plus 17 recorded status attempts. Nine attempts produced explicit denials, seven could not establish access, and one was unavailable on that gateway. An earlier probe with invalid heartbeat parameters does not establish license coverage. There is no accepted vendor sample, quoted all-in cost, or proven live entitlement in these receipts.

Two NYSE sample packet captures are saved locally. Reading the capture headers offline found 42,854 frames dated August 16, 2018 in BBO_American.pcap (SHA-256 prefix b94dabe40e79) and 59,144 frames dated February 23, 2022 in Pillar-March-2022-sampledata.pcap (ff0a5b35ec8c). These extracts may help develop a decoder. The dates and frame counts do not identify authoritative per-symbol halt and SSR transitions, demonstrate present-day Texas or American listing coverage, or establish a live license. The normalized example below exercises the evaluator independently of those captures.

## How to judge a quote

Compare the all-in price with the number of additional completed round trips on the covered venues over the same dates. Count an event once even when several publishers report it. Record the number that cleared every other check, the number that actually sold shares, and the number that bought those shares back. Divide the price by that last count. With zero completed round trips the feed expense has no demonstrated trading payback in the sample.

The five unresolved cases all have unverified venues. Assigning all five to either Nasdaq or NYSE American would overstate what that single subscription could deliver. A venue-specific trial should first identify those listings and observe the remaining checks, then compare the cost per additional completed trade with its net return after trading and borrow fees.

## Reproduce the offline result

Run from the SSI checkout. All paths below refer to saved files. Both commands print JSON. They do not contact a provider, connect to a broker, modify a journal or write eligibility.

~~~powershell
$private = Join-Path $env:USERPROFILE '.codex/private'
$review = Join-Path $env:USERPROFILE 'Projects/dashboards/single-stock-investments/output/rs-acceptance-review-2026-11-22'
$packets = Join-Path $private 'rs-security-packets-20261202'
python -m _system.trading.rs_evidence.status_evaluation evaluate --operations "$review/box-r-current.json" --entitlements "$private/rs-databento-ssr-20261202/box-r-live-ssr.log" --security-packet "$packets/DDC-owner-approved.json" --security-packet "$packets/MTEN-owner-approved.json" --security-packet "$packets/TOVX-owner-approved.json" --pilot-status "$private/rs-ny4-pilot-prep-20261202/ny4-pilot-status.json"
python -m _system.trading.rs_evidence.status_evaluation sample _system/trading/rs_evidence/status_trial.example.json
~~~

The reader also accepts the direct detailed operations document. Supply an optional consistent offline backup using the shadow-journal argument to count a broker-observed conditional opportunity. It requires a dedicated live-account shadow journal with no orders or positions. An observed conditional decision must match the original candidate, issuer/action, ticker and clocks within its live entry window. It proves the recorded shadow policy passed the later checks, while explicitly identifying unknown status. It establishes neither a live fill nor future acceptance under a different policy. A genuine fully gated event is reported separately.

The evaluator labels an original timing blocker only from deterministic policy rules and original timestamps. The first scoreable research-decision timestamp also requires the collector's metadata check. It is retained as context. A later repeat or score verdict never becomes an original broker refusal. The application emits every classified action, excluded-record counts and SHA-256 fingerprints of the input files so the result can be reproduced without distributing the private receipts.

## How to qualify a trial sample

Request a dated source specification, covered listing venues, non-display and storage rights, a price including connectivity, and sample data that contains startup, halt, trading resumption, Rule 201 on/off/continuing, a missing sequence, and a fresh recovery snapshot. An uninterrupted stream of quotes cannot demonstrate the status fields. Independently bind the security to its primary venue and contract as of the sample time. A vendor sample identifier must be translated by the adapter using the dated security map; the vendor need not emit an IBKR contract ID.

The example is synthetic. It produces **clear → unknown → restricted**. The trial envelope identifies the reviewer-expected source, ticker, venue and contract. Each observation contains the checked time, source generation, sequence and one of baseline, update or gap. For baseline and update observations the packet uses the existing status-input schema, plus a dated contract and venue binding per ticker. The generation and sequence describe the ordered normalized input, including events that leave this stock's status unchanged. Record explicit gaps from the native feed. Ordinary heartbeat receipt without a recovered starting state cannot restore clearance.

The offline evaluator uses the executor's status parser, 30-second limit and restriction logic. It adds contract binding, listing coverage, baseline, sequence and recovery checks for the trial. A clear result establishes what the saved normalized message says for that observation. Vendor-to-normalized mapping, native sequence continuity, primary-venue semantics, independent clock quality and actual entitlement require separate source evidence. No output grants permission to trade.
