"""SQLite schema and queries. All times UTC ISO 8601 (…Z)."""

import gzip
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from .form4 import Filing

SCHEMA = """
CREATE TABLE IF NOT EXISTS filings (
    accession TEXT PRIMARY KEY,
    form_type TEXT,
    issuer_cik INTEGER,
    accepted_at TEXT,               -- = available_at
    accepted_at_method TEXT,        -- acceptance | filing_date_2200 (data sets, upper bound)
    filed_date TEXT,
    period_of_report TEXT,
    date_of_original_submission TEXT,
    aff10b5_one INTEGER,
    source TEXT NOT NULL,           -- feed | index | dataset
    parse_status TEXT NOT NULL,     -- ok | error | fetch_error
    parse_error TEXT,
    raw_xml_gz BLOB,                -- only for filings with a code-P line (or parse errors)
    fetched_at TEXT
);
CREATE INDEX IF NOT EXISTS filings_issuer ON filings(issuer_cik);

CREATE TABLE IF NOT EXISTS owners (
    accession TEXT NOT NULL,
    owner_cik INTEGER NOT NULL,
    name TEXT,
    is_director INTEGER, is_officer INTEGER, officer_title TEXT,
    is_ten_pct INTEGER, is_other INTEGER, other_text TEXT,
    PRIMARY KEY (accession, owner_cik)
);
CREATE INDEX IF NOT EXISTS owners_cik ON owners(owner_cik);

CREATE TABLE IF NOT EXISTS footnotes (
    accession TEXT NOT NULL,
    fn_id TEXT NOT NULL,
    text TEXT,
    PRIMARY KEY (accession, fn_id)
);

CREATE TABLE IF NOT EXISTS transactions (
    id INTEGER PRIMARY KEY,
    accession TEXT NOT NULL,
    line_no INTEGER NOT NULL,
    issuer_cik INTEGER,
    ticker_at_filing TEXT,
    security_title TEXT,
    txn_date TEXT,
    code TEXT,
    acq_disp TEXT,
    shares REAL, price REAL, value_usd REAL, shares_after REAL,
    direct_indirect TEXT,
    is_10b5_1 INTEGER,
    is_10b5_1_method TEXT,          -- checkbox | footnote
    price_from_footnote INTEGER,
    price_is_weighted_avg INTEGER,
    footnote_ids TEXT,              -- JSON list
    sale_note TEXT,                 -- code S: sell_to_cover | forced | non_market (M5)
    available_at TEXT,
    superseded_by TEXT,             -- accession of the 4/A that replaced this line
    UNIQUE (accession, line_no)
);
CREATE INDEX IF NOT EXISTS txn_issuer_code ON transactions(issuer_cik, code);
CREATE INDEX IF NOT EXISTS txn_issuer_date ON transactions(issuer_cik, txn_date);

CREATE TABLE IF NOT EXISTS issuers (
    cik INTEGER PRIMARY KEY,
    ticker TEXT,                    -- from the SEC ticker map
    name TEXT,
    exchange TEXT,
    sic TEXT, sic_description TEXT, sector TEXT,
    filer_category TEXT,
    is_foreign_private_issuer INTEGER,
    is_fund INTEGER,
    in_ticker_map INTEGER DEFAULT 0,
    record_fetched_at TEXT,
    shares_fetched_at TEXT,
    filing_times_fetched_at TEXT,   -- exact Form 4 acceptance times read from the company record
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS issuer_themes (cik INTEGER, theme TEXT, PRIMARY KEY (cik, theme));

CREATE TABLE IF NOT EXISTS shares_outstanding (
    cik INTEGER NOT NULL,
    concept TEXT NOT NULL,          -- e.g. dei/EntityCommonStockSharesOutstanding
    value REAL,
    as_of TEXT,
    filed TEXT,
    accn TEXT,
    form TEXT,
    fetched_at TEXT,
    PRIMARY KEY (cik, concept, accn, as_of)
);

CREATE TABLE IF NOT EXISTS buy_events (   -- one or more insiders buying at one issuer
    id INTEGER PRIMARY KEY,
    issuer_cik INTEGER NOT NULL,
    window_start TEXT NOT NULL,
    window_end TEXT,
    n_insiders INTEGER,
    insider_group TEXT,             -- 1 / 2 / 3 / 4-5 / 6+ (config event.insider_groups)
    total_value REAL,
    size_band TEXT,                 -- e.g. $1M-$2M (config event.size_bands_usd)
    vwap_price REAL,
    est_market_cap REAL,
    est_market_cap_note TEXT,
    buy_pct_of_mcap REAL,           -- total / est. market cap * 100; NULL when unknown
    avg_holdings_increase REAL,     -- average per-insider increase, capped at 1.0
    score REAL,
    score_breakdown TEXT,           -- JSON
    flags TEXT,                     -- JSON
    qualified_at TEXT,              -- when the event first qualified on public information
    first_detected_at TEXT,         -- when this tool first saw it
    last_alerted_at TEXT,
    alert_state TEXT,
    historical INTEGER DEFAULT 0,
    categories TEXT,                -- JSON (M2 Part D): sector, market_cap, cluster_size, ...
    updated_at TEXT,
    UNIQUE (issuer_cik, window_start)
);
CREATE INDEX IF NOT EXISTS buy_events_end ON buy_events(window_end);
CREATE INDEX IF NOT EXISTS buy_events_qualified ON buy_events(qualified_at);

CREATE TABLE IF NOT EXISTS buy_event_members (
    event_id INTEGER NOT NULL,
    transaction_id INTEGER NOT NULL,
    counted INTEGER NOT NULL,       -- 1 = director/officer buy; 0 = shown only (e.g. 10% owner)
    PRIMARY KEY (event_id, transaction_id)
);

-- M5: sell events (discretionary sales), same mechanics as buy events. Kept apart from buys.
CREATE TABLE IF NOT EXISTS sell_events (
    id INTEGER PRIMARY KEY,
    issuer_cik INTEGER NOT NULL,
    window_start TEXT NOT NULL,
    window_end TEXT,
    n_insiders INTEGER,
    insider_group TEXT,
    total_value REAL,
    size_band TEXT,
    vwap_price REAL,
    est_market_cap REAL,
    est_market_cap_note TEXT,
    sale_pct_of_mcap REAL,          -- total / est. market cap * 100; NULL when unknown
    avg_holdings_sold REAL,         -- average per-insider share of holdings sold, capped at 1.0
    score REAL,
    score_breakdown TEXT,           -- JSON
    flags TEXT,                     -- JSON (buy_overlap, price_suspect, late_report_days, ...)
    qualified_at TEXT,
    first_detected_at TEXT,
    last_alerted_at TEXT,
    alert_state TEXT,
    historical INTEGER DEFAULT 0,
    categories TEXT,                -- JSON
    updated_at TEXT,
    UNIQUE (issuer_cik, window_start)
);
CREATE INDEX IF NOT EXISTS sell_events_end ON sell_events(window_end);
CREATE INDEX IF NOT EXISTS sell_events_qualified ON sell_events(qualified_at);

CREATE TABLE IF NOT EXISTS sell_event_members (
    event_id INTEGER NOT NULL,
    transaction_id INTEGER NOT NULL,
    counted INTEGER NOT NULL,       -- 1 = director/officer sale; 0 = shown only
    PRIMARY KEY (event_id, transaction_id)
);

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY,
    job TEXT, started_at TEXT, finished_at TEXT, status TEXT, counts TEXT, error TEXT
);

CREATE TABLE IF NOT EXISTS reconciliation (
    day TEXT PRIMARY KEY, index_count INTEGER, stored_count INTEGER,
    missing_fetched INTEGER, status TEXT
);

CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

-- M3: every alert decision (sent, dry run, failed, or a silent baseline snapshot).
CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,             -- new | grew | baseline | digest | health | test
    event_id INTEGER,               -- buy_events.id (sell_events.id if side = sell)
    issuer_cik INTEGER,
    window_start TEXT,
    labels TEXT,                    -- JSON list: cluster, large
    n_insiders INTEGER,
    total_value REAL,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL,           -- sent | dry_run | failed | baseline
    error TEXT,
    message TEXT
);
CREATE INDEX IF NOT EXISTS alerts_event ON alerts(event_id);

-- M2 Part B: manual price CSVs and returns per buy event.
CREATE TABLE IF NOT EXISTS price_imports (   -- one row per imported file, kept when replaced
    id INTEGER PRIMARY KEY,
    ticker TEXT NOT NULL,           -- from the file name
    issuer_cik INTEGER,             -- NULL for the benchmark
    is_benchmark INTEGER NOT NULL DEFAULT 0,
    file_name TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    file_format TEXT,               -- nasdaq | generic
    first_date TEXT, last_date TEXT,
    rows INTEGER,
    warnings TEXT,                  -- JSON: {"jumps": [[date, one-day change], ...]}
    imported_at TEXT,
    replaced_by INTEGER             -- id of the newer import; NULL = active
);
CREATE INDEX IF NOT EXISTS price_imports_cik ON price_imports(issuer_cik);

CREATE TABLE IF NOT EXISTS manual_prices (   -- closes of active imports only
    import_id INTEGER NOT NULL,
    ticker TEXT NOT NULL,
    date TEXT NOT NULL,             -- trading day (US Eastern), ISO date
    close REAL NOT NULL,
    PRIMARY KEY (import_id, date)
);

CREATE TABLE IF NOT EXISTS event_returns (   -- the PLAN's cluster_returns, per buy event
    event_id INTEGER NOT NULL,
    horizon_days INTEGER NOT NULL,  -- trading days after entry: 5 / 20 / 60 / 120
    status TEXT NOT NULL,           -- ok | pending | not_covered
    entry_date TEXT, entry_close REAL,
    exit_date TEXT, exit_close REAL,
    return_raw REAL,                -- price-only (no dividends)
    spy_return REAL,
    return_vs_spy REAL,             -- return_raw - spy_return; NULL when SPY lacks the dates
    warnings TEXT,                  -- JSON list
    price_import_id INTEGER, spy_import_id INTEGER,
    computed_at TEXT,
    PRIMARY KEY (event_id, horizon_days)
);

CREATE TABLE IF NOT EXISTS sell_event_returns (   -- M5: as event_returns, per sell event
    event_id INTEGER NOT NULL,
    horizon_days INTEGER NOT NULL,
    status TEXT NOT NULL,
    entry_date TEXT, entry_close REAL,
    exit_date TEXT, exit_close REAL,
    return_raw REAL,
    spy_return REAL,
    return_vs_spy REAL,
    warnings TEXT,
    price_import_id INTEGER, spy_import_id INTEGER,
    computed_at TEXT,
    PRIMARY KEY (event_id, horizon_days)
);

-- M2 Part C: backtest samples (saved before any returns are shown) and results.
CREATE TABLE IF NOT EXISTS backtest_samples (
    name TEXT PRIMARY KEY,
    rule TEXT NOT NULL,             -- JSON: mode (period/random/all_since), period/n/seed/since,
                                    -- min_insiders, exclude, sub_dollar_price
    events TEXT NOT NULL,           -- JSON list of {issuer_cik, window_start, event_id, date}
    n_events INTEGER NOT NULL,
    excluded TEXT,                  -- JSON: events left out by each filter when drawn
    config_hash TEXT NOT NULL,      -- event/price settings when drawn
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS backtest_results (
    id INTEGER PRIMARY KEY,
    sample_name TEXT NOT NULL,
    run_at TEXT NOT NULL,
    config_hash TEXT NOT NULL,
    summary TEXT NOT NULL,          -- JSON: counts, stats per horizon, best/worst
    report_md TEXT, report_html TEXT
);
CREATE INDEX IF NOT EXISTS backtest_results_sample ON backtest_results(sample_name);

-- M2 Part D: categories broken down per sample, for the report's slicing warning.
CREATE TABLE IF NOT EXISTS backtest_breakdowns (
    sample_name TEXT NOT NULL,
    category TEXT NOT NULL,         -- sector, market_cap, ... (radar backtest --by)
    first_run_at TEXT NOT NULL,
    last_run_at TEXT NOT NULL,
    runs INTEGER NOT NULL,
    PRIMARY KEY (sample_name, category)
);

-- Forward tests (2026-12-07): a rule frozen before any of its signals exist, and the signals
-- it records from then on (append-only; re-detection never removes a recorded signal).
CREATE TABLE IF NOT EXISTS forward_tests (
    name TEXT PRIMARY KEY,
    rule TEXT NOT NULL,             -- JSON: min_total_usd, min_insiders, exclusions, horizon,
                                    -- pass criterion
    started_at TEXT NOT NULL,       -- only signals public at or after this moment count
    config_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS forward_signals (
    test_name TEXT NOT NULL,
    issuer_cik INTEGER NOT NULL,
    window_start TEXT NOT NULL,     -- the buy event's key when recorded
    event_id INTEGER,
    signal_at TEXT NOT NULL,        -- when the event's public total first met the rule
    total_at_signal REAL,
    insiders_when_recorded INTEGER,
    recorded_at TEXT NOT NULL,
    PRIMARY KEY (test_name, issuer_cik, window_start)
);

-- Alpaca prices (2026-12-07): the last fetch per issuer, so runs resume and the backtest report
-- can say why an issuer is unpriced or trimmed. Prices themselves go to price_imports /
-- manual_prices with file_format 'alpaca'.
CREATE TABLE IF NOT EXISTS alpaca_fetches (
    issuer_cik INTEGER PRIMARY KEY, -- 0 = the benchmark
    status TEXT NOT NULL,           -- stored | unchanged | trimmed | kept_csv | no_data | skipped
                                    -- | error
    symbol TEXT, asof TEXT,         -- the query that gave the data
    first_date TEXT, last_date TEXT,
    detail TEXT,                    -- tickers tried, why skipped or trimmed
    import_id INTEGER,
    fetched_at TEXT NOT NULL
);
"""

