# Fund Letters

The shared reader lives at `/fund-letters/` and in the dashboard’s Fund Letters tab. It reads published revisions through `/api/fund-letters`. It never reads the legacy extract-based dashboard shards.

## Access boundary

The verified owner identities are `drew@magiscapitalpartners.com` and `mike@magiscapitalpartners.com`. A login is also an owner when its address is listed in `PORTFOLIO_DREW_ACCESS_EMAILS` or `PORTFOLIO_MICHAEL_ACCESS_EMAILS`. An address listed for both is not an owner. Those two people, and no others, can load the main dashboard. Every other admitted human identity is a reader. Service tokens cannot become human readers or owners. A human Access token may include the person's name beside the email; that name does not remove ownership. An owner who opens `/fund-letters/` is sent back to the portfolio dashboard at `/`.

Root Pages middleware runs on **every path**, including static assets, guessed filenames, manifests, preview hosts and APIs. `_routes.json` has no exclusions. Only the Fund Letters reader shell, its two assets and its API are reader-accessible. A reader opening `/` or `/index.html` is redirected to `/fund-letters/`, the Fund Letters tab, and every other dashboard path is denied before the asset or API is read. Owner APIs also check ownership themselves. Exact POST ingestion routes retain their existing cryptographic machine authentication; there is no ingestion-prefix exemption.

Configure `CF_ACCESS_TEAM_DOMAIN` and `CF_ACCESS_AUD` in both production and preview environments. Missing identity configuration denies access. Use a Cloudflare Access application covering the entire hostname, with the intended approved-user policy. Application authorization restricts those admitted users further. If more-specific Access applications exist, reconcile their audiences/policies before release. An ordinary Cloudflare account is not admission to the application. Keep R2 public access disabled.

`CF_ACCESS_REVOKED_EMAILS` supports immediate application-level denial of an email. Revoke the user’s Access sessions as well when removing admission. No-store responses prevent shared/browser cache reuse by role. Previously cached or publicly distributed copies require separate cleanup.

Local development bypass requires `PORTFOLIO_AUTH_MODE=development` **and** a localhost request. It cannot enable access on a deployed hostname.

## Reader workspace

The reader is one workspace with three views, **By fund**, **Ideas** and **By ticker**, under one header: a quarter selector (the latest reporting quarter by default, or all quarters), one search box (fund, company, ticker or argument text, plus the `fund:`, `ticker:`, `type:`, `action:` and `focus:` tokens), and the view toggle. Switching views keeps every filter. Companies are the securities each idea resolves to (see **Company identity** below), never the raw ticker text.

Every choice lives in one state object written to the address: `view`, `period`, `q`, `f` (filter chips), `fund`, `letter`, `ticker`, `type` and `focus`. Defaults are left out, so a link to the latest quarter stays current. Back and forward restore the view, filters and list position. Inside the dashboard tab the same state is kept for the browser session instead of the page address. Older links using `activity=`, `scope=book` or `tickers=` still open the same filters.

**By fund** keeps the fund list on the left (name, discussions in the quarter, letter date or quarter) beside the reading pane. Choosing a fund replaces only the pane; the filters, search and list scroll stay put. Under 900 pixels wide the list becomes a drawer. When filters are on, a letter shows the discussions that match first and folds the rest under one line.

The reporting quarter and the letter date are always shown separately. A letter with no verified printed date says **Letter date unavailable**; the reader never derives one from the quarter.

Filter chips (`f=`) combine with the search and with each other (AND); chips within one group are alternatives (OR):

- **Position activity:** New position, Added, Reduced, Exited (includes covered shorts), Short.
- **First mentioned this quarter:** the fund has a published letter from an earlier quarter, and the idea names a resolved security the fund never named in an earlier quarter, holdings tables included. It is independent of activity: a new position can be a company the fund wrote about before, and a first mention can be a position the fund already held. A fund's first letter has nothing to compare against, so nothing in it counts as a first mention.
- **Theme:** Quality compounders and M&A compounders. An idea carries a theme when it resolves to a company on our lists (`core_compounders.json` or a registry archetype of `compounder`; the `acquirers` watchlist group or a `serial_acquirer` archetype), or when a long, short, special-situation or private idea describes its own company that way ("a compounder", "a high-quality business"; "serial acquirer", "roll-up", "bolt-on acquisitions"). A fund saying it buys "high-quality companies" in general does not count.
- **Our book** (owners only): companies in the current Magis holdings. Only names are used, never position sizes; the owner's dashboard sends the list to narrow the query and nothing about it is returned.

