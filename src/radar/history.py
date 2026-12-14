"""SEC Insider Transactions Data Sets: quarterly history (M2 Part A).

One zip per quarter with tab-separated files extracted from Forms 3/4/5. Format checked
against real files (docs/findings.md, "M2 Part A"). Rows become the same Filing objects the
XML parser produces, so detection (events.py) runs unchanged on both sources.

- The data sets give a filing date, not an acceptance time, so `available_at` starts as the
  filing date at 22:00 ET (an upper bound; method `filing_date_2200`). Exact times are filled
  in later from the issuer's company record (issuers.refresh_filing_times).
- Prices and shares are rounded to 2 decimals in the data sets (accepted, see STATUS.md).
- Lean storage: Form 4/4A filings with a P line (all lines, owners, footnotes), all 4/A
  filings (same), and filings with S/F lines at issuers that have a P line in the quarter
  (lines and owners only; their prices feed the `price_suspect` reference check).
- An accession that is already stored (from any source) is skipped.
- Sales (M5, `radar history --sales`): every Form 4/4A with a code-S line and a director,
  officer or 10% owner, with all lines and owners but no footnotes; the 10b5-1 flag and the
  sale note (sell-to-cover, forced, not on the market) are computed from the footnotes while
  loading. Reference filings stored earlier without footnotes are rewritten so they get the
  same flags (keeping exact acceptance times already filled in).
"""

import csv
import io
import json
import re
import zipfile
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime, time

from . import store
from .form4 import ET_ZONE, Filing, Owner, build_transaction, sale_note
from .store import get_meta, now, set_meta

csv.field_size_limit(10**8)

FORM4_TYPES = ("4", "4/A")
REF_CODES = ("S", "F")
_ZIP_LINK = re.compile(r'href="(/files/[^"]*?/(\d{4})q([1-4])_form345\.zip)"', re.IGNORECASE)
_FN_SPLIT = re.compile(r"\s*,\s*")


def list_quarters(page_html: str, base: str = "https://www.sec.gov") -> dict[str, str]:
    """Quarter ('2016q1') -> zip URL, from the data sets page. The page uses more than one
    URL prefix, so links are read rather than built."""
    return {f"{m[2]}q{m[3]}": base + m[1] for m in _ZIP_LINK.finditer(page_html)}


def quarter_key(q: str) -> tuple[int, int]:
    m = re.fullmatch(r"(\d{4})q([1-4])", q.lower())
    if not m:
        raise ValueError(f"quarter must look like 2016q1, got {q!r}")
    return int(m[1]), int(m[2])


def quarter_end(q: str) -> date:
    y, n = quarter_key(q)
    return date(y, 3 * n, 31 if n in (1, 4) else 30)


def ds_date(s: str | None) -> str | None:
    """'31-JUL-2026' -> '2026-07-31'."""
    if not s:
        return None
    try:
        return datetime.strptime(s.strip(), "%d-%b-%Y").date().isoformat()
    except ValueError:
        return None


def day_at_et(day: str, hour: int) -> str:
    """A date at HH:00 America/New_York, as UTC ISO 8601."""
    local = datetime.combine(date.fromisoformat(day), time(hour), tzinfo=ET_ZONE)
    return local.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _num(s: str | None) -> float | None:
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _fn_ids(*values: str | None) -> list[str]:
    out: list[str] = []
    for v in values:
        if v:
            out.extend(x for x in _FN_SPLIT.split(v.strip()) if x)
    return list(dict.fromkeys(out))


def _rows(zf: zipfile.ZipFile, name: str, bad: Counter) -> Iterator[dict]:
    """Rows of NAME.tsv. Fields with quotes are CSV-quoted (doubled quotes); csv removes it.
    Rows with the wrong number of fields are counted in `bad` and skipped."""
    member = next((n for n in zf.namelist() if n.upper().endswith(f"{name}.TSV")), None)
    if member is None:
        raise ValueError(f"{name}.tsv missing from data set zip")
    with zf.open(member) as fh:
        reader = csv.DictReader(io.TextIOWrapper(fh, encoding="utf-8", newline=""), delimiter="\t")
        for row in reader:
            if None in row or None in row.values():
                bad[name] += 1
                continue
            yield row


