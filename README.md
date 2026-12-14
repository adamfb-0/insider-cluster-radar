# Insider Radar

Insider Radar watches SEC Form 4 filings for **clusters of insider trades**: several directors
or officers of one company buying (or selling) on the open market within a few weeks. It parses
every filing, groups the trades into events, scores them, and sends Telegram alerts and a daily
digest. A backtest measures whether these clusters were followed by better (or worse) returns.

It is a personal research tool. **Nothing here is investment advice**, and the backtests below
say plainly that the signal is weak.

## What it does

- **Collects filings:** the SEC's live Atom feed (polled every 15 minutes during filing hours),
  reconciled every night against the daily index so nothing is missed. History from 2016
  comes from the SEC's quarterly Insider Transactions Data Sets.
- **Parses Form 4 XML:** open-market buys (code P) and sales (code S), joint filings, 4/A
  amendments, weighted-average prices in footnotes, 10b5-1 plan flags (checkbox and footnotes),
  and sale notes that mark sell-to-cover, forced and off-market sales.
- **Finds events:** trades by different insiders at one issuer, chained at most 30 days apart,
  qualifying once a 14-day window reaches $100k. Each event gets a score (insiders, size,
  CEO/CFO involvement, share of holdings bought or sold, size vs market cap) and data checks
  (possible offering purchases, prices far from the issuer's other filings, late reports,
  implausible totals).
- **Alerts:**
  - Buys: *Cluster buy* (3+ insiders) and *Large buy* ($5M+).
  - Sells, sent by a separate bot: *Conviction sell* (3+ insiders selling 30%+ of their
    holdings) and *Big sell* ($5M+ by 1–2 insiders).
  - Each event is alerted once, again only if it grows, and never for stale filings.
- **Backtests:** saved samples frozen before any returns are seen, returns at +5/+20/+60/+120
  trading days vs SPY and IWM, breakdowns by category with 90% bootstrap intervals, and a
  holdout test (patterns from the earlier two-thirds must hold in the later third).

## Results so far

Since 2016, about 20,500 buy events and 45,900 sell events. Returns are price-only
(split-adjusted daily closes, no dividends) and measured from the first close after the
filing became public.

| Sample | Events | +60 days vs SPY, mean / median | +120 days vs SPY, mean | vs IWM (small caps) |
|---|---|---|---|---|
| Buy clusters, 3+ insiders | 4,147 | +1.3% / −1.8% | −0.3% | +1.3% mean at +60 |
| Sell clusters, 3+ insiders | 13,740 | −0.3% / −1.2% | −1.6% | about 0% |

- Buy clusters do slightly better on average than single-insider buys, but the differences sit
  within the bootstrap intervals, and the median event trails the S&P 500.
- Sell clusters lag the S&P 500 at +120, but so does the average small company over these
  years; against small caps the effect disappears. None of six candidate sell alert rules beat
  "all sell events".
- So the alerts are framed as **information** (who is trading, and how much of their stake),
  not as a trading signal. A frozen forward test (`radar forward`) checks one buy rule on new
  filings only.

The full write-up, with every decision and number, is in [`docs/STATUS.md`](docs/STATUS.md).

## How it runs

```
SEC EDGAR ──► poll / reconcile (GitHub Actions, triggered by cron-job.org)
                 │
                 ▼
          SQLite (slim, ~12 months, no prices) ◄──► orphan `data` branch
                 │
                 ├──► event detection + scoring ──► Telegram alerts and daily digests
                 │
          full local database (history from 2016 + Alpaca daily closes)
                 └──► backtests, breakdowns, forward tests (local only)
```

- Python 3.12 with `uv`; dependencies are only `httpx` and `pyyaml` (stdlib XML and `sqlite3`).
- SEC rules in every code path: a declared User-Agent, at most 5 requests a second, back-off on
  429/5xx, and a hard stop after repeated 403s.
- Every stored trade keeps `available_at` (the filing's acceptance time), so backtests only use
  what was public at the time.
- Market prices come only from Alpaca's free market data API and are used only for returns.
  They are never committed or published: the `data` branch holds SEC data only.
- 273 tests, no network: parser tests run on real filings in `tests/fixtures/`, event tests on
  small synthetic cases.

## Running it

```bash
uv sync
cp .env.example .env        # set SEC_USER_AGENT; Telegram and Alpaca keys are optional
uv run radar backfill --days 45
uv run radar detect --offline
uv run radar events --days 30 --summary
uv run radar sells --days 30
```

History and backtests: `radar history --from 2016 [--sales]`, `radar prices needed`,
`radar prices fetch`, `radar backtest --sample <name> --by <category> --holdout`. Settings are
in [`config/radar.yaml`](config/radar.yaml).

## How it was built

Planned in milestones, each ending at a written "done when" check and a decision gate
([`docs/PLAN.md`](docs/PLAN.md)). I made the decisions; the code was written with Claude Code
as a pair programmer, following the working rules in [`CLAUDE.md`](CLAUDE.md). Uncertain data
meanings were checked against real filings and recorded in [`docs/STATUS.md`](docs/STATUS.md)
and [`docs/findings.md`](docs/findings.md).

This repository is a public copy; the live system runs from a private repository, so the
workflows here only run by hand.
