"""M3 poller and reconciliation: real feed fixture, fake SEC responses, no network."""

import json
from datetime import date

import httpx

from radar import cli, live
from radar.feeds import FEED_PAGE_SIZE, parse_feed
from radar.sec_client import SecClient

from .conftest import FIXTURES, fixture_bytes

FEED = (FIXTURES / "atom_getcurrent_type4__2026-12-08.xml").read_bytes()
P_FILING = "p_officer_plain"  # 0001213900-26-126999


def client_for(routes: dict) -> SecClient:
    """routes: substring of the URL -> bytes, dict (JSON) or int (status)."""
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        seen.append(url)
        for key, body in routes.items():
            if key in url:
                if isinstance(body, int):
                    return httpx.Response(body)
                if isinstance(body, dict):
                    return httpx.Response(200, json=body)
                return httpx.Response(200, content=body)
        return httpx.Response(404)

    c = SecClient(user_agent="Test test@example.com", transport=httpx.MockTransport(handler),
                  sleep=lambda s: None)  # fmt: skip
    c.seen = seen
    return c


def test_parse_feed_real_page():
    entries, rows = parse_feed(FEED)
    assert rows == 100
    # 14 Form 4 rows (issuer + reporting owner rows) are 7 filings; 424B2, 497 etc. are skipped
    assert len(entries) == 7 and {e.form_type for e in entries} == {"4"}
    e = entries[0]
    assert e.accession == "0001825274-26-000014"
    assert e.accepted_at == "2026-12-08T15:58:40Z"  # 10:58:40 EST
    assert e.url == "https://www.sec.gov/Archives/edgar/data/1829576/0001825274-26-000014.txt"


def page(accessions: list[str], rows: int = FEED_PAGE_SIZE) -> bytes:
    """A synthetic feed page: one Form 4 row per accession, padded with 424B2 rows."""
    ent = []
    for k, acc in enumerate(accessions):
        ent.append(f"""<entry><title>4 - X (0000000001) (Issuer)</title>
<link rel="alternate" type="text/html" href="https://www.sec.gov/Archives/edgar/data/1/x/{acc}-index.htm"/>
<updated>2026-12-08T10:{59 - k:02d}:00-05:00</updated>
<category scheme="https://www.sec.gov/" label="form type" term="4"/>
<id>urn:tag:sec.gov,2008:accession-number={acc}</id></entry>""")
    for _ in range(rows - len(accessions)):
        ent.append("""<entry><title>424B2</title><link href="https://www.sec.gov/Archives/edgar/data/9/x/y"/>
<updated>2026-12-08T10:00:00-05:00</updated><category term="424B2"/>
<id>urn:tag:sec.gov,2008:accession-number=0000000009-26-000009</id></entry>""")
    return f'<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">{"".join(ent)}</feed>'.encode()


def acc(n: int) -> str:
    return f"0000000001-26-{n:06d}"


def store_acc(conn, a: str) -> None:
    conn.execute("INSERT INTO filings(accession, source, parse_status) VALUES (?, 'index', 'ok')", (a,))
    conn.commit()


def test_poll_feed_pages_until_stored_plus_overlap(conn):
    store_acc(conn, acc(5))
    pages = {
        "start=0&": page([acc(1), acc(2)]),
        "start=100&": page([acc(3), acc(5), acc(4)]),  # stored acc 5: one more page, then stop
        "start=200&": page([acc(6), acc(2)]),  # repeated row on a live feed: deduped
        "start=300&": page([acc(7)]),
    }
    client = client_for(pages)
    counts = live.new_counts()
    todo = live.poll_feed(conn, client, counts, max_pages=10, overlap_pages=1)
    assert counts["pages"] == 3 and not counts["page_limit_reached"]
    assert sorted(e.accession for e in todo) == [acc(n) for n in (1, 2, 3, 4, 6)]
    assert [e.accepted_at for e in todo] == sorted(e.accepted_at for e in todo)  # oldest first


