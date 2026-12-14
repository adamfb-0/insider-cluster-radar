# Data sources and terms

| Source | URL | Terms as applied | Checked |
|---|---|---|---|
| SEC EDGAR (sec.gov, data.sec.gov) | https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data | Public domain. Declare a User-Agent with name and email (set as `SEC_USER_AGENT` in `.env`). Max 10 requests/second total; we use 5. Download only what's needed. | 2026-12-06 (behaviour observed in M0; terms page to be re-read before M3) |
| SEC Insider Transactions Data Sets | https://www.sec.gov/data-research/sec-markets-data/insider-transactions-data-sets | Same SEC rules. Quarterly zips (M2). | not yet (M2) |
| TradingView chart widget | https://www.tradingview.com/widget/ | Embedded in the dashboard only; the tool fetches nothing. | not yet (M4) |
| Telegram Bot API | https://core.telegram.org/bots/api | Free. | not yet (M3) |
| Manual price CSVs | downloaded by the user | Used only for returns. No automatic price source anywhere. | n/a |
