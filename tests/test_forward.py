"""Forward tests: frozen rule, point-in-time signals, returns and verdict. Synthetic, no network."""

import json

import pytest

from radar import cli
from radar import forward as fw
from radar.manual_prices import save_import

from .test_manual_prices import trading_days

START = "2026-01-01T00:00:00+00:00"
DAYS = trading_days("2025-12-01", 80)  # Dec 2025 .. Mar 2026


def add_event(conn, cik, buys, flags=None, vwap=10.0):
    """buys: list of (available_at, value_usd). Returns the event id."""
    conn.execute("INSERT OR IGNORE INTO issuers(cik, ticker, name, in_ticker_map) VALUES (?,?,?,1)",
                 (cik, f"T{cik}", f"Co {cik}"))  # fmt: skip
    eid = conn.execute(
        "INSERT INTO buy_events(issuer_cik, window_start, n_insiders, total_value, vwap_price, "
        "flags, qualified_at) VALUES (?,?,?,?,?,?,?)",
        (cik, buys[0][0][:10], len(buys), sum(v for _, v in buys), vwap,
         json.dumps(flags or {}), buys[0][0]),
    ).lastrowid  # fmt: skip
    for k, (at, v) in enumerate(buys):
        tid = conn.execute(
            "INSERT INTO transactions(accession, line_no, issuer_cik, code, value_usd, available_at) "
            "VALUES (?,?,?,'P',?,?)", (f"a{eid}-{k}", 1, cik, v, at)).lastrowid  # fmt: skip
        conn.execute("INSERT INTO buy_event_members VALUES (?,?,1)", (eid, tid))
    conn.commit()
    return eid


def add_prices(conn, cik, step):
    """Closes on DAYS: 10 growing by `step` per day (cik None = SPY, flat when step 0)."""
    rows = [(d, 10.0 * (1 + step) ** i) for i, d in enumerate(DAYS)]
    save_import(conn, "SPY" if cik is None else f"T{cik}", cik, "x.csv", f"s{cik}", "alpaca",
                rows, {"jumps": []})  # fmt: skip


def rule(cfg, **kw):
    return fw.make_rule(cfg, min_total_usd=5e6, **kw)


def test_rule_is_validated_and_frozen(conn, cfg):
    with pytest.raises(fw.ForwardError, match="horizon"):
        rule(cfg, horizon=7)
    with pytest.raises(fw.ForwardError, match="at least 20"):
        rule(cfg, min_signals=5)
    r = rule(cfg)
    assert r["exclude"] == sorted(cfg["backtest"]["exclude"]) and r["horizon"] == 5
    t = fw.start_test(conn, cfg, "big", r, START)
    assert t["rule"] == r and t["started_at"] == START
    with pytest.raises(fw.ForwardError, match="can't change"):
        fw.start_test(conn, cfg, "big", rule(cfg, min_insiders=2))
    assert "$5,000,000" in fw.describe(r) and "+0.5%" in fw.describe(r)


def test_signal_time_uses_public_running_total(conn):
    eid = add_event(conn, 1, [("2026-01-05T15:00:00+00:00", 2e6),
                              ("2026-01-07T22:00:00+00:00", 2.5e6),
                              ("2026-01-06T15:00:00+00:00", 1e6)])  # fmt: skip
    assert fw.signal_time(conn, eid, 5e6) == ("2026-01-07T22:00:00+00:00", 5.5e6)
    assert fw.signal_time(conn, eid, 6e6) is None


