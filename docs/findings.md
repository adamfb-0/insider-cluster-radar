# M0 findings — Gate 0

_Checked against live EDGAR on 2026-12-06 (a Sunday, so the feed was static and
held Thu 2026-12-03 and Fri 2026-12-04). Probe helper: `scripts/m0_fetch.py`._

## 1. Full submission file — CONFIRMED

`https://www.sec.gov/Archives/edgar/data/{cik}/{acc_no_dashes}/{acc}.txt` works with
**either** the issuer CIK or the reporting-owner CIK in the path.

- 20/20 sampled filings (and all of the 2-day bulk sample, see §6) contain one
  `<XML>…<ownershipDocument>…</XML>` block.
- 20/20 headers contain `<ACCEPTANCE-DATETIME>YYYYMMDDHHMMSS`.
- **The acceptance time has no time zone; it is US Eastern** (the feed shows the
  same instant as `…-05:00`). Convert with `zoneinfo("America/New_York")` to UTC, so
  DST is handled.
- Header also gives `CONFORMED SUBMISSION TYPE` (4 / 4/A), `FILED AS OF DATE`,
  `CONFORMED PERIOD OF REPORT`, and the issuer's SIC code (`STANDARD INDUSTRIAL
  CLASSIFICATION: RETAIL-EATING PLACES [5812]`).
- Filings accepted up to 22:00 ET keep that day's filing date (e.g. accepted
  21:55:04 → filed 2026-12-04).

**One request per filing is enough.**

## 2. XML fields — CONFIRMED (schema `X0609`)

All paths are relative to `/ownershipDocument`.

| Field | Path |
|---|---|
| Schema / document type | `schemaVersion` (`X0609`), `documentType` (`4`, `4/A`) |
| Period of report | `periodOfReport` |
| Issuer | `issuer/issuerCik`, `issuer/issuerName`, `issuer/issuerTradingSymbol` |
| Foreign symbol (new) | `issuer/issuerForeignTradingSymbol` (present, usually empty) |
| Owner (repeats) | `reportingOwner/reportingOwnerId/rptOwnerCik`, `…/rptOwnerName` |
| Relationship | `reportingOwner/reportingOwnerRelationship/isDirector`, `isOfficer`, `officerTitle`, `isTenPercentOwner`, `isOther`, `otherText` |
| 10b5-1 box | `aff10b5One` (filing level, see §3) |
| Non-derivative txn (repeats) | `nonDerivativeTable/nonDerivativeTransaction` |
| – security | `securityTitle/value` |
| – date | `transactionDate/value`, optional `deemedExecutionDate/value` |
| – code | `transactionCoding/transactionCode`, `transactionFormType`, `equitySwapInvolved` |
| – shares / price / A-D | `transactionAmounts/transactionShares/value`, `transactionPricePerShare/value`, `transactionAcquiredDisposedCode/value` |
| – after | `postTransactionAmounts/sharesOwnedFollowingTransaction/value` |
| – ownership | `ownershipNature/directOrIndirectOwnership/value` (D/I), `natureOfOwnership/value` |
| Footnote refs | `footnoteId/@id` can sit under almost any field above (price, shares, after, code, ownership) |
| Footnotes | `footnotes/footnote[@id]` text; also free-text `remarks` |
| Holdings rows | `nonDerivativeTable/nonDerivativeHolding` (no transaction; ignore for buys) |
| Other | `notSubjectToSection16`, `transactionTimeliness`, `ownerSignature` |

Parser notes:
- **Booleans come as `true`/`false` and as `1`/`0`**; some relationship flags are
  omitted entirely (treat missing as false).
- A field may carry a `footnoteId` **instead of** a `value` (seen on price).
- `transactionPricePerShare` is present but has no `value` on some lines.

## 3. 10b5-1 flag — CONFIRMED, with a catch

- Element: `/ownershipDocument/aff10b5One`, present in all 1,714 sampled filings.
  Values seen: `0` (1,054), `false` (368), `1` (215), `true` (77).
- **It is one flag per filing, not per transaction.** The form wording is "a
  transaction was made pursuant to…". In a mixed filing (e.g. BJRI: option exercise
  `M` + sale `S`, box checked) it doesn't say which line it covers.
- Purchases under 10b5-1 plans are real: 19 of 227 P lines (8%) sat in filings
  with the box checked. 6 of those 7 filings contained only P lines (e.g. Atlassian,
  where a footnote says "pursuant to a Rule 10b5-1 trading plan adopted … August 9, 2026").
- **The box and the footnotes disagree sometimes:** 3 filings have the box
  unchecked while a footnote says the trades were under a 10b5-1 plan.
- **Footnote search needs negation handling:** one P filing says "pursuant to a
  **non-Rule 10b5-1** trading arrangement". A plain `"10b5-1" in text` would
  wrongly flag it. This matters for the M2 footnote method too.

## 6. Edge cases and fixtures

Bulk sample: every Form 4/4A in the feed (1,714 filings, 2026-12-03/04), all
fetched and parsed with 0 failures, all schema `X0609`. Transaction codes on
non-derivative lines: S 1,203 · M 510 · F 446 · A 334 · **P 227** (132 filings,
102 issuers) · G 115 · J 109 · D 92 · C 14 · I 6. 4/A: 20 filings. Joint: 31.

Fixtures saved in `tests/fixtures/` (15 files, index in `tests/fixtures/README.md`):

| Case | Example |
|---|---|
| Joint filing, several owners | Claritev (8 Ares entities, all 10% owners, P); Playboy (4 entities, director + 10%, 3 P lines) |
| 4/A amendment | NextTrip 4/A + its original; GMR Solutions 4/A without P |
| Weighted-average price footnote | NeOnc (price value given + "weighted average" footnote with range) |
| Price only in a footnote | Greenbacker: P line with **no price value**, only a footnote |
| Code P | Circle8 (plain officer purchase) plus most of the above |
| Foreign private issuer insider | Cresud (P in local "Common Shares" at $0.82–0.87; ticker CRESY is the ADS), Butterfield (P), Sony (no P) |
| 10b5-1 box on purchases | Atlassian (only P), Lee Enterprises (A + P) |
| 10b5-1 box on a sale | BJRI (M + S) |
| Non-traded fund/REIT P | BREIT (`issuerTradingSymbol` = `NONE`) |

What the edge cases showed:
- **Joint filings:** every owner is listed with its own relationship flags; the
  transaction lines appear once. Most joint P filings in the sample are
  fund/entity 10% owners, not directors/officers.
- **4/A amendments carry `dateOfOriginalSubmission`** and may restate the whole
  filing. **The NextTrip 4/A changes the code itself:** the original had both lines
  as `S`/`A`, the amendment `P`/`A` ("solely to correct an administrative error in
  the Transaction Codes"). The plan's dedupe key (issuer, owner, date, **code**,
  shares, price) would not match them, but matching without the code would.
- **Code P isn't always open market.** NextTrip's "P" is units issued by the
  company in a private placement (footnote: "The Reporting Person was issued …
  units"). Several insiders joining one placement at one price would look like a
  cluster.
- **Weighted-average prices are common:** 62 of 227 P lines (27%) give a price
  value **and** a footnote saying it's a weighted average over a range. A price
  that exists **only** in a footnote happened once in 227 (and that one is a
  non-traded LLC).
- **Non-traded funds and REITs file P:** 10 of 132 P filings are non-traded REITs,
  interval funds or BDCs (BREIT, Hamilton Lane, Fidelity Core Real Estate, Calamos
  Aksia…). Their tickers are `NONE` or `N/A`, or a mutual-fund symbol (`PAISX`), and
  titles look like "Class I Common Shares of Beneficial Interest". These need to be
  excluded or they'll produce junk clusters.
- **Foreign private issuers now file:** Honda, Sony, Li Auto, Hesai, Vista, Vesta,
  Cresud, IRSA and Butterfield are all in two days. `issuerForeignTradingSymbol` is
  filled for many (`TSE: 7267`, `HKEX:2525`, `6758`) but isn't a reliable FPI
  test (Anteris, a Delaware company, fills it too). FPI insiders may buy **ordinary
  shares on the home market while the US ticker is an ADS**, so price and share
  counts can be in different units from the US ticker.

## 4. Live Atom feed

`https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=4&owner=include&count=100&output=atom`

- **Max `count` = 100.** `count=200` returns HTTP 400.
- **Paging:** `&start=N` (offset in rows). Stable on a static feed. On a live feed,
  new rows push older ones down, so a page can repeat rows but doesn't skip any.
  Dedupe by accession.
- **Depth:** the last non-empty page started at `start=5000` (5,096 rows), reaching
  back to 06:00 ET on the previous business day. So the feed holds roughly **the
  current and the previous business day**. It's plenty for a 30-minute poller,
  and the daily index is the safety net.
- **`type=4` is a prefix filter:** pages also contain `424B2`, `485BXT`, `497`,
  `40-F` and similar. **Keep only `<category term>` = `4` or `4/A`** (4/A is
  included in `type=4`).
- **Each filing appears at least twice:** one row with `(Issuer)` and one per
  reporting owner `(Reporting)` (joint filings: up to 10 rows). In 2 days there
  were 3,526 Form 4/4A rows and 1,714 unique accessions.
- **`<updated>` equals `ACCEPTANCE-DATETIME`** (with ET offset) in 20/20 checked.
  `<summary>` gives `Filed:` date and `AccNo`. `<id>` ends in the accession number.
- The entry link's CIK can be the owner's or the issuer's; both work in the
  `.txt` URL.

## 5. Daily index

`https://www.sec.gov/Archives/edgar/daily-index/{YYYY}/QTR{n}/form.{YYYYMMDD}.idx`

