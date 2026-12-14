# Insider Radar — Construction Plan

_Version 8, 2026-12-11 (M5: cluster sell radar, after M3). Version 7, 2026-12-07 (M2 outcome: forward test). Version 6, 2026-12-07 (prices from Alpaca). Version 5, 2026-12-04. Build order: backtest (M2) before automation (M3) and
dashboard (M4). Personal, single-user tool. Not investment advice; it
never trades and never connects to a broker._

## 1. What we are building

A tool that watches every US insider purchase filed with the SEC (Form 4),
detects **cluster buys** (several insiders at the same company buying on the
open market within a short window), sends me a **Telegram alert** and shows
the results on a **dashboard**. It runs automatically in the cloud on GitHub
Actions, so my laptop can be off.

**Scope:** US only (SEC EDGAR). Since 2026-03-18 this includes directors and
officers of foreign private issuers listed in the US.

**Components:**

| Component | How |
|---|---|
| Insider data | SEC EDGAR Form 4 (live feed + daily index) |
| Ticker and company | SEC ticker map + issuer data from filings + XBRL shares outstanding |
| Database | SQLite |
| Scheduler and hosting | GitHub Actions |
| Alerts | Telegram bot |
| Dashboard | Static HTML page with embedded TradingView charts |

**Price data: Alpaca only (changed 2026-12-07).** The tool downloads daily
closes from Alpaca's free market data API (split-adjusted, price-only, 2016 to
yesterday) for follow-up and backtesting; it is the only free source found
that covers 2016–today in bulk. Prices are used only for returns, never in
the score or the market-cap estimate. Manual CSVs (M2 Part B) remain for
what Alpaca lacks (e.g. a stock's OTC years). For charts, the dashboard embeds
one. No other price source is used.

**Design principles:**
- **Simple first:** Python + SQLite + GitHub Actions. No Postgres, no web
  server and no Docker.
- **Point-in-time:** every insider transaction stores `available_at`, the
  moment the filing became public (the SEC acceptance datetime). Anything
  computed later uses only information that was public at that time.
- **Nothing silently dropped:** a filing that fails to parse is stored with
  its error and counted in the run summary.
- **Free data only, with terms respected** (see §3).

## 2. Milestones

Work one milestone at a time. At each **Done when**, stop, report the results
and update `docs/STATUS.md`. Don't start the next milestone until I confirm.

### M0 — Gate 0: verify assumptions against real filings (half a day)

Before writing the main code, check these against live EDGAR data, and record
the answers in `docs/findings.md`:

1. **Full submission file.** Fetch ~20 recent Form 4s as complete submission
   text files (`https://www.sec.gov/Archives/edgar/data/{cik}/{accession_no_dashes}/{accession}.txt`).
   Confirm that:
   - each one contains the `ownershipDocument` XML;
   - the SEC header contains `ACCEPTANCE-DATETIME`.

   If both hold, one request per filing is enough.
2. **XML fields.** Confirm the field names and paths we need: issuer CIK, name
   and trading symbol; for each reporting owner, CIK, name and relationship
   (`isDirector`, `isOfficer`, `officerTitle`, `isTenPercentOwner`, `isOther`);
   for each non-derivative transaction, security title, date, transaction
   code, shares, price, A/D code, shares owned afterwards and direct/indirect
   ownership; footnotes; document type (`4` vs `4/A`).
3. **10b5-1 flag.** Find the element for the Rule 10b5-1 checkbox (expected:
   `aff10b5One`, added in 2023) and its observed values.
4. **Live feed.** Check the "latest filings" Atom feed
   (`https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=4&owner=include&count=100&output=atom`):
   - maximum `count` per page;
   - how paging with `start=` works;
   - how far back the feed reaches;
   - whether `<updated>` equals the acceptance time.
5. **Daily index.** Check the format of
   `https://www.sec.gov/Archives/edgar/daily-index/{YYYY}/QTR{n}/form.{YYYYMMDD}.idx`,
   whether a filing appears once per filer (so it needs deduplication by
   accession number), and when it appears.
6. **Edge cases.** Collect real examples of:
   - a joint filing with several reporting owners;
   - a 4/A amendment;
   - a price given only in a footnote (weighted average);
   - a transaction with code `P`;
   - a filing by a foreign private issuer insider.

   Save them as test fixtures in `tests/fixtures/`. SEC filings are public
   domain.
7. **Shares outstanding.** Check
   `https://data.sec.gov/api/xbrl/companyconcept/CIK##########/dei/EntityCommonStockSharesOutstanding.json`
   for a few issuers (including one foreign private issuer). Record:
   - how often it's missing;
   - whether there are several share classes;
   - which field gives the filing date.

8. **Company record.** Check `https://data.sec.gov/submissions/CIK##########.json`
   for a few issuers, and confirm the fields for:
   - SIC code and description;
   - filer category;
   - exchanges;
   - whether the company is a foreign private issuer, or how to tell.

**Done when:** `docs/findings.md` answers all eight points, with fixtures
saved. If any assumption in this plan turns out wrong, say so and propose the
change before building on it.

### M1 — Local prototype (an afternoon)

- **SEC client:** declares the User-Agent from `SEC_USER_AGENT`, stays at or
  below 5 requests/second, retries with backoff on 429/5xx, and stops after
  repeated 403s.
- **Form 4 parser:** turns a full submission file into filing, owner and
  transaction rows. Unit tests run against the M0 fixtures.
- **SQLite store** with the schema in §4.
- **Ticker and company data:** load the SEC ticker map
  (`https://www.sec.gov/files/company_tickers.json`) into `issuers`, refreshed
  weekly. The ticker in the filing itself is kept as a fallback, because it
  can be stale.
- **Backfill command:** `radar backfill --days 7` reads the daily indexes for
  the last N days and fetches every Form 4 and 4/A it hasn't seen yet. It must
  be resumable, so a rerun skips accession numbers already stored.
- **Company size without price data.** For each cluster, estimate market cap
  as:
  - shares outstanding (latest XBRL value filed before `available_at`)
  - times the insiders' volume-weighted purchase price.

  Label it "estimate (insider price)". If shares outstanding is missing, show
  "unknown"; never guess. Fetch only for issuers with clusters, and cache the
  result.
- **Cluster detection** using the rules in §5, settings read from
  `config/radar.yaml`.
- **Report command:** `radar clusters --days 30` prints a ranked table with
  company, ticker, number of insiders, total $, date range, score and filing
  links.

**Done when:** the backfill finishes with a summary (filings fetched, parsed,
failed, transactions, qualifying buys), and clusters are listed. I spot-check
5 of them against EDGAR or OpenInsider, and there are no obvious misses or
duplicates.

### M2 — Backtest: does it work? (1–2 days)

This comes before any automation. Its purpose is to find out whether the
cluster signal is worth automating at all, using old clusters and price CSVs I
download by hand.

**Part A: 10 years of insider history.**
- `radar history --from 2016` loads the SEC's quarterly **Insider
  Transactions Data Sets**, one zip per quarter, into the same tables, with
  `source = dataset`. Check the readme PDF on the data sets page for tables
  and columns.
- The data sets give a filing date without a time, so set `available_at` to
  that date at 22:00 ET (conservative).
- The 10b5-1 checkbox only exists from 2023. For older filings, search the
  footnotes for "10b5-1" as a weaker flag, and record which method was used.
- Run the same cluster rules over the full history. Historical clusters are
  marked `historical` and never trigger alerts.
- Add the M0 point: confirm the data sets' columns, and that a quarter
  overlapping the daily-index backfill doesn't create duplicates (match on
  accession number).

