"""Data set loader (history.py) and exact filing times. Fixtures are real data set rows
(tests/fixtures/dataset_*), plus the original .txt of two of those filings."""

import io
import json
import zipfile

import httpx
import pytest

from radar import store
from radar.events import mark_historical, resolve_amendments, run_detection
from radar.form4 import parse_submission
from radar.history import (
    build_filings,
    day_at_et,
    ds_date,
    list_quarters,
    load_quarter,
    loaded_quarters,
    quarter_end,
    run_history,
)
from radar.issuers import refresh_filing_times
from radar.sec_client import SecClient

from .conftest import FIXTURES, fixture_bytes

ROUNDED = "0001536588-26-000023"  # 4 P lines; data set prices rounded to 2 decimals
QUOTED = "0001213900-26-100498"  # footnotes with quotes (CSV-quoted in the data set)
AMEND = "0001493152-26-036583"  # 4/A with a P line
REF = "0001213900-26-095244"  # S-only filing at the same issuer as QUOTED
OTHER = "0001786299-26-000009"  # S-only filing at an issuer without P: skipped
FORM3 = "0000947871-26-000739"
BOX = "0001437749-26-029357"  # P with the 10b5-1 box checked


def quarter_zip(name: str) -> zipfile.ZipFile:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for p in sorted((FIXTURES / name).glob("*.tsv")):
            zf.write(p, p.name)
    buf.seek(0)
    return zipfile.ZipFile(buf)


def zip_bytes(name: str) -> bytes:
    zf = quarter_zip(name)
    zf.fp.seek(0)
    return zf.fp.read()


def client_for(routes: dict):
    def handler(req):
        body = routes.get(str(req.url))
        if body is None:
            return httpx.Response(404)
        if isinstance(body, bytes):
            return httpx.Response(200, content=body)
        return httpx.Response(200, content=json.dumps(body).encode())

    c = SecClient(
        user_agent="Test test@example.com",
        transport=httpx.MockTransport(handler),
        sleep=lambda s: None,
    )
    c.urls = []
    orig = c.get

    def get(url):
        c.urls.append(url)
        return orig(url)

    c.get = get
    return c


# ---------------------------------------------------------------- format helpers


def test_list_quarters_reads_both_url_prefixes():
    html = """
      <a href="/files/datastandardsinnovation/data/insider-transactions-data-sets/2026q3_form345.zip">
      <a href="/files/structureddata/data/insider-transactions-data-sets/2016q1_form345.zip">
      <a href="/files/insider_transactions_readme.pdf">
    """
    q = list_quarters(html)
    assert q == {
        "2026q3": "https://www.sec.gov/files/datastandardsinnovation/data/"
        "insider-transactions-data-sets/2026q3_form345.zip",
        "2016q1": "https://www.sec.gov/files/structureddata/data/"
        "insider-transactions-data-sets/2016q1_form345.zip",
    }


def test_dates_and_filing_date_upper_bound():
    assert ds_date("31-JUL-2026") == "2026-07-31"
    assert ds_date("") is None
    assert day_at_et("2026-07-31", 22) == "2026-08-01T02:00:00Z"  # EDT
    assert day_at_et("2016-01-15", 22) == "2016-01-16T03:00:00Z"  # EST
    assert quarter_end("2026q3").isoformat() == "2026-09-30"
    assert quarter_end("2016q1").isoformat() == "2016-03-31"


# ---------------------------------------------------------------- building filings


def _built(cfg, name="dataset_2026q3", skip=frozenset()):
    filings, failed, counts = build_filings(quarter_zip(name), cfg, set(skip))
    return {f.accession: f for f in filings}, failed, counts


def test_selection_keeps_p_amendments_and_reference_filings(cfg):
    by_acc, failed, counts = _built(cfg)
    assert set(by_acc) == {ROUNDED, QUOTED, AMEND, REF, BOX}
    assert OTHER not in by_acc and FORM3 not in by_acc
    assert not failed
    assert counts["reference_filings"] == 1
    assert counts["bad_rows"] == 0
    assert by_acc[REF].footnotes == {}  # reference filings: lines and owners only
    assert all(f.accepted_at_method == "filing_date_2200" for f in by_acc.values())
    assert by_acc[ROUNDED].accepted_at == day_at_et(by_acc[ROUNDED].filed_date, 22)
    assert by_acc[ROUNDED].xml == b""