When filters leave nothing, the reader names the filter that emptied the list and how many discussions were left before it, with a button to remove it (`emptied_by` in the API).

An idea card shows each resolved ticker, the company, direction and activity, **First mention**, theme and **Our book** badges, and any ticker text that resolved to nothing in muted type (not a link, not counted), the headline with the next two or three statements, **Read full argument**, and **What changed**. What changed compares the card with the same fund's most recent discussion of any of its securities in an earlier quarter and is hidden when there is none. The footer gives the fund, reporting quarter, letter date and source type.

**Independent managers** is the one count used wherever companies are ranked. A fund counts once however many letters or ideas it has. Two funds count as one manager when their arguments are near-identical: the ideas quote the same passages of a letter (two shared quotes of eight words or more, or the only one either has), or their summaries share half their three-word phrases. In practice that is one manager writing the same argument word for word in the letters of several sleeves, or a feeder fund republishing its master. The earlier letter stands for the pair. Quotes are compared on the server and never sent to readers.

The overlap strip lists the tickers discussed by two or more independent managers in the quarter under the current filters, top eight first ("FICO 3 · ROL 2"), with **Show all**; the tooltip gives how many funds are long and how many short or selling. Selecting a ticker opens it in **By ticker**. Mentions that resolved to no security are counted apart ("44 unmatched mentions not counted") and never join a fund to a company.

**Ideas** lists discussions across funds. Companies that more independent managers discussed under the current filters come first, the most recently discussed first among equals, with each company's ideas together; ideas on no shared company follow, newest first. Cards for shared companies say how many independent managers discussed them.

**By ticker** without a company lists every company in the view, ranked by independent managers, with how many funds are long and how many short or selling. With a company it shows every manager's argument in the chosen quarter under the current filters: the headline count of independent managers, then **Long** beside **Short or selling** (shorts, trims and exits), then **Other discussions**. Each manager appears once: a fund's other ideas on the company that quarter fold under its card, and a near-identical argument from another fund is named beneath it ("Same argument also published by …"). Earlier quarters of the company follow, unfiltered, one line per manager linking to the letter. Choosing a fund from this view opens it in **By fund** with the company filter kept.