# Columns added after M1: (table, column, type, SQL that fills existing rows or None).
# Added with plain ALTER TABLE when missing (portable SQL).
MIGRATIONS = [
    (
        "filings", "accepted_at_method", "TEXT",
        "UPDATE filings SET accepted_at_method='acceptance' WHERE accepted_at IS NOT NULL",
    ),
    ("issuers", "filing_times_fetched_at", "TEXT", None),
    ("transactions", "sale_note", "TEXT", None),
    ("alerts", "side", "TEXT NOT NULL DEFAULT 'buy'", None),  # M5 Part D: buy | sell
]  # fmt: skip


def now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect(path: str | Path) -> sqlite3.Connection:
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    for table, column, typ, fill in MIGRATIONS:
        try:
            conn.execute(f"SELECT {column} FROM {table} WHERE 1=0")
        except sqlite3.OperationalError:
            with conn:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {typ}")
                if fill:
                    conn.execute(fill)


def get_meta(conn, key: str) -> str | None:
    r = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return r["value"] if r else None


def set_meta(conn, key: str, value: str) -> None:
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (key, value))


def stored_accessions(conn) -> set[str]:
    """Accessions that need no refetch (parsed, or failed to parse)."""
    rows = conn.execute("SELECT accession FROM filings WHERE parse_status IN ('ok','error')")
    return {r[0] for r in rows}


