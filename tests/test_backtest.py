"""Backtest tools (M2 Part C). Synthetic events and returns, no network."""

import json

import pytest

from radar import backtest as bt
from radar import cli

ACME, BETA, GONE, DUPE = 2001, 2002, 2003, 2004


def add_event(conn, cik, qualified_at, n=3, vwap=10.0, start=None, **flags) -> int:
    cur = conn.execute(
        "INSERT INTO buy_events(issuer_cik, window_start, n_insiders, total_value, vwap_price, "
        "flags, qualified_at) VALUES (?,?,?,?,?,?,?)",
        (cik, start or qualified_at[:10], n, 500000, vwap, json.dumps(flags), qualified_at),
    )
    return cur.lastrowid


def add_returns(conn, eid, raw_by_h: dict, status="ok", spy=0.01):
    for h in (5, 20, 60, 120):
        st = status if h in raw_by_h or status != "ok" else "pending"
        raw = raw_by_h.get(h)
        conn.execute(
            "INSERT INTO event_returns(event_id, horizon_days, status, entry_date, exit_date, "
            "return_raw, spy_return, return_vs_spy, warnings) VALUES (?,?,?,?,?,?,?,?,?)",
            (eid, h, st, "2024-07-02", "2024-09-01", raw, spy if raw is not None else None,
             raw - spy if raw is not None else None, "[]"),
        )  # fmt: skip


def add_import(conn, cik, ticker, first="2010-01-04", last="2026-12-01"):
    conn.execute(
        "INSERT INTO price_imports(ticker, issuer_cik, is_benchmark, file_name, sha256, "
        "first_date, last_date, rows) VALUES (?,?,0,?,'x',?,?,100)",
        (ticker, cik, f"{ticker}.csv", first, last),
    )


@pytest.fixture
def db(conn):
    conn.executemany(
        "INSERT INTO issuers(cik, ticker, name, in_ticker_map) VALUES (?,?,?,?)",
        [(ACME, "ACME", "Acme Corp", 1), (BETA, "BETA", "Beta Inc", 1),
         (GONE, None, "Gone Co (delisted)", 0), (DUPE, None, "Dupe Co (delisted)", 0)],
    )  # fmt: skip
    conn.executemany(
        "INSERT INTO transactions(accession, line_no, issuer_cik, ticker_at_filing, txn_date, "
        "code) VALUES (?,?,?,?,?, 'P')",
        [("a1", 1, ACME, "ACME", "2024-07-01"), ("a2", 1, GONE, "GONE", "2019-01-02"),
         ("a3", 1, GONE, "GNE", "2017-01-02"), ("a4", 1, DUPE, "ACME", "2016-03-01")],
    )  # fmt: skip
    conn.commit()
    return conn


def q3_events(conn) -> dict:
    ids = {
        "acme": add_event(conn, ACME, "2024-07-01T20:00:00Z"),
        "beta": add_event(conn, BETA, "2024-08-15T15:00:00Z", n=4),
        "gone": add_event(conn, GONE, "2024-09-10T15:00:00Z", n=5),
        "two": add_event(conn, ACME, "2024-08-01T15:00:00Z", n=2),
        "offer": add_event(conn, BETA, "2024-09-02T15:00:00Z", possible_offering=True),
        "ps": add_event(conn, ACME, "2024-09-03T15:00:00Z", price_suspect=["x"]),
        "penny": add_event(conn, BETA, "2024-09-04T15:00:00Z", vwap=0.5),
        "late": add_event(conn, GONE, "2024-09-05T15:00:00Z", late_report_days=40),
        "q4": add_event(conn, ACME, "2024-10-01T03:00:00Z"),  # Sep 30 evening ET → Q3
        "q2": add_event(conn, ACME, "2024-07-01T03:00:00Z", start="2024-06-28"),  # Jun 30 ET
    }
    conn.commit()
    return ids


# ---------------------------------------------------------------- sample selection


def test_period_sample_filters_and_et_dates(db, cfg):
    ids = q3_events(db)
    rule = bt.make_rule(cfg, period="2024q3")
    assert rule["min_insiders"] == 3
    assert rule["exclude"] == ["possible_offering", "price_suspect", "sub_dollar"]
    events, excluded = bt.select_events(db, rule)
    got = {e["event_id"] for e in events}
    assert got == {ids["acme"], ids["beta"], ids["gone"], ids["late"], ids["q4"]}
    assert excluded == {"min_insiders": 1, "possible_offering": 1, "price_suspect": 1,
                        "sub_dollar": 1}  # fmt: skip
    assert [e["date"] for e in events] == sorted(e["date"] for e in events)


def test_include_exclude_and_min_insiders(db, cfg):
    ids = q3_events(db)
    rule = bt.make_rule(cfg, period="2024Q3", min_insiders=2, include=["sub_dollar"],
                        exclude=["late_report"])  # fmt: skip
    got = {e["event_id"] for e in bt.select_events(db, rule)[0]}
    assert ids["two"] in got and ids["penny"] in got and ids["late"] not in got
    assert bt.default_name(rule, cfg) == "2024Q3_ins2_xlate-off-ps"


