# Form 4 fixtures (M0)

Real SEC full submission files (public domain), fetched 2026-12-06.

| File | Accession | Issuer | Why |
|---|---|---|---|
| `joint_p_ten_pct_owners_8__0001104659-26-134821.txt` | 0001104659-26-134821 | Claritev Corp | joint p ten pct owners 8 |
| `joint_p_director_entities__0001012975-26-001142.txt` | 0001012975-26-001142 | Playboy, Inc. | joint p director entities |
| `amend_4a_code_s_to_p__0001493152-26-055246.txt` | 0001493152-26-055246 | NextTrip, Inc. | amend 4a code s to p |
| `amend_original_coded_s__0001493152-26-055064.txt` | 0001493152-26-055064 | NextTrip, Inc. | amend original coded s |
| `p_weighted_avg_price_footnote__0001213900-26-126988.txt` | 0001213900-26-126988 | NEONC TECHNOLOGIES HOLDINGS, INC. | p weighted avg price footnote |
| `p_price_missing_footnote_only__0001753926-26-002327.txt` | 0001753926-26-002327 | Greenbacker Renewable Energy Co LLC | p price missing footnote only |
| `p_with_10b5_1_box_atlassian__0001666120-26-000048.txt` | 0001666120-26-000048 | Atlassian Corp | p with 10b5 1 box atlassian |
| `p_and_a_with_10b5_1_box__0001183010-26-000074.txt` | 0001183010-26-000074 | LEE ENTERPRISES, Inc | p and a with 10b5 1 box |
| `fpi_p_common_shares_cresud__0002119764-26-000044.txt` | 0002119764-26-000044 | CRESUD INC | fpi p common shares cresud |
| `fpi_p_butterfield__0001653242-26-000171.txt` | 0001653242-26-000171 | Bank of N.T. Butterfield & Son Ltd | fpi p butterfield |
| `fpi_sony_no_p__0001193125-26-486313.txt` | 0001193125-26-486313 | Sony Group Corp | fpi sony no p |
| `nontraded_reit_p_breit__0001770754-26-000006.txt` | 0001770754-26-000006 | Blackstone Real Estate Income Trust, Inc. | nontraded reit p breit |
| `sale_10b5_1_box_mixed_m_s__0001193125-26-488720.txt` | 0001193125-26-488720 | BJs RESTAURANTS INC | sale 10b5 1 box mixed m s |
| `p_officer_plain__0001213900-26-126999.txt` | 0001213900-26-126999 | CIRCLE8 GROUP INC | p officer plain |
| `amend_4a_no_p__0001104659-26-134843.txt` | 0001104659-26-134843 | GMR Solutions Inc. | amend 4a no p |

## M2 Part A: Insider Transactions Data Sets

Real rows copied verbatim from the SEC quarterly data sets (header + selected accessions),
used by `tests/test_history.py`:

| Folder | Accessions | Why |
|---|---|---|
| `dataset_2026q3/` | 0001536588-26-000023 (JCTC) | 4 P lines with prices rounded to 2 decimals |
| | 0001213900-26-100498 (AXIA) | footnotes containing quotes (CSV-quoted); P and S lines |
| | 0001493152-26-036583 (OKYO) | 4/A with a P line |
| | 0001213900-26-095244 (AXIA) | S-only filing at a P issuer: stored as reference |
| | 0001786299-26-000009 (DBX) | S-only filing elsewhere: skipped |
| | 0000947871-26-000739 (TPG) | Form 3: skipped |
| | 0001437749-26-029357 (OVLY) | P with the 10b5-1 box checked |
| `dataset_2016q1/` | 0001179110-16-022400 | relationship written `DirectorOther`; 10b5-1 in a footnote; no AFF10B5ONE column |
| | 0001104659-16-109064 | joint filing, 6 owners (1 director) |

| `dataset_2024q2_sales/` (M5) | 0001127602-24-017915, -018360, -018358, -018817 (PODD) | 3 insiders' discretionary sales 2024-06-04..06-14: a real cluster sell |
| | 0000950170-24-079190 (CLSK) | sale with the 10b5-1 box checked |
| | 0001104659-24-076442 (CKPT) | sell-to-cover footnote; a G line too |
| | 0000950170-24-076820 (LSEA) | director and 10% owner; sales by a holder entity |
| | 0001127602-24-019346 (ALTR) | 10% owner only: stored, not counted |
| | 0001864991-24-000011 (SEZL) | owner "Other" only: not stored |

The original `.txt` of the first two 2026 Q3 filings are saved as
`ds_compare_rounded_prices__…` and `ds_compare_quoted_footnotes__…` to check that both
sources give the same rows.

# Alpaca daily bars fixtures (2026-12-07)

Real responses from Alpaca's `/v2/stocks/{symbol}/bars` (`timeframe=1Day`, `adjustment=split`,
`feed=sip`), saved by `radar prices probe` and trimmed to a few bars. Personal use only.

| File | Why |
|---|---|
| `alpaca_bars_synthetic_split__2024-06.json` | Synthetic bars in Alpaca's response shape around a split date: adjusted, no jump; EDT timestamps (no real market data is published) |
| `alpaca_bars_synthetic_acquired__2026-05.json` | Synthetic last bars of an acquired stock (last bar has volume 0) |

## M3: live Atom feed

| File | Why |
|---|---|
| `atom_getcurrent_type4__2026-12-08.xml` | One real page (`start=0`, `count=100`) of the `type=4` "latest filings" feed, fetched 2026-12-08 11:09 ET: 14 Form 4 rows (issuer and reporting rows) among 424B2, 497 and other forms |