**Part B: manual price import.** I download one stock's full price history
(MAX) myself, e.g. from nasdaq.com, and drop the CSV into `inbox/prices/`.
- **Import:**
  - auto-detect at least the nasdaq.com format (`Date, Close/Last, Volume,
    Open, High, Low`, with `$` signs and US dates);
  - a file it can't read gets a clear error and no partial import;
  - the file name gives the ticker (e.g. `ACME.csv`), and the ticker maps to
    the issuer CIK via `issuers`;
  - if the ticker is ambiguous or has changed, ask via a clear error message
    with a way to map it (`config/ticker_overrides.yaml`);
  - a newer file for the same ticker replaces the older import (keep the
    import record for each file).
- **Benchmark:** a `SPY.csv` in the same folder is the benchmark. One MAX
  download covers everything.
- **Returns for every cluster of that issuer inside the file's date range:**
  - +5, +20, +60 and +120 trading days;
  - entry is the first close **after** `available_at`, never on or before it;
  - raw returns, and relative to SPY when SPY covers the same dates;
  - returns not yet reached are "pending";
  - clusters before the file's first date are "not covered".
- **Price basis rule:** downloaded prices are usually split-adjusted, while
  Form 4 prices are as-traded. Compute returns **only from CSV closes**. Never
  compare a Form 4 price with a CSV price, and never use CSV prices in the
  cluster score or the market-cap estimate. Returns are price-only (dividends
  are probably not included); say so in every report.

