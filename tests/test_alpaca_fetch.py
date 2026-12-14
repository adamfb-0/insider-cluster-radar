"""Alpaca fetcher: ticker choice, reused tickers, storage, resume. Synthetic, no network."""

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from radar.alpaca_prices import (
    AlpacaClient,
    clean_symbol,
    fetch_issuer,
    fetch_sample,
    other_users,
    store_series,
    ticker_candidates,
    trim_reused,
)
from radar.backtest import report_sections, run_backtest
from radar.manual_prices import TickerContext, save_import, ticker_context

from .test_manual_prices import trading_days

OLD_AARON, NEW_AARON, LISTED, BANKRUPT, TENNANT, ELANCO = 11, 12, 13, 14, 15, 16


def ctx_for(**over):
    base = {
        "overrides": {},
        "today": {"LST": {LISTED}, "TSEOQ": {BANKRUPT}, "TNC": {TENNANT}, "ELAN": {ELANCO}},
        "past": {
            "AAN": {OLD_AARON: ("2015-06-19", "2019-07-30"), NEW_AARON: ("2021-11-04", "2024-07-08")},
            "(LST)": {LISTED: ("2018-01-02", "2026-11-01")},
            "TSE": {BANKRUPT: ("2016-05-12", "2025-09-25")},
            "TNC": {TENNANT: ("2016-01-05", "2026-10-01"), ELANCO: ("2019-03-01", "2019-03-01")},
        },
        "issuers": {
            OLD_AARON: {"name": "Aaron's Inc", "ticker": None, "in_ticker_map": 0},
            NEW_AARON: {"name": "The Aaron's Company", "ticker": None, "in_ticker_map": 0},
            LISTED: {"name": "Listed Co", "ticker": "LST", "in_ticker_map": 1},
            BANKRUPT: {"name": "Trinseo", "ticker": "TSEOQ", "in_ticker_map": 1},
            TENNANT: {"name": "Tennant", "ticker": "TNC", "in_ticker_map": 1},
            ELANCO: {"name": "Elanco", "ticker": "ELAN", "in_ticker_map": 1},
        },
    }  # fmt: skip
    base.update(over)
    return TickerContext(**base)


def stitched(cut="2020-12-01", n=2300, start="2016-01-04", before=250.0, after=18.0):
    """One series joining two companies, with a step at `cut` (like AAN)."""
    out = []
    for i, d in enumerate(trading_days(start, n)):
        out.append((d, (before if d < cut else after) * (1 + 0.0002 * i)))
    return out


@pytest.mark.parametrize("raw,want", [
    ("(LUMO)", "LUMO"), ("NYSE:FBC", "FBC"), ("brk-b", "BRK.B"), ("aan", "AAN"),
    ("N/A", None), ("", None), (None, None), ("TOOLONGTICKER", None),
])  # fmt: skip
def test_clean_symbol(raw, want):
    assert clean_symbol(raw) == want


def test_candidates_order():
    ctx = ctx_for()
    assert [(c.symbol, c.asof) for c in ticker_candidates(BANKRUPT, ctx)] == [
        ("TSEOQ", None), ("TSE", "2025-09-25")]  # fmt: skip
    assert [(c.symbol, c.asof) for c in ticker_candidates(LISTED, ctx)] == [("LST", None)]
    ov = ctx_for(overrides={"AAN": NEW_AARON})
    assert [(c.symbol, c.asof, c.how) for c in ticker_candidates(NEW_AARON, ov)] == [
        ("AAN", "2024-07-08", "override")]  # fmt: skip


def test_typo_in_another_filing_is_not_a_reuse():
    ctx = ctx_for()
    assert other_users("TNC", TENNANT, ctx) == []  # Elanco's one-off typo overlaps Tennant's use
    assert other_users("AAN", NEW_AARON, ctx) == [(OLD_AARON, "2015-06-19", "2019-07-30")]


def test_trim_reused_keeps_each_companys_side(cfg):
    ctx, rows = ctx_for(), stitched()
    new, note, skip = trim_reused(rows, "AAN", NEW_AARON, ctx, cfg)
    assert skip is None and new[0][0] == "2020-12-01" and "Aaron's Inc" in note
    old, note, skip = trim_reused(rows, "AAN", OLD_AARON, ctx, cfg)
    assert skip is None and old[-1][0] == "2020-11-30" and old[0][0] == "2016-01-04"
    assert "The Aaron's Company" in note