@pytest.mark.parametrize("acc", [ROUNDED, QUOTED])
def test_data_set_matches_xml_parser(cfg, acc):
    """Same filing from both sources: same owners, footnotes, lines and flags; prices equal
    up to the data set's 2-decimal rounding."""
    by_acc, _, _ = _built(cfg)
    ds = by_acc[acc]
    xml = parse_submission(
        fixture_bytes(f"ds_compare_{'rounded_prices' if acc == ROUNDED else 'quoted_footnotes'}")
    )
    assert ds.filed_date == xml.filed_date
    assert ds.accepted_at >= xml.accepted_at  # 22:00 ET is an upper bound
    assert (ds.form_type, ds.issuer_cik, ds.ticker, ds.aff10b5_one) == (
        xml.form_type, xml.issuer_cik, xml.ticker, xml.aff10b5_one
    )  # fmt: skip
    assert ds.footnotes == xml.footnotes

    def owner_key(f):  # row order differs between sources; detection keys on CIK
        return sorted(
            (o.cik, o.is_director, o.is_officer, o.officer_title, o.is_ten_pct, o.is_other)
            for o in f.owners
        )

    assert owner_key(ds) == owner_key(xml)
    assert len(ds.transactions) == len(xml.transactions)
    for a, b in zip(ds.transactions, xml.transactions, strict=True):
        assert (a.line_no, a.code, a.txn_date, a.security_title, a.acq_disp) == (
            b.line_no, b.code, b.txn_date, b.security_title, b.acq_disp
        )  # fmt: skip
        assert (a.is_10b5_1, a.is_10b5_1_method, a.price_is_weighted_avg) == (
            b.is_10b5_1, b.is_10b5_1_method, b.price_is_weighted_avg
        )  # fmt: skip
        assert set(a.footnote_ids) == set(b.footnote_ids)
        assert a.price == pytest.approx(b.price, abs=0.005)
        assert a.shares == pytest.approx(b.shares, abs=0.005)


def test_rounded_price_is_kept_as_given(cfg):
    by_acc, _, _ = _built(cfg)
    prices = [t.price for t in by_acc[ROUNDED].transactions]
    assert prices == [2.53, 2.53, 2.55, 2.6]  # XML: 2.525, 2.527, 2.545, 2.604


def test_10b5_1_box_from_submission(cfg):
    by_acc, _, _ = _built(cfg)
    (t,) = by_acc[BOX].transactions
    assert by_acc[BOX].aff10b5_one is True
    assert (t.is_10b5_1, t.is_10b5_1_method) == (True, "checkbox")


def test_old_files_without_box_column_use_footnotes_and_odd_relationships(cfg):
    by_acc, failed, counts = _built(cfg, "dataset_2016q1")
    assert not failed and counts["bad_rows"] == 0
    odd = by_acc["0001179110-16-022400"]
    assert odd.aff10b5_one is None  # no AFF10B5ONE column before the 2023+ re-extracts
    (o,) = odd.owners  # relationship written "DirectorOther"
    assert (o.is_director, o.is_officer, o.is_ten_pct, o.is_other) == (True, False, False, True)
    assert all(t.is_10b5_1_method == "footnote" for t in odd.transactions)
    assert [t.shares for t in odd.transactions] == [1.0, 28.0, 150.0, 200.0, 300.0]  # SK order
    joint = by_acc["0001104659-16-109064"]
    assert sum(o.is_director for o in joint.owners) == 1
    assert sum(o.is_ten_pct for o in joint.owners) == 6


# ---------------------------------------------------------------- storing


def test_load_quarter_stores_and_skips_already_stored(conn, cfg):
    # The same filing came in earlier from the daily index (exact time, unrounded prices).
    store.save_filing(conn, parse_submission(fixture_bytes("ds_compare_rounded_prices")), "index")
    counts = load_quarter(conn, quarter_zip("dataset_2026q3"), "2026q3", cfg)
    assert counts["already_stored"] == 1
    row = conn.execute(
        "SELECT source, accepted_at_method FROM filings WHERE accession=?", (ROUNDED,)
    ).fetchone()
    assert tuple(row) == ("index", "acceptance")
    prices = [r[0] for r in conn.execute(
        "SELECT price FROM transactions WHERE accession=? ORDER BY line_no", (ROUNDED,))]  # fmt: skip
    assert prices == [2.525, 2.527, 2.545, 2.604]
    n = conn.execute("SELECT COUNT(*) FROM filings WHERE source='dataset'").fetchone()[0]
    assert n == 4
    assert loaded_quarters(conn) == ["2026q3"]
    assert store.get_meta(conn, "history_cutoff") == "2026-10-01T02:00:00Z"
    # A later daily-index backfill skips data set accessions too.
    assert QUOTED in store.stored_accessions(conn)