def build_filings(
    zf: zipfile.ZipFile, cfg: dict, skip: set[str]
) -> tuple[list[Filing], list[tuple[str, str]], Counter]:
    """Filings to store from one quarter, filings that could not be built (accession, error),
    and counts."""
    hour = cfg.get("history", {}).get("available_hour_et", 22)
    counts: Counter = Counter({"already_stored": 0})
    bad: Counter = Counter()

    subs = {}
    for r in _rows(zf, "SUBMISSION", bad):
        counts["submissions"] += 1
        if r["DOCUMENT_TYPE"] not in FORM4_TYPES:
            continue
        counts["form4_filings"] += 1
        if r["ACCESSION_NUMBER"] in skip:
            counts["already_stored"] += 1
            continue
        subs[r["ACCESSION_NUMBER"]] = r

    lines = _read_lines(zf, subs, bad)

    p_filings = {a for a, ls in lines.items() if any(x["code"] == "P" for x in ls)}
    p_issuers = {subs[a]["ISSUERCIK"] for a in p_filings}
    full = p_filings | {a for a, s in subs.items() if s["DOCUMENT_TYPE"] == "4/A"}
    ref = {
        a
        for a, ls in lines.items()
        if a not in full
        and subs[a]["ISSUERCIK"] in p_issuers
        and any(x["code"] in REF_CODES for x in ls)
    }
    keep = full | ref
    counts["p_filings"] = len(p_filings)
    counts["amendments"] = sum(subs[a]["DOCUMENT_TYPE"] == "4/A" for a in full)
    counts["reference_filings"] = len(ref)
    counts["skipped_filings"] = len(subs) - len(keep)

    owners = defaultdict(list)
    for r in _rows(zf, "REPORTINGOWNER", bad):
        if r["ACCESSION_NUMBER"] in keep:
            owners[r["ACCESSION_NUMBER"]].append(r)
    footnotes = defaultdict(dict)
    for r in _rows(zf, "FOOTNOTES", bad):
        if r["ACCESSION_NUMBER"] in full:
            footnotes[r["ACCESSION_NUMBER"]][r["FOOTNOTE_ID"]] = " ".join(r["FOOTNOTE_TXT"].split())

    filings, failed = [], []
    for acc in sorted(keep):
        try:
            filings.append(_filing(subs[acc], owners[acc], lines[acc], footnotes[acc], hour))
        except ValueError as e:
            failed.append((acc, str(e)))
    counts["filings"] = len(filings)
    counts["build_failed"] = len(failed)
    counts["transactions"] = sum(len(f.transactions) for f in filings)
    counts["p_lines"] = sum(t.code == "P" for f in filings for t in f.transactions)
    counts["bad_rows"] = sum(bad.values())
    return filings, failed, counts


def _read_lines(zf: zipfile.ZipFile, wanted, bad: Counter) -> dict[str, list[dict]]:
    lines = defaultdict(list)
    fn_cols: list[str] = []
    for r in _rows(zf, "NONDERIV_TRANS", bad):
        if r["ACCESSION_NUMBER"] not in wanted:
            continue
        if not fn_cols:
            fn_cols = [k for k in r if k.endswith("_FN")]
        lines[r["ACCESSION_NUMBER"]].append(
            {
                "sk": int(r["NONDERIV_TRANS_SK"]),
                "title": r["SECURITY_TITLE"] or None,
                "date": ds_date(r["TRANS_DATE"]),
                "code": r["TRANS_CODE"] or None,
                "ad": r["TRANS_ACQUIRED_DISP_CD"] or None,
                "shares": _num(r["TRANS_SHARES"]),
                "price": _num(r["TRANS_PRICEPERSHARE"]),
                "after": _num(r["SHRS_OWND_FOLWNG_TRANS"]),
                "di": r["DIRECT_INDIRECT_OWNERSHIP"] or None,
                "fn": _fn_ids(*(r[k] for k in fn_cols)),
                "price_fn": _fn_ids(r["TRANS_PRICEPERSHARE_FN"]),
            }
        )
    return lines


def _insider_rel(rel: str) -> bool:
    return any(x in rel for x in ("Director", "Officer", "TenPercentOwner"))


