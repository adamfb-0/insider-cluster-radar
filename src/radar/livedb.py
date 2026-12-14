"""M3: the slim live database kept on the `data` branch.

It holds about the last 12 months (config `live.keep_days`) of filings, buy and sell events
(M5 Part D) and alert
state, and no price data at all: Alpaca closes, returns, backtests and forward tests stay in
the full local database. `export` builds it from the full database; `prune` keeps it slim."""

import gzip
import json
import shutil
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

from . import store

# Tables that hold prices or results computed from prices. Emptied in the live database.
PRICE_TABLES = (
    "price_imports", "manual_prices", "event_returns", "sell_event_returns", "alpaca_fetches",
    "backtest_samples", "backtest_results", "backtest_breakdowns",
    "forward_tests", "forward_signals",
)  # fmt: skip
PRICE_CATEGORIES = ("market_mood",)  # from SPY closes
PRICE_META_PREFIXES = ("alpaca", "prices", "price_")


def _cutoff(keep_days: int, now: datetime | None = None) -> str:
    return ((now or datetime.now(UTC)) - timedelta(days=keep_days)).strftime("%Y-%m-%d")


def strip_prices(conn) -> dict:
    out = {}
    with conn:
        for t in PRICE_TABLES:
            out[t] = conn.execute(f"DELETE FROM {t}").rowcount
        for table in ("buy_events", "sell_events"):
            for key, cats in conn.execute(
                f"SELECT id, categories FROM {table} WHERE categories IS NOT NULL"
            ).fetchall():
                c = json.loads(cats)
                if any(k in c for k in PRICE_CATEGORIES):
                    for k in PRICE_CATEGORIES:
                        c.pop(k, None)
                    conn.execute(f"UPDATE {table} SET categories=? WHERE id=?",
                                 (json.dumps(c), key))  # fmt: skip
        for (k,) in conn.execute("SELECT key FROM meta").fetchall():
            if k.startswith(PRICE_META_PREFIXES):
                conn.execute("DELETE FROM meta WHERE key=?", (k,))
    return out


def prune(conn, keep_days: int, now: datetime | None = None) -> dict:
    """Delete filings accepted (or, for failures, fetched) before the cutoff with their rows,
    events whose last buy is before it, and older alerts and runs. Events with alert state stay
    while their window is recent."""
    cut = _cutoff(keep_days, now)
    counts = {}
    with conn:
        old = [
            r[0]
            for r in conn.execute(
                """SELECT accession FROM filings
                   WHERE COALESCE(accepted_at, fetched_at, filed_date) < ?""",
                (cut,),
            )
        ]
        counts["filings"] = len(old)
        for i in range(0, len(old), 500):
            part = old[i : i + 500]
            qs = ",".join("?" * len(part))
            for members in ("buy_event_members", "sell_event_members"):
                conn.execute(
                    f"DELETE FROM {members} WHERE transaction_id IN "
                    f"(SELECT id FROM transactions WHERE accession IN ({qs}))",
                    part,
                )
            for t in ("transactions", "owners", "footnotes", "filings"):
                conn.execute(f"DELETE FROM {t} WHERE accession IN ({qs})", part)
        for side, events, members in (("", "buy_events", "buy_event_members"),
                                      ("sell_", "sell_events", "sell_event_members")):  # fmt: skip
            ev = [r[0] for r in conn.execute(f"SELECT id FROM {events} WHERE window_end < ?",
                                             (cut,))]  # fmt: skip
            counts[f"{side}events"] = len(ev)
            for i in range(0, len(ev), 500):
                part = ev[i : i + 500]
                qs = ",".join("?" * len(part))
                conn.execute(f"DELETE FROM {members} WHERE event_id IN ({qs})", part)
                conn.execute(f"DELETE FROM {events} WHERE id IN ({qs})", part)
        counts["alerts"] = conn.execute("DELETE FROM alerts WHERE created_at < ?", (cut,)).rowcount
        counts["runs"] = conn.execute("DELETE FROM runs WHERE started_at < ?", (cut,)).rowcount
        counts["reconciliation"] = conn.execute(
            "DELETE FROM reconciliation WHERE day < ?", (cut,)
        ).rowcount
        counts.update(trim(conn))
        counts["shares_outstanding"] += conn.execute(
            "DELETE FROM shares_outstanding WHERE filed < ?",
            (_cutoff(keep_days + 460, now),),  # older counts can't be used for kept events
        ).rowcount
    return counts


def trim(conn) -> dict:
    """Drop rows detection never reads (no commit). Filings without a code-P line keep their
    filing row, owners (4/A matching) and P/S/F lines (reference prices for the price check);
    their footnotes and other lines go. Share counts are kept only for issuers with an event;
    other issuers are marked unfetched, so a new event fetches them again."""
    p_accs = "SELECT accession FROM transactions WHERE code = 'P'"
    counts = {
        "footnotes": conn.execute(
            f"DELETE FROM footnotes WHERE accession NOT IN ({p_accs})"
        ).rowcount,
        "lines": conn.execute(
            f"""DELETE FROM transactions WHERE code NOT IN ('P', 'S', 'F')
                AND accession NOT IN ({p_accs})"""
        ).rowcount,
    }
    with_events = "SELECT issuer_cik FROM buy_events UNION SELECT issuer_cik FROM sell_events"
    counts["shares_outstanding"] = conn.execute(
        f"DELETE FROM shares_outstanding WHERE cik NOT IN ({with_events})"
    ).rowcount
    conn.execute(
        f"""UPDATE issuers SET shares_fetched_at = NULL WHERE shares_fetched_at IS NOT NULL
            AND cik NOT IN ({with_events})"""
    )
    return counts


def export(src: Path, dst: Path, keep_days: int, now: datetime | None = None) -> dict:
    """Copy the full database to dst, strip prices, prune to keep_days and vacuum."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    with sqlite3.connect(src) as s, sqlite3.connect(tmp) as d:
        s.backup(d)
    conn = store.connect(tmp)
    counts = {"stripped": strip_prices(conn), "pruned": prune(conn, keep_days, now)}
    finish(conn)
    shutil.move(tmp, dst)
    counts["bytes"] = dst.stat().st_size
    return counts


def finish(conn) -> None:
    """Vacuum, leave WAL mode (one self-contained file to commit) and close."""
    conn.execute("PRAGMA journal_mode=DELETE")
    conn.execute("VACUUM")
    conn.close()


def gzip_file(src: Path, dst: Path) -> int:
    with open(src, "rb") as f, gzip.open(dst, "wb", compresslevel=9) as g:
        shutil.copyfileobj(f, g)
    return dst.stat().st_size


def gunzip_file(src: Path, dst: Path) -> int:
    with gzip.open(src, "rb") as g, open(dst, "wb") as f:
        shutil.copyfileobj(g, f)
    return dst.stat().st_size
