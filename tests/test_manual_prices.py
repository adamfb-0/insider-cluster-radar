"""Manual price import and event returns (M2 Part B). Synthetic CSVs, no network."""

from datetime import date, timedelta

import pytest

from radar import cli
from radar.manual_prices import (
    PriceFileError,
    TickerError,
    close_time_utc,
    compute_event_returns,
    import_inbox,
    parse_price_csv,
    refresh_returns,
    resolve_ticker,
    ticker_context,
)

ACME, OLDCO, NEWCO, META = 1001, 1002, 1003, 1004


def trading_days(start: str, n: int) -> list[str]:
    d, out = date.fromisoformat(start), []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def nasdaq_csv(rows: list[tuple[str, float]]) -> str:
    """nasdaq.com layout: newest first, $ signs, MM/DD/YYYY."""
    lines = ["Date,Close/Last,Volume,Open,High,Low"]
    for d, c in sorted(rows, reverse=True):
        y, m, dd = d.split("-")
        lines.append(f"{m}/{dd}/{y},${c:.4f},123456,${c:.2f},${c:.2f},${c:.2f}")
    return "\n".join(lines) + "\n"


def series(start: str, n: int, first: float = 10.0, step: float = 0.1) -> list[tuple[str, float]]:
    return [(d, round(first + i * step, 4)) for i, d in enumerate(trading_days(start, n))]


@pytest.fixture
def db(conn):
    conn.executemany(
        "INSERT INTO issuers(cik, ticker, name, in_ticker_map) VALUES (?,?,?,?)",
        [(ACME, "ACME", "Acme Corp", 1), (OLDCO, None, "Old Co (delisted)", 0),
         (NEWCO, "OLD", "New Co", 1), (META, "META", "Meta Platforms", 1)],
    )  # fmt: skip
    conn.executemany(
        "INSERT INTO transactions(accession, line_no, issuer_cik, ticker_at_filing, txn_date, "
        "code) VALUES (?,?,?,?,?, 'P')",
        [("a1", 1, ACME, "acme", "2020-03-02"), ("a2", 1, OLDCO, "OLD", "2017-05-01"),
         ("a3", 1, OLDCO, "DEAD", "2018-05-01"), ("a4", 1, META, "FB", "2019-01-02")],
    )  # fmt: skip
    conn.commit()
    return conn


def add_event(conn, cik, qualified_at, start=None) -> int:
    cur = conn.execute(
        "INSERT INTO buy_events(issuer_cik, window_start, n_insiders, total_value, qualified_at) "
        "VALUES (?,?,3,500000,?)",
        (cik, start or qualified_at[:10], qualified_at),
    )
    conn.commit()
    return cur.lastrowid


def write(folder, name, text):
    folder.mkdir(exist_ok=True)
    (folder / name).write_text(text)


# ---------------------------------------------------------------- parsing


def test_nasdaq_format(cfg):
    pf = parse_price_csv(
        b"Date,Close/Last,Volume,Open,High,Low\n"
        b"12/04/2026,$1,234.50,1000,$1200,$1250,$1190\n".replace(b"$1,234.50", b'"$1,234.50"')
        + b"12/03/2026,$1200.00,900,$1,$1,$1\n",
        "ACME.csv", cfg,
    )  # fmt: skip
    assert pf.fmt == "nasdaq"
    assert pf.rows == [("2026-12-03", 1200.0), ("2026-12-04", 1234.5)]


def test_generic_format_iso_dates(cfg):
    pf = parse_price_csv(
        b"Date,Open,High,Low,Close,Volume\n2026-01-05,1,1,1,9.5,10\n", "X.csv", cfg
    )
    assert pf.fmt == "generic" and pf.rows == [("2026-01-05", 9.5)]


@pytest.mark.parametrize(
    "data, msg",
    [
        (b"", "empty"),
        (b"\xff\xfe\x00junk", "decode"),
        (b"Day,Price\n1,2\n", "no Date column"),
        (b"Date,Volume\n01/02/2026,5\n", "no Close/Last"),
        (b"Date,Close/Last\n", "no price rows"),
        (b"Date,Close/Last\n01/02/2026,$5\n01/03/2026,N/A\n", "line 3"),
        (b"Date,Close/Last\n01/02/2026,$5\n2026-01-05,$5\n", "doesn't match"),
        (b"Date,Close/Last\n01/02/2026,$5\n01/02/2026,$6\n", "appears twice"),
        (b"Date,Close/Last\n01/02/2026,$0\n", "positive"),
        (b"Date,Close/Last\n01/02/2026,$5,9\n", "columns"),
    ],
)
def test_unreadable_files(cfg, data, msg):
    with pytest.raises(PriceFileError, match=msg):
        parse_price_csv(data, "BAD.csv", cfg)