def build_sale_filings(
    zf: zipfile.ZipFile, cfg: dict, skip: set[str], rewrite: set[str]
) -> tuple[list[Filing], list[tuple[str, str]], Counter]:
    """Sale filings to store from one quarter (M5): Form 4/4A with a code-S line and a
    director, officer or 10% owner. `skip` = accessions already stored; those in `rewrite`
    (reference filings stored without footnotes) are built again. Footnotes are read to set
    the flags but not stored."""
    hour = cfg.get("history", {}).get("available_hour_et", 22)
    counts: Counter = Counter()
    bad: Counter = Counter()
    subs = {}
    for r in _rows(zf, "SUBMISSION", bad):
        if r["DOCUMENT_TYPE"] not in FORM4_TYPES:
            continue
        a = r["ACCESSION_NUMBER"]
        if a in skip and a not in rewrite:
            counts["already_stored"] += 1
            continue
        subs[a] = r
    lines = _read_lines(zf, subs, bad)
    with_s = {a for a, ls in lines.items() if any(x["code"] == "S" for x in ls)}
    owners = defaultdict(list)
    for r in _rows(zf, "REPORTINGOWNER", bad):
        if r["ACCESSION_NUMBER"] in with_s:
            owners[r["ACCESSION_NUMBER"]].append(r)
    keep = {a for a in with_s if any(_insider_rel(o["RPTOWNER_RELATIONSHIP"] or "")
                                     for o in owners[a])}  # fmt: skip
    counts["sale_filings"] = len(keep)
    counts["rewritten"] = len(keep & rewrite)
    counts["no_insider_owner"] = len(with_s - keep)
    footnotes = defaultdict(dict)
    for r in _rows(zf, "FOOTNOTES", bad):
        if r["ACCESSION_NUMBER"] in keep:
            footnotes[r["ACCESSION_NUMBER"]][r["FOOTNOTE_ID"]] = " ".join(r["FOOTNOTE_TXT"].split())
    filings, failed = [], []
    for acc in sorted(keep):
        try:
            f = _filing(subs[acc], owners[acc], lines[acc], footnotes[acc], hour)
        except ValueError as e:
            failed.append((acc, str(e)))
            continue
        f.footnotes = {}  # flags are set; the text stays on EDGAR
        filings.append(f)
    counts["filings"] = len(filings)
    counts["build_failed"] = len(failed)
    counts["s_lines"] = sum(t.code == "S" for f in filings for t in f.transactions)
    for f in filings:
        for t in f.transactions:
            if t.code == "S":
                counts["s_plan"] += t.is_10b5_1
                if t.sale_note:
                    counts[f"s_{t.sale_note}"] += 1
    counts["bad_rows"] = sum(bad.values())
    return filings, failed, counts


def reference_filings(conn) -> set[str]:
    """Data set filings stored without footnotes (M2's S/F reference filings): Form 4 from a
    data set without a code-P line."""
    rows = conn.execute(
        """SELECT f.accession FROM filings f WHERE f.source = 'dataset' AND f.form_type = '4'
           AND f.parse_status = 'ok' AND NOT EXISTS (SELECT 1 FROM transactions t
           WHERE t.accession = f.accession AND t.code = 'P')"""
    )
    return {r[0] for r in rows}


def load_sales_quarter(conn, zf: zipfile.ZipFile, quarter: str, cfg: dict) -> dict:
    """Store one quarter's sale filings in a single transaction and mark it loaded."""
    rewrite = reference_filings(conn)
    filings, failed, counts = build_sale_filings(zf, cfg, store.stored_accessions(conn), rewrite)
    with conn:
        for f in filings:
            if f.accession in rewrite:  # keep an exact acceptance time filled in earlier
                old = conn.execute(
                    "SELECT accepted_at, accepted_at_method FROM filings WHERE accession=?",
                    (f.accession,),
                ).fetchone()
                if old and old["accepted_at_method"] == "acceptance":
                    f.accepted_at, f.accepted_at_method = old["accepted_at"], "acceptance"
            store.write_filing(conn, f, "dataset")
        for acc, err in failed:
            if acc in rewrite:
                continue  # stored before; keep it as it was
            conn.execute(
                """INSERT OR REPLACE INTO filings(accession, source, parse_status, parse_error,
                   fetched_at) VALUES (?, 'dataset', 'error', ?, ?)""",
                (acc, err[:2000], now()),
            )
        counts = dict(counts)
        set_meta(
            conn, f"dataset_sales_quarter:{quarter}", json.dumps({"loaded_at": now(), **counts})
        )
    return counts