**Part C: backtest tools.**
- `radar prices needed` lists the tickers to download for a chosen sample,
  with each ticker's cluster dates and whether a file already covers them.
  Choose the sample **before** seeing any returns:
  - `--period 2024Q3`: all clusters in a period; or
  - `--random 30 --seed N`: a random sample; or
  - `--all-since 2016`.
- `radar backtest --sample <name>` reports, for the chosen sample:
  - number of clusters and how many are priced, pending or not covered;
  - mean and median return per horizon, raw and vs SPY;
  - hit rate;
  - best and worst 5.
- **Always list unpriced clusters separately** (often delisted companies,
  which tend to be the worst outcomes), with a warning that the average
  excludes them.
- Say plainly when the sample is under 30 priced clusters: "too small to
  conclude anything".
- Save samples and results in the database so I can compare rule variants on
  the **same** sample later.
- **Report files:** every backtest also writes a readable report
  (`reports/backtest_<sample>.md` and a simple `.html`), so results can be
  reviewed before the dashboard exists. Include a per-stock overview, e.g.
  "ACME: 4 clusters since 2016, 3 priced, 1 not covered".

**Part D: breakdowns by category.**
- **Company record:**
  - store industry (SIC code and description), filer category, exchange and
    foreign/US status per issuer, from the SEC company record;
  - fetch it only for issuers with clusters, and refresh it monthly;
  - map SIC codes to about 10 broad sectors (e.g. Healthcare, Technology,
    Financials, Energy, Industrials, Consumer, Real Estate, Utilities,
    Materials, Communication) in `config/sectors.yaml`, so I can adjust the
    mapping;
  - note that the SIC code is today's, not necessarily the one at the time of
    the cluster.
- **Per-cluster categories** (computed and stored when the cluster is
  detected; group boundaries in `config/radar.yaml`):
  - market-cap group from the estimate: micro <$300M, small $300M–2B,
    mid $2–10B, large >$10B, unknown;
  - cluster size: 3 vs 4 vs 5+ insiders;
  - total value: <$500k, $500k–2M, >$2M;
  - CEO or CFO involved: yes or no;
  - buy size as a % of estimated market cap (groups);
  - average holdings increase (groups);
  - US vs foreign private issuer, and exchange;
  - market mood: whether SPY was above or below its 200-day average at the
    entry date (only when `SPY.csv` covers it).
- **Optional themes:** `config/themes.yaml`, where I tag companies myself by
  ticker or CIK (e.g. `renewables: [ENPH, FSLR, ...]`). A company can have
  several themes, and untagged companies are "untagged".
- **Breakdown command:** `radar backtest --sample <name> --by sector` (also
  `market_cap`, `cluster_size`, `total_value`, `ceo_involved`, `buy_pct`,
  `holdings_increase`, `issuer_type`, `exchange`, `market_mood` and `theme`).
  For each group, show:
  - the number of priced clusters;
  - mean and median return vs SPY per horizon;
  - hit rate;
  - an uncertainty range (a bootstrap 90% interval of the mean).
- **Guardrails:**
  - groups with fewer than 20 priced clusters (configurable) show "too few",
    with no averages;
  - when two groups' ranges overlap, say "difference within noise";
  - the report header states how many breakdowns have been run on this sample
    and warns that the more you slice, the more likely a striking group is
    luck;
  - `--holdout` splits the sample by date. A pattern found in the earlier
    part is only reported as "confirmed" if it also holds in the later part.
