# Status

## Current milestone
**M2 — Backtest: started 2026-12-07.** Part A (history loading) done 2026-12-07. Part B (manual
price import and returns) built 2026-12-07. Part C (backtest tools) built 2026-12-07. Prices from
Alpaca added 2026-12-07. Part D (breakdowns by category) built 2026-12-07. All M2 "Done
when" items met (checked 2026-12-07; returns hand-checked by you). **M2 gate decided 2026-12-07:
adjust. Forward test `big5m_5d` ($5M+ buys, 5-day hold) running since 2026-12-07; verdict after
50 priced signals (about 4–5 months).**

**M3 — Automatic: started 2026-12-08** (your go: complete the tool, not a buy signal). **Built
and tested locally 2026-12-08**; merged to `main` 2026-12-10 (PRs #2 and #3). **Deployed to GitHub
Actions 2026-12-10** (repo private, poll every 15 minutes). GitHub's scheduler is unreliable
here (Known issues 17): the first scheduled poll ran 2026-12-11T10:30Z, but only about 1 in 10
due runs start. The 7 unattended days count once polls run on schedule, from GitHub or from
cron-job.org (`docs/SCHEDULER.md`; jobs set up 2026-12-12, first calls 12-13 and 12-14). Done when = 7 days unattended, zero
unrecovered misses, alerts arrived,
billed minutes within the free 2,000. See Decisions, "M3 choices" and "M3 build", and
"M3 go-live" under Done.

M1 was confirmed done by you on 2026-12-07.

**M5 — Cluster sell radar: started 2026-12-12** (your go, on branch `m5-sell-radar`, no deploy;
M3's unattended run goes on separately on `main`). Parts A–C done 2026-12-12 (see "M5 Part A",
"M5 build", "M5 Part B real-data run", "M5 Part C"). **Gate decided 2026-12-12 (you): keep, with
sell alerts, sent by a separate Telegram bot.** Part D built 2026-12-12 (see "M5 Part D"):
two sell alerts, your choice after the rule backtests. **Not deployed:** `main` is untouched;
deploy steps are listed in that section.

## Done
- 2026-12-06: Repo scaffolded (uv 0.13, Python 3.12, httpx, PyYAML, pytest, ruff; git init,
  no commits). `.env` holds `SEC_USER_AGENT`.
- 2026-12-06: **M0** complete (`docs/findings.md`), 15 fixtures, 9 plan changes approved.
- 2026-12-06: **M1** complete.
  - `radar backfill --days N` reads the daily indexes and fetches new Form 4/4A. It is
    resumable, and the rest of the steps run automatically after it: ticker map refresh,
    then detection, then issuer data for the issuers with buy events.
  - `radar detect [--offline]` re-runs detection on stored data.
  - `radar events --days 30 [--detail] [--summary] [--min-insiders N] [--min-total $]`
    prints the ranked table, or with `--summary` the counts by size band and insider group.
    `--min-insiders 3` shows the PLAN's clusters only.
  - `radar tickers` forces a ticker-map refresh.
  - Modules: `sec_client`, `feeds` (daily index), `form4`, `store`, `issuers`, `events`,
    `cli`, `config`. Settings in `config/radar.yaml`.
  - 89 tests pass, with no network calls. Ruff is clean.
- 2026-12-07: **M1 confirmed done by you** (including the widening to buy events).
- 2026-12-07: **M2 Part A built** (you approved exact acceptance times and accepting the
  data sets' 2-decimal prices).
  - `radar history [--from 2016] [--to 2026q3] [--no-fetch]`: reads the zip links from the
    SEC page, loads missing quarters (in memory, one transaction per quarter, a marker per
    quarter), detects events, fills exact acceptance times for issuers with events, fetches
    their issuer data, and detects again. Resumable at every step.
  - New module `history.py`. `form4.build_transaction` is now shared by the XML parser and the
    data set loader, so both derive 10b5-1 and price flags with the same code.
  - `issuers.refresh_filing_times`: exact times from the company record (submissions JSON),
    reading older pages only when they cover a needed filing date. The record itself is saved
    on the way, so Part D's company data comes at no extra cost.
  - New columns `filings.accepted_at_method` (`acceptance` / `filing_date_2200`) and
    `issuers.filing_times_fetched_at`, added with plain `ALTER TABLE` to existing databases.
  - `radar events --historical` includes historical events (hidden by default).
  - 4/A matching: an original with the same time as its amendment (same-day data set
    filings) counts as earlier when its accession number is lower.
  - 105 tests pass (16 new, on real data set rows), with no network calls. Ruff is clean.
- 2026-12-07: **Two data checks added** (approved by you): buys dated after their filing are
  excluded, and `price_suspect` now also catches impossible market caps and typos at issuers
  that file rarely. 111 tests pass.

- 2026-12-07: **M2 Part B built: manual price import and returns.** No code downloads prices.
  - `radar prices import [--dir]` reads every `*.csv` in `inbox/prices/`. Formats: nasdaq.com
    (`Date, Close/Last, Volume, Open, High, Low`, `$` signs, MM/DD/YYYY, newest first) and a
    generic `Date … Close` file (ISO or US dates; `Adj Close` is ignored to stay price-only).
    Any bad row, duplicate date, non-positive close or decoding error rejects the whole file
    with the line number; nothing from it is stored. Exit code 1 if any file failed.
  - `radar prices list` shows active imports and how many events each prices, is pending or
    not covered. `radar prices returns <TICKER>` shows one ticker's events and returns, for
    checking against a chart (deliberately one ticker at a time, so samples are still chosen
    before seeing returns in Part C).
  - New module `manual_prices.py`; tables `price_imports`, `manual_prices`, `event_returns`
    (the PLAN's `cluster_returns`, keyed by buy event). Settings under `prices:` in
    `config/radar.yaml`; ticker map fixes in `config/ticker_overrides.yaml`.
  - `radar detect` recomputes returns at the end when imports exist, since event dates can
    change. Returns of removed events are deleted.
  - 135 tests pass (24 new, synthetic CSVs), with no network calls. Ruff is clean.

- 2026-12-07: **M2 Part C built: backtest tools.** No code downloads prices.
  - `radar prices needed --period 2024Q3 | --random 30 --seed N [--since 2016] | --all-since 2016`
    with `--min-insiders N`, `--include/--exclude <filter>`, `--name`, `--show-covered`. It saves
    the sample first (`backtest_samples`), then lists the tickers to download with each one's
    event dates and whether an active import covers them. No returns are shown.
  - Tickers come from Part B's resolution run in reverse: an override, else today's ticker, else
    the newest ticker in the issuer's filings (delisted). If importing `<TICKER>.csv` would not map
    back to the issuer, the line says which `ticker_overrides.yaml` entry to add.
  - `radar backtest --sample <name>` reads `event_returns` and prints the report, writes
    `reports/backtest_<name>.md` and `.html`, and stores a row in `backtest_results`. `radar
    backtest` with no sample lists saved samples. `reports/` is git-ignored (generated output).
  - New module `backtest.py`; settings under `backtest:` in `config/radar.yaml`.
  - 147 tests pass (12 new, synthetic), with no network calls. Ruff is clean.
  - Dry run on a copy of the real database (no prices yet): `2024Q3_ins3` = 59 events at 59
    issuers, 0 need an override; `random30_seed1_ins3` = 30 events (1 needs an override);
    `since2016_ins3` = 4,147 events at 2,092 issuers (82 need an override).
  - **First real backtest (2026-12-07), sample `2024Q3_ins3`:** 50 nasdaq.com CSVs (49 stocks +
    SPY, 10-year MAX files) imported cleanly. 49 of 59 events priced; 10 unpriced (no CSV found on
    nasdaq.com: IMMR, TSEOQ, LESLQ, MERCQ, VMEO, PCRX, GTLS, RLMD, ZBIO, CTLP, mostly bankrupt or
    acquired). At +60: mean +9.6% raw / +2.0% vs SPY, median +1.9% / −4.9%, 35% beat SPY. One
    quarter only; not evidence either way. No return in the sample crosses a jump warning; the
    flagged jumps looked like news moves (e.g. AMLX −82% on 2024-03-08), not splits.
  - Sub-$1 filtering uses the Form 4 buy price at the event, never today's price: stocks that
    are cheap today (LESLQ, NXH, OEC…) stay in the sample, since dropping them would remove the
    worst outcomes in hindsight.
  - `radar prices import` now shows jump warnings only for new or replaced files.
- 2026-12-07: **Alpaca probe built** (`radar prices probe [TICKER[@YYYY-MM-DD] …]`, new module
  `alpaca_prices.py`). Default set: SPY, AMLX, VRDN, MTDR, LKQ (compared with their CSVs), NVDA
  (10:1 split 2024-06-10), VMEO, CTLP, ZGNX (acquired), AAN (reused ticker), TSEOQ (bankrupt,
  OTC). Prints bars per ticker, one-day jumps, and agreement with the active CSV import. 161
  tests pass (14 new, synthetic responses; a real response becomes a fixture after the first
  run). Waiting for your Alpaca keys.
- 2026-12-07: **Alpaca probe run** (16 requests, no errors). Bars start 2016-01-04.
  - Agreement with nasdaq.com CSVs: AMLX, VRDN, MTDR, LKQ match on every common day (worst
    +0.47%), with the same trading days. SPY differs by more than 1% on 2 of 2,512 days
    (2020-03-12 +2.9%, 2020-03-18 −1.8%, Covid crash days).
  - Splits: NVDA shows no jump on its 10:1 split (2024-06-10), so `adjustment=split` works.
    The jumps flagged in the CSVs (AMLX, VRDN, MTDR) are in Alpaca too: real moves.
  - **Delisted stocks are covered** when queried by the ticker used in filings with `asof`:
    VMEO (to 2025-11-21), CTLP (to 2026-05-08, cash deal at $11.20), ZGNX (to 2022-03-04),
    TSE (Trinseo, to 2026-02-27), LESL (Leslie's, to 2026-10-05), MERC (to 2026-11-19).
    Bankrupt "Q" tickers from today's SEC map (TSEOQ) return no data (OTC), so the fetcher
    must fall back to the filing ticker.
  - **Reused ticker problem:** AAN with any `asof` returns one series that joins the old
    Aaron's Inc. (2016–2020-11-30, at an odd price level: $90 in 2016) and The Aaron's
    Company (from 2020-12-01), with a −93% step between them. PRG (old Aaron's, renamed)
    starts only 2020-12-01. So a shared ticker can give another company's prices.
  - Two real responses (trimmed) saved as fixtures; 163 tests pass.
- 2026-12-07: **Alpaca fetcher built** (approved by you): `radar prices fetch --sample <name>`
  (or `--period/--random/--all-since` like `prices needed`), `--refresh`, `--limit N`.
  - Per issuer it tries: an override, today's ticker, then each ticker from its filings
    (newest first, `asof` = last filing that used it). First series with bars wins.
  - Stored like a CSV import (`price_imports.file_format = 'alpaca'`, file name
    `alpaca:SYM[@asof]`), so returns and backtests are unchanged. New table `alpaca_fetches`
    logs the last fetch per issuer (resume within `alpaca.refetch_days` = 7; reasons for the
    report). SPY is fetched too.
  - CSV vs Alpaca: Alpaca replaces an active CSV only if it covers the CSV's whole range
    (`kept_csv` otherwise); a CSV replaces an Alpaca series only if it ends later.
  - Reused tickers (`trim_reused`): another issuer wrote the same ticker in filings at a time
    that doesn't overlap this issuer's (overlaps are typos and ignored). Between the two uses,
    exactly one jump → keep this issuer's side; several jumps, or no jump while the series
    reaches into the other issuer's period → skipped.
  - Backtest report: new "Price sources" section (issuers by Alpaca / CSV / none, and every
    trimmed, kept-CSV, skipped or no-data issuer with the reason and what prices it);
    unpriced events say why Alpaca didn't price them.
  - `radar prices import` no longer replaces an Alpaca series with a CSV that ends the same day.
  - 184 tests pass (21 new, synthetic). Database backed up before the first real run:
    `scratch/backup/radar_before_alpaca_2026-12-07.sqlite`.
- 2026-12-07: **First fetch, sample `2024Q3_ins3`** (59 issuers, 63 requests, under a minute):
  - 48 issuers now priced by Alpaca, 11 by the CSVs; **all 59 events priced** (before: 49).
    The 10 that had no CSV (IMMR, TSEOQ/TSE, LESLQ/LESL, MERCQ, VMEO, PCRX, GTLS, RLMD, ZBIO,
    CTLP) are all covered.
  - At +60: mean +9.1% raw / +1.4% vs SPY, median +2.1% / −4.9%, 64% up, 37% beat SPY
    (CSV-only run: +9.6% / +2.0%, median +1.9% / −4.9%, 35%). Still one quarter only.
  - kept_csv (7): Alpaca starts later than the CSV, mostly years the stock traded OTC
    (HHS before 2021-12, COFS before 2020-02, ZVRA/KemPharm before 2021-01, GRWG before
    2019-12). **Alpaca has no OTC history**, so events from a stock's OTC years stay unpriced
    unless a CSV covers them.
  - skipped (4), all still priced by their CSV: XPER and BHVN are spin-offs that took the
    parent's ticker; Alpaca returns the parent's history from 2017 with no jump at the switch,
    so the rule is right to refuse them. OSG and HR (ticker taken over after a merger/rename)
    are refused for the same reason.
  - Found on the way: the nasdaq.com OBDE CSV continues after OBDE merged into OBDC on
    2025-01-13 (and starts in 2019, before its 2024 listing), so CSVs can join companies too.
    It is still the active source for OBDE because it is longer than Alpaca's.
- 2026-12-07: **Full fetch, sample `since2016_ins3`** (4,147 events at 2,092 issuers; ~2,100
  requests in two runs, the first stopped when its session ended).
  - Fix: a stopped run had stored prices without computing returns (about 600 events showed
    "no price file"). `fetch_sample` now also recomputes returns for any sample issuer with
    prices but an event without returns, so a resumed run catches up. 185 tests pass.
  - Fetch status per issuer: stored 1,985, trimmed 18, kept CSV 7, skipped 65, no data 18.
    No data: OTC-only banks and small caps (CSBB, WBHC, EMYB…), foreign OTC (TSNDF), and a
    preferred share (ICR.PA). The 18 trims all match real events (SmartRent took SMRT
    2021-08-25, SharkNinja took SN 2023-07-31, Arconic spun off 2020-04-01, LandBridge
    IPO 2024-06-28…).
  - **Backtest: 3,947 of 4,147 events priced (95%)**; 123 no prices, 66 not covered, 11
    pending only. At +60: mean +5.7% raw / +1.3% vs SPY, median +2.4% / −1.8%, 56% up, 46%
    beat SPY. At +120: +7.5% / −0.3%, median +2.4% / −5.1%, 41% beat SPY.
  - The "no jump → skip" rule was too strict: most of the 65 skipped issuers (112 events) were
    holding-company reorganizations or renames where the series is one continuous stock
    (MRVL, QDEL, DKNG, XOM, APA, DCOM, PNFP, TPL, XRX…) or the other "user" was a one-off
    typo (AMES wrote AT once). Only a few were real ticker transfers without a jump (XPER,
    BHVN spin-offs).
- 2026-12-07: **Reused-ticker rule changed (decided by you):** with no jump between the two
  companies' uses, keep only the dates the issuer's own filings used the ticker on the side
  facing the other company (from its first use when the other came first; up to its last use
  when the other came later), instead of skipping. Several jumps still skip.
  - Refinement (mine; kept by you 2026-12-07): that cut dropped events filed under an earlier ticker
    of the same company (Coterra was COG, Axon TASR, Caesars ERI). After a cut at the start,
    the fetcher now queries the issuer's earlier ticker (`asof` its last use) and joins that
    series on only if both agree on every common date in the first 20 days after the cut
    (within 1%, at least 5 dates). 14 issuers joined this way (e.g. ACET ← TORC, RPT ← AJX).
  - Fix: an unchanged trimmed series was logged as "unchanged" and dropped out of the
    report's trimmed list; it now stays "trimmed". 189 tests pass.
  - Result: skipped 65 → 7 (several jumps: BBBY, CBIO, BIOA, AKTS, BETR; REVA has nothing
    left after the cut), trimmed 72, no data 18, kept CSV 11.
  - **Backtest `since2016_ins3`: 4,029 of 4,147 events priced (97%)**; 35 no prices, 72 not
    covered (mostly OTC years), 11 pending only. At +60: mean +5.7% raw / +1.3% vs SPY,
    median +2.4% / −1.8%, 56% up, 46% beat SPY. At +120: +7.5% / −0.3%, median +2.5% /
    −5.0%, 42% beat SPY. Nearly unchanged from the 95% run, so the added events were average.
  - Seen in passing: when the newest filing ticker returns data, older tickers aren't tried,
    so a series can start late (Mallinckrodt: MNKTQ gives 2022-10..2023-08; its 2016–2022
    events as MNK are "not covered"). Report tickers can show "NONE" (Keenova's filings use
    it). Both are small; listed under Later.
- 2026-12-07: **M2 Part D built: breakdowns by category.** No code downloads anything new; no
  SEC requests were needed.
  - **Company record:** already stored for all 5,412 issuers with events (saved by Part A, Dec
    6–7). `radar detect` (online) refreshes records older than 30 days
    (`refresh.company_record_days`); `--offline` uses what is stored. New `issuers.sector`.
  - **Per-event categories** (new module `categories.py`), stored as JSON in
    `buy_events.categories` at the end of every `radar detect`, and again when SPY is
    imported or fetched (market mood): `sector`, `market_cap`, `cluster_size`, `total_value`,
    `ceo_involved`, `buy_pct`, `holdings_increase`, `issuer_type`, `exchange`, `market_mood`.
    Boundaries under `categories:` in `config/radar.yaml`; SIC → sector in
    `config/sectors.yaml`; optional tags in `config/themes.yaml` (`theme`, read at run time).
  - `radar backtest --sample X --by <category>` (repeatable) `[--holdout | --holdout-date D]`
    adds one table per category to the same report files (.md/.html) and the
    `backtest_results` summary. Settings under `breakdowns:`. New table `backtest_breakdowns`
    counts the categories run per sample.
  - **Real data:** all 20,489 events have categories. Sectors of the 5,412 issuers: Healthcare
    1,213, Financials 814, Industrials 761, Technology 718, Consumer 645, Materials 306, Real
    Estate 279, Energy 242, Communication 125, Utilities 84, Other 225 (159 SPACs, 65 without a
    SIC code). Market mood known for 19,136 events (SPY from Alpaca starts 2016-01-04, so events
    before about October 2016 are "unknown", as are the newest). CEO/CFO involved in 9,063.
  - **Done-when run on `2024Q3_ins3`** (`--by sector --by market_cap`): every sector group and 4
    of 5 market-cap groups show "too few" (only "small", 21 priced, gets averages), and the
    header warns "2 breakdown categories run on this sample so far". The noise notes were
    checked on a scratch copy of the database with the group minimum lowered to 10 (micro vs
    small at +5/+20: "intervals apart"; the rest "difference within noise"), and by tests.
  - **`since2016_ins3`, all 11 categories with `--holdout`** (run on your request, result #13,
    `reports/backtest_since2016_ins3.md/.html`; slicing count now 11). Holdout split: before
    2022-11-02 (2,764 events) / from 2022-11-02 (1,383). At +60 vs SPY:
    - **Confirmed (2 of 11):** market cap: micro beat mid (earlier +2.4% vs −1.6%, later +2.8%
      vs −1.2%); market mood: SPY below its 200-day average beat above (earlier +4.0% vs
      −1.1%, later +4.1% vs +0.8%).
    - Not testable: exchange (OTC −13.5% earlier, but only 9 OTC events later).
    - No pattern (all within noise in the earlier part): sector, cluster size, total value,
      CEO/CFO, buy %, holdings increase, issuer type, theme (no themes tagged yet).
    - Caveats: 11 categories were tested, so about one "confirmed" pattern could be luck. The
      bootstrap treats events as independent, but "SPY below its 200-day average" comes in a
      few market episodes (late 2018, 2020, 2022), so its interval is too narrow; the later
      part's 211 below-average events are mostly late 2022. Medians vs SPY are negative in
      every market-cap group: the positive means come from a minority of large winners.
  - 208 tests pass (19 new, synthetic), with no network calls. Ruff is clean. Database backed
    up first: `scratch/backup/radar_before_partD_2026-12-07.sqlite`.
  - Committed as `1232304` (your request).
- 2026-12-07: **Two comparisons before the M2 gate** (your request, after my M0–M2 check).
  - **IWM as a comparison benchmark (approved by you):** `backtest.compare_benchmarks: [IWM]`
    (under `backtest:`, so saved samples' settings hash doesn't change). `radar prices fetch`
    fetches IWM from Alpaca with SPY (stored as `price_imports.is_benchmark = 2`; stored
    returns stay vs SPY). `radar backtest --benchmark IWM` recomputes "vs" figures as raw
    minus IWM over the same entry and exit dates and writes `reports/backtest_<sample>_vsIWM.*`.
    Market mood still uses SPY. 211 tests pass (3 new); ruff clean. Not committed yet.
  - **All events since 2016, any number of insiders** (`since2016_ins1`, 17,262 events; same
    default exclusions): fetched 2,435 more issuers from Alpaca (2,309 stored, 64 trimmed, 56 no
    data, 5 skipped, 1 error: AXIA3, a Brazilian ticker Alpaca rejects). 16,645 events priced.
    Database backed up first: `scratch/backup/radar_before_all_sample_2026-12-07.sqlite`.
  - **Do clusters beat single-insider buys?** Mean vs SPY at +60: 1 insider −0.4%, 2 +0.8%,
    3 +1.2%, 4 +1.1%, 5+ +1.4%; medians about −2% in every group; all intervals overlap at
    +60 and +120, and the holdout finds no pattern in the earlier part. Only at +5 do 3
    insiders (+0.8%) differ from 1 (+0.1%). Clusters look slightly better, but not beyond noise.
  - **Is it insiders or small caps?** On `since2016_ins3` vs IWM, both patterns "confirmed" vs
    SPY no longer appear in the earlier part (intervals overlap): micro +2.0% vs mid −1.4%;
    SPY below its 200-day average +2.1% vs above −0.0%. So they were at least partly small-cap
    behaviour. On `since2016_ins1` the market-mood pattern reverses in the later part (vs SPY
    and vs IWM: "NOT confirmed").
  - Headline vs IWM: 3+ insiders +1.3% mean / −1.6% median at +60 (beat IWM 46%); all events
    +0.4% / −1.7%. Before costs (micro-cap spreads can be 1%+), and the 107 unpriced events
    (often delisted) are left out, so the true figure is likely lower.
  - Reports: `reports/backtest_since2016_ins1.*`, `..._ins1_vsIWM.*`, `..._ins3_vsIWM.*`.
    Slicing count: 3 categories on `since2016_ins1`, still 11 on `since2016_ins3`.
- 2026-12-07: **Winners vs losers, periods, all horizons** (your request; ad-hoc script
  `scratch/analysis_winners_periods.py`, output `scratch/analysis_winners_periods.md`; stored
  data only, no code changes).
  - **Periods** (`since2016_ins3`, beat SPY at +5/+20/+60/+120): 2016–18 54/54/51/47%;
    2019–21 45/45/42/38%; 2022–24 50/47/46/41%; 2025–26 50/50/44/41%. The best period is the
    oldest; recent years are not better. Same picture vs IWM and for all events.
  - **Winners vs losers** (+60 vs SPY, 99 groups over 19 traits): winners and losers look alike
    on almost every trait (shares within 1–3 points). 23 groups fall outside the 90% range
    (about 10 expected by chance). The strongest, buying spread over 25+ days (beat 40%, mean
    −2.8%), is **hindsight**: 831 of 835 such events had their later buys after the entry date
    (on average 34 days later), i.e. insiders kept buying a falling stock. Not usable as a
    signal. Days from first buy to qualifying (known at entry) shows no pattern.
  - Weaker traits that hold in both holdout parts: Industrials 52% vs Energy 40% and Other
    (mostly SPACs) 34%; SPY below its 200-day average 49% vs above 44% (partly small-cap
    behaviour, see IWM); events in February–March below (37%, 41%), November–December above
    (52%, 51%). Not tested for costs or market regime; treat as hypotheses.
- 2026-12-07: **Very large buys** (your request; ad-hoc scripts in the session scratchpad, stored
  data only, no code changes). Tiers by event total value on `since2016_ins1` and
  `since2016_ins3`, vs SPY and IWM, with holdout and the four periods.
  - **+60 and +120: no edge at any size.** $5M+ (1,249 events): +0.5% mean / −2.4% median
    at +60, beat SPY 45%; $50M+ (172): −6.1% mean at +120.
  - **+5: a short-term pop that grows with size and holds everywhere.** Mean vs SPY at +5:
    all events +0.3%, $2M+ +1.2%, $5M+ +1.6% (median +0.5%, beat 54%), $10M+ +1.6%; with
    3+ insiders, $5M+ +3.3% (median +0.8%, beat 57%, n=297). Positive and outside noise in
    both holdout parts and in all four periods (3+ insiders 2025–26 weaker: +1.4%), vs SPY
    and vs IWM. Mostly gone by +20 (median below 0) and fully by +60.
  - **It decays fast:** about 40% comes on the first day after entry. Buying one close later
    halves it ($5M+: +0.7% mean, median 0%, beat 49%; 3+ insiders $10M+: +1.9%, median +0.6%,
    n=168). Not tested for costs; spreads on these mostly larger companies are smaller.
  - Timing: 82% of $5M+ events became public after 16:00 ET (entry = next close), 11% during
    market hours (entry = the same close), 7% before the open. 16% of history filings use the
    conservative 22:00 fallback time (makes entry later, not earlier).
  - **Correction (same day): the figures above used hindsight.** They group events by their
    *final* total, but 475 of the 1,249 $5M+ events (223 of 297 with 3+ insiders) reached $5M
    only after the entry date. Recomputed with entry at the first close after the moment the
    public total reached the threshold: **$5M+ +0.94% mean vs SPY at +5 (90% interval +0.53%
    to +1.34%), median +0.16%, beat 52%**; earlier part +0.85%, later +1.14%; periods
    2016–18 +0.58% (interval touches 0), 2019–21 +0.87%, 2022–24 +1.06%, 2025–26 +1.33%. $10M+
    +0.70%. The 3+ insider variants fall within noise (+0.88%, interval −0.13% to +1.88%). At
    +20 nothing is left. The forward test below uses this point-in-time rule.
- 2026-12-07: **M2 decision gate: adjust (your decision).** Candidate rule "$5M+ insider buys,
  5-trading-day hold", to be confirmed on new filings by a forward test before any automation.
  M3 not started.
  - **Forward tests (new module `forward.py`):** `radar forward start NAME --min-total N
    [--min-insiders] [--horizon] [--min-signals] [--min-mean] [--note]` freezes a rule once
    (`forward_tests`; a changed rule needs a new name). `radar forward run [--name] [--fetch]`
    records events whose public total reaches the minimum after the start (`forward_signals`,
    append-only), computes returns from stored closes (entry = first close after the signal
    moment), fetches missing closes from Alpaca with `--fetch`, and writes
    `reports/forward_<name>.md/.html` with a verdict. `radar forward list`. No SEC requests;
    new filings come from `radar backfill`. Report renderers in `backtest.py` now shared
    (`sections_md`, `sections_html`).
  - **`big5m_5d` frozen 2026-12-07T22:35:13Z:** $5M+ public total, 1+ insiders, default
    exclusions (possible offering, suspect price, sub-dollar), exit at +5. **Pass criterion
    (mine; change only by starting a new test):** after 50+ priced signals, mean vs SPY at +5
    at least +0.5% (a rough cost allowance) and its 90% bootstrap interval above 0; until then
    "WAITING". At the 2025–26 rate (~135 such events a year) 50 signals take about 4–5 months.
  - **Raw returns and non-alerted stocks (your question, same day; ad-hoc script, stored data
    only).** 1,286 point-in-time $5M+ alerts since 2016. Plain % change after entry: +1 day
    +0.42% mean / +0.18% median (53% up); +5 +1.10% / +0.74% (55% up; 10th–90th percentile
    −8.0% to +10.2%); +20 +0.75% / +0.36%; +60 +3.17% / +1.78%. Every other stock with stored
    closes on the same entry days (~3,200 a day, price ≥ $1; the universe is stocks that had an
    insider buy event since 2016): +5 +0.15% mean / −0.09% median. Alert minus same-day others
    at +5: +0.94% mean (90% interval +0.55% to +1.33%), median +0.30%; beats the typical other
    stock 54% of the time. At +20 and +60: no difference. Same conclusion as vs SPY.
  - **Routine (manual until M3):** weekly `uv run radar backfill --days 10`, then
    `uv run radar forward run --fetch`.
  - 218 tests pass (7 new); ruff clean. Database backed up first:
    `scratch/backup/radar_before_forward_2026-12-07.sqlite`. Not committed yet.

- 2026-12-08: **M3 built** (branch `m3-automation`):
  - `radar poll`: reads the live Atom feed until a page holds a stored filing (plus one
    overlap page), fetches the new Form 4/4As oldest first, re-runs detection when a new buy
    or 4/A arrived, then sends alerts. `--max-pages`, `--detect`, `--no-alerts`.
  - `radar reconcile`: refreshes the ticker map (weekly), compares stored filings with each
    published daily index in the last 14 days not yet reconciled ok, fetches misses, records
    each day in `reconciliation` (`ok` or `unrecovered N`), then detection and alerts.
  - `radar digest [--force]`: the daily digest, once per Stockholm day from 07:00.
  - `radar alerts test` (sends a Telegram test message), `radar alerts list [--days N]
    [--all] [--text]`.
  - `radar live export --out F` (slim copy of the full DB), `live prune`, `live pack`,
    `live unpack` (gzip for the `data` branch, with an integrity check before packing).
  - New modules `live.py` (poller, reconciliation, shared fetch loop; `backfill` uses it
    too), `alerts.py` (labels, alert state, Telegram, health, digest), `livedb.py` (slim DB).
    `feeds.parse_feed` reads the Atom feed. New table `alerts`.
  - `.github/workflows/`: `ci.yml` (ruff + pytest on every push and PR), `poll.yml` (every 15
    minutes while private, 10 once public; 06:00–22:00 ET weekdays), `nightly.yml` (05:05 and 06:05 UTC daily: reconcile,
    prune, digest, Sunday backup artifact kept 35 days). Both share the concurrency group
    `radar-data`, so they never overlap. `scripts/data_branch.sh pull|push` moves the DB.
  - 240 tests pass (22 new: real feed fixture, fake SEC/Telegram responses), no network.
    Ruff is clean.
  - **Local real-data run (2026-12-08, dry run, on a fresh slim export):** first poll read 25
    feed pages (696 Form 4/4A filings), fetched and parsed 616 new, 0 failures, 662 SEC
    requests, 4.5 minutes; 108 labelled events got silent baselines, no alerts. Second poll:
    2 pages, 1 new filing, 3 requests, 6 seconds. Reconcile: 8 index days (Nov 24 – Dec 4),
    0 missing. Digest and an alert rendered as expected (printed, not sent).
- 2026-12-10: **M3 go-live.** PRs #2 (M2) and #3 (M3) merged to `main`. Seeded the `data`
  branch: `radar backfill --days 3` found nothing (SEC daily indexes stop at Dec 4, Known
  issues 16), so the slim export was caught up from the live feed instead (`radar poll
  --max-pages 300`, Telegram off): 43 pages, 1,196 new filings (Dec 8–10), 0 parse failures,
  104 silent baselines, `alerts_started_at` 2026-12-10T14:50:05Z. Checked: no price rows,
  `market_mood` only "unknown". Pushed (12.6 MB gz). Workflows enabled; manual `poll` run
  (29 s, 0 new) and `nightly` run (29 s: reconciled Nov 27 – Dec 4, all ok; prune; digest
  sent) both succeeded.

## M1 real-data run (2026-12-06, `radar backfill --days 45`)
- 29 index days (2 holidays had no index: Nov 11, Nov 26). 16,424 filings listed; all
  fetched and parsed: **0 parse failures, 0 fetch failures**. 16,794 SEC requests in
  about 55 minutes.
- 30,095 non-derivative transactions, 3,690 code-P lines. 199 4/A filings; 143 original
  lines were replaced by their amendment (24 of them P lines).
- Qualifying buys: 2,189 (1,769 by directors/officers). Excluded:
  - 945 below $10k;
  - 315 under 10b5-1;
  - 175 by security title (preferred/notes/warrants/units, non-traded REIT share classes);
  - 30 duplicates;
  - 24 with no usable ticker;
  - 10 with no price.
- **84 clusters** under the original 3-insider rule (superseded below). 70 have a market-cap estimate. The other 14 show "unknown":
  - 9 have no XBRL share count, mostly fresh IPOs and multi-class companies;
  - 3 have a stale share count;
  - 2 bought ADSs;
  - 1 has an implausible share count.

  4 clusters carry the placement/IPO flag, and 8 are foreign private issuers.
- Database `data/radar.sqlite`: 31 MB.

## Decisions
- 2026-12-06: SEC User-Agent contact email chosen by you; it lives only in `.env` (`SEC_USER_AGENT`).
- 2026-12-06: Acceptance times from `.txt`/feed are America/New_York; convert to UTC.
- 2026-12-06 (M0, approved): the 9 plan changes at the end of `docs/findings.md`.
- 2026-12-06 (M1):
  - **sec.gov answers 403 (not 404) for files that don't exist** (holiday/weekend indexes).
    The backfill reads each quarter's `index.json` listing to know which days exist. A
    single 403 fails only that URL. Three consecutive 403s stop the run.
  - Ticker map uses `company_tickers_exchange.json` (same as `company_tickers.json`
    plus the exchange). The first listing per CIK is the primary ticker.
  - **"No usable ticker" = filing ticker unusable AND issuer not in today's ticker map.**
    Requiring the ticker map alone would drop delisted companies from M2 history
    (survivorship bias).
  - 4/A matching adds a second pass: an unmatched line with the same line number and date
    is an in-place correction (e.g. a fixed price), so it replaces the original instead of
    being added twice.
  - Window: buys count if at most `window_days` (14) apart from the window's first buy.
    The cluster starts at the first qualifying window. Later buys join while each is
    within `active_days` (30) of the previous one.
  - `qualified_at` is the moment the rules were first met using only filings public by
    then. The market-cap share count is taken as of that moment.
  - Joint filings: the insider is the lowest-CIK director/officer owner on the filing.
    The line counts once.
  - Dedupe: the same date, shares and price in two filings counts once if the filings
    share an owner, **or if one filing is entity-only (LLC/LP/Fund…) and the other is a
    person**. This catches a fund and its partner each reporting the same buy (e.g. OrbiMed
    and its partner, 23 lines in the real data).
  - Market cap is "unknown: implausible share count" when the buy would exceed 25% of the
    estimate. Suncrete reported 100 shares, a pre-IPO shell value.
  - The placement flag also covers IPO and offering allocations (footnote patterns in
    `config/radar.yaml`).
  - Score `size` = log10(total $) − 4, matching the plan's example of $1.24M giving
    "size 2.1". Holdings = 5 × the average per-insider increase, capped at 100%.
  - Only non-derivative transactions are stored (derivative lines aren't needed for
    buys). Raw XML is kept, gzipped, only for filings with a P line; full text is kept for
    parse errors.
- 2026-12-07 (approved by you): **store every buy event of $100k or more; decide alert
  thresholds at the M2 gate.**
  - A buy event is directors'/officers' buys at one issuer, chained at most 30 days apart.
    It starts at the first 14-day window worth $100k or more, from any number of insiders.
    The PLAN's "cluster" is an event with 3+ insiders.
  - Insider groups are 1 / 2 / 3 / 4-5 / 6+. Size bands are $100k, $250k, $500k, $1M, $2M,
    $5M, $10M, $25M and $100M (all in `config/radar.yaml`).
  - Raw share count isn't used: shares bought ÷ shares outstanding is the same as
    % of market cap.
  - Score `insiders` = number of insiders − 3, so it is negative for 1-2 insiders. The
    score is provisional until M2.
  - Data checks:
    - a buy whose trade date is more than 365 days before the filing is excluded (typos
      such as 2006, or very late filings);
    - an event with a buy reported more than 30 days late is flagged `late_report_days`;
    - a buy line priced more than 3x away from the median price of the issuer's other
      P/S/F lines within 45 days is flagged `price_suspect`. ADS lines are compared only
      with ADS lines. Only SEC data is used, no market prices;
    - `possible_offering` (renamed from `possible_private_placement`) is set by a footnote,
      by several insiders on the same day at the same price, or by a whole-dollar price on
      a buy of $1M or more.
  - Tables `clusters`/`cluster_members` were renamed `buy_events`/`buy_event_members`, and
    the module `clusters.py` became `events.py`. The old tables were dropped; they are
    derived data, rebuilt by `radar detect`.

- 2026-12-07 (M2 Part A, from the data set check in `docs/findings.md`):
  - The loader reads the zip links from the data sets page (two URL prefixes are in use),
    downloads one zip per quarter (8–14 MB, one request), loads it, and deletes the zip. A
    per-quarter marker in `meta` makes reruns skip loaded quarters.
  - Files are read with `csv` (tab delimiter), which removes the `""` quoting. Dates are
    `DD-MON-YYYY`. Only Form 4 and 4/A are loaded, as in M1.
  - `line_no` = rank of `NONDERIV_TRANS_SK` within the accession (matches XML order 67/67).
  - Relationship flags: match `Director`, `Officer`, `TenPercentOwner`, `Other` as substrings
    (older files write `TenPercentOwnerOther`).
  - 10b5-1, `price_from_footnote` and `price_is_weighted_avg` use the same rules and code as
    the XML parser: box checked → `checkbox`; otherwise a negation-aware footnote/remarks
    match → `footnote`. Before April 2023 the box is empty, so only the footnote method applies.
  - An accession already stored from any source is skipped. XML sources keep priority: exact
    time and unrounded prices. Data set rows get `source = dataset`.
  - Lean storage: filings with a P line (all lines, owners, footnotes) plus all 4/A filings,
    and S/F lines at issuers with a P line in that quarter (for `price_suspect`). Not loaded:
    Forms 3/5, holdings, derivative tables, signatures, and other filings.
  - `historical = 1` for events that qualified before the end of the newest loaded data set
    quarter. They never alert.
- 2026-12-07 (data checks, approved by you):
  - A buy whose trade date is after its filing date is excluded (`trade_after_filing`).
  - An estimated market cap above $5T (`market_cap.max_plausible_usd`) is impossible. The
    estimate becomes "unknown: implausible market cap", and the event gets `price_suspect`.
  - If the issuer has no other P/S/F prices within 45 days, its prices within 365 days are
    used. **Change from the proposal:** that longer window flags only at **10x** or more
    (`price_max_ratio_fallback`), not 3x. At 3x, 213 of the 421 events it flagged were 3–5x
    off, and the samples were real moves (ALX Oncology: $19 IPO in July 2020, insiders
    bought at $76 that December). Decimal and total-as-price typos are 10x or more. The
    45-day check keeps 3x.
  - Flag messages show sub-dollar prices with 4 decimals (`$0.0600`), so tiny prices no
    longer show as `$0.00`.

- 2026-12-07 (M2 Part B):
  - **Ticker → issuer.** `config/ticker_overrides.yaml` wins. Then, a ticker in today's SEC
    ticker map means that issuer, if the file is current (ends within 30 days,
    `current_file_days`). Otherwise the tickers written in stored Form 4s: one delisted issuer
    is accepted; an issuer that trades under another ticker today is a "ticker changed" error
    (rename the file or map it); several issuers are an "ambiguous" error listing each CIK with
    the dates it used the ticker. A stale file for a ticker another issuer also wrote in
    filings is ambiguous too (it may be the delisted company's history, e.g. MINDBODY's `MB`,
    now Masterbeef's). Why today's map wins: 168 of 3,606 listed event issuers share their
    ticker with a one-off typo in another company's Form 4 (Elanco once wrote "TNC", Tennant's
    ticker). The import prints those other issuers as a note.
    Real data: all 3,606 listed event issuers resolve by today's ticker; 1,639 of 1,806
    delisted event issuers resolve by a filing ticker, 167 need an override.
  - **Replacement** is per issuer (per benchmark for SPY): a file with different content
    replaces the active import unless it ends earlier (then it is skipped with a message).
    The old `price_imports` row stays with `replaced_by`; its prices are deleted. The same
    content again is "unchanged".
  - **Entry** = first CSV close strictly after `qualified_at`. Closes are 16:00 ET (DST-aware),
    and 13:00 ET on the day after Thanksgiving, Dec 24 and Jul 3. That early-close list is
    conservative: on a year when one of those days closed normally, a 13:00–16:00 filing
    only enters one day later. A filing accepted exactly at the close enters the next day.
  - **Horizons** count CSV rows (the stock's own trading days) after entry: +5/+20/+60/+120.
    `pending` = entry or exit not in the file yet (also a delisted stock whose file ends);
    `not_covered` = the event's ET date is before the file's first date (conservative: an
    event the evening before the first trading day is not covered).
  - **vs SPY** = raw − SPY return over the same entry and exit dates; empty (with a warning)
    when SPY.csv lacks either date. Importing SPY recomputes all issuers.
  - **Splits: unverified.** I could not confirm from a web search whether nasdaq.com's
    historical CSVs are split-adjusted (an old forum post says no; most current sources
    adjust). So the import checks instead: a one-day close change of +80% or more, or −45% or
    less, is reported as a possible unadjusted split, and every return whose holding period
    crosses it carries a "split?" warning. Returns are not changed. Please check this on your
    first stock with a known split (PLAN done-when item).
  - Warnings stored per return: entry more than 10 days after qualifying (halts, gaps),
    crossed jumps, missing SPY dates.

- 2026-12-07 (M2 Part C):
  - **Sample filters (decided by you):** default 3+ insiders (`--min-insiders 1` or `2` for wider
    samples later). Excluded by default: `possible_offering`, `price_suspect` and sub-$1 stocks
    (average Form 4 buy price below $1). Kept: late reports (may help find patterns) and foreign
    private issuers. Each filter can be switched per sample with `--include` / `--exclude`.
  - A sample is defined by its rule (mode, period/seed/since, min insiders, exclusions) and saved
    with its event list as `(issuer CIK, window_start)` keys, the IDs events keep across
    re-detection. Reusing a name with the same rule reuses the saved list unchanged, even if new
    events were detected since; a different rule under the same name is an error. Saved events that
    no longer exist are listed as unpriced ("event no longer detected").
  - Default names: `2024Q3_ins3`, `random30_seed7_ins3`, `since2016_ins3`, plus `_x…` when the
    exclusions differ from the config default.
  - **Period = the ET date of `qualified_at`** (when the event became public and tradable), not
    the first buy. A random sample draws from events since `--since` (default 2016) up to today,
    so recent events can be pending.
  - Excluded counts are by the first matching filter (an offering that is also price-suspect
    counts as offering).
  - The config hash covers the settings that change events or returns (`qualifying_buy`,
    `insiders`, `event`, `data_checks`, `market_cap`, `offering`, `score`, `prices`). The report
    warns when it differs from the sample's.
  - Statuses per horizon: priced (`ok`), pending, not covered, no price file. An event counts as
    priced in the per-stock view if at least one horizon is priced. "Unpriced" (listed with a
    warning) = no price file, not covered, or no longer detected; pending events get their own list.
  - Hit rate = share of priced events with a positive raw return; "beat SPY" = share with a
    positive return vs SPY. "Too small to conclude anything" is shown per horizon under 30 priced
    events (`backtest.min_priced`), and in the summary for the ranking horizon.
  - Best and worst 5 are ranked by raw return at +60 trading days (`backtest.rank_horizon`). With
    fewer than 10 priced events the two lists overlap.
- 2026-12-07 (prices from Alpaca, decided by you):
  - **Prices may be downloaded from Alpaca's free market data API** (personal use), replacing
    manual CSVs where it has data. Compared with Twelve Data (no deep history on the free plan),
    Finnhub (candles now paid), FMP (5 years only) and Alpha Vantage (100 days on free keys),
    it is the only free tier that covers 2016–today at 200 requests/min. Settings under
    `alpaca:` in `config/radar.yaml`; keys `ALPACA_KEY_ID` / `ALPACA_SECRET` in `.env`.
  - Requests: daily bars, `adjustment=split` (price-only, like the CSVs), `feed=sip`, end =
    yesterday's ET date (no partial bars), `asof` = the last filing date that used the ticker
    for issuers not listed today, so a reused ticker maps to the company that had it then.
  - **Delisted stocks Alpaca doesn't cover are skipped in the backtest** (listed as unpriced,
    as now). Expected coverage of `since2016_ins3`: ~2,870 of ~4,000 events are at issuers
    listed today; 1,136 events (658 issuers) are delisted and depend on the probe result;
    bankrupt OTC "Q" tickers are probably not available (OTC data is for broker partners).
    The report must say how many were skipped (survivorship bias: the skipped ones are
    likely the worst outcomes).
  - Step 1 is `radar prices probe` (fetches a test set, stores nothing in the database, saves
    raw JSON in `scratch/alpaca_probe/`). The fetcher that stores prices follows after you
    see the probe result.
  - 2026-12-07 (approved by you): `CLAUDE.md` and `docs/PLAN.md` (v6: "Price data", §3
    sources, §6 layout, §7 rules) now allow Alpaca as the only downloaded price source.
- 2026-12-07 (M2 Part D, decided by you unless marked "mine"):
  - **Sectors:** ordered SIC ranges in `config/sectors.yaml`, first match wins (4-digit
    exceptions such as pharma 2834 come before chemicals 2800–2899). Blank checks (6770),
    non-operating (9995), unclassified (9999) and missing SIC codes → Other. 10 sectors + Other.
  - **Group boundaries:** market cap micro <$300M / small $300M–2B / mid $2–10B / large $10B+
    (PLAN); cluster size 1 / 2 / 3 / 4 / 5+ (the PLAN's 3 / 4 / 5+, plus 1 and 2 for wider
    samples); total value <$500k / $500k–2M / $2M+ (PLAN); buy % of market cap <0.1% /
    0.1–1% / 1%+; holdings increase <20% / 20–50% / 50%+; each plus "unknown". A value on a
    boundary goes to the upper group.
  - **CEO/CFO involved (mine):** a counted buy's filing lists a director/officer whose title
    matches CEO, CFO, chief executive/financial, or principal executive/financial officer
    (`categories.ceo_cfo_regex`). Chair alone doesn't count (unlike the score's top-role bonus);
    "President" alone doesn't either. 840 distinct titles matched in real data.
  - **Exchange (mine):** the first exchange in the company record ("NYSE,OTC" → NYSE); none →
    "not listed today". That group uses hindsight (mostly delisted later), so the report says
    so and the holdout never picks it as a pattern. Issuer type: US / foreign private issuer,
    from the company record (today's).
  - **Market mood (mine on details):** the SPY close at the entry close (the first SPY close
    strictly after `qualified_at`, the same rule as returns) above or below the average of the
    200 closes ending there (`categories.market_mood_days`). Unknown when the stored SPY series
    has fewer than 200 closes by then or doesn't reach the entry yet. Computed from stored
    closes only.
  - **Themes:** by ticker (`ticker_overrides.yaml`, then today's SEC ticker) or CIK; an event
    can be in several theme groups; others are "untagged". Not stored per event: read when a
    theme breakdown runs, so edits apply at once. Unknown entries are listed in the report.
  - **Statistics:** each group's returns **vs SPY** per horizon: priced count, mean, median,
    beat SPY (share above 0), and a 90% percentile bootstrap interval of the mean (10,000
    resamples, seed 42; the seed string includes category, group and horizon, so numbers don't
    change with what else runs). Under 20 priced (`breakdowns.min_group_priced`): "too few", no
    averages. Groups with 20+ priced whose intervals overlap: "difference within noise";
    otherwise the note lists the groups it is apart from.
  - **Slicing count:** distinct categories per sample (reruns and holdout runs don't add).
  - **Holdout:** the earlier 2/3 of the sample's events by date (`holdout_earlier_share`;
    events on the cutoff date go to the later part) finds the pattern: the best and worst
    group by mean vs SPY at +60 whose intervals don't overlap. **Confirmed** only if, in the
    later 1/3, the best group's mean is still above the worst's and still above 0, with 20+
    priced events in both; otherwise "not confirmed" or "not testable". Unknown, untagged and
    "not listed today" groups are never candidates (mine: the first scratch run picked market
    mood "unknown", which is just the 2016 events). `--holdout-date` sets the cutoff instead.
  - **Returns checked by hand (you, 2026-12-07): all 8 correct.** Entry and +60/+120 closes
    for T (after-close filing → next-day entry), INV (worst; pre-market → same-day entry),
    GLSI (best), GPMT (reverse split, adjusted), AX (older-ticker join; join kept), COFS
    (your CSV), IBTX (delisted) and SPY matched charts. This also confirms Alpaca closes are
    split-adjusted.

- **M3 choices (you, 2026-12-08):**
  - **Goal:** a complete, working tool (resume project), not a trading signal. Alerts say so.
  - **Alerts: both rules, labelled.** "Cluster buy" = 3+ insiders (the M1 rule); "Large buy" =
    $5M+ public total (point-in-time, as in the forward test). An event matching both carries
    both labels. Alerts are informational; no returns or prices in them.
  - **Repo goes public** (you flip it after the pre-public checks). Public repos get free
    GitHub Actions minutes, so polling runs **every 10 minutes during EDGAR filing hours**
    (06:00–22:00 ET weekdays) instead of 30.
  - **Confirmed 2026-12-10 (you): keep both alert types** after the first digest (Cluster buy
    alerts at any total; $5M is the Large buy threshold only). Alerts stay one message per
    event as soon as it's found; the digest is an extra daily summary. Digest lists changed
    to monospace tables (`<pre>`, ~33 characters wide for a phone): #, ticker, type (C, L,
    C+L), insiders, total, score, latest buy date; names and date ranges dropped.
  - **Changed 2026-12-09 (you): stay private until the tool is finished; poll every 15
    minutes meanwhile.** 18 filing hours × 4 runs × ~21.7 weekdays ≈ 1,560 poll runs plus ~60
    nightly runs ≈ 1,700 billed minutes if a poll run bills about 1 minute (each run rounds up
    to a whole minute), within the free 2,000. Check the real billed minutes during the
    7-day run. Back to every 10 minutes (`3,13,23,33,43,53`) when the repo goes public.
  - **Slim live DB on the `data` branch:** about the last 12 months of filings, events and
    alert state; **no price data** (Alpaca data stays out of anything published). Full
    history, prices and backtests stay local in `data/radar.sqlite`. This settles the
    100 MB question (known issue 9, Later "M3 storage").
  - **Branching:** m2-backtest pushed; PR #2 to `main` (2026-12-08; #1 closed by the history rewrite). You merge it.
  - **Commit emails rewritten (2026-12-08, your go):** all 7 commits now use your GitHub noreply
    address; main and m2-backtest force-pushed; the repo uses the noreply email from now on.
- **M3 build (2026-12-08, mine unless marked):**
  - **Alert state.** Every decision is a row in `alerts` (sent, dry_run, failed, baseline).
    An event is alerted "new" when it first has a label, "grew" when an insider joins or it
    gains a label; nothing else re-alerts. A failed send is retried next run. Without
    Telegram secrets alerts are printed and count as handled (no flood when secrets arrive).
  - **No alerts on old news.** The first alert run (`meta alerts_started_at`) and any event
    whose newest filing is over 72 hours old get a silent baseline. If such an event later
    grows, the alert says "New" (you never saw it).
  - **Window shifts.** A late filing with an earlier buy gives the event a new row; the
    alerted row is marked `superseded` and its state carries over, so it's "grew", not "new".
  - **Alerts exclude** possible offerings, suspect prices and sub-$1 events (as backtests).
    Kymera's $625M offering still shows up as a Large buy (offering detection gap, see Later).
  - **Alert text** groups buy lines per insider (total, average price, number of buys,
    holdings increase), shows the score breakdown and up to 5 EDGAR links. No prices from
    Alpaca, no returns.
  - **Health alerts:** no successful poll for 6 hours on a weekday after 12:00 ET; a run's
    parse-failure rate above 2%; a run that ended blocked or with an error; unrecovered
    reconciliation days in the last 14. Each problem at most once per 6 hours. A workflow
    failure outside the radar step (checkout, data branch) sends a short Telegram notice.
  - **Errors never print the bot token** (Actions logs are public once the repo is).
  - **Slim DB contents:** filings accepted in the last 365 days; filings without a P line
    keep only their row, owners (for 4/A matching) and P/S/F lines (reference prices); events
    with a buy in the last 365 days; share counts only for issuers with events. Price tables,
    `market_mood` and Alpaca meta are removed. Today's export: 45 MB, 12 MB gzipped. A year
    of the full feed (~130,000 filings) should stay under 100 MB raw.
  - **Detection runs in full** on each poll with a new buy (about 1 second on the slim DB);
    issuer data (company record, shares) is fetched only for events with a buy in the last
    60 days, so polls don't refresh a year of old events.
  - **A single 403 on a listed daily index** skips that day; it's retried next run.
  - **Digest timing:** nightly runs at 05:05 and 06:05 UTC; the digest goes with the first
    run at or after 07:00 Stockholm (winter: 06:05 UTC; summer: 05:05 UTC).
- 2026-12-11 (you): add a **cluster sell radar** as M5, planned now, built after M3. It counts
  discretionary sales only (code `S`, not 10b5-1, not tax withholding). Found while planning: the
  M2 history kept sales only at issuers with buys and without footnotes, so M5 reloads sales.

## M2 Part A real-data run (2026-12-07, `radar history --from 2016`; numbers after the data checks)
- 43 quarters (2016 Q1 – 2026 Q3) loaded in about 2 minutes: 336,050 filings stored
  (171,749 with a P line, 37,539 amendments, 130,854 reference filings), 704,559 lines,
  328,577 P lines. **0 build failures, 0 bad rows.** No overlap with the backfill yet.
- Exact acceptance times: 5,475 issuers, 399 older pages read. **All 59,264 event filings were
  listed** (0 missing), and 282,446 of 336,050 data set filings now have exact times. 54
  were accepted after their filing date (filing-date adjustments; now correct).
- Issuer data: 5,006 share-count fetches, 7 fetch errors. 20,941 SEC requests in total,
  about 85 minutes, with no 403s or blocks.
- **20,125 historical buy events** at about 5,400 issuers, 1,450–2,250 per year:
  - by insider group: 10,412 had 1 insider, 4,454 had 2, 2,245 had 3, 2,036 had 4-5, 983
    had 6+. 5,264 had 3+ insiders (the PLAN's clusters);
  - 16,918 (84%) have a market-cap estimate;
  - flags: 2,338 possible offering, 330 suspect price, 728 late report, 425 foreign private
    issuer.
  - Data checks: 39 buys excluded as dated after their filing (removed 5 events, including
    one dated 2033). Suspect price: 197 events from the 45-day check, about 110 from the
    365-day check, and the rest from impossible market caps. No event has an estimated
    market cap above $5T any more. 3 events above $1B carry no flag (down from 12).
  - Recent (M1) events with a suspect price: 5 of 364 (was 2). New: RedCloud ($0.25 vs
    $2.50), Reliance Global ($2.60 vs $0.21), and Pampa (a line priced like an ADS but titled
    as an ordinary share).
  - About half qualified before that day's close (ET). With the 22:00 rule, their entry
    would have been one trading day late.
- Excluded buys over all stored data: 46,886 under 10b5-1 (25,904 of them are small
  Hyster-Yale family purchases in 2018–19, under a stated plan); 4,577 at fund issuers
  (known once the company records arrived); 4,054 with a stale trade date.
- The 364 non-historical M1 events are unchanged, except one that merged into a longer
  event starting 2026-07-02 (July buys that M1 couldn't see).
- Database `data/radar.sqlite`: 568 MB. The M1 copy is kept as `data/radar-m1-backup.sqlite`.

## Buy events (2026-12-07, replaces the 3-insider cluster rule for storage)
- Every buy event of $100k or more is stored in `buy_events` (members in
  `buy_event_members`), whatever the number of insiders. Alert thresholds are set at the
  M2 decision gate from backtest results.
- Each event stores: insider group (1 / 2 / 3 / 4-5 / 6+), size band ($100k-$250k …
  $100M+), % of estimated market cap, average holdings increase, score and flags.
- Real data (`radar events --days 60 --summary`): **365 events**.
  - By insider group: 174 had 1 insider, 99 had 2, 41 had 3, 37 had 4-5, 11 had 6+.
  - 89 had 3+ insiders (the PLAN's clusters).
  - 312 have a market-cap estimate.
  - 23 are flagged as possible offering/IPO buys; 2 have a suspect price.
  - 40 buy lines were excluded as stale (trade date more than a year before filing).

## M5 Part A: sales in real filings (2026-12-12)
Checked on two full quarterly data sets, 2019 Q2 and 2024 Q2 (`scratch/ds_probe/`, not committed):
every Form 4/4A with a code-`S` line, director/officer filings only.

| | 2019 Q2 | 2024 Q2 |
|---|---|---|
| Filings with an `S` line | 8,858 | 9,166 |
| `S` lines by directors/officers | 15,534 | 18,203 |
| ...of which 10b5-1 by checkbox | – (no checkbox yet) | 10,231 |
| ...10b5-1 by footnote only | 8,242 | 929 |
| `S` lines $10k+ not flagged 10b5-1 | 6,082 | 6,095 |
| ...sell-to-cover (footnote rule) | 591 | 1,457 |
| ...forced (margin call, pledged-loan repayment) | 5 | 17 |
| ...not on the market (underwriters, tender offer, sold to the issuer) | 53 | 70 |
| ...discretionary (what M5 counts) | 5,433 | 4,551 |

- **How sales look:** code `S` with disposed `D` (other `S` lines: 55 and 24, data errors).
  Most carry weighted-average price footnotes; one day's sales are usually one line.
- **10b5-1, from 2023-04 (checkbox):** per filing, so a filing with plan and non-plan sales marks
  all as plan. Accepted: it drops a few discretionary sales, never adds plan sales.
- **10b5-1, before 2023 (footnotes only):** weaker. Measured on 2024 Q2: the footnote rule alone
  would leave 7,148 lines unflagged, of which **1,053 (15%) have the plan checkbox**. So roughly
  1 in 7 of the older "discretionary" sales is really a plan sale. The backtest breaks results
  down by era (`plan_era`) so this shows.
- **Sell-to-cover** is common (10% of non-plan lines in 2019, 24% in 2024) and almost always
  says so in a footnote ("sold to cover tax withholding", "mandatory sell to cover",
  "non-discretionary"). Read 40 hits: all real; the rule needs a sell/cover/satisfy/pay word near
  "tax" or "withholding", or "sell-to-cover" / "non-discretionary".
- **Other non-discretionary `S` lines found:** broker sales on a margin call or to repay a
  loan secured by pledged shares (forced); sales to underwriters in IPOs, secondary offerings
  and greenshoes, Dutch-auction tender offers, and private sales back to the issuer (not on the
  open market). Merger-required sales and fund distributions did not show up as `S` lines.

**Decisions (2026-12-12, from these findings):**
- A sale line is **excluded** when its footnotes or the filing's remarks show sell-to-cover,
  a forced sale, or a sale not on the open market. The parser stores this per line as
  `sale_note` (`sell_to_cover` / `forced` / `non_market`), so it also works in the slim live DB,
  whose footnotes are trimmed. Excluded lines are counted by reason in `radar sells` output.
- Plan sales are excluded by checkbox or footnote, as for buys; the pre-2023 gap is accepted and
  reported (above), not patched.
- History storage for sales: filings with an `S` line and a director, officer or 10% owner;
  all lines and owners; **no footnotes** (the flags are computed when loading). EDGAR links stay
  the way to read a footnote.

## M5 build (2026-12-12, branch `m5-sell-radar`)
- **One code path, two sides** (`src/radar/sides.py`): buy and sell events share detection,
  returns, categories and the backtest; a side names the tables (`sell_events`,
  `sell_event_members`, `sell_event_returns`), columns (`sale_pct_of_mcap`,
  `avg_holdings_sold`) and config sections (`qualifying_sale`, `sell_event`, `sell_score`, all
  starting at the buy values). Buy samples, buy config hashes and buy reports are unchanged.
- **Parser:** every code-S line gets `sale_note` at parse time (`form4.SALE_NOTES`), from its
  footnotes and the filing's remarks. Stored lines from before M5 get it from their stored
  footnotes (`classify_stored_sales`; remarks aren't stored, so only footnotes count there).
- **History:** `radar history --from 2016 --sales` (resumable per quarter, meta
  `dataset_sales_quarter:*`). Reference filings stored by M2 without footnotes are rewritten
  with the flags; an exact acceptance time already filled in is kept.
- **Sell measures:** share of holdings sold (shares sold ÷ shares held before the first sale,
  per insider, capped at 100%, averaged); `buy_overlap` flag (a buy event within 30 days,
  `sell_event.buy_overlap_days`); no offering check (sales to underwriters are excluded per
  line instead). Categories: `sale_pct`, `holdings_sold` (<10% / 10-30% / 30%+) and
  `plan_era` (before / from 2023-04) instead of the two buy-only ones.
- **Commands:** `radar sells` (same options as `radar events`), `radar detect --side sell`,
  `radar prices needed|fetch ... --sells`, `radar backtest --sample sell_...` (`--by
  holdings_sold`, `--by plan_era`, `--holdout`). Sell reports open with a note that negative
  returns vs SPY are the signal working; the holdout looks for the group that fell most.
- **Live:** added in Part D (below): poll/reconcile detect sells, and `radar live export`
  keeps the sell tables (it still empties `sell_event_returns`, a price table).

## M5 Part B real-data run (2026-12-12, `radar history --from 2016 --sales`)
- 43 quarters, about 75 minutes (mostly SEC company records for exact filing times and issuer
  data; 8,852 SEC requests at ≤5/s, no errors). Backup first: `data/radar-pre-m5-backup.sqlite`.
- **Stored:** 405,107 sale filings (56,466 of them M2 reference filings rewritten with flags),
  893,936 code-S lines: 493,080 10b5-1, 84,127 sell-to-cover, 3,459 not on the market, 134
  forced. 4,915 filings skipped (no director, officer or 10% owner). Notes set from stored
  footnotes on 25,120 older lines. Database 1.12 GB → 1.59 GB.
- **Sell events:** 45,885 (45,168 historical), 13,834 with 3+ insiders; 3,550 have a buy event
  within 30 days (`buy_overlap`). Qualifying sales 288,475 (241,945 by directors/officers).
  Excluded lines: 10b5-1 500,680, sell-to-cover 58,483, below $10k 44,900, duplicates 6,943,
  security title 4,500, non-market 3,414, stale date 2,864, no price 1,802, fund issuer
  1,770, forced 150.
- **Exact filing times** filled for 341,962 data set filings at 4,544 issuers (1 not listed).
- **Buy events after the load:** same 20,489 events; no change in insiders, totals, dates,
  score or market cap; returns rows unchanged (75,776). **But 55 buy events' `price_suspect`
  flag changed** (25 now suspect, 7 no longer, 23 only the text), 11 of them with 3+ insiders:
  the price check compares a buy with the issuer's other P/S/F prices, and more sale prices
  are now stored. Saved samples keep their event lists; a newly drawn buy sample could differ
  by these events. See Known issues 18.
- **Spot check vs EDGAR (2026-12-12):** 10 random 3+ insider sell events (seed 20261212; AMN
  2019, ECL 2020, MMC 2021, CHD 2016, NSP 2017; OFG 2026, AIR 2026, XERS 2025, ZG 2023, PAG
  2025). All 79 member lines match the filing's original XML (code, date, shares, price,
  acceptance time); none has a 10b5-1 box, a 10b5-1 footnote or a sale note there.
  `scratch/ds_probe/spotcheck.py`. Caveat: before 2023 a plan sale with no footnote can't be
  told apart (Part A: about 15%).
- **Sell sample** `sell_since2016_ins3` saved before any returns: 13,740 events at 2,656
  issuers (excluded: 32,050 under 3 insiders, 61 price suspect, 34 under $1).

## M5 Part C: sell backtest (2026-12-12, sample `sell_since2016_ins3`)
Reports: `reports/backtest_sell_since2016_ins3.md` (vs SPY, with breakdowns and holdout) and
`..._vsIWM.md`. 13,740 events, 13,562 priced (Alpaca; 658 issuers fetched now, 2 symbol errors,
16 skipped as no data or reused tickers). For sells, **negative** vs the benchmark = the signal.

| Horizon | Mean vs SPY | Median vs SPY | Beat SPY | Mean vs IWM | Beat IWM |
|---|---|---|---|---|---|
| +5 | +0.1% | +0.0% | 50% | +0.2% | 51% |
| +20 | +0.2% | +0.1% | 50% | +0.4% | 51% |
| +60 | −0.3% | −1.2% | 46% | +0.5% | 49% |
| +120 | −1.6% | −2.8% | 43% | −0.1% | 48% |

- **No short-term signal** (+5, +20 trading days: zero or slightly positive).
- **+120 vs SPY −1.6%** (beat 43%), but **vs IWM −0.1%** (beat 48%): most of the lag is the
  small/mid-cap vs S&P 500 gap of 2016–2026, not the sales. For context, buy clusters
  (`since2016_ins3`) at +120: mean −0.3%, median −5.0%, beat 42% vs SPY. So a below-50% beat
  rate is normal for these stocks; sells lag buys by about 1–1.5 points at +60/+120.
- **Breakdowns (vs SPY, +120):** every holdings-sold, CEO and sale-% group lies within noise of
  the others. `plan_era`: from 2023-04 −2.7% vs before −1.2% (intervals apart), but that is
  also the period when the S&P 500 beat most stocks (vs IWM: −0.9% vs +0.3%, within noise);
  the holdout can't test it (the split date separates the eras by construction).
- **Holdout (+60):** only `cluster_size` had a pattern: 3-insider events fell more than 5+
  (earlier −0.4% vs +0.8%; later −2.1% vs −1.4%): **confirmed**, but small, and 5+ events
  span longer windows. Six categories were sliced on this sample (the report warns).
- **My read:** as a trading signal, sell clusters add little beyond "these stocks lag the S&P
  500". As information next to buys (who is selling, how much of their stake) they are
  sound: the spot check found no misclassified lines.

## M5: sell alert rules compared (2026-12-12)
Your request: backtest the six candidate alert rules. One sample of all sell events since 2016
(`sell_since2016_ins1`, 45,383 events; 851 more issuers fetched from Alpaca), each rule a subset.
Script `scratch/ds_probe/sell_rules.py`, full tables `scratch/m5_sell_rules.md`. Negative = signal.

| Rule | Events | Last 12 mo | +120 vs SPY (90% interval) | +120 vs IWM | Beat SPY |
|---|---|---|---|---|---|
| All sell events (baseline) | 45,383 | 4,125 | −1.5% (−1.9 to −1.2) | +0.1% | 42% |
| 3+ insiders | 13,740 | 1,115 | −1.6% (−2.0 to −1.2) | −0.1% | 43% |
| 3+ insiders, $1M+ | 11,628 | 952 | −1.3% (−1.7 to −0.8) | +0.2% | 44% |
| 4+ insiders | 8,254 | 644 | −1.3% (−1.8 to −0.8) | +0.1% | 44% |
| 3+ insiders, $5M+ | 6,329 | 546 | −0.9% (−1.6 to −0.3) | +0.4% | 44% |
| 3+ insiders, sold 30%+ | 6,264 | 429 | −1.6% (−2.1 to −1.0) | −0.2% | 43% |
| $5M+, any insiders | 10,257 | 932 | −1.4% (−1.9 to −0.8) | +0.0% | 43% |

- No rule beats the baseline of all sell events: every interval overlaps it. Bigger clusters
  and bigger totals are slightly *weaker*, and at +20/+60 most rules are slightly positive.
- Strongest by a hair: "3+ insiders, sold 30%+" and "3+ insiders" (−1.6%); the same in both
  halves of the period (before/from 2022-08-09: −0.7%/−3.7% and −0.8%/−3.3% vs SPY).
- Against small caps (IWM) every rule is within ±0.4%: no rule picks stocks that do worse.
- All horizons (vs SPY, mean): baseline −0.1% / −0.4% / −0.8% / −1.5% at +5/+20/+60/+120;
  "3+ insiders" +0.1% / +0.2% / −0.3% / −1.6%; "3+, sold 30%+" +0.2% / +0.4% / −0.3% / −1.6%;
  "3+, $5M+" +0.3% / +0.6% / +0.2% / −0.9%. Up to +60 the baseline's interval lies *below*
  every cluster rule's: in the short run the filters remove the stocks that fall, not add them.

## M5 Part D: live sell alerts (built 2026-12-12, not deployed)
- **Rules (your choice, 2026-12-12; config `sell_alerts`):** 🔴 **Conviction sell** = 3+
  directors/officers who sold on average 30%+ of their holdings; **Big sell** = $5M+ by 1–2
  insiders (3+ is the conviction alert's ground, so the two rarely overlap). Excluded:
  `price_suspect`, `sub_dollar`. Same machinery as buy alerts: never twice, "grew" when an
  insider joins or a label is gained, 72-hour age limit, and a baseline on the first run (sell
  alerts keep their own start time, `sell_alerts_started_at`, so going live sends no backlog).
- **Separate bot:** `TELEGRAM_SELL_BOT_TOKEN`, plus `TELEGRAM_SELL_CHAT_ID` (or, if unset,
  `TELEGRAM_CHAT_ID`). Without the sell token, sell alerts are printed only (dry run); they
  never go to the buy bot. `radar alerts test --sells`. Health alerts stay on the buy bot.
- **Digest:** `radar digest` also sends a "sells digest" to the sell bot (sell alerts in the
  last 24 hours, top 10 active sell events); the buy digest is unchanged.
- **Live jobs:** poll and reconcile count new S lines and run sell detection (0.8 s on the
  live database) and sell alerts after the buy ones. `alerts.side` (buy | sell) added.
- **Plausibility cap (both sides):** `data_checks.max_plausible_event_usd` = $10B; an event
  over it is `price_suspect`. The largest real event since 2016 is $8.5B (TSLA 2022). Newly
  flagged: 15 buy and 11 sell events, all typos (SPPL $67B, HYEX $307,763B, ...); 5 of the
  buy events have 3+ insiders. Changes the backtest config hash: old samples' reports now say
  the config changed (their event lists stay frozen).
- **Slim live DB** keeps sell events and members (prices still stripped): 18.1 → 19.0 MB
  gzipped (+0.9 MB) in a fresh export.
- **Older sale lines lack sale notes** in the `data`-branch DB (parsed before M5, footnotes
  trimmed): 12,232 S lines from the last 45 days. `radar live sale-notes --source
  data/radar.sqlite` copies notes from the full DB, then re-fetches the rest from EDGAR. Dry
  run on a copy of the 2026-12-11 data DB: 1,199 copied, 596 filings re-fetched (596 SEC
  requests, 0 failures), 120 more notes.
- **Expected volume:** ~16 sell alerts a week on average (815 in the last 12 months), but
  seasonal: ~25/week in November, ~8/week in September; a dry run for 2026-12-08..11 gave 34
  (a post-earnings selling week).
- **Deploy steps (when you say go):** (1) create the sell bot with @BotFather, send it a
  message; (2) add `TELEGRAM_SELL_BOT_TOKEN` (and `TELEGRAM_SELL_CHAT_ID` if the chat differs)
  to `.env` and GitHub Secrets; `radar alerts test --sells`; (3) merge the branch;
  (4) `scripts/data_branch.sh pull`, `RADAR_DB=data/live.sqlite radar live sale-notes --source
  data/radar.sqlite`, `radar detect --side sell` on it, `scripts/data_branch.sh push`. The
  workflows already pass the two secrets.

## Known issues / open questions for you
1. **One person under two CIKs** ("Klein Gal Nir" / "Klein Nir", identical buys) counts as
   two insiders. A name-based merge is possible but risky; not done.
2. **Pairs of people with identical buys on several dates** (Cumming/Steinberg,
   Rosenthal/Cohen, Wlezien/Press): likely one shared holding reported by both, but it
   could be coordinated buying. Both count today. Options: count once, or flag it.
3. Clusters near the start of the backfill window may be missing earlier buys (backfill
   started 2026-10-23).
4. `scripts/m0_fetch.py` is the M0 probe helper. It can be deleted.
5. Standard BioTools (LAB) buys at about $23 are flagged as a suspect price, because other
   filings two weeks earlier show about $0.61. This could be a reverse split rather than a
   typo; it's left flagged for you to check.

6. ~~Exact acceptance times for history~~: approved and built 2026-12-07 (see above).
7. ~~Data set prices rounded to 2 decimals~~: accepted by you 2026-12-07. Data set rows have
   `source = dataset`; a backtest can exclude sub-$1 events.
8. **Gap Oct 1–22, 2026:** not in any data set yet (2026 Q4 comes in early January). Either
   run `radar backfill --days 70` (about 15 more index days) or accept the gap for now.
9. **Database size:** with history, `data/radar.sqlite` is 568 MB.
   This is fine locally, but it is above GitHub's 100 MB file limit for the M3 `data` branch
   (see Later).
10. ~~A buy dated after its filing date~~: excluded since 2026-12-07 (39 buys in all data).
11. ~~Total value entered as the price~~: `price_suspect` extended 2026-12-07 (see
    Decisions). 3 events above $1B are still unflagged: SNEY 2016 ($553 per share, no
    reference prices), BNKL 2021 ($338,904 per share, but the estimated market cap stays below
    $5T), SVRE 2026 (implausible share count). Backtests should exclude flagged events, and
    can also cap total value.

12. **Check nasdaq.com split adjustment** with your first CSV of a stock that split (see
    Decisions, M2 Part B). If the file is unadjusted, the import's jump warning will show.

13. **M3 setup: done 2026-12-10.** Telegram bot and `radar alerts test` (you); Actions secrets
    `SEC_USER_AGENT`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` (you); `data` branch seeded,
    workflows enabled and each run once by hand (me). See "M3 go-live" under Done.
14. **Before going public (deferred by you 2026-12-08 until M3 works; the repo stays private
    until the tool is finished, 2026-12-09):** the closed PR #1 still
    references the old commits with your Gmail address. Options: ask GitHub Support to delete
    PR #1 (keeps this repo), or push the clean branches to a new repo. **Resolved 2026-12-14:**
    this public repository is a fresh copy (new history, synthetic Alpaca test fixtures).
15. **Public repos:** GitHub disables scheduled workflows after 60 days without repository
    activity and emails a warning first; re-enabling is one click. Whether the bot's data
    pushes count as activity is unclear; check if it happens.
16. **SEC's daily indexes stop at 2026-12-04** (last checked 2026-12-10 21:30 UTC). The live DB
    had a gap from Monday 2026-12-07 11:00 UTC to 12-08 02:58 UTC; the feed no longer reached
    back that far at seeding. **Filled 2026-12-11** from the 2026-12-08 dry-run copy
    (`scratch/live.sqlite`, same schema and parser): 578 filings (474 on 12-07, 104 on 12-08),
    956 lines, 136 P lines, copied as parsed and re-detected offline; a dry run of the alert
    step gave 9 silent baselines and no stale alerts. Pushed before any newer poll ran. The
    nightly reconcile still checks those days against SEC's index once it is published.
    Correction: an earlier note called 12-05 incomplete; that was a Saturday in UTC, and its
    81 filings are Friday evening ET.
17. **GitHub's scheduler is unreliable here.** On 2026-12-10, from re-enabling (14:50 UTC) to
    21:26 UTC, 26 polls were due and none started; `nightly` (05:05 and 06:05 UTC on 12-11)
    didn't start either. Manual runs work. Changing `3-59/15` to `3,18,33,48` (20:25 UTC)
    wasn't the cause. Scheduled polls then started on their own on 12-11 (10:30 and 14:54
    UTC), still only about 1 in 10 of those due. Ruled out: workflow disabled, Actions off,
    wrong default branch, an open GitHub incident. **Decided 2026-12-11 (you):** start both
    workflows from cron-job.org (`docs/SCHEDULER.md`). The `schedule:` blocks stay until
    those jobs work, then come out (otherwise polls run twice). The `no_poll` health alert
    runs inside the jobs, so it can't report that nothing runs; cron-job.org's failure emails
    cover the trigger side. **Set up 2026-12-12:** fine-grained token `insider-radar-cron`
    (insider-radar only, Actions read/write, expires 2027-03-12, regenerated once that day)
    and both cron-job.org jobs (poll `3,18,33,48 6-22 * * 1-5` New York; nightly `5 7 * * *`
    Stockholm; email after 2 / 1 failures and on recovery). cron-job.org's Test run fails its
    bot check in the app's browser pane, so the token was checked with curl instead (204,
    poll run 2026-12-12T13:20Z succeeded). First real calls: nightly 2026-12-13 06:05 UTC,
    poll Monday 2026-12-14 11:03 UTC.
18. **Sale prices change some buy events' `price_suspect` flag** (M5, 2026-12-12): 55 of
    20,489 after the sales load (see "M5 Part B real-data run"). Mostly more reference prices;
    a few look worse (a $50,000 typo'd buy no longer flagged because the same issuer also
    reported sales at such prices). Your call: accept, or compare buys only with P/F lines
    plus sales from filings already stored before M5.
19. **Typo'd prices without reference prices slip through on sells too** (M5): `radar sells`
    ranks SIMPPLE (SPPL, 3 insiders, 2026-11-04) at **$67B** sold, 5% of an equally inflated
    market-cap estimate; no other Form 4 prices exist to flag it. Same gap as for buys. For the
    gate: a plausibility cap (e.g. total over $X billion = `price_suspect`) would catch it.
    **Fixed in Part D:** $10B cap, both sides.

## Later
- From Part D (2026-12-07):
  - Sector, exchange and issuer type are today's. A point-in-time SIC would need old company
    records (not in the submissions JSON).
  - A breakdown run takes about 8 seconds per category on `since2016_ins3` (pure-Python
    bootstrap, 10,000 resamples). Fine now; numpy would speed it up if samples grow.
- From the all-events fetch (2026-12-07): AXIA Energia (CIK 1439124) files with the Brazilian
  ticker AXIA3, which Alpaca rejects (HTTP 400); its US ADR ticker would need an override.
- From the full Alpaca fetch (2026-12-07):
  - Try older filing tickers too when the newest one's series doesn't cover the issuer's
    events (Mallinckrodt: MNKTQ vs MNK).
  - Show a real ticker in reports when filings write "NONE" (Keenova Therapeutics).
- From the Finviz comparison (2026-12-07):
  - **ADS price typos escape `price_suspect`** when the issuer has no other ADS lines.
    Example: Loma Negra (LOMA) 0002022936-26-000021 reports ADSs at "$90,900", probably a
    decimal-separator mix-up for ~$9.09. Our event shows $31.4M with no flag. Finviz shows
    $9.09, so it seems to normalize prices, likely against market data, which we don't
    download.
  - Per-insider history (all buys by one owner CIK, as Finviz links each owner) for the M4
    dashboard.
  - M3 poll interval: Finviz listed a filing about 16 minutes after acceptance. Our planned
    30 minutes is fine for cluster alerts; 15 minutes would cost about twice the Actions
    minutes.
- M3 storage: history makes the database bigger than GitHub's 100 MB file limit. Options:
  commit a gzipped copy, keep history in a separate file that stays local, or move to
  PostgreSQL. Decide at M3.
- Possible commercial product (2026-12-07, your idea):
  - keep SQL portable now: standard SQL, no new SQLite-only features;
  - move to PostgreSQL when there are several users, accounts or an API. Events can be
    rebuilt from the stored filings;
  - a product needs licensed price data (free price CSVs usually forbid commercial use);
  - serve users from our own database, never the SEC once per user request;
  - get legal advice on investment-recommendation rules (EU MAR/MiFID, US adviser rules)
    before charging money.
- Texas Stock Exchange (`TXSE`) appears in `exchanges`. Include it in any listed-exchange list.
- Name normalization for owners with several CIKs (see known issue 1).
- Better offering detection: check whether the issuer filed an offering prospectus (424B*)
  or 8-K around the buy date. Today's hints miss some, e.g. Kymera's $625M at $150.37.
