"""M3: the live poller (Atom feed) and reconciliation against the daily index.

Both fetch only filings not stored yet, parse and save them, then re-run detection when a new
filing could change a buy event. SEC rules are in SecClient (User-Agent, 5/s, back-off, stop
after repeated 403s)."""

from collections.abc import Callable, Iterable
from datetime import date, datetime, timedelta

from . import store
from .feeds import (
    FEED_PAGE_SIZE,
    daily_index_url,
    feed_url,
    parse_feed,
    parse_form_index,
    published_index_days,
    quarter_listing_url,
)
from .form4 import ET_ZONE, ParseError, parse_submission
from .sec_client import SecBlocked, SecClient, SecError, SecForbidden

Log = Callable[[str], None]


def new_counts() -> dict:
    return {
        "fetched": 0, "parsed": 0, "parse_failed": 0, "fetch_failed": 0,
        "transactions": 0, "p_lines": 0, "s_lines": 0, "amendments": 0,
    }  # fmt: skip


def fetch_filings(conn, client: SecClient, entries: Iterable, source: str, counts: dict,
                  log: Log | None = None) -> list[str]:  # fmt: skip
    """Fetch, parse and store each entry (anything with .accession and .url). Failures are
    stored with their error, never dropped. Returns the accessions that failed to fetch.
    SecBlocked (repeated 403s) is raised: the run must stop."""
    entries = list(entries)
    failed = []
    for i, e in enumerate(entries, 1):
        try:
            raw = client.get_bytes(e.url)
        except SecBlocked:
            raise
        except SecError as ex:
            raw, err = None, str(ex)
        else:
            err = "404"
        if raw is None:
            store.save_failed(conn, e.accession, source, "fetch_error", err)
            counts["fetch_failed"] += 1
            failed.append(e.accession)
            continue
        counts["fetched"] += 1
        try:
            f = parse_submission(raw)
            store.save_filing(conn, f, source)
        except (ParseError, ValueError) as ex:
            store.save_failed(conn, e.accession, source, "error", str(ex), raw)
            counts["parse_failed"] += 1
            continue
        counts["parsed"] += 1
        counts["transactions"] += len(f.transactions)
        counts["p_lines"] += sum(t.code == "P" for t in f.transactions)
        counts["s_lines"] = counts.get("s_lines", 0) + sum(t.code == "S" for t in f.transactions)
        counts["amendments"] += f.form_type == "4/A"
        if log and i % 250 == 0:
            log(f"  {i}/{len(entries)} fetched ({counts['parse_failed']} parse failures)")
    return failed


def needs_detection(counts: dict, side: str = "buy") -> bool:
    """A new buy (or, for sells, sale) line, or a 4/A that may change or remove one."""
    lines = counts.get("s_lines", 0) if side == "sell" else counts["p_lines"]
    return lines > 0 or counts["amendments"] > 0


# ---------------------------------------------------------------- poll


def poll_feed(conn, client: SecClient, counts: dict, max_pages: int = 60,
              overlap_pages: int = 1) -> list:  # fmt: skip
    """New Form 4/4A filings from the live feed, oldest first. Pages until a page holds an
    accession already stored, then reads `overlap_pages` more (the feed is ordered by
    acceptance; a filing disseminated late can sit just below stored ones). The daily-index
    reconciliation is the safety net for anything deeper."""
    stored = store.stored_accessions(conn)
    new: dict[str, object] = {}
    extra = None
    counts.update(pages=0, feed_rows=0, feed_filings=0, page_limit_reached=False)
    for page in range(max_pages):
        raw = client.get_bytes(feed_url(page * FEED_PAGE_SIZE))
        if raw is None:
            break
        entries, rows = parse_feed(raw)
        counts["pages"] += 1
        counts["feed_rows"] += rows
        counts["feed_filings"] += len(entries)
        hit = False
        for e in entries:
            if e.accession in stored:
                hit = True
            else:
                new.setdefault(e.accession, e)
        if rows < FEED_PAGE_SIZE:
            break
        if extra is None and hit:
            extra = overlap_pages
        elif extra is not None:
            extra -= 1
        if extra is not None and extra <= 0:
            break
    else:
        counts["page_limit_reached"] = True
    return sorted(new.values(), key=lambda e: e.accepted_at)


# ---------------------------------------------------------------- reconcile


def et_today() -> date:
    return datetime.now(ET_ZONE).date()


def days_to_reconcile(conn, published: set[date], today: date, lookback_days: int) -> list[date]:
    """Published index days in the lookback window that aren't reconciled with status ok,
    oldest first."""
    lo = today - timedelta(days=lookback_days)
    done = {r[0] for r in conn.execute("SELECT day FROM reconciliation WHERE status = 'ok'")}
    return sorted(d for d in published if lo <= d <= today and d.isoformat() not in done)