- Breakdowns go into the same report files, one table per category, with the
  uncertainty ranges and the warnings above.

**Done when:**
- 10 years of clusters are loaded;
- a test sample of at least 10 tickers (my CSVs) plus SPY imports cleanly;
- the backtest report matches a few returns I check by hand on a chart;
- a ticker with a split in the period gives sensible returns;
- every cluster has its categories;
- `--by sector` and `--by market_cap` produce reports with "too few" and
  noise warnings working on a small test sample.

**Decision gate (after M2):** I review the results, ideally on a sample of at
least 50–100 priced clusters, with a hold-out. Then I decide:
- **go:** automate with the current rules;
- **adjust:** change the rules, then confirm on the hold-out;
- **stop.**

Record the decision and the evidence in `docs/STATUS.md`. Don't start M3
without my explicit go.

**Outcome (2026-12-07): adjust.** No cluster rule beat SPY or IWM reliably over
20–120 trading days. The one candidate: insider buys whose public total reaches
$5M, held 5 trading days (backtest +0.9% vs SPY on average, small median). It is
confirmed on new filings by a forward test (`radar forward`, rule frozen
2026-12-07, verdict after 50 priced signals) before any automation. Details in
`docs/STATUS.md`.

### M3 — Automatic: poller, alerts and GitHub Actions (a weekend)

Uses the cluster rules as confirmed at the M2 decision gate.

**Changed 2026-12-08 (your choices):** the goal is a complete tool, not a trading signal.
Alerts carry labels: **Cluster buy** (3+ directors/officers) and **Large buy** ($5M+ of
counted buys); an event can have both. `poll.yml` runs **every 15 minutes** while the repo is
private (`3,18,33,48 10-23 * * 1-5`, `3,18,33,48 0-3 * * 2-6`, about 1,700 of the 2,000 free Actions
minutes a month); **every 10 minutes** once it is public (free minutes). The
`data` branch holds a **slim live database** (about 12 months, no price data, gzipped); full
history, prices and backtests stay local. `nightly.yml` runs at `5 5,6 * * *` and sends the
digest from the run at or after 07:00 Stockholm. Details in STATUS (M3 choices, M3 build).

- **Poller.** `radar poll` reads the Atom feed, paging until it reaches
  accession numbers already stored, then fetches and parses new filings and
  re-runs cluster detection for affected issuers only.
- **Reconciliation.** `radar reconcile` compares stored filings with the daily
  index for every day that is published and not yet reconciled (catch-up,
  oldest first), and fetches anything missed. Each run logs the counts.
- **Alerts** via a Telegram bot:
  - a **new cluster** alert when a cluster first qualifies;
  - a **cluster grew** alert when another insider joins;
  - never the same alert twice (alert state is stored);
  - a **daily digest** at 07:00 Stockholm time: new clusters, the top 10
    active clusters and run health;
  - a **health alert** if no poll has succeeded in 6 hours or a run's parse
    failure rate exceeds 2%.
- **GitHub Actions** (all cron times in UTC):
  - `poll.yml`: every 30 minutes during EDGAR filing hours, `7,37 10-23 * * 1-5`
    and `7,37 0-3 * * 2-6`.
  - `nightly.yml`: `15 6 * * 2-6` runs reconciliation, the weekly ticker-map
    refresh and, from M4, the dashboard build.
  - `ci.yml`: ruff and pytest on push.
  - Workflows must not overlap (use a `concurrency` group).
- **State storage.** The SQLite file lives on an orphan `data` branch, so the
  main history stays small. Each run checks it out, updates it and pushes a
  single amended commit (force-push). Keep a dated copy weekly as a workflow
  artifact for backup. Raw filings are **not** committed; only filings with
  at least one code-`P` transaction keep their raw XML, gzipped, in the
  database.
- **Secrets** live in GitHub Secrets: `SEC_USER_AGENT`, `TELEGRAM_BOT_TOKEN`
  and `TELEGRAM_CHAT_ID`. Never in the repo.

**Done when:** it has run unattended for 7 days, reconciliation shows zero
unrecovered misses, alerts arrived, and (while private) the billed Actions minutes fit in
the free 2,000 a month.