def test_unreadable_file_imports_nothing(db, cfg, tmp_path):
    inbox = tmp_path / "in"
    rows = series("2020-01-02", 30)
    text = nasdaq_csv(rows).replace("$10.5000", "#VALUE!")  # one bad row in the middle
    write(inbox, "ACME.csv", text)
    res = import_inbox(db, cfg, inbox, tmp_path / "none.yaml")
    assert res["results"] == [] and "line" in res["errors"][0]["error"]
    assert db.execute("SELECT COUNT(*) FROM price_imports").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM manual_prices").fetchone()[0] == 0


# ---------------------------------------------------------------- ticker → CIK


def test_ticker_resolution(db, tmp_path):
    ctx = ticker_context(db, {})
    assert resolve_ticker("ACME", ctx, "2020-12-31") == (ACME, None)  # today's ticker map
    cik, note = resolve_ticker("DEAD", ctx, "2018-12-31")  # delisted: ticker from its filings
    assert cik == OLDCO and "not listed today" in note
    # OLD: Old Co's ticker until 2017, reused by New Co today. A current file is New Co's;
    # a stale one may be Old Co's history, so it must be mapped by hand.
    cik, note = resolve_ticker("OLD", ctx, date.today().isoformat())
    assert cik == NEWCO and "Old Co" in note
    with pytest.raises(TickerError, match="(?s)ambiguous.*ends 2017-06-30.*ticker_overrides.yaml"):
        resolve_ticker("OLD", ctx, "2017-06-30")
    with pytest.raises(TickerError, match="ticker changed.*META.csv.*ticker_overrides"):
        resolve_ticker("FB", ctx)
    with pytest.raises(TickerError, match="no issuer"):
        resolve_ticker("ZZZZ", ctx)


def test_ticker_override(db, cfg, tmp_path):
    ov = tmp_path / "ticker_overrides.yaml"
    ov.write_text("OLD: 1002\nfb: 1004\n")
    inbox = tmp_path / "in"
    write(inbox, "OLD.csv", nasdaq_csv(series("2017-01-03", 10)))
    write(inbox, "FB.csv", nasdaq_csv(series("2017-01-03", 10)))
    res = import_inbox(db, cfg, inbox, ov)
    assert not res["errors"]
    assert {r["ticker"]: r["cik"] for r in res["results"]} == {"FB": META, "OLD": OLDCO}
    ov.write_text("OLD: 999\n")
    with pytest.raises(TickerError, match="not in the database"):
        resolve_ticker("OLD", ticker_context(db, {"OLD": 999}))
    db.execute("INSERT INTO issuers(cik, ticker, name, in_ticker_map) VALUES (1005,'ACME','Dup',1)")
    with pytest.raises(TickerError, match="ambiguous.*today's ticker map"):
        resolve_ticker("ACME", ticker_context(db, {}))


# ---------------------------------------------------------------- replace on newer file


def test_replace_on_newer_file(db, cfg, tmp_path):
    inbox, ov = tmp_path / "in", tmp_path / "none.yaml"
    write(inbox, "ACME.csv", nasdaq_csv(series("2020-01-02", 30)))
    (r1,) = import_inbox(db, cfg, inbox, ov)["results"]
    assert r1["status"] == "imported"
    (again,) = import_inbox(db, cfg, inbox, ov)["results"]
    assert again["status"] == "unchanged"

    write(inbox, "ACME.csv", nasdaq_csv(series("2020-01-02", 40)))
    (r2,) = import_inbox(db, cfg, inbox, ov)["results"]
    assert r2["status"] == "replaced" and r2["replaced_id"] == r1["import_id"]
    imps = db.execute("SELECT id, replaced_by, rows FROM price_imports ORDER BY id").fetchall()
    assert [tuple(r) for r in imps] == [(r1["import_id"], r2["import_id"], 30),
                                        (r2["import_id"], None, 40)]  # fmt: skip
    assert db.execute("SELECT COUNT(*) FROM manual_prices").fetchone()[0] == 40

    write(inbox, "ACME.csv", nasdaq_csv(series("2020-01-02", 20)))  # ends earlier
    (r3,) = import_inbox(db, cfg, inbox, ov)["results"]
    assert r3["status"] == "older"
    assert db.execute("SELECT COUNT(*) FROM price_imports").fetchone()[0] == 2