- Fixed-width text: header block, then `Form Type | Company Name | CIK | Date Filed
  | File Name` (`edgar/data/{cik}/{accession}.txt`). Parse by splitting on 2+ spaces
  from the right; the File Name gives the accession.
- **One line per filer** (issuer and each owner), so **dedupe by accession**
  (Dec 4: 1,087 lines → 526 accessions; up to 9 lines for one joint filing).
- Form types `4` and `4/A` both appear; match the form column exactly.
- **Published at about 22:00–22:05 ET the same day** (`index.json` last-modified:
  Dec 1 22:01:50, Dec 2 22:05:26, Dec 3 22:02:01, Dec 4 22:02:32). It includes
  filings accepted up to 22:00 ET. The planned 06:15 UTC nightly reconciliation
  (01:15 ET, or 02:15 ET in winter) runs after it's out.
- **Feed vs index match exactly:** Dec 3 1,188 = 1,188 and Dec 4 526 = 526 accessions,
  with none missing either way.
- The directory listing `…/QTR{n}/index.json` gives each file's last-modified time.
  Use it to tell whether a day's index is published yet.

## 7. Shares outstanding (XBRL)

`https://data.sec.gov/api/xbrl/companyconcept/CIK##########/dei/EntityCommonStockSharesOutstanding.json`