### M4 — Dashboard (a day)

A static `report.html`, rebuilt by the nightly job and after any poll that
changed a cluster. It's one self-contained file with no server, showing:

- **Active clusters:** a sortable table with company, ticker, insiders, total
  $, buy size as a percentage of estimated market cap, date range, score and
  alert time.
- **Cluster detail:**
  - each insider's role, date, shares, price, value, holdings increase and
    10b5-1 flag;
  - links to the EDGAR filings;
  - an **embedded TradingView chart widget** for the ticker. It loads in my
    browser, so the tool downloads no prices.
- **History:** past clusters, searchable by ticker, with a per-stock
  overview (clusters since 2016; priced or not covered).
- **Returns** on each cluster's detail, where I've imported a CSV.
- **Backtest pages:** the latest backtest results and the breakdowns by
  category, with their uncertainty ranges and warnings (same content as the M2
  report files).
- **Health:** last successful poll, reconciliation status and parse failures.

**Hosting:** GitHub Pages needs a public repo on the free plan. Default: keep
the repo private and publish `report.html` as a workflow artifact plus on the
`data` branch, which I open locally. Mention if a better free option fits.
Each Telegram alert links to the cluster's section of the dashboard.

**Done when:** the dashboard shows all clusters from the backfill, the backtest pages
match the M2 reports, the charts load, and it updates automatically.

### M5 — Cluster sell radar (2–3 days)

**Added 2026-12-11 (your choices):** a radar for **cluster sells**, built after M3 is
confirmed done (whether before or after M4 is decided then). It counts **discretionary**
sales only: open-market sales that are not 10b5-1 planned sales and not tax withholding.
Sells are tracked apart from buys (own table, own label, own backtest); they never change
a buy event or its score. Informational, like the buy radar: not a short signal.

**Part A: check the data (half a day, like M0).** On real filings, before any rule is fixed:
- how sales are reported: code `S` / disposed `D`, price ranges with weighted-average
  footnotes, one sale split over many lines and filings;
- **10b5-1 coverage:** the `aff10b5One` checkbox (from 2023-04) is per filing, so a filing
  with mixed plan and non-plan sales marks all of them as plan (conservative: drops some
  discretionary sales). Before 2023 only footnotes flag plans, so older "discretionary"
  sales include unflagged plan sales. Measure both on a sample and report how many sales
  each method flags per year;
- **sell-to-cover** sales reported as `S` (footnotes like "to cover taxes", "satisfy tax
  withholding" on vesting): how common, and whether a footnote rule catches them;
- other non-discretionary sales reported as `S` (e.g. sales required by a merger,
  fund distributions); list what turns up.
Record the decisions in STATUS.md before Part B.

**Part B: history and detection.**
- **History reload of sales.** M2 Part A kept sales only at issuers with buys, and without
  footnotes. `radar history --sales` re-reads the quarterly data sets from 2016 and adds,
  for every issuer, all filings with a code-`S` line by a director or officer, with
  owners and footnotes (so footnote 10b5-1 flags work). Resumable; download each quarter
  once. Report the database size before and after.
- **A qualifying sale is:** non-derivative; code `S`, disposed `D`; price > 0; not 10b5-1
  (checkbox or footnote); not sell-to-cover (Part A rule); common stock or equivalent
  (same title rules as buys); worth at least $10,000. Same insider rules (directors and
  officers; 10% owners and "other" shown, not counted) and the same deduplication as buys.
- **A sell event** uses the buy event's mechanics (window 14 days, active 30 days,
  $100,000 minimum, insider groups, size bands), with its own settings block
  `qualifying_sale` / `sell_event` in `config/radar.yaml`, starting at the buy values.
- **Sell-side measures** (stored, shown, and in the score):
  - **share of holdings sold** (shares sold ÷ shares held before), per insider and averaged;
    selling 80% of a stake says more than selling 2%;
  - total ÷ estimated market cap;
  - CEO, CFO or Chair participation;
  - flags: `late_report`, `price_suspect`, `sub_dollar`, and **`buy_overlap`** when the
    issuer has a buy event within 30 days (mixed signals are shown, not resolved).