# ---------------------------------------------------------------- returns


def test_close_time_utc_dst_and_early_close(cfg):
    assert close_time_utc(date(2026, 1, 5), cfg).isoformat() == "2026-01-05T21:00:00+00:00"
    assert close_time_utc(date(2026, 7, 6), cfg).isoformat() == "2026-07-06T20:00:00+00:00"
    assert close_time_utc(date(2026, 11, 27), cfg).isoformat() == "2026-11-27T18:00:00+00:00"


def test_entry_exactly_at_close_is_next_day(cfg):
    prices = series("2026-01-05", 200)  # Mon Jan 5, 2026 (EST: close 21:00Z)
    at_close = compute_event_returns("2026-01-05T21:00:00Z", prices, None, cfg)
    assert at_close[0]["entry_date"] == "2026-01-06"
    before = compute_event_returns("2026-01-05T20:59:59Z", prices, None, cfg)
    assert before[0]["entry_date"] == "2026-01-05"
    # After-hours filing on Friday: entry Monday.
    fri = compute_event_returns("2026-01-09T23:30:00Z", prices, None, cfg)
    assert fri[0]["entry_date"] == "2026-01-12"
    # Day after Thanksgiving closes 13:00 ET: a 13:30 ET filing enters the next trading day.
    thx = compute_event_returns("2026-11-27T18:30:00Z", series("2026-11-02", 60), None, cfg)
    assert thx[0]["entry_date"] == "2026-11-30"


def test_horizons_raw_vs_spy_pending(cfg):
    days = trading_days("2026-01-05", 70)
    prices = [(d, 10.0 + i) for i, d in enumerate(days)]
    spy = {d: 100.0 + i for i, d in enumerate(days)}
    rows = {r["horizon_days"]: r for r in
            compute_event_returns("2026-01-05T15:00:00Z", prices, spy, cfg)}  # fmt: skip
    r5 = rows[5]  # entry day index 0 (close 10), exit index 5 (close 15)
    assert (r5["status"], r5["entry_date"], r5["exit_date"]) == ("ok", days[0], days[5])
    assert r5["return_raw"] == pytest.approx(0.5)
    assert r5["spy_return"] == pytest.approx(0.05)
    assert r5["return_vs_spy"] == pytest.approx(0.45)
    assert rows[60]["status"] == "ok" and rows[60]["exit_date"] == days[60]
    assert rows[120]["status"] == "pending" and rows[120]["entry_date"] == days[0]


def test_pending_without_entry_and_not_covered(cfg):
    prices = series("2026-01-05", 10)
    late = compute_event_returns("2026-03-01T15:00:00Z", prices, None, cfg)
    assert {r["status"] for r in late} == {"pending"} and "entry_date" not in late[0]
    early = compute_event_returns("2025-12-31T15:00:00Z", prices, None, cfg)
    assert {r["status"] for r in early} == {"not_covered"}


def test_missing_spy_dates_leave_vs_spy_empty(cfg):
    prices = series("2026-01-05", 30)
    spy = dict(series("2026-01-12", 30, 100))  # starts after the entry date
    (r5, *_) = compute_event_returns("2026-01-05T15:00:00Z", prices, spy, cfg)
    assert r5["return_raw"] is not None and r5["return_vs_spy"] is None
    assert "no SPY close" in r5["warnings"][0]


