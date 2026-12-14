"""M3 slim live database: no price data, 12-month pruning, trimming. Synthetic, no network."""

import json
from datetime import UTC, datetime

from radar import cli, livedb, store
from radar.events import run_detection
from radar.manual_prices import save_import

from .test_events import add, line, owner

NOW = datetime(2026, 12, 8, tzinfo=UTC)


def seed(conn, cfg):
    # an old event (2025) and a recent one (2026), plus a filing without purchases
    for i, d in enumerate(("2025-06-02", "2025-06-03", "2025-06-04")):
        add(conn, [owner(10 + i)], [line(d, shares=2000, price=50.37)], accepted=f"{d}T21:00:00Z")
    for i, d in enumerate(("2026-11-02", "2026-11-03", "2026-11-04")):
        add(conn, [owner(20 + i)], [line(d, shares=2000, price=50.37)], accepted=f"{d}T21:00:00Z",
            footnotes={"F1": "weighted average"})  # fmt: skip
    add(conn, [owner(30)], [line("2026-11-05", code="S", ad="D"), line("2026-11-05", code="M")],
        accepted="2026-11-05T21:00:00Z", footnotes={"F1": "plan"}, acc="0000000000-26-999999")  # fmt: skip
    run_detection(conn, cfg)
    save_import(conn, "SPY", None, "SPY.csv", "s", "alpaca", [("2026-11-02", 600.0)], {"jumps": []})
    conn.execute("UPDATE buy_events SET categories = ?",
                 (json.dumps({"sector": "Tech", "market_mood": "SPY above 200d avg"}),))  # fmt: skip
    store.set_meta(conn, "alpaca_last_fetch", "x")
    conn.execute("INSERT INTO shares_outstanding VALUES (100, 'dei/x', 1e6, '2026-09-30', '2026-10-15', 'a', '10-Q', 'x')")
    conn.execute("INSERT INTO shares_outstanding VALUES (100, 'dei/x', 1e6, '2023-09-30', '2023-10-15', 'b', '10-Q', 'x')")
    conn.execute("INSERT INTO shares_outstanding VALUES (555, 'dei/x', 1e6, '2026-09-30', '2026-10-15', 'c', '10-Q', 'x')")
    conn.execute("INSERT INTO issuers(cik, shares_fetched_at) VALUES (555, '2026-12-01T00:00:00Z')")
    conn.commit()


def count(conn, sql):
    return conn.execute(f"SELECT COUNT(*) FROM {sql}").fetchone()[0]


def test_strip_prices(conn, cfg):
    seed(conn, cfg)
    assert count(conn, "manual_prices") == 1
    livedb.strip_prices(conn)
    for t in livedb.PRICE_TABLES:
        assert count(conn, t) == 0, t
    cats = {json.loads(r[0]).get("market_mood") for r in conn.execute("SELECT categories FROM buy_events")}
    assert cats == {None}
    assert store.get_meta(conn, "alpaca_last_fetch") is None


def test_prune_and_trim(conn, cfg):
    seed(conn, cfg)
    assert count(conn, "buy_events") == 2
    res = livedb.prune(conn, 365, NOW)
    assert res["filings"] == 3 and res["events"] == 1
    assert [r[0] for r in conn.execute("SELECT window_start FROM buy_events")] == ["2026-11-02"]
    # the non-purchase filing keeps its row, owner and S line; its M line and footnote go
    acc = "0000000000-26-999999"
    assert count(conn, f"filings WHERE accession = '{acc}'") == 1
    assert count(conn, f"owners WHERE accession = '{acc}'") == 1
    assert [r[0] for r in conn.execute("SELECT code FROM transactions WHERE accession = ?", (acc,))] == ["S"]
    assert count(conn, f"footnotes WHERE accession = '{acc}'") == 0
    assert count(conn, "footnotes") == 3  # the purchases keep theirs
    # share counts: only issuers with events, and not older than the estimate can use
    assert [tuple(r) for r in conn.execute("SELECT cik, accn FROM shares_outstanding")] == [(100, "a")]
    assert conn.execute("SELECT shares_fetched_at FROM issuers WHERE cik = 555").fetchone()[0] is None
    # detection still works and finds the same recent event
    assert run_detection(conn, cfg)["events"] == 1


def test_export_and_pack_roundtrip(tmp_path, cfg, monkeypatch, capsys):
    full = tmp_path / "full.sqlite"
    conn = store.connect(full)
    seed(conn, cfg)
    conn.close()
    out = tmp_path / "live.sqlite"
    res = livedb.export(full, out, 365, NOW)
    assert res["stripped"]["manual_prices"] == 1 and res["pruned"]["events"] == 1
    live = store.connect(out)
    assert count(live, "manual_prices") == 0 and count(live, "buy_events") == 1
    live.close()
    monkeypatch.setenv("RADAR_DB", str(out))
    gz = tmp_path / "live.sqlite.gz"
    assert cli.main(["live", "pack", "--out", str(gz)]) == 0
    monkeypatch.setenv("RADAR_DB", str(tmp_path / "copy.sqlite"))
    assert cli.main(["live", "unpack", "--src", str(gz)]) == 0
    copy = store.connect(tmp_path / "copy.sqlite")
    assert count(copy, "buy_events") == 1
    assert "MB" in capsys.readouterr().out