- Shape: `units.shares[]` with `end` (as-of date), `val`, `accn`, `fy`, `fp`,
  `form`, **`filed` (the filing date; use this for point-in-time)**, `frame`.
- The same `end` can appear with different values in later filings (Cresud:
  2025-10-14 → 614M filed 2025, 709M filed 2026). Point-in-time rule: pick the
  row with the latest `filed` strictly before `available_at`.
- `fy` isn't reliable (BJRI shows `fy 2023` on a 2026 10-K). Don't use it.
- **Coverage across the 102 issuers with a P in the sample:**

  | Issuer type | Fresh (filed ≤ 15 months ago) | Stale | Missing (404) |
  |---|---|---|---|
  | US operating (79) | 69 (87%) | 2 | 8 (10%) |
  | Foreign private issuer (14) | 7 | 1 | 6 |
  | Fund / non-traded (9) | 0 | 0 | 9 |

- **Several share classes:** this endpoint returns only non-dimensional facts, so
  multi-class companies usually come back **404** (e.g. Atlassian, which only has
  `EntityPublicFloat` under dei).
- **Stale values are dangerous:** Sony's latest dei value is from 2019 (1.26B
  shares), before a 5:1 split. Its IFRS `NumberOfSharesOutstanding` for 2025 is
  6.15B. Honda's latest is from 2020.
- FPI share counts are in **ordinary shares** (Uxin: 62.7 billion weighted). If an
  insider bought ADSs, shares × ADS price overstates market cap by the ADS ratio.
- Junk exists: BREIT's only value is 20,000 shares (2016).

## 8. Company record

`https://data.sec.gov/submissions/CIK##########.json`

- **SIC:** `sic` (string code), `sicDescription`. The `.txt` header has it too.
- **Filer category:** `category`, which can hold several values joined by `<br>`
  (e.g. `Non-accelerated filer<br>Smaller reporting company`).