def test_trim_reused_without_a_jump_keeps_own_filing_dates(cfg):
    ctx = ctx_for()
    smooth = [(d, 10.0) for d in trading_days("2016-01-04", 2300)]  # to 2024-10
    new, note, skip = trim_reused(smooth, "AAN", NEW_AARON, ctx, cfg)
    assert skip is None and new[0][0] == "2021-11-04" and new[-1] == smooth[-1]
    assert "no jump" in note and "first filing" in note
    old, note, skip = trim_reused(smooth, "AAN", OLD_AARON, ctx, cfg)
    assert skip is None and old[0] == smooth[0] and old[-1][0] == "2019-07-30"
    assert "last filing" in note


def test_trim_reused_skips_with_several_jumps(cfg):
    two = [(d, c * (0.3 if "2020-06-01" <= d < "2020-07-01" else 1)) for d, c in stitched()]
    _, _, skip = trim_reused(two, "AAN", NEW_AARON, ctx_for(), cfg)
    assert skip and "jumps" in skip and "cut is unknown" in skip


def test_trim_not_needed_when_series_starts_after_old_user(cfg):
    ctx = ctx_for()
    rows = [(d, 18.0) for d in trading_days("2020-12-01", 300)]
    kept, note, skip = trim_reused(rows, "AAN", NEW_AARON, ctx, cfg)
    assert kept == rows and note is None and skip is None


def _client(responses: dict):
    """responses: (symbol, asof or None) -> list of (date, close)."""
    seen = []

    def h(req):
        sym = req.url.path.split("/")[3]
        key = (sym, req.url.params.get("asof"))
        seen.append(key)
        rows = responses.get(key, [])
        bars = [{"t": f"{d}T05:00:00Z", "c": c} for d, c in rows] or None
        return httpx.Response(200, json={"bars": bars, "symbol": sym, "next_page_token": None})

    c = AlpacaClient(key_id="k", secret="s", transport=httpx.MockTransport(h),
                     requests_per_minute=60000, sleep=lambda s: None)  # fmt: skip
    return c, seen


@pytest.fixture
def db(conn):
    conn.executemany(
        "INSERT INTO issuers(cik, ticker, name, in_ticker_map) VALUES (?,?,?,?)",
        [(OLD_AARON, None, "Aaron's Inc", 0), (NEW_AARON, None, "The Aaron's Company", 0),
         (LISTED, "LST", "Listed Co", 1), (BANKRUPT, "TSEOQ", "Trinseo", 1)],
    )  # fmt: skip
    conn.executemany(
        "INSERT INTO transactions(accession, line_no, issuer_cik, ticker_at_filing, txn_date, "
        "code) VALUES (?,?,?,?,?, 'P')",
        [("a1", 1, OLD_AARON, "AAN", "2016-03-08"), ("a2", 1, OLD_AARON, "AAN", "2019-07-30"),
         ("a3", 1, NEW_AARON, "AAN", "2021-11-04"), ("a4", 1, NEW_AARON, "AAN", "2024-07-08"),
         ("a5", 1, LISTED, "LST", "2021-03-01"), ("a6", 1, BANKRUPT, "TSE", "2025-09-25")],
    )  # fmt: skip
    conn.commit()
    return conn


def test_fetch_falls_back_to_filing_ticker(db, cfg):
    rows = [(d, 5.0) for d in trading_days("2016-01-04", 100)]
    client, seen = _client({("TSE", "2025-09-25"): rows})
    r = fetch_issuer(db, cfg, client, BANKRUPT, ticker_context(db, {}))
    assert r["status"] == "stored" and r["symbol"] == "TSE"
    assert seen == [("TSEOQ", None), ("TSE", "2025-09-25")]
    imp = db.execute("SELECT * FROM price_imports WHERE issuer_cik = ?", (BANKRUPT,)).fetchone()
    assert (imp["file_name"], imp["file_format"], imp["rows"]) == ("alpaca:TSE@2025-09-25", "alpaca", 100)
    log = db.execute("SELECT * FROM alpaca_fetches WHERE issuer_cik = ?", (BANKRUPT,)).fetchone()
    assert log["status"] == "stored" and "TSEOQ: no data" in log["detail"]


def test_fetch_no_data_is_logged(db, cfg):
    client, _ = _client({})
    r = fetch_issuer(db, cfg, client, LISTED, ticker_context(db, {}))
    assert r["status"] == "no_data"
    assert not db.execute("SELECT 1 FROM price_imports").fetchone()


def test_fetch_trims_reused_ticker(db, cfg):
    client, _ = _client({("AAN", "2024-07-08"): stitched()})
    r = fetch_issuer(db, cfg, client, NEW_AARON, ticker_context(db, {}))
    assert r["status"] == "trimmed" and r["first_date"] == "2020-12-01"