def test_split_adjusted_series(cfg):
    """A split-adjusted file (as most downloads are) has no jump: returns are smooth.
    The same data unadjusted (2:1 split on day 10) is flagged, and returns across it warn."""
    days = trading_days("2026-01-05", 30)
    adjusted = [(d, 50.0 + 0.5 * i) for i, d in enumerate(days)]
    unadjusted = [(d, c * 2 if i < 10 else c) for i, (d, c) in enumerate(adjusted)]

    def csv_of(rows):
        return nasdaq_csv(rows).encode()

    pa = parse_price_csv(csv_of(adjusted), "ACME.csv", cfg)
    assert pa.jumps == []
    (r5, r20, *_) = compute_event_returns("2026-01-05T15:00:00Z", pa.rows, None, cfg, pa.jumps)
    assert r20["return_raw"] == pytest.approx(60.0 / 50.0 - 1) and r20["warnings"] == []

    pu = parse_price_csv(csv_of(unadjusted), "ACME.csv", cfg)
    assert [d for d, _ in pu.jumps] == [days[10]]
    (r5, r20, *_) = compute_event_returns("2026-01-05T15:00:00Z", pu.rows, None, cfg, pu.jumps)
    assert r5["warnings"] == []  # exit before the jump
    assert "split?" in r20["warnings"][0]


def test_import_computes_and_refreshes_returns(db, cfg, tmp_path):
    inbox, ov = tmp_path / "in", tmp_path / "none.yaml"
    e_ok = add_event(db, ACME, "2020-01-06T15:00:00Z")
    e_old = add_event(db, ACME, "2019-06-03T15:00:00Z")
    e_dead = add_event(db, OLDCO, "2018-05-02T22:00:00Z")
    write(inbox, "ACME.csv", nasdaq_csv(series("2020-01-02", 100)))
    write(inbox, "DEAD.csv", nasdaq_csv(series("2018-01-02", 300)))
    res = import_inbox(db, cfg, inbox, ov)
    assert not res["errors"]

    def status(eid):
        return {r["horizon_days"]: r["status"] for r in db.execute(
            "SELECT * FROM event_returns WHERE event_id=?", (eid,))}  # fmt: skip

    assert status(e_ok) == {5: "ok", 20: "ok", 60: "ok", 120: "pending"}
    assert set(status(e_old).values()) == {"not_covered"}
    assert set(status(e_dead).values()) == {"ok"}
    assert db.execute("SELECT COUNT(*) FROM event_returns WHERE return_vs_spy IS NOT NULL"
                      ).fetchone()[0] == 0  # fmt: skip

    # SPY arrives later: every issuer's returns are recomputed with vs-SPY.
    write(inbox, "SPY.csv", nasdaq_csv(series("2017-01-03", 1000, 200)))
    res = import_inbox(db, cfg, inbox, ov)
    assert [r["status"] for r in res["results"] if r["benchmark"]] == ["imported"]
    assert res["returns"]["no_spy"] == 0
    r = db.execute("SELECT * FROM event_returns WHERE event_id=? AND horizon_days=5",
                   (e_ok,)).fetchone()  # fmt: skip
    assert r["return_vs_spy"] == pytest.approx(r["return_raw"] - r["spy_return"])
    assert r["spy_import_id"] is not None

    # Events removed by a later detection run lose their returns.
    db.execute("DELETE FROM buy_events WHERE id=?", (e_dead,))
    db.commit()
    refresh_returns(db, cfg)
    assert status(e_dead) == {}


def test_cli_prices_import(db, cfg, tmp_path, monkeypatch, capsys):
    dbfile = tmp_path / "radar.sqlite"
    monkeypatch.setenv("RADAR_DB", str(dbfile))
    disk = cli.store.connect(dbfile)
    disk.execute("INSERT INTO issuers(cik, ticker, name, in_ticker_map) VALUES (1001,'ACME','A',1)")
    disk.commit()
    add_event(disk, ACME, "2020-01-06T15:00:00Z")
    disk.close()
    inbox = tmp_path / "in"
    write(inbox, "ACME.csv", nasdaq_csv(series("2020-01-02", 100)))
    write(inbox, "JUNK.csv", "not,a,price,file\n")
    assert cli.main(["prices", "import", "--dir", str(inbox)]) == 1
    out = capsys.readouterr().out
    assert "ACME" in out and "imported" in out and "ERROR JUNK.csv" in out
    assert "price-only" in out and "no SPY.csv" in out
    assert cli.main(["prices", "list"]) == 0
    assert "1 events: 1 priced" in capsys.readouterr().out
    assert cli.main(["prices", "returns", "acme"]) == 0
    out = capsys.readouterr().out
    assert "pending" in out and "price-only" in out