def test_rule_errors(cfg):
    with pytest.raises(bt.SampleError, match="seed"):
        bt.make_rule(cfg, random_n=5)
    with pytest.raises(bt.SampleError, match="quarter"):
        bt.make_rule(cfg, period="2024-07")
    with pytest.raises(bt.SampleError, match="one of"):
        bt.make_rule(cfg, period="2024Q3", all_since=2016)
    with pytest.raises(bt.SampleError, match="unknown filter"):
        bt.make_rule(cfg, all_since=2016, include=["nope"])


def test_random_sample_is_reproducible(db, cfg):
    for k in range(40):
        add_event(db, ACME, f"2020-01-{1 + k % 28:02d}T15:00:00Z", start=f"2020-{k:03d}")
    db.commit()
    rule = bt.make_rule(cfg, random_n=10, seed=7)
    a = bt.select_events(db, rule)[0]
    b = bt.select_events(db, rule)[0]
    c = bt.select_events(db, bt.make_rule(cfg, random_n=10, seed=8))[0]
    assert a == b and len(a) == 10 and a != c
    assert bt.default_name(rule, cfg) == "random10_seed7_ins3"
    assert len(bt.select_events(db, bt.make_rule(cfg, random_n=99, seed=1))[0]) == 40


def test_saved_sample_is_reused_and_protected(db, cfg):
    q3_events(db)
    rule = bt.make_rule(cfg, period="2024Q3")
    s1, created = bt.get_or_create_sample(db, cfg, rule)
    assert created and s1["name"] == "2024Q3_ins3" and s1["n_events"] == 5
    assert s1["config_hash"] == bt.config_hash(cfg)
    add_event(db, BETA, "2024-07-20T15:00:00Z", n=6)  # detected after the sample was saved
    db.commit()
    s2, created = bt.get_or_create_sample(db, cfg, rule)
    assert not created and s2["events"] == s1["events"]
    with pytest.raises(bt.SampleError, match="another definition"):
        bt.get_or_create_sample(db, cfg, bt.make_rule(cfg, period="2024Q2"), "2024Q3_ins3")
    with pytest.raises(bt.SampleError, match="sample name"):
        bt.get_or_create_sample(db, cfg, rule, "bad name/../x")


# ---------------------------------------------------------------- download list


def test_suggest_ticker(db, tmp_path):
    from radar.manual_prices import ticker_context

    ctx = ticker_context(db, {})
    assert bt.suggest_ticker(ACME, ctx) == ("ACME", "today's ticker", None)
    t, how, problem = bt.suggest_ticker(GONE, ctx)
    assert t == "GONE" and "until 2019-01-02" in how and problem is None
    # DUPE wrote ACME (today another issuer's ticker): the import would be ambiguous.
    t, _, problem = bt.suggest_ticker(DUPE, ctx)
    assert t == "ACME" and f"'ACME: {DUPE}'" in problem
    assert bt.suggest_ticker(9999, ctx)[0] is None
    ctx = ticker_context(db, {"DUPEX": DUPE})
    assert bt.suggest_ticker(DUPE, ctx) == ("DUPEX", "mapped by config/ticker_overrides.yaml",
                                            None)  # fmt: skip


def test_prices_needed_coverage(db, cfg, tmp_path):
    q3_events(db)
    add_import(db, ACME, "ACME", first="2024-08-01")  # covers the Q4-dated event, not July 1
    db.commit()
    sample, _ = bt.get_or_create_sample(db, cfg, bt.make_rule(cfg, period="2024Q3"))
    need = bt.prices_needed(db, cfg, sample, tmp_path / "none.yaml")
    by = {r["cik"]: r for r in need["rows"]}
    assert by[ACME]["covered"] == 1 and len(by[ACME]["dates"]) == 2
    assert by[GONE]["ticker"] == "GONE" and by[GONE]["file"] is None
    assert need["spy"] is None


# ---------------------------------------------------------------- backtest


def priced_sample(db, cfg, n_extra=0):
    ids = q3_events(db)
    add_import(db, ACME, "ACME")
    add_import(db, BETA, "BETA", first="2025-01-02")
    add_returns(db, ids["acme"], {5: 0.02, 20: 0.10, 60: 0.30, 120: 0.25})
    add_returns(db, ids["q4"], {5: -0.01, 20: -0.05, 60: -0.20})  # +120 pending
    add_returns(db, ids["beta"], {}, status="not_covered")
    for k in range(n_extra):
        cik = 3000 + k
        db.execute("INSERT INTO issuers(cik, ticker, name, in_ticker_map) VALUES (?,?,?,1)",
                   (cik, f"X{k}", f"Extra {k}"))  # fmt: skip
        add_import(db, cik, f"X{k}")
        add_returns(db, add_event(db, cik, "2024-08-20T15:00:00Z"),
                    {5: 0.01, 20: 0.01, 60: 0.05 + k / 100, 120: 0.1})  # fmt: skip
    db.commit()
    sample, _ = bt.get_or_create_sample(db, cfg, bt.make_rule(cfg, period="2024Q3"))
    return ids, sample