def test_poll_feed_short_page_and_page_limit(conn):
    client = client_for({"start=0&": page([acc(1)], rows=40)})
    counts = live.new_counts()
    assert len(live.poll_feed(conn, client, counts, max_pages=5)) == 1 and counts["pages"] == 1
    client = client_for({"start=": page([acc(1)])})  # never a stored accession
    counts = live.new_counts()
    live.poll_feed(conn, client, counts, max_pages=3)
    assert counts["pages"] == 3 and counts["page_limit_reached"]


def test_fetch_filings_stores_failures(conn):
    class E:
        def __init__(self, a, url):
            self.accession, self.url = a, url

    client = client_for({"good": fixture_bytes(P_FILING), "bad": b"not a filing", "gone": 404})
    counts = live.new_counts()
    failed = live.fetch_filings(conn, client, [E("0001213900-26-126999", "https://x/good"),
                                              E("a-bad", "https://x/bad"),
                                              E("a-gone", "https://x/gone")], "feed", counts)  # fmt: skip
    assert failed == ["a-gone"]
    assert (counts["parsed"], counts["parse_failed"], counts["fetch_failed"], counts["p_lines"]) == (1, 1, 1, 1)
    st = dict(conn.execute("SELECT accession, parse_status FROM filings").fetchall())
    assert st == {"0001213900-26-126999": "ok", "a-bad": "error", "a-gone": "fetch_error"}
    assert live.needs_detection(counts)


def test_reconcile_fetches_misses_and_records_days(conn):
    idx = (FIXTURES / "form.20261204.sample.idx").read_bytes()
    listing = {"directory": {"item": [{"name": "form.20261204.idx"}, {"name": "form.20261203.idx"}]}}
    from radar.feeds import parse_form_index

    entries = parse_form_index(idx.decode("latin-1"))
    for e in entries[1:]:
        store_acc(conn, e.accession)
    missed = entries[0]
    client = client_for({"QTR4/index.json": listing, "form.20261204.idx": idx,
                         "form.20261203.idx": 403, missed.accession: fixture_bytes(P_FILING)})  # fmt: skip
    counts = live.new_counts()
    # Dec 3 is listed but answers 403: skipped, not recorded, tried again next run
    rows = live.reconcile(conn, client, counts, lookback_days=10, today=date(2026, 12, 4))
    assert rows == [{"day": "2026-12-04", "index_count": len(entries),
                     "stored_count": len(entries) - 1, "missing_fetched": 1, "status": "ok"}]  # fmt: skip
    assert live.reconcile(conn, client, live.new_counts(), 10, today=date(2026, 12, 4)) == []
    assert any("form.20261203.idx" in u for u in client.seen)


def test_reconcile_marks_unrecovered(conn):
    idx = (FIXTURES / "form.20261204.sample.idx").read_bytes()
    listing = {"directory": {"item": [{"name": "form.20261204.idx"}]}}
    client = client_for({"index.json": listing, "form.20261204.idx": idx})  # filings: 404
    rows = live.reconcile(conn, client, live.new_counts(), 10, today=date(2026, 12, 4))
    assert rows[0]["status"].startswith("unrecovered") and rows[0]["missing_fetched"] == 0
    # not ok: tried again next time
    assert len(live.reconcile(conn, client, live.new_counts(), 10, today=date(2026, 12, 4))) == 1


def test_cli_poll_records_run(conn, cfg, monkeypatch, capsys):
    client = client_for({"start=0&": page([acc(1)], rows=10), acc(1): fixture_bytes(P_FILING)})
    monkeypatch.setattr(cli, "_setup", lambda: (cfg, conn))
    monkeypatch.setattr(cli.SecClient, "from_config", classmethod(lambda c, cfg, **kw: client))
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    assert cli.main(["poll"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("poll ok")
    run = conn.execute("SELECT * FROM runs WHERE job = 'poll'").fetchone()
    c = json.loads(run["counts"])
    assert run["status"] == "ok" and c["parsed"] == 1 and c["p_lines"] == 1 and "detection" in c