def classify_stored_sales(conn) -> dict:
    """Set sale_note on stored code-S lines from their stored footnotes (feed, index and full
    data set filings). Lines of filings stored without footnotes keep the note they were
    loaded with. The filing's remarks are not stored, so only footnotes count here."""
    fns = defaultdict(dict)
    for r in conn.execute(
        """SELECT fn.accession, fn.fn_id, fn.text FROM footnotes fn WHERE fn.accession IN
           (SELECT DISTINCT accession FROM transactions WHERE code = 'S')"""
    ):
        fns[r["accession"]][r["fn_id"]] = r["text"] or ""
    counts: Counter = Counter()
    with conn:
        for r in conn.execute(
            "SELECT id, accession, footnote_ids FROM transactions WHERE code = 'S'"
        ).fetchall():
            if r["accession"] not in fns:
                continue
            ids = json.loads(r["footnote_ids"] or "[]")
            note = sale_note(" ".join(fns[r["accession"]].get(i, "") for i in ids))
            conn.execute("UPDATE transactions SET sale_note=? WHERE id=?", (note, r["id"]))
            counts["lines"] += 1
            if note:
                counts[note] += 1
    return dict(counts)


def loaded_sales_quarters(conn) -> list[str]:
    rows = conn.execute("SELECT key FROM meta WHERE key LIKE 'dataset_sales_quarter:%'")
    return sorted((r[0].split(":", 1)[1] for r in rows), key=quarter_key)


def _filing(s: dict, owner_rows: list[dict], line_rows: list[dict], fns: dict, hour: int):
    filed = ds_date(s["FILING_DATE"])
    if not filed:
        raise ValueError(f"bad FILING_DATE {s['FILING_DATE']!r}")
    if not owner_rows:
        raise ValueError("no reporting owner")
    aff_raw = (s.get("AFF10B5ONE") or "").strip().lower()  # column absent before 2023 files
    aff = None if not aff_raw else aff_raw in ("1", "true")
    remarks = (s.get("REMARKS") or "").strip() or None
    owners = []
    for o in owner_rows:
        # One text field, e.g. "Director,Officer"; older files write "TenPercentOwnerOther".
        rel = o["RPTOWNER_RELATIONSHIP"] or ""
        owners.append(
            Owner(
                cik=int(o["RPTOWNERCIK"]),
                name=o["RPTOWNERNAME"] or "",
                is_director="Director" in rel,
                is_officer="Officer" in rel,
                officer_title=o["RPTOWNER_TITLE"] or None,
                is_ten_pct="TenPercentOwner" in rel,
                is_other="Other" in rel,
                other_text=o["RPTOWNER_TXT"] or None,
            )
        )
    txns = [
        build_transaction(
            line_no=i,  # SK order = XML line order (verified)
            security_title=x["title"],
            txn_date=x["date"],
            code=x["code"],
            acq_disp=x["ad"],
            shares=x["shares"],
            price=x["price"],
            shares_after=x["after"],
            direct_indirect=x["di"],
            fn_ids=x["fn"],
            price_fn_ids=x["price_fn"],
            footnotes=fns,
            remarks=remarks,
            aff10b5_one=aff,
        )
        for i, x in enumerate(sorted(line_rows, key=lambda x: x["sk"]), 1)
    ]
    return Filing(
        accession=s["ACCESSION_NUMBER"],
        form_type=s["DOCUMENT_TYPE"],
        accepted_at=day_at_et(filed, hour),
        filed_date=filed,
        period_of_report=ds_date(s["PERIOD_OF_REPORT"]),
        date_of_original_submission=ds_date(s["DATE_OF_ORIG_SUB"]),
        issuer_cik=int(s["ISSUERCIK"]),
        issuer_name=s["ISSUERNAME"] or None,
        ticker=(s["ISSUERTRADINGSYMBOL"] or "").strip() or None,
        foreign_ticker=None,
        aff10b5_one=aff,
        owners=owners,
        transactions=txns,
        footnotes=fns,
        remarks=remarks,
        accepted_at_method="filing_date_2200",
    )


def load_quarter(conn, zf: zipfile.ZipFile, quarter: str, cfg: dict) -> dict:
    """Store one quarter in a single transaction and mark it loaded."""
    filings, failed, counts = build_filings(zf, cfg, store.stored_accessions(conn))
    with conn:
        for f in filings:
            store.write_filing(conn, f, "dataset")
        for acc, err in failed:
            conn.execute(
                """INSERT OR REPLACE INTO filings(accession, source, parse_status, parse_error,
                   fetched_at) VALUES (?, 'dataset', 'error', ?, ?)""",
                (acc, err[:2000], now()),
            )
        counts = dict(counts)
        set_meta(conn, f"dataset_quarter:{quarter}", json.dumps({"loaded_at": now(), **counts}))
        _update_cutoff(conn)
    return counts