- Stored in `sell_events` and `sell_event_members` (same columns as the buy tables, with
  `avg_holdings_sold` instead of `avg_holdings_increase`). Historical events are marked
  `historical` and never alert.
- `radar sells --days 30 [--detail|--summary] [--min-insiders 3]`, like `radar events`.

**Part C: backtest.** Same rules as M2: the sample is chosen and saved before any
returns are shown; the same horizons (5/20/60/120 trading days), entry at the first close
after the event qualifies, returns vs SPY with 90% bootstrap intervals, breakdowns by
category and the earlier/later holdout. For sells the signal **works when returns vs SPY
are negative**; the report says so in its header so the sign is never misread. Breakdowns
add: share of holdings sold, and 10b5-1 method era (before / from 2023-04). Prices from
Alpaca only, as for buys.

**Part D: live.** At the end of Part C you decide (keep / adjust / alerts off):
- the poller and reconciliation already store sale lines; detection also runs sell events
  for affected issuers;
- alert labels (decided 2026-12-12) **🔴 Conviction sell** (3+ directors/officers who sold
  30%+ of their holdings) and **Big sell** ($5M+ by 1–2 insiders), sent by a separate
  Telegram bot, never twice, same 72-hour age limit; a "grew" alert when another insider joins;
- a separate daily sells digest from the sell bot (decided 2026-12-12);
- the slim live DB keeps sell events and their members' lines (no prices); report the
  size change on the `data` branch;
- M4 (whenever it is built) gets a sells tab with the same table and detail as buys.

**Done when:** Part A's findings and decisions are in STATUS.md; the sales history is
loaded and the sell events from 2016 are spot-checked against EDGAR (10 events, including
5 from before 2023); the sell backtest report exists with its holdout; you have decided
the gate; and, if alerts stay on, a live sell alert and digest section have arrived.


## 3. Data sources and rules

| Source | Used for | Rules |
|---|---|---|
| SEC EDGAR (sec.gov, data.sec.gov) | Form 4s, daily indexes, quarterly Insider Transactions Data Sets (history from 2016), ticker map, XBRL shares outstanding, company records (industry, filer category, exchange) | Free, public domain. **Must** send a User-Agent with name and email. At most 10 requests/second in total; we use 5. Download only what's needed. |
| TradingView chart widget | Charts on the dashboard | Embedded in the page only; the tool fetches nothing. |
| Telegram Bot API | Alerts | Free. |
| Alpaca market data API (free plan), plus SPY | Follow-up and backtests (M2 onward) | Personal use. Daily bars, `adjustment=split`, keys in `.env`; at most 150 requests/minute (plan allows 200). Fetched only for issuers in a sample or with events. Prices are used only for returns (see the price basis rule in M2). |
| Price CSVs I download myself (MAX history) | Gaps Alpaca lacks (e.g. OTC years) | One stock at a time, imported only when I supply the file. |

Not used: any other automatic price source (yfinance or Yahoo, Tiingo, Massive,
Stooq and others), and paid scrapers or wrappers.

## 4. Data model (SQLite)

All times are stored in UTC, ISO 8601.

- `filings`: `accession` (PK), `form_type`, `issuer_cik`, `accepted_at`
  (= `available_at`), `filed_date`, `period_of_report`, `source`
  (`feed`/`index`/`dataset`), `parse_status`, `parse_error`, `raw_xml_gz`
  (only if the filing contains code `P`).
- `owners`: `accession`, `owner_cik`, `name`, `is_director`, `is_officer`,
  `officer_title`, `is_ten_pct`, `is_other`.
- `transactions`: `id`, `accession`, `line_no`, `issuer_cik`,
  `ticker_at_filing`, `security_title`, `txn_date`, `code`, `acq_disp`,
  `shares`, `price`, `value_usd`, `shares_after`, `direct_indirect`,
  `is_10b5_1`, `is_10b5_1_method` (`checkbox`/`footnote`),
  `price_in_footnote`, `available_at`.
- `issuers`: `cik`, `ticker`, `name`, `exchange`, `sic`, `sic_description`,
  `sector`, `filer_category`, `is_foreign_private_issuer`,
  `record_fetched_at`, `updated_at`.