API actions: `workspace` returns the quarters, the fund list with counts, totals (with `unresolved`), the overlap strip (`managers`, `funds`, `letters`, `long`, `short`) and `emptied_by`; `ideas` returns the cross-fund feed with `first_mentioned`, `managers` and `prior` on each idea; `letters` adds `matches`, `first_mentioned` and `prior` to each idea; `ticker` without `ticker=` returns `companies` (same fields as the strip), and with it returns `managers`, `current` (the quarter shown in full, or null when the filters leave nothing) and up to twelve `quarters`, each with `managers` and `long`, `opposing` and `other` entries (`stance`, `idea`, `more`, `also`). Every idea carries `tickers` (resolved, in the letter's order), `unresolved` (mention text) and `themes`; `ticker` is the resolved list joined for display. Ticker lists travel as one JSON parameter because D1 limits a statement to 100 bound parameters.

## Company identity

`_system/scripts/fund_letter_entities.py` resolves each idea's ticker text to securities (ticker plus exchange) and tags themes. It runs inside `fund_letters.export_release`, so every release the lane exports carries the rows; it only reads the security master, `core_compounders.json` and the company registry, and changes none of them.

Each mention ends in one of three states:

- **resolved**: the security master's company for the symbol is the one the idea discusses, or the letter prints the symbol as a ticker (`NYSE: X`, `$X`, `X US`, `(X, $10.78`) and the master has no conflicting company. Bloomberg forms become exchange tickers (`5019 JP` is `5019.T`, `TW LN` is `TW.L`, `14 HK` is `0014.HK`, `VIE.FP` is `VIE.PA`).
- **unresolved**: kept for display and for `unresolved` counts, never matched. Ticker reuse is the usual reason: El Paso's EP is Empire Petroleum's today, Weight Watchers' WTW is Willis Towers Watson's, and SJM Holdings is not Smucker.
- **dropped**: finance and macro acronyms (FCF, ROIC, EBITDA, NAV, AUM, CEO, RMBS meaning mortgage securities) unless the company the master gives the letters is the subject, as with Cheniere (LNG), Philip Morris (PM) or Rambus (RMBS). Dropped rows never leave the private archive. The summarizer applies the same test when it keeps a ticker.

The display name is the master's, or, for a security the master lacks, the capitalized phrase the letter prints before the ticker. Extracted PDF text often breaks that phrase ("Gr een Mountain", "Level 3"), so when the idea's title opens with capitalized words ending in the phrase, the title's words are used ("Communications" becomes "Level 3 Communications").

Schema: `dashboard/cloudflare/migrations/0026_fund_letter_entities.sql`. Rows are keyed by the rule version that produced them (`entities-N:<master digest>`), so a release never rewrites an accepted row and the release ledger can skip rows already sent. `fl_settings` names the current resolver and theme set; the two views `fl_idea_tickers` and `fl_themed_ideas` show only those rows, and `archive.sql` moves the pointers last. A new security master or rule version therefore adds a fresh set of rows and switches to it in one statement. The local archive also records which revisions each version has processed (`fl_entity_runs`), so a cycle resolves only new publications.

```powershell
python _system/scripts/fund_letter_entities.py --db _private/fund_letters/archive.sqlite --report
```

## Canonical archive and editorial processing

Schema: `dashboard/cloudflare/migrations/0023_fund_letters.sql`. Funds, canonical letters, source sections, idea discussions, evidence, immutable revisions, review issues, processing checkpoints and releases are separate records. Published pointers identify the reader-visible revision; a failed later attempt does not remove an existing publication.

All local generated data goes under ignored `_private/fund_letters/`. The inventory starts from the complete private vault, reuses established fund normalization, and hashes full normalized text. It collapses exact copies within a fund, preserves distinct same-quarter letters, and recovers nonidentical editions from prior duplicate-source lists. The automated lane resolves an identity, extraction or duplicate-source question only on deterministic evidence: the canonical fund record exists, the full text reconciles exactly to its sections, or the content hash is unique within the fund. Anything else stays unpublished with the reason recorded. It does not auto-merge distinct strategies.

Dates are separate: reporting period, verified printed date, independently supplied publication date, first ingestion, revision creation and summary publication. Quarter/month endpoints, filename dates and file modification dates are not promoted to verified printed dates. Unknown exact dates remain visibly unknown. Owners can correct dates with a recorded evidence note.

Synthesis maps **every** source passage, including tables and footnotes, independent of the ticker universe. It covers public and private companies, credit, shorts, special situations, unnamed investments, sector/macro arguments and portfolio reasoning. Table-only references stay factual notes. Passage inventories are cached by canonical content and pipeline version; repeated ideas are consolidated for the letter. `--retry-failed` retries failed work. The summarizer itself never publishes; the automated lane below publishes only after the deterministic verifier passes.

Validation checks full passage reconciliation, unique idea IDs, exact private evidence quotes, numerical support, dated comparisons, source-link leakage and copied twelve-word sequences. Publication records all six checks as machine-verified on the exact revision: complete document, idea coverage, claim accuracy, numerical accuracy, original writing and historical dates. The verifier repairs before it rejects: a figure backed elsewhere in the letter gains that exact source sentence as evidence, a figure found nowhere in the letter loses its sentence, a dropped passage note becomes its own idea, and a copied sentence is removed. Letters that still fail are quarantined with the reason and retried by the summarizer; no human review is required. Unresolved identity, extraction or alternate-source issues block publication. Unknown printed dates can remain unknown.

Owner review controls still expose the in-page original reader, original-letter links, private references/evidence, draft editing, revision selection, explicit editorial checks and issue resolution for the two owners. Saving creates a new revision. Publishing an older revision restores it while retaining the later revisions. Optimistic concurrency rejects publication against a stale published pointer.

## Fund Letters task: before the next batch

Keep the existing permissions, publication schedule and any pause in effect. These are operator checks for the **one** `_system/scripts/auto_fund_letters.py` publisher, not instructions to launch another copy.

1. **Locate the publisher.** Match the service definition to the live process, its working directory, script path and `RESEARCH_VAULT_ROOT`. On the Mac check `com.magis.fund-letters`. If stopped, distinguish the configured checkout from running code. Record both repositories' paths, branches (or detached state), upstreams and HEADs privately. Check for concurrent jobs, local changes, unsent commits and unfinished releases before proceeding. The GitHub Letter Backfill job can write to the vault; it is not the reader publisher.
2. **Verify SSI.** Confirm `origin` is `magis-capital-partners/single-stock-investments`, run `git fetch origin main`, and read `dashboard/FUND_LETTERS.md` and [DOCS/D1_READ_BUDGET.md](../DOCS/D1_READ_BUDGET.md) at that fetched `origin/main`. Only in your own clean, idle `main` tracking `origin/main`, with no local-only commits, run `git merge --ff-only origin/main`. Preserve detached, off-branch, dirty, diverged, busy or other people's checkouts. Review in a clean isolated checkout and report the live cutover still needed. Never reset, force-push or switch someone else's checkout.
3. **Check the private push separately.** Verify the vault fetch and push destinations are the private `magis-capital-partners/research-vault`, confirm the intended branch and upstream, and refresh that remote ref. Inspect the index, working tree, untracked files and outgoing history. The workflow commits only `superinvestor-letters/_reader_summaries`, but its push sends branch history. Stop if unrelated work would ride along or the branch has diverged. Preserve a failed push's commit and reconcile upstream separately. Never republish to fix Git.
4. **Verify the loaded version.** Check for the budgeted sync from [PR #1943](https://github.com/magis-capital-partners/single-stock-investments/pull/1943) or its current replacement: unavailable analytics must defer imports and the next batch must fit the remaining budget. Check the actual sync script and `.github/actions/deploy-cloudflare-dashboard/d1_budget.py`, not just merge ancestry. A changed checkout does not update a running interpreter. If code changed, reload the existing worker only at an authorized idle checkpoint after the vault and release checks pass. Confirm one process on the intended SHA. If that cannot be verified, report it and defer.

Never stage letters, extracts, private summaries, local databases, credentials or release SQL in SSI. Put code changes on a scoped SSI branch and submit a PR.

### Release and verification

- Use only `_system/scripts/sync_fund_letters_release.py` for remote publication. Match the explicit `--remote --target-database-id EXACT_UUID` to both the dedicated production `FUND_LETTERS_DB` and the private config. Never fall back to `DB`. Confirm `PRIVATE_ARTIFACTS` is the intended private R2 bucket. Require the current account budget check before importing and throughout the release.
- **Resume before exporting.** Compare the immutable manifest ID, target database, `remote-progress.json`, applied-statement and source ledgers, and last verification receipt. A later export can prune older release directories. On a hold, record the release ID and directory privately, preserve all progress and prevent another export. Resume **that same release** through the sync tool only when allowed. No quota retries, full-history replay (`--full`), manual SQL or manual cache changes.
- Preserve immutable revisions, publication checks, guarded activation and automatic cache invalidation. A zero exit status, `synced` flag or activation attempt is not proof. Check import completion, then use an authorized, budgeted read limited to the changed letter IDs. Compare their published revision pointers (including withdrawals) to the expected changes. Report conflicting online edits separately; if readback is unavailable, report activation as unverified.
- Report the running SSI SHA (or stopped state), private vault commit and remote push confirmation, D1 release ID and activation or deferral, and any conflicts or pending cutover separately. Confirm the commit on the intended remote branch. Do not print credentials, private content or raw logs.

## Commands

Run from the repository root. The examples below are for isolated local work, not additional scheduled tasks. No command uses ThetaData or IB Gateway.

```powershell
python _system/scripts/fund_letters.py inventory
python _system/scripts/fund_letters.py status
python _system/scripts/fund_letters.py synthesize --fund FUND_ID --limit 10
python _system/scripts/fund_letters.py synthesize --letter LETTER_ID --retry-failed
python _system/scripts/fund_letters.py import-draft LETTER_ID PRIVATE_DRAFT.json --author EDITOR
```

Synthesis defaults to LM Studio’s native `/api/v1/chat` endpoint through the existing local transport, with reasoning disabled, no stored chats and no integrations. Start/load a suitable local model before running it. `--transport compatible` supports a compatible chat endpoint. Hidden reasoning and output exhausted at the token budget are rejected. The endpoint must be loopback. Large or scanned documents that cannot be processed must remain unresolved; do not sample away text, invent a thesis, or substitute the old extracts.

A local reader-summary stage also runs over the private vault extracts. It reads every passage, asks the local model for detailed company-level notes (business, thesis, activity, size, valuation, catalyst, named risk) and, for macro or mixed letters, the fund's main stances with what it is leaning into or out of. Every figure must appear in a verbatim quote checked in code; calendar years and labels such as QE2 are not numerical claims. It writes private summaries plus dashboard-shaped draft files (overview, ideas, private evidence, completeness checklist, and a stance block the reader renders as “Leaning in / Leaning out”) under `superinvestor-letters/_reader_summaries/` in the private vault.

Prompt `letter_detail_v5` (from 2026-10-28) asks for more detail than v4: a 350-500 word overview that opens with the fund's stated results and closes with risks and what the manager says to watch, and 110-180 word idea summaries that include what would change the manager's mind when the letter says so. Thin ideas and thin overviews get one expansion pass from their own verified notes, and the deterministic verifier re-checks everything afterwards. The overview comes back as separate paragraphs. The verifier also removes any sentence about what the letter does not say ("the letter does not specify…", "…in the provided text"), because that is filler, not detail. Finished v4 summaries stay valid and publishable. Only new letters, and v4 letters that failed or were quarantined, are summarized with v5. A letter that fails or quarantines three times under the current prompt is parked (`attempts` in its summary file), so the lane keeps moving. Delete its summary file to retry it.

Prompt `letter_detail_v6` (from 2026-11-10) changes how a summary is built, so that reading it is close to having read the letter, and so that every statement can be traced:

- **Statements, not paragraphs.** The letter is cut into numbered sentences. For each passage the model writes notes of up to twelve statements per company or topic and names the sentences each statement comes from. An idea is all the statements about one subject, in the letter's order; nothing is condensed away afterwards.
- **Every statement cites its sentences.** A figure must be printed in a cited sentence of prose, with the same sign: a minus the letter prints is carried into the statement, and a minus the letter does not print removes it. When the model names the wrong sentence, the nearest one that prints the figure is cited as well; a figure no sentence prints removes the statement.
- **A second reading.** Each statement is shown to the model again beside only the sentences it cites, ten at a time, and asked whether they support it: who did what, to which company, in which direction. A rejected statement is replaced by its correction when that passes the same rules, and removed otherwise.
- **One letter, one record.** A revision is stored as one D1 statement, and D1 refuses a statement over 100,000 bytes. The size checked is that of the stored record (the draft, its overview a second time, and about a kilobyte of ids and check records) against 98,000 bytes. When a long letter's summary is over, its private quotes are narrowed in stages (200, 140, 90, 60, then 40 characters around each figure, one quote per statement) and its later tables go last; statements are never cut. A long summary takes about seven bytes per word of its letter, so a record holds a letter of roughly 14,000 to 15,000 words. A summary that is still too large is quarantined and not attempted again. A letter over 18,000 words (about 2% of the archive) is recorded as `blocked_length` with no model call, and is taken up again when `MAX_SOURCE_WORDS` is raised.
- **The extract must be readable.** Some PDFs embed a font whose characters do not map back to letters, and their extract is glyph numbers or a substitution cipher; others lose their spaces. `readable_share` is the share of an extract's characters that sit in ordinary words and numbers (addresses and links are left out). Below 0.6 a letter is not summarized: it is recorded as `blocked_extraction` with no model call and waits for its original to be extracted again (about 280 of the 18,250 letters). Below 0.3 nothing published from the extract can be trusted: automated publication refuses it, the extraction review stays open, and a letter already published is withdrawn here and online (`withdraw_unreadable`; the release clears the online pointer only when it still points at the revision this archive published).
- **Statements without a figure must echo their source.** A figure is checked exactly; a statement without one could cite any sentence at all. So at least a quarter of its words (two or more) must occur in the sentences it cites. When the model named the wrong sentence, the sentence of the passage that does say it is cited instead; when none does, the statement is removed. Remarks about the source material itself ("the source text contains no information on...") are removed, and so is a statement that repeats an earlier one in the same topic with only the attribution changed.
- **Trades need trade words.** A topic is filed as bought or added to, or as reduced, only when a sentence it cites reports that as the fund's own action; otherwise it is recorded as held.
- **Sales need sale words.** A statement that a position was sold or closed must cite a sentence that speaks of a completed sale. "Entering and exiting the quarter" is not a sale, and "all but exited" or "closed the majority" is a reduction. An idea is marked `exit` only when such a statement stands.
- **Tables are transcribed, not summarized.** A table is copied by code, under the letter's own column headings, only when its text keeps one row per printed line with exactly one value under each heading; the model never reads those figures. Tables that do not meet that test (and charts) are left out and counted, and the reader says so.
- **The overview is chosen, not written.** It is made of statements from the ideas, picked and ordered by the model, so it can say nothing the checked statements do not. Only the headline is free text, and it is checked against the letter's opening table and nearest sentences. A headline that reports a trade other than the one recorded for a topic it names is replaced by the statement the overview opens with.
- **What readers see.** A small number after each statement gives the passage of the original it comes from (`cites` on each idea; `tables` and `coverage` on the letter). The quoted source words stay in owner-only evidence: an owner can select a marker to open the original at that passage with the cited sentences highlighted.

Contact details, links and remarks about what a letter leaves out are dropped. The publication gate checks tables too: each value must be printed in the table's quoted source, and one shown as negative must be printed with a minus. Summaries written by v4 and v5 stay published as they are; `--refresh-older N` redoes N of them per run and keeps the old one unless the new one passes.

The lane waits instead of summarizing while the machine is short of memory: critical memory pressure, more than `FUND_LETTERS_MAX_SWAP_GB` (12) of swap in use, or less than `FUND_LETTERS_MIN_FREE_DISK_GB` (8) of free disk. This is checked before every letter. A letter already in progress is put down, to be read again later, when swap passes `FUND_LETTERS_ABORT_SWAP_GB` (18) or the disk floor is reached. While it waits it unloads the model when no other lane is mid-reply (a loaded model holds about 10 GB), and loads it again once there is room. Publishing still runs in that cycle.

On this Mac, `com.magis.fund-letters` is a KeepAlive launchd agent configured for the `ssi-fund-letters` worktree. Manage it through launchd, not by killing the process. Each cycle repairs saved drafts, summarizes the next batch with the local model, imports verified drafts, publishes on machine-verified checks and exports changes. With `--sync-remote` it requests sync and activation before the separate private vault commit and push. `publish_state.json` records local outcomes, not remote activation or push success. Quarantined letters are retried with `--retry-failed` up to the attempt cap. They are never silently published.

At startup the lane links every letter to its original PDF in Google Drive, using `superinvestor-letters/drive_import_manifest.json` in the private vault. Releases carry that link to D1 for every letter with a revision. Owners get **Original** on each letter card and **Read original** on the letter page. Both open an in-page reader with the full extracted text, a **PDF** tab that embeds Google Drive's preview (it renders only for a Google account with access to the file), and an **Open in Google Drive** link. The owner-only `action=original` API serves this. Readers get 403, and reader responses never include the link.

```powershell
$env:RESEARCH_VAULT_ROOT = "PATH_TO_PRIVATE_RESEARCH_VAULT"
python _system/scripts/summarize_fund_letter_reader.py --fund FUND_ID --period 2011Q1 --limit 1
python _system/scripts/summarize_fund_letter_reader.py --repair-existing
```

Publication through the local pipeline can also be run one revision at a time, with no human attestation:

```powershell
python _system/scripts/fund_letters.py publish REVISION_ID --automated
python _system/scripts/fund_letters.py export --output _private/fund_letters/releases/RELEASE_NAME
```

The owner interface keeps its six explicit editorial checkboxes for manual publishing; the automated lane does not use them and cannot fabricate them. Its `checks_json` records `mode: machine`, the verifier version, section/idea/evidence counts, and the per-check results for the exact revision.

Export refuses an existing release directory. It creates an immutable content-hashed manifest, append-only `archive.sql`, private source text objects, guarded `activate.sql`, and guarded `rollback.sql`. Full text is stored locally and in private R2, rather than duplicated in the remote D1 database. Sources are required for server-side editing/publication checks. Reader responses use explicit field allowlists and omit URLs, file paths, Drive IDs, raw extracts and evidence.

The existing deployment's migration step manages the archive (0023), entity resolution (0026) and reader invalidation (0029). Local import is the release tool's default:

```powershell
python _system/scripts/sync_fund_letters_release.py _private/fund_letters/releases/RELEASE_NAME --config _cf_project/wrangler.jsonc --max-batches 5
```

For remote imports follow [Release and verification](#release-and-verification). The tool uploads the required sources, imports bounded batches and records durable progress. `--activate` requests compare-and-set activation only after all import batches finish. Existing online edits are preserved. A code rollback alone does not roll back data.

For interface testing:

```powershell
node dashboard/cloudflare/preview-fund-letters.mjs --fixture --reader
node dashboard/cloudflare/preview-fund-letters.mjs --db _private/fund_letters/archive.sqlite --port 8875
```

The preview binds only to loopback and rejects other Host headers. The fixture is synthetic; it is never written into the research archive or deployed.

## Public repository and private source preservation

The repository stays public. `migrate_dashboard_sources.py` preserves each full affected dashboard/catalog/research asset as a content-addressed object in the **private** `research-vault/dashboard-private/objects/` directory, verifies its exact bytes, then replaces its public counterpart with structural metadata only. Unknown field names and nested source prose cannot survive this explicit publication boundary. Original PDFs are copied and verified in that private directory before removal from the public tree. Public JSON, JSONL and CSV counterparts contain only placeholder flags and structural counts. The public `dashboard/private-assets.json` contains only paths of managed public assets and checksums; it contains no source URLs, Drive IDs, evidence, or original-letter paths.

The review branch migration preserved 1,022 dashboard files, 12 shared research files and one original PDF. An append-only private journal recovers interruptions. Old private versions remain available for previous public releases. Git attributes preserve checksum-sensitive bytes across Windows and Linux. The private preservation commits are in `magis-capital-partners/research-vault`; public removal takes effect only when the corresponding public change is merged.

The Cloudflare artifact builder restores exact full versions from the private vault for the owner dashboard; middleware protects every resulting resource. It fails before replacing a previous artifact if a private snapshot is absent or mismatched. Vault checkout and rebuilds hydrate their selected inputs first. A local hydration marker proves that a changed payload came from a full private snapshot; exporting consumes that marker. Unchanged rebuilds do not grow the private journal. The shared preservation action pushes private objects before public staging or deployment, and a guard examines actual staged blobs. Unexpected edits to sanitized managed files require hydration rather than silently replacing their full private versions.

```powershell
python _system/scripts/private_dashboard_assets.py
# Run the authorized dashboard/research builders, then preserve private updates:
python _system/scripts/migrate_dashboard_sources.py
python _system/scripts/audit_fund_letter_exposure.py --strict
python _system/scripts/audit_fund_letter_exposure.py --staged --strict
```

Hydrated files contain private material and must be sanitized before public staging. Do not commit private object storage, local releases or `_private/` to this repository. CI requires the configured private-vault clone token to build managed assets. Deployment-only runs also obtain the private vault.

## Release gates and remaining work

**Remote sync is incremental.** The local inventory built by the automated lane contains 19,339 canonical letters across 5,074 fund identities, with 1,050 missing text extracts. Verified batches use the private `_cf_project/wrangler.jsonc` on this Mac. Authentication alone does not authorize an import: unavailable analytics or insufficient budget defers the release. The live Fund Letters tab shows activated published revisions as each release lands. Inventory counts are not a claim that the whole corpus has been summarized.

The refined exposure audit examines actual Drive links, letter references, letter extracts and tracked originals. It covers current tracked dashboard assets and letter-related repository data/research. The detailed report is `_private/fund_letters/exposure.json`. Historical public copies cannot be recalled. The audit does not certify forks, git history, external mirrors, other research collections or alternate hosting.

```powershell
python _system/scripts/audit_fund_letter_exposure.py --strict
```

The automated lane has published its first verified batch into the local archive and checkpoints each batch to the private research vault. Neither an inventory nor a failed model run counts as backfill completion; the corpus backfill is the resumable lane, and letters with no readable extract stay quarantined with the reason recorded. Remote publication follows the sync step above, one release per batch, so the Fund Letters tab fills incrementally rather than in one cutover.

GitHub Pages publication is disabled in the publishing action because it cannot enforce the application middleware. The GitHub Pages API returned 404 during inspection; that is not a certificate about cached copies or alternate hosting. Before declaring the live site verified, check actual owner, reader, removed and unauthenticated logins and direct requests on primary, preview and alternate hosts. Report legacy caches and hosting for separate remediation outside this task. Do not describe a local role simulation as a live Access-policy validation.

Relevant Cloudflare references: [JWT validation](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/authorization-cookie/validating-json/), [application path precedence](https://developers.cloudflare.com/cloudflare-one/access-controls/policies/app-paths/), and [Pages middleware](https://developers.cloudflare.com/pages/functions/middleware/).
