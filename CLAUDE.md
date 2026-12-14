# Insider Radar — working rules

The plan is `docs/PLAN.md`. Progress, decisions and "Later" ideas: `docs/STATUS.md`.

- One milestone at a time. At each "Done when", stop, report, update `docs/STATUS.md`,
  and wait for the user's confirmation before the next milestone.
- Python 3.12 via uv (`~/.local/bin/uv`). Deps: httpx, stdlib XML/sqlite3, pytest, ruff.
  Keep dependencies few.
- **Market prices come only from Alpaca's free market data API** (daily closes, split-adjusted,
  approved 2026-12-07; keys `ALPACA_KEY_ID` / `ALPACA_SECRET` in `.env`) or from CSVs I supply
  in `inbox/prices/`. Never add another price source, and never use prices outside returns and
  backtests (not in the score or the market-cap estimate). Ask before anything else.
- SEC rules: send `SEC_USER_AGENT` (from `.env`) on every request, ≤5 requests/second,
  back off on 429/5xx, stop after repeated 403s. Download only what's needed.
- Tests never call the network. Parser tests use real fixtures in `tests/fixtures/`;
  event/dedupe tests use small synthetic cases.
- Never commit secrets. `.env` is git-ignored; `.env.example` holds names only.
- No features outside the current milestone; put ideas under "Later" in STATUS.md.
- Unsure about a data meaning? Check real filings, record the decision in STATUS.md,
  tell the user. Don't guess silently.
- All stored times UTC ISO 8601. Every transaction keeps `available_at`.
- Run checks: `uv run ruff check . && uv run pytest`.

## Commands
- `uv run radar backfill --days 45` (resumable), `uv run radar detect --offline`,
  `uv run radar events --days 30 [--detail|--summary] [--min-insiders 3]`, `uv run radar tickers`
- Forward test: `uv run radar forward run --fetch` (after `radar backfill`); `radar forward list`
- Live (M3, also run by GitHub Actions on the slim DB): `uv run radar poll`, `radar reconcile`,
  `radar digest [--force]`, `radar alerts test|list`, `radar live export --out data/live.sqlite`
  (slim copy, no prices), `scripts/data_branch.sh pull|push`.
- The `data` branch and anything published never contain prices (Alpaca or CSV).
- DB: `data/radar.sqlite` (override with `RADAR_DB`); config: `config/radar.yaml`.