- `issuer_themes`: `cik`, `theme` (from `config/themes.yaml`).
- `shares_outstanding`: `cik`, `value`, `as_of`, `filed`, `fetched_at`.
- `clusters`: `id`, `issuer_cik`, `window_start`, `window_end`,
  `n_insiders`, `total_value`, `vwap_price`, `est_market_cap`, `score`,
  `score_breakdown` (JSON), `first_detected_at`, `last_alerted_at`,
  `alert_state`, `historical` (bool), `categories` (JSON: market-cap group,
  cluster size, total value, CEO/CFO involved, buy % group, holdings-increase
  group, issuer type, exchange, sector).
- `cluster_members`: `cluster_id`, `transaction_id`.
- `sell_events`, `sell_event_members` (M5): as the buy tables, for discretionary
  sales; `avg_holdings_sold` replaces `avg_holdings_increase`.
- `runs`: `id`, `job`, `started_at`, `finished_at`, `status`, `counts` (JSON),
  `error`.
- `reconciliation`: `day`, `index_count`, `stored_count`, `missing_fetched`,
  `status`.
- `price_imports` (M2): `id`, `ticker`, `issuer_cik`, `file_name`,
  `sha256`, `first_date`, `last_date`, `rows`, `imported_at`, `replaced_by`.
- `manual_prices` (M2): `import_id`, `ticker`, `date`, `close`.
- `cluster_returns` (M2): `cluster_id`, `horizon_days`, `entry_date`,
  `entry_close`, `exit_date`, `return_raw`, `return_vs_spy`, `status`
  (`ok`/`pending`/`not_covered`).
- `backtest_samples` and `backtest_results` (M2): sample definition (rule,
  period/seed), cluster list, the config hash used and summary results.

## 5. Cluster rules v1 (all values configurable in `config/radar.yaml`)

**A qualifying buy is:**
- a non-derivative transaction;
- with code `P` (open-market purchase) and acquired/disposed code `A`;
- with price > 0 (if the price exists only in a footnote, keep it and set
  `price_in_footnote`);
- not marked 10b5-1 (default: excluded; a setting can include them instead,
  at lower weight);
- in common stock or an equivalent (security title doesn't look like
  preferred stock, notes or warrants);
- worth at least $10,000.

**Who counts as an insider:** directors and officers. Owners who are only 10%
holders or "other" are recorded and shown in alerts, but don't count toward
the insider count by default (setting: `count_ten_pct_owners: false`).

**Deduplication:**
- A transaction line counts once, however many reporting owners a joint filing
  lists.
- A 4/A that repeats an original transaction (same issuer, owner, date, code,
  shares and price) replaces it rather than adding to it.
- The same purchase reported separately by a person and their own entity
  (same date, shares and price) counts once.

**A cluster is:**
- at least 3 distinct insiders at the same issuer;
- with qualifying buys whose transaction dates fall within 14 calendar days;
- totalling at least $100,000.

A cluster stays "active" for 30 days after its last buy. New qualifying buys
in that time extend it and can trigger a "grew" alert.

**Score (explainable; every alert shows the breakdown):**
- number of insiders above the minimum;
- log10 of the total dollar value;
- CEO, CFO or Chair participation;
- average holdings increase (shares bought ÷ shares owned before);
- total buy ÷ estimated market cap (left out of the score when market cap is
  unknown).

Weights live in the config. Keep them simple and explainable. Change them only
deliberately, and judge a change by rerunning `radar backtest` on the **same**
saved sample, not on a new hand-picked one.

**Example alert:**
```
🟢 New cluster: ACME Corp (ACME)
4 insiders bought $1.24M, Nov 12–21 · ≈0.9% of est. market cap
• CEO Jane Doe: $450k @ $12.30 (+18% holdings)
• CFO John Roe: $210k @ $12.10 (+35% holdings)
• Director A. Smith: $380k @ $12.45
• Director B. Lee: $200k @ $12.60
Score 7.4 (insiders +1, size 2.1, CEO/CFO +2, holdings +2.3)
Dashboard: <link> · EDGAR: <filing links>
```

## 6. Repository layout

