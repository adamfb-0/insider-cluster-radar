"""Issuer data from SEC: ticker map, company record, XBRL shares outstanding.

Fetched only for issuers that need it (those with buy events), and cached.
"""

from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta

from .sec_client import SecBlocked, SecClient, SecError
from .store import get_meta, now, set_meta

TICKER_MAP_URL = "https://www.sec.gov/files/company_tickers_exchange.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
SUBMISSIONS_PAGE_URL = "https://data.sec.gov/submissions/{name}"
CONCEPT_URL = "https://data.sec.gov/api/xbrl/companyconcept/CIK{cik:010d}/{concept}.json"

ANNUAL_OPERATING_FORMS = {"10-K", "10-K/A", "10-Q", "10-Q/A", "20-F", "20-F/A", "40-F", "40-F/A"}
FPI_FORMS = {"20-F", "20-F/A", "40-F", "40-F/A"}


def _older_than(ts: str | None, days: int) -> bool:
    if not ts:
        return True
    then = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    return datetime.now(UTC) - then > timedelta(days=days)


def refresh_ticker_map(conn, client: SecClient, cfg: dict, force: bool = False) -> int | None:
    """Load the SEC ticker map into issuers (weekly). Returns rows loaded, or None if fresh."""
    days = cfg.get("refresh", {}).get("ticker_map_days", 7)
    if not force and not _older_than(get_meta(conn, "ticker_map_loaded_at"), days):
        return None
    data = client.get_json(TICKER_MAP_URL)
    if not data:
        raise RuntimeError("ticker map not available")
    fields = data["fields"]
    rows, seen = [], set()
    for rec in data["data"]:
        r = dict(zip(fields, rec, strict=False))
        if r["cik"] in seen:  # first listing per CIK is the primary one
            continue
        seen.add(r["cik"])
        rows.append((r["cik"], r["ticker"], r["name"], r["exchange"], now()))
    with conn:
        conn.execute("UPDATE issuers SET in_ticker_map=0")
        conn.executemany(
            """INSERT INTO issuers(cik, ticker, name, exchange, in_ticker_map, updated_at)
               VALUES (?,?,?,?,1,?)
               ON CONFLICT(cik) DO UPDATE SET ticker=excluded.ticker, name=excluded.name,
                 exchange=COALESCE(issuers.exchange, excluded.exchange), in_ticker_map=1,
                 updated_at=excluded.updated_at""",
            rows,
        )
        set_meta(conn, "ticker_map_loaded_at", now())
    return len(rows)


def classify_forms(forms: list[str]) -> tuple[bool, bool]:
    """(is_foreign_private_issuer, is_fund) from the issuer's recent form types."""
    fs = set(forms)
    is_fpi = bool(fs & FPI_FORMS)
    is_fund = any(f.startswith("N-") for f in fs) and not (fs & ANNUAL_OPERATING_FORMS)
    return is_fpi, is_fund


def refresh_company_record(conn, client: SecClient, cik: int) -> bool:
    s = client.get_json(SUBMISSIONS_URL.format(cik=cik))
    if s is None:
        return False
    save_company_record(conn, cik, s)
    return True


def save_company_record(conn, cik: int, s: dict) -> None:
    """Store the fields we use from a company record (submissions JSON)."""
    is_fpi, is_fund = classify_forms(s.get("filings", {}).get("recent", {}).get("form", []))
    exchanges = [e for e in (s.get("exchanges") or []) if e]
    category = (s.get("category") or "").replace("<br>", "; ") or None
    with conn:
        conn.execute(
            """INSERT INTO issuers(cik, name, exchange, sic, sic_description, filer_category,
                 is_foreign_private_issuer, is_fund, record_fetched_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(cik) DO UPDATE SET name=COALESCE(excluded.name, issuers.name),
                 exchange=excluded.exchange, sic=excluded.sic,
                 sic_description=excluded.sic_description,
                 filer_category=excluded.filer_category,
                 is_foreign_private_issuer=excluded.is_foreign_private_issuer,
                 is_fund=excluded.is_fund, record_fetched_at=excluded.record_fetched_at,
                 updated_at=excluded.updated_at""",
            (
                cik, s.get("name"), ",".join(exchanges) or None, s.get("sic") or None,
                s.get("sicDescription") or None, category, int(is_fpi), int(is_fund), now(), now(),
            ),
        )  # fmt: skip


def refresh_shares(conn, client: SecClient, cik: int, concepts: list[str]) -> int:
    rows = []
    for concept in concepts:
        data = client.get_json(CONCEPT_URL.format(cik=cik, concept=concept))
        if not data:
            continue
        for r in data.get("units", {}).get("shares", []):
            rows.append(
                (cik, concept, r.get("val"), r.get("end"), r.get("filed"), r.get("accn"),
                 r.get("form"), now())
            )  # fmt: skip
    with conn:
        conn.execute("DELETE FROM shares_outstanding WHERE cik=?", (cik,))
        conn.executemany("INSERT OR REPLACE INTO shares_outstanding VALUES (?,?,?,?,?,?,?,?)", rows)
        conn.execute("UPDATE issuers SET shares_fetched_at=? WHERE cik=?", (now(), cik))
    return len(rows)