def test_record_signals(conn, cfg):
    t = fw.start_test(conn, cfg, "big", rule(cfg), START)
    before = add_event(conn, 1, [("2025-12-10T15:00:00+00:00", 6e6)])  # public before the start
    crossing = add_event(
        conn,
        2,
        [
            ("2025-12-20T15:00:00+00:00", 1e6),  # qualified before start,
            ("2026-01-08T15:00:00+00:00", 4e6),
        ],
    )  # reached $5M after it
    add_event(conn, 3, [("2026-01-09T15:00:00+00:00", 9e6)], flags={"possible_offering": True})
    add_event(conn, 4, [("2026-01-09T15:00:00+00:00", 4e6)])  # too small
    add_event(conn, 5, [("2026-01-09T15:00:00+00:00", 9e6)], vwap=0.5)  # sub-dollar
    assert fw.record_signals(conn, t) == 1
    assert fw.record_signals(conn, t) == 0  # idempotent
    (s,) = fw.signals(conn, "big")
    assert (s["event_id"], s["signal_at"], s["total_at_signal"]) == (
        crossing,
        "2026-01-08T15:00:00+00:00",
        5e6,
    )
    conn.execute("DELETE FROM buy_events WHERE id IN (?, ?)", (before, crossing))
    conn.commit()
    assert len(fw.signals(conn, "big")) == 1  # recorded signals stay


def _many(conn, cfg, step, n=25):
    t = fw.start_test(conn, cfg, "big", rule(cfg, min_signals=20), START)
    add_prices(conn, None, 0.0)
    for k in range(n):
        cik = 100 + k
        add_event(conn, cik, [(f"2026-01-{5 + k % 20:02d}T22:00:00+00:00", 6e6)])
        add_prices(conn, cik, step + 0.0001 * (k % 5))
    fw.record_signals(conn, t)
    return t


@pytest.mark.parametrize(("step", "verdict"), [(0.002, "PASS"), (-0.002, "FAIL")])
def test_verdict(conn, cfg, step, verdict):
    t = _many(conn, cfg, step)
    res = fw.evaluate(conn, cfg, t)
    assert res["verdict"].startswith(verdict)
    r = res["rows"][0]["returns"][5]
    # signal 2026-01-05 22:00 UTC is after the 16:00 ET close: entry is the next day's close
    assert r["entry_date"] == "2026-01-06" and r["exit_date"] == "2026-01-13"
    assert res["vs_spy"][5]["n"] == 25


def test_waiting_pending_and_no_prices(conn, cfg):
    t = fw.start_test(conn, cfg, "big", rule(cfg), START)
    add_prices(conn, None, 0.0)
    add_event(conn, 1, [("2026-03-20T15:00:00+00:00", 6e6)])  # after the last close: pending
    add_prices(conn, 1, 0.001)
    add_event(conn, 2, [("2026-01-05T15:00:00+00:00", 6e6)])  # no prices stored
    fw.record_signals(conn, t)
    res = fw.evaluate(conn, cfg, t)
    assert res["verdict"].startswith("WAITING: 0 of 50")
    assert [r["returns"][5]["status"] for r in res["rows"]] == ["no_prices", "pending"]
    assert fw.needs_prices(res["rows"], 5) == {1, 2}


def test_cli_start_run_list(conn, cfg, tmp_path, monkeypatch, capsys):
    cfg["backtest"]["reports_dir"] = str(tmp_path)
    monkeypatch.setattr(cli, "_setup", lambda: (cfg, conn))
    assert cli.main(["forward", "run"]) == 1
    assert cli.main(["forward", "start", "big5m", "--min-total", "5000000",
                     "--note", "backtest +0.9%"]) == 0  # fmt: skip
    assert "frozen at" in capsys.readouterr().out
    assert cli.main(["forward", "start", "big5m", "--min-total", "1"]) == 1
    conn.execute("UPDATE forward_tests SET started_at = ?", (START,))
    add_prices(conn, None, 0.0)
    add_event(conn, 1, [("2026-01-05T22:00:00+00:00", 6e6)])
    add_prices(conn, 1, 0.01)
    assert cli.main(["forward", "run", "--name", "big5m"]) == 0
    out = capsys.readouterr().out
    assert "Verdict: WAITING: 1 of 50" in out and "Note: backtest +0.9%" in out
    assert "| T1 | Co 1 |" in out and "1 new signal(s) recorded" in out
    assert (tmp_path / "forward_big5m.md").exists() and (tmp_path / "forward_big5m.html").exists()
    assert cli.main(["forward", "list"]) == 0
    assert "big5m: started" in capsys.readouterr().out