```
insider-radar/
  CLAUDE.md                 # working rules for Claude Code (see §7)
  pyproject.toml            # uv, Python 3.12
  config/radar.yaml
  src/radar/
    sec_client.py           # User-Agent, rate limit, retries
    feeds.py                # Atom feed + daily index
    form4.py                # parser
    issuers.py              # ticker map, shares outstanding
    store.py                # SQLite schema + queries
    clusters.py             # rules + scoring
    alerts.py               # Telegram, labels, alert state, digest, health
    live.py                 # poller (Atom feed) + reconciliation (M3)
    livedb.py               # slim live database for the data branch (M3)
    dashboard.py            # report.html builder
    history.py              # quarterly data sets (M2)
    manual_prices.py        # CSV import + returns (M2)
    alpaca_prices.py        # daily closes from Alpaca (M2, approved 2026-12-07)
    categories.py           # per-event categories for breakdowns (M2 Part D)
    backtest.py             # samples, reports, breakdowns (M2)
    forward.py              # forward tests: frozen rule, signals on new filings
    cli.py                  # radar backfill|poll|reconcile|clusters|digest|dashboard|
                            #       history|prices needed|backtest
  inbox/prices/             # my manual MAX CSVs + SPY.csv (M2)
  reports/                  # backtest reports, .md + .html (M2)
  config/ticker_overrides.yaml
  config/sectors.yaml       # SIC code → broad sector
  config/themes.yaml        # my own tags, e.g. renewables (optional)
  tests/
    fixtures/               # real Form 4s from M0
  .github/workflows/        # poll.yml, nightly.yml, ci.yml
  scripts/data_branch.sh    # pull/push the slim live database (M3)
  docs/
    PLAN.md                 # this file
    STATUS.md               # progress, decisions, known issues
    findings.md             # M0 results
    sources.md              # terms checked, with date and URL
```

## 7. Working rules for Claude Code

- Use Python 3.12 with uv, httpx, the standard library's XML parser (or lxml
  if needed), SQLite via `sqlite3`, pytest and ruff. Keep dependencies few.
- **Prices come only from Alpaca** (and CSVs I supply). Never add another
  price source; if a feature seems to need prices beyond returns and
  backtests, stop and ask me.
- Tests:
  - parser tests run on the real fixtures;
  - cluster and dedupe tests use small synthetic cases, including joint
    filings, 4/A amendments, 10b5-1 buys and footnote prices;
  - tests never call the network.
- Never commit secrets. Keep `.env` in `.gitignore` and use `.env.example` for
  names only.
- Respect the SEC rules in §3 in every code path, including tests run with a
  live flag.
- Don't add features outside the current milestone. Put ideas in
  `docs/STATUS.md` under "Later".
- When unsure about a data meaning (e.g. how to treat a code or a footnote),
  look at real filings, record the decision in `docs/STATUS.md` and tell me.
  Don't guess silently.
- At the end of each milestone, report what was built, test results, real-data
  numbers, known issues and the steps I need to take.

## 8. Manual steps for me

1. **Now:**
   - choose the User-Agent email, e.g. `InsiderRadar adam@example.com`;
   - create a private GitHub repo `insider-radar`.
2. **Before M3 (only after a "go" at the M2 decision gate):**
   - create a Telegram bot with @BotFather and copy the token;
   - send the bot a message and get my chat ID;
   - add the three secrets to the GitHub repo.
3. **Before M4:** decide between a private repo (open the dashboard locally
   or download it) and a public repo (GitHub Pages link). The data is public
   either way; secrets stay secret in both cases.
4. **At each milestone:** spot-check results against EDGAR or OpenInsider.
5. **For follow-up or backtests:**
   - download `SPY.csv` (MAX) once;
   - after an alert, or for a sample from `radar prices needed`, download each
     stock's MAX price CSV, name it `<TICKER>.csv` and drop it into
     `inbox/prices/`;
   - re-download a stock later to fill in pending returns.
6. **For breakdowns:**
   - optionally tag companies with my own themes in `config/themes.yaml`;
   - write down my hypothesis before running a breakdown (e.g. "micro-caps do
     better");
   - aim for 100–200 priced clusters before trusting differences between
     groups.