def test_backtest_stats_and_unpriced(db, cfg):
    ids, sample = priced_sample(db, cfg)
    res = bt.run_backtest(db, cfg, sample)
    h60 = res["horizons"][60]
    assert (h60["ok"], h60["not_covered"], h60["no_file"]) == (2, 1, 2)
    assert h60["raw"]["mean"] == pytest.approx(0.05)
    assert h60["raw"]["median"] == pytest.approx(0.05)
    assert h60["raw"]["hit"] == 0.5
    assert h60["vs_spy"]["mean"] == pytest.approx(0.04)
    assert h60["too_small"]
    assert res["horizons"][120]["ok"] == 1 and res["horizons"][120]["pending"] == 1
    assert res["overall"] == {"priced": 2, "pending": 0, "not_covered": 1, "no_file": 2}
    assert {e["event_id"] for e in res["unpriced"]} == {ids["beta"], ids["gone"], ids["late"]}
    assert res["best"][0]["return_raw"] == pytest.approx(0.30)
    assert res["worst"][0]["return_raw"] == pytest.approx(-0.20)
    acme = next(s for s in res["stocks"] if s["ticker"] == "ACME")
    assert acme["events"] == 2 and acme["priced"] == 2
    gone = next(s for s in res["stocks"] if s["name"].startswith("Gone"))
    assert gone["ticker"] == "GONE" and gone["no_file"] == 2


def test_backtest_missing_event_and_config_change(db, cfg):
    ids, sample = priced_sample(db, cfg)
    db.execute("DELETE FROM buy_events WHERE id = ?", (ids["gone"],))
    db.commit()
    cfg["event"]["window_days"] = 99
    res = bt.run_backtest(db, cfg, sample)
    assert len(res["missing"]) == 1
    md = bt.render_md(res)
    assert "settings changed since this sample was saved" in md
    assert "event no longer detected" in md


def test_reports_and_results(db, cfg, tmp_path):
    _, sample = priced_sample(db, cfg)
    res = bt.run_backtest(db, cfg, sample)
    md_path, html_path, md = bt.write_reports(res, tmp_path)
    rid = bt.save_result(db, res, md_path, html_path)
    assert md_path.name == "backtest_2024Q3_ins3.md" and html_path.exists()
    for text in (md, html_path.read_text()):
        assert bt.TOO_SMALL in text
        assert "price-only" in text
        assert "averages exclude 3 unpriced event(s)" in text
        assert "ACME: 2 events since 2024-07-01, 2 priced" in text
        assert "GONE: 2 events since 2024-09-05, 0 priced, 2 no price file" in text
    row = db.execute("SELECT * FROM backtest_results WHERE id = ?", (rid,)).fetchone()
    summary = json.loads(row["summary"])
    assert row["sample_name"] == "2024Q3_ins3" and summary["horizons"]["60"]["ok"] == 2
    assert "<script" not in html_path.read_text()


def test_large_enough_sample_has_no_too_small_warning(db, cfg):
    _, sample = priced_sample(db, cfg, n_extra=30)
    res = bt.run_backtest(db, cfg, sample)
    assert res["horizons"][60]["raw"]["n"] == 32 and not res["horizons"][60]["too_small"]
    assert res["horizons"][5]["too_small"] is False
    assert f"+60 trading days: {bt.TOO_SMALL}" not in bt.render_md(res)
    assert len(res["best"]) == 5 and len(res["worst"]) == 5


# ---------------------------------------------------------------- CLI


def test_cli_needed_then_backtest(db, cfg, tmp_path, monkeypatch, capsys):
    priced_sample(db, cfg)
    cfg["backtest"]["reports_dir"] = str(tmp_path / "reports")
    monkeypatch.setattr(cli, "_setup", lambda: (cfg, db))
    assert cli.main(["prices", "needed", "--period", "2024Q3"]) == 0
    out = capsys.readouterr().out
    assert "reused unchanged" in out and "SPY: MISSING" in out and "GONE" in out
    assert "%" not in out  # no returns before the backtest
    assert cli.main(["prices", "needed", "--random", "3"]) == 1
    assert "--seed" in capsys.readouterr().out
    assert cli.main(["backtest", "--sample", "2024Q3_ins3"]) == 0
    out = capsys.readouterr().out
    assert "## Unpriced events" in out and "Saved as backtest result #1" in out
    assert (tmp_path / "reports" / "backtest_2024Q3_ins3.html").exists()
    assert cli.main(["backtest", "--sample", "nope"]) == 1
    assert cli.main(["backtest"]) == 0
    assert "2024Q3_ins3" in capsys.readouterr().out