- **Exchanges:** `exchanges` (list, e.g. `["NYSE","OTC"]`; can be empty or contain
  `null`; `TXSE` seen), with matching `tickers`.
- **No explicit foreign-private-issuer field.** Derive it: **the issuer files
  `20-F` or `40-F`** (also `6-K`) in `filings.recent.form`. `entityType` is
  `other` for the FPIs checked versus `operating` for US companies, but it isn't
  documented as an FPI flag. `stateOfIncorporation` is blank for some (Honda,
  Atlassian) and isn't usable.
- Other useful fields: `tickers`, `stateOfIncorporation`, `fiscalYearEnd`,
  `entityType`, `insiderTransactionForIssuerExists`, `formerNames`.
- `filings.recent` holds about the last 1,000 filings with `acceptanceDateTime` in
  **real UTC** (`…Z`); the `.txt` header and feed are in **ET**. Both agree once
  converted.
- Funds can be told apart by `N-` form types (N-CSR, N-2, N-CEN) and no 10-K/20-F.

## Proposed plan changes (need your OK before M1)

1. **4/A dedupe:** match an amendment to its original by issuer + owner +
   `dateOfOriginalSubmission`. Within that, match lines on (date, shares, price)
   **without** the code. Matched lines are replaced by the 4/A version; unmatched
   4/A lines are added.
2. **10b5-1 per transaction:** a P line is `is_10b5_1` if the filing's box is
   checked (`method = checkbox`, conservative for mixed filings, 1 of 132 here) **or**
   a footnote on that line affirmatively says 10b5-1 (`method = footnote`),
   ignoring "non-Rule 10b5-1" or "not pursuant to".
3. **`price_in_footnote` → split into two flags:** `price_from_footnote` (no price
   value; rare) and `price_is_weighted_avg` (27% of P lines; price is fine, only
   informational).
4. **Exclude non-traded issuers** from qualifying buys: no usable ticker (`NONE`,
   `N/A`, empty, or not in the SEC ticker map), fund issuers (N- forms, no
   10-K/20-F), and share-class titles like "Class I/S/D/T/Y … Shares" or "beneficial
   interest". OTC-listed operating companies stay in. Exclusions are counted in the
   run summary.
5. **Possible private placement flag** (shown, not excluded): all insiders
   buying on the same day at the same price, or footnotes mentioning
   placement/units/subscription/"issued". The score and alerts show the flag.
6. **Market-cap estimate rules:**
   - shares outstanding from dei, then fall back to `us-gaap:CommonStockSharesOutstanding`,
     then `ifrs-full:NumberOfSharesOutstanding`, recording which source was used;
   - "unknown" if the value was filed more than 15 months before `available_at`;
   - "unknown" for FPIs when the purchased security is an ADS, or the title differs
     from the class the share count covers.
7. **Foreign private issuer status** = files 20-F/40-F (from the company record),
   not a field.
8. **Time zones:** convert `.txt`/feed acceptance times from America/New_York to
   UTC; data.sec.gov times are already UTC.
9. **Feed poller:** filter `category term` ∈ {`4`, `4/A`} exactly (`type=4` also
   returns 424B2, 485BXT, 40-F and similar). Max `count=100`.

## Addendum (M1, 2026-12-06)

- **sec.gov returns HTTP 403, not 404, for a file that doesn't exist** (e.g.
  `form.20261111.idx` on Veterans Day, or any weekend date). The backfill uses the
  quarter's `index.json` listing to pick existing days, and treats a single 403 as a
  failure of that URL only.
- Real 45-day run: 16,424 Form 4/4A, 0 parse failures. See `docs/STATUS.md`.

## M2 Part A: Insider Transactions Data Sets (checked 2026-12-07)

Page: `https://www.sec.gov/data-research/sec-markets-data/insider-transactions-data-sets`
(lists 2006 Q1 – 2026 Q3). Readme: `https://www.sec.gov/files/insider_transactions_readme.pdf`.
Checked against 2016 Q1, 2023 Q2 and 2026 Q3, plus 35 P filings from 2026 Q3 fetched as
`.txt` and parsed with `form4.py` for a field-by-field comparison.

**Files and format**
- One zip per quarter, 8–14 MB. Two URL prefixes are in use
  (`/files/structureddata/…` up to 2026 Q1, `/files/datastandardsinnovation/…` from 2026 Q2),
  so the loader takes the zip links from the page instead of building URLs.