def ensure_issuer_data(
    conn, client: SecClient, cfg: dict, ciks: set[int], log: Callable[[str], None] | None = None
) -> dict:
    """Fetch company record and shares outstanding where missing or older than configured."""
    ref = cfg.get("refresh", {})
    concepts = cfg["market_cap"]["concepts"]
    counts = {"company_records": 0, "shares_fetched": 0, "issuer_fetch_errors": 0}
    for i, cik in enumerate(sorted(ciks), 1):
        if log and i % 250 == 0:
            log(f"  issuer data {i}/{len(ciks)} ({client.requests} SEC requests)")
        row = conn.execute(
            "SELECT record_fetched_at, shares_fetched_at FROM issuers WHERE cik=?", (cik,)
        ).fetchone()
        rec_at, sh_at = (row["record_fetched_at"], row["shares_fetched_at"]) if row else (None,) * 2
        try:
            if _older_than(rec_at, ref.get("company_record_days", 30)):
                counts["company_records"] += refresh_company_record(conn, client, cik)
            if _older_than(sh_at, ref.get("shares_outstanding_days", 7)):
                refresh_shares(conn, client, cik, concepts)
                counts["shares_fetched"] += 1
        except SecBlocked:
            raise
        except SecError:
            counts["issuer_fetch_errors"] += 1
    return counts


def _acceptance_times(block: dict) -> dict[str, str]:
    """accession -> acceptance time (UTC ISO 8601) from a submissions column block. The JSON
    value is real UTC: '2026-09-16T19:54:56.000Z' = header 20260916155456 ET (M2 check)."""
    out = {}
    for acc, ts in zip(
        block.get("accessionNumber", []), block.get("acceptanceDateTime", []), strict=False
    ):
        if acc and ts and len(ts) >= 19:
            out[acc] = ts[:19] + "Z"
    return out


def refresh_filing_times(conn, client: SecClient, log: Callable[[str], None] | None = None) -> dict:
    """Replace filing-date-22:00 times (data sets) with exact acceptance times, for issuers
    whose buy or sell events include such filings. Reads the issuer's company record (which also
    refreshes it) and only the older pages that cover a needed filing date. Filings not
    listed keep the 22:00 upper bound. Resumable: an issuer is done until newer data set
    filings arrive for it."""
    need = defaultdict(dict)
    for r in conn.execute(
        """SELECT DISTINCT f.issuer_cik, f.accession, f.filed_date
           FROM (SELECT transaction_id FROM buy_event_members
                 UNION SELECT transaction_id FROM sell_event_members) m
           JOIN transactions t ON t.id = m.transaction_id
           JOIN filings f ON f.accession = t.accession
           LEFT JOIN issuers i ON i.cik = f.issuer_cik
           WHERE f.accepted_at_method = 'filing_date_2200'
             AND (i.filing_times_fetched_at IS NULL OR f.fetched_at > i.filing_times_fetched_at)"""
    ):
        need[r["issuer_cik"]][r["accession"]] = r["filed_date"]
    counts = {"issuers": len(need), "pages": 0, "updated": 0, "not_listed": 0,
              "later_than_filing_date": 0, "errors": 0}  # fmt: skip
    for i, cik in enumerate(sorted(need), 1):
        if log and i % 250 == 0:
            log(f"  filing times {i}/{len(need)} ({client.requests} SEC requests)")
        try:
            s = client.get_json(SUBMISSIONS_URL.format(cik=cik))
            times: dict[str, str] = {}
            if s is not None:
                save_company_record(conn, cik, s)
                filings = s.get("filings", {})
                times = _acceptance_times(filings.get("recent", {}))
                for page in filings.get("files", []):
                    missing = [d for a, d in need[cik].items() if a not in times]
                    lo, hi = page.get("filingFrom", ""), page.get("filingTo", "9999")
                    if not any(d and lo <= d <= hi for d in missing):
                        continue
                    block = client.get_json(SUBMISSIONS_PAGE_URL.format(name=page["name"]))
                    counts["pages"] += 1
                    times.update(_acceptance_times(block or {}))
        except SecBlocked:
            raise
        except SecError:
            counts["errors"] += 1
            continue
        with conn:
            rows = conn.execute(
                """SELECT accession, accepted_at FROM filings
                   WHERE issuer_cik=? AND accepted_at_method='filing_date_2200'""",
                (cik,),
            ).fetchall()
            for r in rows:
                ts = times.get(r["accession"])
                if not ts:
                    continue
                counts["later_than_filing_date"] += ts > r["accepted_at"]
                conn.execute(
                    """UPDATE filings SET accepted_at=?, accepted_at_method='acceptance'
                       WHERE accession=?""",
                    (ts, r["accession"]),
                )
                conn.execute(
                    "UPDATE transactions SET available_at=? WHERE accession=?",
                    (ts, r["accession"]),
                )
                counts["updated"] += 1
            counts["not_listed"] += sum(a not in times for a in need[cik])
            conn.execute("UPDATE issuers SET filing_times_fetched_at=? WHERE cik=?", (now(), cik))
    return counts


def shares_at(conn, cik: int, at: str, cfg: dict) -> tuple[float | None, str]:
    """Point-in-time shares outstanding: the latest value filed strictly before the date of
    `at`, per concept in configured order; a value older than max_shares_age_days is skipped.
    Returns (value, note)."""
    mc = cfg["market_cap"]
    at_day = date.fromisoformat(at[:10])
    seen_any = False
    for concept in mc["concepts"]:
        r = conn.execute(
            """SELECT value, filed, as_of FROM shares_outstanding
               WHERE cik=? AND concept=? AND filed < ? AND value > 0
               ORDER BY filed DESC, as_of DESC LIMIT 1""",
            (cik, concept, at_day.isoformat()),
        ).fetchone()
        if not r:
            continue
        seen_any = True
        age = (at_day - date.fromisoformat(r["filed"])).days
        if age <= mc["max_shares_age_days"]:
            return r["value"], f"{concept.split('/')[-1]} as of {r['as_of']} (filed {r['filed']})"
    return None, "unknown: share count stale" if seen_any else "unknown: no XBRL share count"


def issuer_row(conn, cik: int):
    return conn.execute("SELECT * FROM issuers WHERE cik=?", (cik,)).fetchone()