def test_store_series_csv_rules(db, cfg):
    csv = [(d, 10.0) for d in trading_days("2016-12-07", 50)]
    save_import(db, "LST", LISTED, "LST.csv", "x", "nasdaq", csv, {"jumps": []})
    shorter = csv[5:]
    assert store_series(db, cfg, LISTED, "LST", None, shorter, None)[0] == "kept_csv"
    longer = [(d, 10.0) for d in trading_days("2016-01-04", 300)]
    st, new_id = store_series(db, cfg, LISTED, "LST", None, longer, None)
    assert st == "stored"
    assert store_series(db, cfg, LISTED, "LST", None, longer, None) == ("unchanged", new_id)
    act = db.execute("SELECT * FROM price_imports WHERE replaced_by IS NULL").fetchall()
    assert [r["file_name"] for r in act] == ["alpaca:LST"]


def test_fetch_sample_resumes_and_computes_returns(db, cfg):
    rows = [(d, 10.0 + i * 0.01) for i, d in enumerate(trading_days("2016-01-04", 400))]
    db.execute("INSERT INTO buy_events(issuer_cik, window_start, n_insiders, total_value, "
               "qualified_at) VALUES (?, '2016-03-01', 3, 500000, '2016-03-02T21:00:00+00:00')",
               (LISTED,))  # fmt: skip
    db.commit()
    sample = {"name": "s", "events": [{"issuer_cik": LISTED, "window_start": "2016-03-01",
                                       "date": "2016-03-02"}]}  # fmt: skip
    client, seen = _client({("LST", None): rows, ("SPY", None): rows, ("IWM", None): rows})
    res = fetch_sample(db, cfg, client, sample, ticker_context(db, {}))
    assert res["counts"] == {"stored": 1} and res["benchmark"]["status"] == "stored"
    assert [c["status"] for c in res["compare_benchmarks"]] == ["stored"]
    assert res["returns"]["ok"] == len(cfg["prices"]["horizons_days"])
    again = fetch_sample(db, cfg, client, sample, ticker_context(db, {}))
    assert again["fetched"] == 0 and again["benchmark"] is None and len(seen) == 3
    assert again["compare_benchmarks"] == []  # IWM follows SPY's schedule once stored
    old = (datetime.now(UTC) - timedelta(days=30)).isoformat()
    db.execute("UPDATE alpaca_fetches SET fetched_at = ?", (old,))
    db.commit()
    third = fetch_sample(db, cfg, client, sample, ticker_context(db, {}))
    assert third["counts"] == {"unchanged": 1}


def test_report_explains_alpaca_skips(db, cfg):
    db.execute("INSERT INTO buy_events(issuer_cik, window_start, n_insiders, total_value, "
               "qualified_at) VALUES (?, '2016-03-01', 3, 500000, '2016-03-02T21:00:00+00:00')",
               (LISTED,))  # fmt: skip
    db.commit()
    client, _ = _client({})
    fetch_issuer(db, cfg, client, LISTED, ticker_context(db, {}))
    sample = {"name": "s", "rule": {"mode": "all_since", "since": 2016, "min_insiders": 3,
              "exclude": []}, "created_at": "x", "config_hash": "x", "excluded": {},
              "events": [{"issuer_cik": LISTED, "window_start": "2016-03-01",
                          "date": "2016-03-02"}]}  # fmt: skip
    res = run_backtest(db, cfg, sample)
    assert res["sources"] == {"alpaca": 0, "csv": 0, "none": 1}
    secs = {t: rows for t, _, rows, _ in report_sections(res)}
    assert "Alpaca no data: LST: no data" in secs["Unpriced events"][1][-1]
    assert secs["Price sources"][1][0] == "no_data"
    assert secs["Price sources"][1][4] == "nothing (left out)"


def test_delisted_series_ending_before_reuse_is_kept(cfg):
    rows = [(d, 30.0) for d in trading_days("2016-01-04", 1000)]  # ends 2019-10
    kept, note, skip = trim_reused(rows, "AAN", OLD_AARON, ctx_for(), cfg)
    assert kept == rows and note is None and skip is None