def save_filing(conn, f: Filing, source: str) -> None:
    with conn:
        write_filing(conn, f, source)


def write_filing(conn, f: Filing, source: str) -> None:
    """Write one filing and its rows without committing (the caller owns the transaction)."""
    raw = gzip.compress(f.xml) if f.xml and f.has_purchase else None
    conn.execute("DELETE FROM owners WHERE accession=?", (f.accession,))
    conn.execute("DELETE FROM footnotes WHERE accession=?", (f.accession,))
    conn.execute("DELETE FROM transactions WHERE accession=?", (f.accession,))
    conn.execute(
        """INSERT OR REPLACE INTO filings(accession, form_type, issuer_cik, accepted_at,
           accepted_at_method, filed_date, period_of_report, date_of_original_submission,
           aff10b5_one, source, parse_status, parse_error, raw_xml_gz, fetched_at)
           VALUES (?,?,?,?,?,?,?,?,?,?, 'ok', NULL, ?, ?)""",
        (
            f.accession, f.form_type, f.issuer_cik, f.accepted_at, f.accepted_at_method,
            f.filed_date,
            f.period_of_report, f.date_of_original_submission,
            None if f.aff10b5_one is None else int(f.aff10b5_one), source, raw, now(),
        ),
    )  # fmt: skip
    conn.executemany(
        "INSERT OR REPLACE INTO owners VALUES (?,?,?,?,?,?,?,?,?)",
        [
            (f.accession, o.cik, o.name, int(o.is_director), int(o.is_officer),
             o.officer_title, int(o.is_ten_pct), int(o.is_other), o.other_text)
            for o in f.owners
        ],
    )  # fmt: skip
    conn.executemany(
        "INSERT OR REPLACE INTO footnotes VALUES (?,?,?)",
        [(f.accession, k, v) for k, v in f.footnotes.items()],
    )
    conn.executemany(
        """INSERT INTO transactions(accession, line_no, issuer_cik, ticker_at_filing,
           security_title, txn_date, code, acq_disp, shares, price, value_usd, shares_after,
           direct_indirect, is_10b5_1, is_10b5_1_method, price_from_footnote,
           price_is_weighted_avg, footnote_ids, sale_note, available_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        [
            (f.accession, t.line_no, f.issuer_cik, f.ticker, t.security_title, t.txn_date,
             t.code, t.acq_disp, t.shares, t.price, t.value_usd, t.shares_after,
             t.direct_indirect, int(t.is_10b5_1), t.is_10b5_1_method,
             int(t.price_from_footnote), int(t.price_is_weighted_avg),
             json.dumps(t.footnote_ids), t.sale_note, f.accepted_at)
            for t in f.transactions
        ],
    )  # fmt: skip
    conn.execute(
        """INSERT INTO issuers(cik, name, updated_at) VALUES (?,?,?)
           ON CONFLICT(cik) DO UPDATE SET name=COALESCE(issuers.name, excluded.name)""",
        (f.issuer_cik, f.issuer_name, now()),
    )


def save_failed(
    conn, accession: str, source: str, status: str, error: str, raw: bytes | None = None
) -> None:
    with conn:
        conn.execute(
            """INSERT OR REPLACE INTO filings(accession, source, parse_status, parse_error,
               raw_xml_gz, fetched_at) VALUES (?,?,?,?,?,?)""",
            (accession, source, status, error[:2000], gzip.compress(raw) if raw else None, now()),
        )


def start_run(conn, job: str) -> int:
    with conn:
        cur = conn.execute(
            "INSERT INTO runs(job, started_at, status) VALUES (?,?, 'running')", (job, now())
        )
    return cur.lastrowid


def finish_run(conn, run_id: int, status: str, counts: dict, error: str | None = None) -> None:
    with conn:
        conn.execute(
            "UPDATE runs SET finished_at=?, status=?, counts=?, error=? WHERE id=?",
            (now(), status, json.dumps(counts), error, run_id),
        )


EDGAR_INDEX = "https://www.sec.gov/Archives/edgar/data/{cik}/{nodash}/{acc}-index.htm"


def edgar_url(cik: int, acc: str) -> str:
    return EDGAR_INDEX.format(cik=cik, nodash=acc.replace("-", ""), acc=acc)


def event_members(conn, event_id: int, members_table: str = "buy_event_members"):
    """An event's buys (or sales) with the owner's name and role (counted first, then by date)."""
    return conn.execute(
        f"""SELECT t.*, m.counted, o.name AS owner_name, o.officer_title, o.is_director,
                  o.is_officer, o.is_ten_pct
           FROM {members_table} m JOIN transactions t ON t.id = m.transaction_id
           LEFT JOIN owners o ON o.accession = t.accession
             AND o.owner_cik = (SELECT MIN(owner_cik) FROM owners WHERE accession = t.accession
                                AND (is_director = 1 OR is_officer = 1 OR m.counted = 0))
           WHERE m.event_id = ? ORDER BY m.counted DESC, t.txn_date, t.id""",
        (event_id,),
    ).fetchall()