def test_transactions_get_available_at_and_raw_xml_not_stored(conn, cfg):
    load_quarter(conn, quarter_zip("dataset_2026q3"), "2026q3", cfg)
    r = conn.execute(
        "SELECT f.raw_xml_gz, f.accepted_at, t.available_at FROM filings f "
        "JOIN transactions t USING (accession) WHERE accession=?",
        (QUOTED,),
    ).fetchone()
    assert r["raw_xml_gz"] is None
    assert r["accepted_at"] == r["available_at"] == "2026-09-17T02:00:00Z"


def test_run_history_loads_new_quarters_only(conn, cfg):
    page = (
        b'<a href="/files/structureddata/data/insider-transactions-data-sets/2016q1_form345.zip">'
        b'<a href="/files/structureddata/data/insider-transactions-data-sets/2015q4_form345.zip">'
        b'<a href="/files/x/insider-transactions-data-sets/2026q3_form345.zip">'
    )
    base = "https://www.sec.gov/files"
    routes = {
        cfg["history"]["page_url"]: page,
        f"{base}/structureddata/data/insider-transactions-data-sets/2016q1_form345.zip": zip_bytes(
            "dataset_2016q1"
        ),
        f"{base}/x/insider-transactions-data-sets/2026q3_form345.zip": zip_bytes("dataset_2026q3"),
    }
    c = client_for(routes)
    out = run_history(conn, c, cfg, from_year=2016, fetch=False)
    assert out["quarters_loaded"] == 2 and out["quarters_listed"] == 2  # 2015q4 not wanted
    assert loaded_quarters(conn) == ["2016q1", "2026q3"]
    c.urls.clear()
    out = run_history(conn, c, cfg, from_year=2016, fetch=False)
    assert out["quarters_loaded"] == 0 and out["quarters_already_loaded"] == 2
    assert c.urls == [cfg["history"]["page_url"]]  # no zip downloaded again


# ---------------------------------------------------------------- exact filing times


def _dataset_event(conn, cfg):
    """Load the 2026q3 fixture and detect: QUOTED is a $5.3M buy (one event)."""
    load_quarter(conn, quarter_zip("dataset_2026q3"), "2026q3", cfg)
    run_detection(conn, cfg)
    ev = conn.execute("SELECT * FROM buy_events WHERE issuer_cik=1439124").fetchone()
    assert ev is not None
    return ev


def test_filing_times_replaced_from_company_record(conn, cfg):
    ev = _dataset_event(conn, cfg)
    assert ev["qualified_at"] == "2026-09-17T02:00:00Z"  # filing date 22:00 ET
    assert ev["historical"] == 1
    sub = "https://data.sec.gov/submissions/CIK0001439124.json"
    routes = {
        sub: {
            "name": "AXIA Energia S.A.",
            "filings": {
                "recent": {
                    "accessionNumber": [QUOTED, "0000000000-26-000001"],
                    "acceptanceDateTime": ["2026-09-16T19:54:56.000Z", "2026-09-01T12:00:00.000Z"],
                    "form": ["4", "6-K"],
                },
                "files": [
                    {
                        "name": "CIK0001439124-submissions-001.json",
                        "filingFrom": "2014-05-01",
                        "filingTo": "2022-11-02",
                    },
                ],
            },
        }
    }
    c = client_for(routes)
    counts = refresh_filing_times(conn, c)
    assert counts["updated"] == 1 and counts["not_listed"] == 0 and counts["pages"] == 0
    assert c.urls == [sub]  # the older page covers no needed date: not fetched
    f = conn.execute(
        "SELECT accepted_at, accepted_at_method FROM filings WHERE accession=?", (QUOTED,)
    ).fetchone()
    assert tuple(f) == ("2026-09-16T19:54:56Z", "acceptance")
    avail = {r[0] for r in conn.execute(
        "SELECT available_at FROM transactions WHERE accession=?", (QUOTED,))}  # fmt: skip
    assert avail == {"2026-09-16T19:54:56Z"}
    # REF (same issuer, not an event member) isn't listed: keeps the upper bound.
    m = conn.execute("SELECT accepted_at_method FROM filings WHERE accession=?", (REF,)).fetchone()
    assert m[0] == "filing_date_2200"
    # The company record was saved on the way, and the issuer is done.
    i = conn.execute("SELECT name, record_fetched_at FROM issuers WHERE cik=1439124").fetchone()
    assert i["name"] == "AXIA Energia S.A." and i["record_fetched_at"]
    c.urls.clear()
    assert refresh_filing_times(conn, c)["issuers"] == 0 and c.urls == []
    run_detection(conn, cfg)
    ev = conn.execute("SELECT qualified_at FROM buy_events WHERE issuer_cik=1439124").fetchone()
    assert ev[0] == "2026-09-16T19:54:56Z"