def loaded_quarters(conn) -> list[str]:
    rows = conn.execute("SELECT key FROM meta WHERE key LIKE 'dataset_quarter:%'")
    return sorted((r[0].split(":", 1)[1] for r in rows), key=quarter_key)


def _update_cutoff(conn) -> None:
    """Events that qualified up to the end of the newest loaded quarter are historical.
    Filings made after 17:30 ET on a quarter's last business day are in the next quarter,
    so the last day at 22:00 ET is after every filing in it."""
    qs = loaded_quarters(conn)
    if qs:
        set_meta(conn, "history_cutoff", day_at_et(quarter_end(qs[-1]).isoformat(), 22))


def run_history(
    conn,
    client,
    cfg: dict,
    from_year: int,
    to_quarter: str | None = None,
    fetch: bool = True,
    log: Callable[[str], None] = lambda m: None,
    sales: bool = False,
) -> dict:
    """Load missing quarters, then detect events. With fetch, also fill exact acceptance times
    for issuers with events and fetch their issuer data, then detect again. With sales (M5),
    also load each quarter's sale filings and detect sell events; each zip is downloaded once
    per run, for whichever part is missing."""
    from .events import run_detection
    from .issuers import refresh_filing_times
    from .sides import BUY, SELL

    h = cfg.get("history", {})
    page = client.get_bytes(h["page_url"])
    if page is None:
        raise RuntimeError("data sets page not found")
    quarters = list_quarters(page.decode("utf-8", "replace"))
    if not quarters:
        raise RuntimeError("no quarterly zip links found on the data sets page")
    lo = (from_year, 1)
    hi = quarter_key(to_quarter) if to_quarter else max(map(quarter_key, quarters))
    wanted = sorted((q for q in quarters if lo <= quarter_key(q) <= hi), key=quarter_key)
    done = set(loaded_quarters(conn))
    done_sales = set(loaded_sales_quarters(conn)) if sales else set(wanted)
    totals: Counter = Counter()
    sale_totals: Counter = Counter()
    out: dict = {"quarters_listed": len(wanted), "quarters_already_loaded": 0}
    loaded = 0
    for q in wanted:
        if q in done and q in done_sales:
            out["quarters_already_loaded"] += 1
            continue
        raw = client.get_bytes(quarters[q])
        if raw is None:
            raise RuntimeError(f"{q}: zip not found at {quarters[q]}")
        loaded += 1
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:  # read in memory, nothing kept on disk
            if q not in done:
                c = load_quarter(conn, zf, q, cfg)
                totals.update(c)
                log(
                    f"{q}: {c['filings']} filings stored ({c['p_filings']} with P, "
                    f"{c['reference_filings']} reference), {c['already_stored']} already "
                    f"stored, {c['build_failed']} failed, {c['bad_rows']} bad rows"
                )
            if q not in done_sales:
                c = load_sales_quarter(conn, zf, q, cfg)
                sale_totals.update(c)
                log(
                    f"{q} sales: {c.get('filings', 0)} filings stored ({c.get('rewritten', 0)} "
                    f"rewritten), {c.get('s_lines', 0)} S lines: {c.get('s_plan', 0)} 10b5-1, "
                    f"{c.get('s_sell_to_cover', 0)} sell-to-cover, {c.get('s_forced', 0)} "
                    f"forced, {c.get('s_non_market', 0)} not on the market; "
                    f"{c.get('build_failed', 0)} failed"
                )
    out["quarters_loaded"] = loaded
    out["loaded"] = dict(totals)
    out["history_cutoff"] = get_meta(conn, "history_cutoff")
    sides = [BUY]
    if sales:
        out["sales_loaded"] = dict(sale_totals)
        out["sale_notes_from_stored_footnotes"] = classify_stored_sales(conn)
        sides.append(SELL)

    if fetch:  # a first pass finds the events whose filing times are needed
        for side in sides:
            log(f"detecting {side.name} events…")
            run_detection(conn, cfg, None, side=side)
        log("filling exact acceptance times for issuers with events…")
        out["filing_times"] = refresh_filing_times(conn, client, log=log)
    out["detection"] = {}
    for side in sides:
        log(f"{'fetching issuer data and ' if fetch else ''}detecting {side.name} events…")
        out["detection"][side.name] = run_detection(
            conn, cfg, client if fetch else None, log=log, side=side
        )
    return out