- 8 tab-separated UTF-8 files: SUBMISSION, REPORTINGOWNER, NONDERIV_TRANS, NONDERIV_HOLDING,
  DERIV_TRANS, DERIV_HOLDING, FOOTNOTES, OWNER_SIGNATURE. Columns are identical in all three
  quarters, except `SUBMISSION.AFF10B5ONE`, which exists only in files re-extracted since
  July 2025 (2023 onward). 2016 Q1 is a 2022 extract without it.
- A field containing `"` is CSV-quoted with doubled quotes (`""ESPP""`). No field contains a
  tab or line break: plain tab splitting and Python's `csv` reader (tab delimiter) give the
  same row counts. Use `csv`, which removes the quoting.
- Dates are `DD-MON-YYYY` (`31-JUL-2026`).
- Every quarter covers Forms 3, 3/A, 4, 4/A, 5, 5/A. Filings made after 17:30 ET on a
  quarter's last business day are in the next quarter's file.

**Field mapping (35/35 filings, 67/67 lines checked)**
- `ACCESSION_NUMBER` matches the EDGAR accession. No duplicates within a quarter.
- **Line order:** sorting `NONDERIV_TRANS_SK` within an accession gives the XML line order
  (code, date, shares, title all match). `line_no` = rank of the SK, so 4/A matching works
  the same for both sources.
- Code, A/D, date, title, D/I, ticker, filing date, 10b5-1 box, owner CIKs: all identical.
- **Footnote IDs:** the `*_FN` columns hold `F1` or `F1, F2`. Their union per line equals the
  set of footnote IDs `form4.py` attaches to that line (67/67), including the code's footnote.
- **Relationship** is one text field: `Director,Officer`, `TenPercentOwner`, … Older files
  drop the comma before `Other` (`TenPercentOwnerOther`), so match each word as a substring.
  `RPTOWNER_TITLE` equals `officerTitle`.
- **Prices and shares are rounded to 2 decimals** (`0.1752` → `0.18`, `208.9169` → `208.92`,
  `38.9563` shares → `38.96`). Above $1 the error is ≤ 0.5%. In 2026 Q3, 591 of 5,183 P lines
  (11%) are under $1, 128 under $0.10, and 18 show `0.00` (treated as no price).
- AFF10B5ONE values: `0`, `1`, `false`, `true`; filled for every Form 4 from April 2023,
  empty before.

**Acceptance time / `available_at`**
- The data sets have **no acceptance time**, only `FILING_DATE` (a day).
- **`FILING_DATE` 22:00 ET is an upper bound** on acceptance: in the M1 data, 16,422 of 16,423
  filings were accepted on their filing date before 22:00 ET (Form 4s accepted until 22:00 keep
  that day's date). The one exception was accepted 17 days **after** its filing date
  (0001999371-26-024599, filed 2026-10-19, accepted 2026-11-05): an EDGAR filing-date
  adjustment. With the 22:00 rule it would look public 17 days too early.
- The 22:00 rule delays entry for filings public before the close: 22% of all M1 filings and
  **38% of P filings** were accepted before 16:00 ET on the filing date; 127 of 365 M1 buy
  events qualified before the close. For those, the backtest entry would be one trading day
  late.
- **Exact times are available cheaply:** `data.sec.gov/submissions/CIK##########.json` (the
  company record, which Part D fetches anyway) lists the issuer's Form 3/4/5 filings with
  `acceptanceDateTime`. It is real UTC (`2026-09-16T19:54:56.000Z` = header `20260916155456`
  ET; 3/3 matched). `filings.recent` holds the latest ~1,000 filings; older ones are in
  `filings.files` pages back to 2008 (one request each).

**Overlap with the daily-index backfill**
- No real overlap exists yet: the newest data set ends 2026-09-30 and the backfill starts
  2026-10-23. The 2026 Q4 file should appear in early January 2027. Oct 1–22, 2026 is
  covered by neither.

**Volume (what detection needs)**
- A quarter has 34k–62k Form 4/4A filings and 60k–94k non-derivative lines; footnotes are
  25–34 MB of text. Storing everything for 43 quarters would be several GB.
- Detection needs much less: filings with a P line (3.2k–5.7k per quarter) with all their
  lines, owners and footnotes; all 4/A filings (0.6k–1.6k); and S/F lines at issuers that have
  a P line, for the `price_suspect` reference (3k–8k lines).