def test_filing_times_fetch_older_page_when_needed(conn, cfg):
    _dataset_event(conn, cfg)
    base = "https://data.sec.gov/submissions"
    routes = {
        f"{base}/CIK0001439124.json": {
            "filings": {
                "recent": {"accessionNumber": [], "acceptanceDateTime": []},
                "files": [
                    {"name": "p-old.json", "filingFrom": "2010-01-01", "filingTo": "2015-12-31"},
                    {"name": "p-new.json", "filingFrom": "2016-01-01", "filingTo": "2026-09-30"},
                ],
            }
        },
        f"{base}/p-new.json": {
            "accessionNumber": [QUOTED],
            "acceptanceDateTime": ["2026-10-05T14:00:00.000Z"],  # filing-date adjustment
        },
    }
    c = client_for(routes)
    counts = refresh_filing_times(conn, c)
    assert counts["pages"] == 1 and counts["updated"] == 1
    assert counts["later_than_filing_date"] == 1
    assert f"{base}/p-old.json" not in c.urls


def test_filing_times_missing_issuer_keeps_upper_bound(conn, cfg):
    _dataset_event(conn, cfg)
    counts = refresh_filing_times(conn, client_for({}))
    assert counts["updated"] == 0 and counts["not_listed"] == 1
    m = conn.execute("SELECT accepted_at_method FROM filings WHERE accession=?", (QUOTED,))
    assert m.fetchone()[0] == "filing_date_2200"


# ---------------------------------------------------------------- historical, amendments


def test_events_after_cutoff_are_not_historical(conn, cfg):
    _dataset_event(conn, cfg)
    store.set_meta(conn, "history_cutoff", "2026-09-01T00:00:00Z")
    conn.commit()
    assert mark_historical(conn) == 0
    store.set_meta(conn, "history_cutoff", "2026-10-01T02:00:00Z")
    conn.commit()
    assert mark_historical(conn) == 1


def test_amendment_with_same_time_as_original_still_replaces_it(conn, cfg):
    """Data set filings from one day share the 22:00 time; the original must still count as
    earlier than its same-day amendment (tie broken by accession)."""
    from radar.form4 import Filing, Owner, build_transaction

    def filing(acc, form, orig=None):
        t = build_transaction(
            line_no=1, security_title="Common Stock", txn_date="2026-08-03", code="P",
            acq_disp="A", shares=10000, price=12.0, shares_after=50000, direct_indirect="D",
            fn_ids=[], price_fn_ids=[], footnotes={}, remarks=None, aff10b5_one=False,
        )  # fmt: skip
        return Filing(
            accession=acc, form_type=form, accepted_at="2026-08-05T02:00:00Z",
            filed_date="2026-08-04", period_of_report="2026-08-03",
            date_of_original_submission=orig, issuer_cik=77, issuer_name="Acme",
            ticker="ACME", foreign_ticker=None, aff10b5_one=False,
            owners=[Owner(5, "Doe Jane", True, False, None, False, False, None)],
            transactions=[t], footnotes={}, remarks=None,
            accepted_at_method="filing_date_2200",
        )  # fmt: skip

    store.save_filing(conn, filing("0000000001-26-000001", "4"), "dataset")
    store.save_filing(conn, filing("0000000001-26-000002", "4/A", "2026-08-04"), "dataset")
    assert resolve_amendments(conn) == 1