def test_csv_import_does_not_replace_alpaca_with_same_end(db, cfg, tmp_path):
    from radar.manual_prices import import_inbox

    from .test_manual_prices import nasdaq_csv

    rows = [(d, 10.0) for d in trading_days("2016-01-04", 300)]
    store_series(db, cfg, LISTED, "LST", None, rows, None)
    inbox = tmp_path / "in"
    inbox.mkdir()
    (inbox / "LST.csv").write_text(nasdaq_csv(rows[10:]))
    (r,) = import_inbox(db, cfg, inbox, tmp_path / "none.yaml")["results"]
    assert r["status"] == "older"
    (inbox / "LST.csv").write_text(nasdaq_csv(rows + [("2017-03-14", 11.0)]))
    (r,) = import_inbox(db, cfg, inbox, tmp_path / "none.yaml")["results"]
    assert r["status"] == "replaced"


def test_resume_computes_returns_missed_by_a_stopped_run(db, cfg):
    rows = [(d, 10.0 + i * 0.01) for i, d in enumerate(trading_days("2016-01-04", 400))]
    db.execute("INSERT INTO buy_events(issuer_cik, window_start, n_insiders, total_value, "
               "qualified_at) VALUES (?, '2016-03-01', 3, 500000, '2016-03-02T21:00:00+00:00')",
               (LISTED,))  # fmt: skip
    db.commit()
    store_series(db, cfg, LISTED, "LST", None, rows, None)  # stored, returns never computed
    db.execute("INSERT INTO alpaca_fetches(issuer_cik, status, fetched_at) VALUES (?, 'stored', ?)",
               (LISTED, datetime.now(UTC).isoformat()))  # fmt: skip
    db.execute("INSERT INTO alpaca_fetches(issuer_cik, status, fetched_at) VALUES (0, 'stored', ?)",
               (datetime.now(UTC).isoformat(),))  # fmt: skip
    db.commit()
    sample = {"name": "s", "events": [{"issuer_cik": LISTED, "window_start": "2016-03-01",
                                       "date": "2016-03-02"}]}  # fmt: skip
    client, seen = _client({})
    res = fetch_sample(db, cfg, client, sample, ticker_context(db, {}))
    assert res["fetched"] == 0 and seen == [("IWM", None)]  # only the missing comparison benchmark
    assert res["returns"]["events"] == 1


def test_join_older_requires_matching_closes():
    from radar.alpaca_prices import join_older

    days = trading_days("2021-01-04", 60)
    old = [(d, 20.0 + i * 0.1) for i, d in enumerate(days[:40])]
    new = [(d, 20.0 + (i + 30) * 0.1) for i, d in enumerate(days[30:])]
    joined = join_older(old, new)
    assert joined[0] == old[0] and joined[30:] == new and len(joined) == 60
    other = [(d, c * 3) for d, c in old]
    assert join_older(other, new) is None
    assert join_older(old[:32], new) is None  # only 2 common days


def test_renamed_issuer_keeps_history_under_old_ticker(db, cfg):
    # COG (2016-2021) renamed to CTRA; another company used CTRA earlier (2019-2020).
    db.executemany("INSERT INTO issuers(cik, ticker, name, in_ticker_map) VALUES (?,?,?,?)",
                   [(21, "CTRA", "Coterra", 1), (22, "AMR", "Contura", 1)])  # fmt: skip
    db.executemany(
        "INSERT INTO transactions(accession, line_no, issuer_cik, ticker_at_filing, txn_date, "
        "code) VALUES (?,?,?,?,?, 'P')",
        [("c1", 1, 21, "COG", "2016-05-09"), ("c2", 1, 21, "COG", "2021-09-01"),
         ("c3", 1, 21, "CTRA", "2021-10-01"), ("c4", 1, 22, "CTRA", "2019-02-28"),
         ("c5", 1, 22, "CTRA", "2020-03-25")],
    )  # fmt: skip
    db.commit()
    series = [(d, 20.0) for d in trading_days("2016-01-04", 2300)]  # one continuous stock
    client, seen = _client({("CTRA", None): series, ("COG", "2021-09-01"): series})
    r = fetch_issuer(db, cfg, client, 21, ticker_context(db, {}))
    assert r["status"] == "trimmed" and r["first_date"] == "2016-01-04"
    assert "joined COG@2021-09-01" in r["detail"]
    assert seen == [("CTRA", None), ("COG", "2021-09-01")]


def test_unchanged_trimmed_series_stays_marked_trimmed(db, cfg):
    client, _ = _client({("AAN", "2024-07-08"): stitched()})
    ctx = ticker_context(db, {})
    assert fetch_issuer(db, cfg, client, NEW_AARON, ctx)["changed"] is True
    again = fetch_issuer(db, cfg, client, NEW_AARON, ctx)
    assert again["status"] == "trimmed" and again["changed"] is False