def reconcile(conn, client: SecClient, counts: dict, lookback_days: int = 14,
              today: date | None = None, log: Log | None = None) -> list[dict]:  # fmt: skip
    """Compare stored filings with each published daily index not yet reconciled, fetch
    anything missed, and record per day: filings in the index, already stored, fetched now,
    and status ('ok', or 'unrecovered N' when some still failed)."""
    today = today or et_today()
    lo = today - timedelta(days=lookback_days)
    published: set[date] = set()
    for year, qtr in sorted({(d.year, (d.month - 1) // 3 + 1) for d in (lo, today)}):
        published |= published_index_days(client.get_json(quarter_listing_url(year, qtr)) or {})
    out = []
    for day in days_to_reconcile(conn, published, today, lookback_days):
        try:
            raw = client.get_bytes(daily_index_url(day))
        except SecForbidden:  # listed but refused: try again next run
            raw = None
        if raw is None:
            if log:
                log(f"  {day}: index not available, skipped")
            continue
        entries = parse_form_index(raw.decode("latin-1"))
        stored = store.stored_accessions(conn)
        missing = [e for e in entries if e.accession not in stored]
        before = counts["fetched"]
        failed = fetch_filings(conn, client, missing, "index", counts, log)
        row = {
            "day": day.isoformat(),
            "index_count": len(entries),
            "stored_count": len(entries) - len(missing),
            "missing_fetched": counts["fetched"] - before,
            "status": "ok" if not failed else f"unrecovered {len(failed)}",
        }
        with conn:
            conn.execute(
                """INSERT OR REPLACE INTO reconciliation(day, index_count, stored_count,
                   missing_fetched, status) VALUES (:day, :index_count, :stored_count,
                   :missing_fetched, :status)""",
                row,
            )
        out.append(row)
        if log:
            log(f"  {row['day']}: {row['index_count']} in index, {len(missing)} missing, "
                f"{row['missing_fetched']} fetched, {row['status']}")  # fmt: skip
    return out


# ---------------------------------------------------------------- M5 Part D: sale notes


def fill_sale_notes(conn, client: SecClient | None, days: int, source=None, log: Log | None = None,
                    now: datetime | None = None) -> dict:  # fmt: skip
    """One-time step when sells go live: sale lines stored before M5 have no sale note, and
    the live database dropped their footnotes. Copy notes from the full database (`source`,
    by accession and line), then re-fetch the remaining filings with a sale line from the last
    `days` days from EDGAR and take the notes from their XML. Sets meta `sale_notes_filled_at`."""
    cut = ((now or datetime.now(ET_ZONE)) - timedelta(days=days)).strftime("%Y-%m-%d")
    lines = conn.execute(
        "SELECT id, accession, line_no, issuer_cik FROM transactions "
        "WHERE code = 'S' AND available_at >= ? AND sale_note IS NULL", (cut,)).fetchall()  # fmt: skip
    counts = {"lines": len(lines), "copied": 0, "from_source": 0, "refetched": 0, "notes": 0,
              "fetch_failed": 0}  # fmt: skip
    known: dict[str, dict[int, str | None]] = {}
    if source is not None:
        accs = sorted({r["accession"] for r in lines})
        for i in range(0, len(accs), 500):
            part = accs[i : i + 500]
            for r in source.execute(
                f"SELECT accession, line_no, sale_note FROM transactions WHERE code = 'S' "
                f"AND accession IN ({','.join('?' * len(part))})", part):  # fmt: skip
                known.setdefault(r[0], {})[r[1]] = r[2]
        counts["from_source"] = len(known)
    todo = {}
    with conn:
        for r in lines:
            if r["accession"] in known:
                note = known[r["accession"]].get(r["line_no"])
                if note:
                    conn.execute("UPDATE transactions SET sale_note=? WHERE id=?", (note, r["id"]))
                    counts["copied"] += 1
            else:
                todo.setdefault(r["accession"], r["issuer_cik"])
    if client is not None:
        for i, (acc, cik) in enumerate(sorted(todo.items()), 1):
            url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc}.txt"
            try:
                raw = client.get_bytes(url)
                f = parse_submission(raw) if raw else None
            except SecBlocked:
                raise
            except (SecError, ParseError, ValueError):
                f = None
            if f is None:
                counts["fetch_failed"] += 1
                continue
            counts["refetched"] += 1
            with conn:
                for t in f.transactions:
                    if t.code == "S" and t.sale_note:
                        n = conn.execute(
                            "UPDATE transactions SET sale_note=? WHERE accession=? AND line_no=?",
                            (t.sale_note, acc, t.line_no)).rowcount  # fmt: skip
                        counts["notes"] += n
            if log and i % 100 == 0:
                log(f"  {i}/{len(todo)} filings re-fetched")
    counts["not_refetched"] = len(todo) - counts["refetched"] - counts["fetch_failed"]
    if client is not None:
        with conn:
            store.set_meta(conn, "sale_notes_filled_at", store.now())
    return counts
