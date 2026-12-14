"""M5 sell events: sale notes, the sales history loader, sell detection, sell backtests and the
live database. Data set rows are real (tests/fixtures/dataset_2024q2_sales); event rules use
small synthetic cases. No network."""

import dataclasses
import json
from datetime import UTC, datetime

import pytest

from radar import alerts, live, livedb, store
from radar import backtest as bt
from radar.events import holdings_sold, run_detection
from radar.form4 import sale_note
from radar.history import (
    build_sale_filings,
    classify_stored_sales,
    load_quarter,
    load_sales_quarter,
    loaded_sales_quarters,
    reference_filings,
)
from radar.sides import BUY, SELL

from .test_events import add, line, owner
from .test_history import OTHER, REF, quarter_zip

PODD = 1145197  # Insulet: 3 insiders sold 2024-06-04..06-14 (real rows)
PODD_ACCS = {"0001127602-24-017915", "0001127602-24-018360", "0001127602-24-018358",
             "0001127602-24-018817"}  # fmt: skip
PLAN = "0000950170-24-079190"  # CleanSpark officer, 10b5-1 box checked
COVER = "0001104659-24-076442"  # Checkpoint: sold to satisfy tax withholding on vesting
LANDSEA = "0000950170-24-076820"  # Landsea Homes director: shares sold by a holder entity
TEN_PCT = "0001127602-24-019346"  # Altair 10% owner only: stored, not counted
OTHER_ONLY = "0001864991-24-000011"  # Sezzle, owner "Other" only: not stored


# ---------------------------------------------------------------- sale notes (form4)


@pytest.mark.parametrize(
    "text, note",
    [
        (("Represents shares sold to cover tax withholding obligations in connection with the "
         "vesting of restricted stock units."), "sell_to_cover"),
        ('The sale was made through a "sell to cover" transaction.', "sell_to_cover"),
        ("These shares were disposed of in non-discretionary transactions.", "sell_to_cover"),
        ("Represents sale of shares to satisfy certain tax withholding related obligations.",
         "sell_to_cover"),
        ("Represents shares sold for estate and tax planning purposes.", None),
        ("Represents a sale for tax and estate planning purposes.", None),
        (("The sales reported in this Form 4 were made by a broker, without instruction by the "
         "reporting person, to satisfy a margin call by the broker."), "forced"),
        (("The sale of shares in connection with the partial repayment of a term loan for which "
         "shares are pledged."), "forced"),
        (("The Reporting Person sold 6,983 shares to the underwriters in connection with the "
         "underwriters' exercise of their option."), "non_market"),
        (('Represents shares tendered and accepted for purchase by the Company in the modified '
         '"Dutch auction" tender offer.'), "non_market"),
        (("Represents shares of common stock sold by the Reporting Person in an underwritten "
         "public offering."), "non_market"),
        (("The shares were repurchased by the Company in a privately negotiated share "
         "repurchase."), "non_market"),
        (("In connection with the issuer's recent public offering, the reporting person was "
         "subject to a 90-day lock-up which expired on June 6, 2024."), None),
        (("GRP may repurchase shares in the open market and through privately negotiated "
         "transactions."), None),
        (("The price reported in Column 4 is a weighted average price. These shares were sold "
         "in multiple transactions at prices ranging from $23.25 to $24.19, inclusive."), None),
        (None, None),
    ],
)  # fmt: skip
def test_sale_note(text, note):
    assert sale_note(text) == note


# ---------------------------------------------------------------- sales history loader


def test_build_sale_filings_from_real_rows(cfg):
    filings, failed, counts = build_sale_filings(
        quarter_zip("dataset_2024q2_sales"), cfg, set(), set()
    )
    by = {f.accession: f for f in filings}
    assert not failed
    assert OTHER_ONLY not in by and counts["no_insider_owner"] == 1
    assert set(by) == PODD_ACCS | {PLAN, COVER, LANDSEA, TEN_PCT}
    s = {a: [t for t in f.transactions if t.code == "S"] for a, f in by.items()}
    assert s[PLAN][0].is_10b5_1 and s[PLAN][0].is_10b5_1_method == "checkbox"
    assert s[COVER][0].sale_note == "sell_to_cover" and not s[COVER][0].is_10b5_1
    assert sorted(t.code for t in by[COVER].transactions) == ["G", "S"]  # all lines kept
    assert all(t.sale_note is None and not t.is_10b5_1 for a in PODD_ACCS for t in s[a])
    assert all(f.footnotes == {} for f in filings)  # flags set, text not stored
    assert counts["s_plan"] == 1 and counts["s_sell_to_cover"] == 1


def test_load_sales_quarter_rewrites_reference_filings(conn, cfg):
    # M2's loader stores REF (S-only, at an issuer with a P line) without footnotes and skips
    # OTHER (S-only elsewhere). The sales loader rewrites REF, keeping an exact time.
    load_quarter(conn, quarter_zip("dataset_2026q3"), "2026q3", cfg)
    assert REF in reference_filings(conn)
    conn.execute("UPDATE filings SET accepted_at='2026-08-01T20:15:00Z', "
                 "accepted_at_method='acceptance' WHERE accession=?", (REF,))  # fmt: skip
    conn.commit()
    c = load_sales_quarter(conn, quarter_zip("dataset_2026q3"), "2026q3", cfg)
    assert c["rewritten"] == 1
    r = conn.execute("SELECT accepted_at, accepted_at_method FROM filings WHERE accession=?",
                     (REF,)).fetchone()  # fmt: skip
    assert tuple(r) == ("2026-08-01T20:15:00Z", "acceptance")
    assert conn.execute("SELECT COUNT(*) FROM filings WHERE accession=?", (OTHER,)).fetchone()[0]
    assert loaded_sales_quarters(conn) == ["2026q3"]


def test_classify_stored_sales_uses_stored_footnotes(conn, cfg):
    add(conn, [owner(1, director=False, officer=True, title="CFO")],
        [dataclasses.replace(line("2026-11-02", code="S", ad="D"), footnote_ids=["F1"])],
        footnotes={"F1": "Shares sold to cover tax withholding upon vesting of RSUs."})  # fmt: skip
    conn.execute("UPDATE transactions SET sale_note = NULL")
    assert classify_stored_sales(conn) == {"lines": 1, "sell_to_cover": 1}
    assert conn.execute("SELECT sale_note FROM transactions").fetchone()[0] == "sell_to_cover"


# ---------------------------------------------------------------- sell detection


def sells(conn):
    return conn.execute("SELECT * FROM sell_events ORDER BY window_start").fetchall()


def test_real_cluster_sell(conn, cfg):
    filings, _, _ = build_sale_filings(quarter_zip("dataset_2024q2_sales"), cfg, set(), set())
    from radar import store

    for f in filings:
        store.save_filing(conn, f, "dataset")
    res = run_detection(conn, cfg, side=SELL)
    ev = [e for e in sells(conn) if e["issuer_cik"] == PODD]
    assert len(ev) == 1
    e = ev[0]
    assert (e["n_insiders"], e["window_start"], e["window_end"]) == (3, "2024-06-04", "2024-06-14")
    assert e["total_value"] == pytest.approx(65728.8 + 1333570.0 + 405806.33 + 299940.0)
    # Director A sold 360 of 3,658; director B 7,000 of 42,586; officer 3,631 of 16,506.
    assert e["avg_holdings_sold"] == pytest.approx(
        (360 / 3658 + 7000 / 42586 + (2131 + 1500) / 16506) / 3, abs=1e-3
    )
    assert res["excluded"]["10b5_1"] == 1 and res["excluded"]["sell_to_cover"] == 1
    assert conn.execute("SELECT COUNT(*) FROM buy_events").fetchone()[0] == 0


def sale(date, shares=1000, price=50.0, note=None, plan=False, after=4000):
    t = line(date, shares=shares, price=price, code="S", ad="D", after=after, plan=plan)
    return dataclasses.replace(t, sale_note=note)


def test_sell_rules_and_buy_overlap(conn, cfg):
    for i, d in enumerate(("2026-11-02", "2026-11-04", "2026-11-06")):
        add(conn, [owner(10 + i)], [sale(d, shares=1000)], accepted=f"{d}T21:00:00Z")
    add(conn, [owner(20)], [sale("2026-11-03", note="sell_to_cover")])
    add(conn, [owner(21)], [sale("2026-11-03", plan=True)])
    add(conn, [owner(22)], [line("2026-11-03", shares=1000, price=50.0, code="S", ad="A")])
    # buys at the same issuer a month later: a buy event, and the sells get buy_overlap
    for i, d in enumerate(("2026-12-01", "2026-12-02", "2026-12-03")):
        add(conn, [owner(30 + i)], [line(d, shares=1000)], accepted=f"{d}T21:00:00Z")
    run_detection(conn, cfg)
    res = run_detection(conn, cfg, side=SELL)
    (e,) = sells(conn)
    assert (e["n_insiders"], e["total_value"]) == (3, 150_000)
    assert e["avg_holdings_sold"] == pytest.approx(0.2)  # 1,000 of 5,000 each
    flags = json.loads(e["flags"])
    assert flags["buy_overlap"] == ["2026-12-01..2026-12-03"]
    assert "possible_offering" not in flags
    assert res["excluded"]["sell_to_cover"] == 1 and res["excluded"]["10b5_1"] == 1
    assert res["qualifying_sales"] == 3 and res["buy_overlap"] == 1
    (b,) = conn.execute("SELECT * FROM buy_events").fetchall()  # sales never touch buys
    assert b["n_insiders"] == 3 and b["window_start"] == "2026-12-01"
    cats = json.loads(e["categories"])
    assert cats["plan_era"] == "from 2023-04" and cats["holdings_sold"] == "10-30%"
    assert "buy_pct" not in cats


def test_holdings_sold_per_insider():
    from radar.events import Buy

    def b(key, d, shares, after):
        from datetime import date

        return Buy(0, "a", 1, key, "x", "Director", False, True, date.fromisoformat(d),
                   f"{d}T21:00:00Z", shares, 10.0, shares * 10, after, False, "Common Stock",
                   None, "", frozenset())  # fmt: skip

    ms = [b(1, "2026-11-02", 500, 1500), b(1, "2026-11-03", 500, 1000), b(2, "2026-11-02", 100, 0)]
    # insider 1: 1,000 of 2,000 = 50%; insider 2: 100 of 100 = 100%
    assert holdings_sold(ms, 1.0) == pytest.approx(0.75)
    assert holdings_sold([b(3, "2026-11-02", 10, None)], 1.0) is None


# ---------------------------------------------------------------- sell backtests


def add_sell_event(conn, cik, qualified_at, n=3, **flags) -> int:
    return conn.execute(
        "INSERT INTO sell_events(issuer_cik, window_start, n_insiders, total_value, vwap_price, "
        "flags, qualified_at) VALUES (?,?,?,?,?,?,?)",
        (cik, qualified_at[:10], n, 500000, 10.0, json.dumps(flags), qualified_at),
    ).lastrowid


def test_sell_sample_rule_and_selection(conn, cfg):
    rule = bt.make_rule(cfg, period="2024Q3", side=SELL)
    assert rule["side"] == "sell" and "possible_offering" not in rule["exclude"]
    assert bt.default_name(rule, cfg) == "sell_2024Q3_ins3"
    assert "side" not in bt.make_rule(cfg, period="2024Q3")  # buy rules unchanged
    with pytest.raises(bt.SampleError):
        bt.make_rule(cfg, period="2024Q3", exclude=["buy_overlap"])  # sells only
    keep = add_sell_event(conn, 5, "2024-07-01T20:00:00Z")
    add_sell_event(conn, 6, "2024-07-02T20:00:00Z", n=2)
    add_sell_event(conn, 7, "2024-07-03T20:00:00Z", price_suspect=["x"])
    conn.execute("INSERT INTO buy_events(issuer_cik, window_start, n_insiders, flags, "
                 "qualified_at) VALUES (8, '2024-07-01', 3, '{}', '2024-07-01T20:00:00Z')")  # fmt: skip
    events, excluded = bt.select_events(conn, rule)
    assert [e["event_id"] for e in events] == [keep]
    assert excluded == {"min_insiders": 1, "price_suspect": 1}
    assert bt.config_hash(cfg, SELL) != bt.config_hash(cfg, BUY)


def test_sell_backtest_report_says_negative_is_good(conn, cfg):
    eid = add_sell_event(conn, 5, "2024-07-01T20:00:00Z")
    conn.execute(
        "INSERT INTO sell_event_returns(event_id, horizon_days, status, entry_date, exit_date, "
        "return_raw, spy_return, return_vs_spy, warnings) VALUES (?, 60, 'ok', '2024-07-02', "
        "'2024-09-26', -0.05, 0.02, -0.07, '[]')",
        (eid,),
    )
    sample, _ = bt.get_or_create_sample(conn, cfg, bt.make_rule(cfg, period="2024Q3", side=SELL))
    res = bt.run_backtest(conn, cfg, sample)
    assert res["side"] == "sell" and res["horizons"][60]["vs_spy"]["mean"] == pytest.approx(-0.07)
    md = bt.render_md(res)
    assert md.startswith("# Sell backtest: sell_2024Q3_ins3") and "NEGATIVE" in md


def test_holdout_direction_for_sells():
    def bd(means):
        return {"groups": [{"group": g, "per_h": {60: {"mean": m, "lo": m - 0.01, "hi": m + 0.01,
                                                       "n": 30, "too_few": False}}}
                           for g, m in means.items()]}  # fmt: skip

    early, late = bd({"big": -0.08, "small": 0.01}), bd({"big": -0.04, "small": 0.0})
    v = bt.holdout_verdict("holdings_sold", early, late, 60, 20, "SPY", direction=-1)
    assert v["pattern"]["best"] == "big" and v["status"] == "confirmed"
    v = bt.holdout_verdict("holdings_sold", early, bd({"big": 0.01, "small": -0.02}), 60, 20,
                           "SPY", direction=-1)  # fmt: skip
    assert v["status"] == "not confirmed"


# ---------------------------------------------------------------- live database


def test_live_db_keeps_sell_events_without_returns(conn, cfg):
    eid = add_sell_event(conn, 5, "2026-11-01T20:00:00Z")
    conn.execute("INSERT INTO sell_event_members VALUES (?, 1, 1)", (eid,))
    conn.execute("INSERT INTO sell_event_returns(event_id, horizon_days, status) "
                 "VALUES (?, 5, 'ok')", (eid,))  # fmt: skip
    livedb.strip_prices(conn)
    counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
              for t in ("sell_events", "sell_event_members", "sell_event_returns")}  # fmt: skip
    assert counts == {"sell_events": 1, "sell_event_members": 1, "sell_event_returns": 0}
    conn.execute("UPDATE sell_events SET window_end = '2024-01-01'")
    assert livedb.prune(conn, 365, datetime(2026, 12, 1, tzinfo=UTC))["sell_events"] == 1
    assert conn.execute("SELECT COUNT(*) FROM sell_event_members").fetchone()[0] == 0


# ---------------------------------------------------------------- M5 Part D: sell alerts

NOW = datetime(2026, 11, 12, 15, 0, tzinfo=UTC)


class Outbox(list):
    def __call__(self, text):
        self.append(text)


def sell_cluster(conn, days, shares=1000, after=1000, price=50.0, ciks=(10, 11, 12)):
    for cik, d in zip(ciks, days, strict=False):
        add(conn, [owner(cik, officer=cik == 10, title="CEO" if cik == 10 else None)],
            [sale(d, shares=shares, price=price, after=after)], accepted=f"{d}T21:00:00Z")  # fmt: skip


def sell_alerts(conn, cfg, out, now=NOW):
    run_detection(conn, cfg, side=SELL)
    return alerts.process_events(conn, cfg, out, now, side=SELL)


@pytest.fixture
def sell_started(conn):
    store.set_meta(conn, "sell_alerts_started_at", "2026-11-01T00:00:00Z")
    conn.commit()


def test_conviction_sell_alert_once_then_grew(conn, cfg, sell_started):
    sell_cluster(conn, ("2026-11-09", "2026-11-10", "2026-11-11"))  # each sold 50% of holdings
    out = Outbox()
    assert sell_alerts(conn, cfg, out)["new"] == 1
    assert "🔴 <b>New: Conviction sell</b>" in out[0] and "3 insiders sold $150k" in out[0]
    assert "CEO Owner 10: $50k @ $50.00 (−50% of holdings)" in out[0]
    assert "no 10b5-1 plan" in out[0]
    assert sell_alerts(conn, cfg, out)["new"] == 0  # never twice
    sell_cluster(conn, ("2026-11-12",), ciks=(13,))
    conn.execute("UPDATE transactions SET available_at='2026-11-12T14:00:00Z' WHERE txn_date='2026-11-12'")
    assert sell_alerts(conn, cfg, out)["grew"] == 1
    assert "Grew: Conviction sell" in out[1] and "now 4 insiders (was 3)" in out[1]
    rows = conn.execute("SELECT side, kind FROM alerts ORDER BY id").fetchall()
    assert [tuple(r) for r in rows] == [("sell", "new"), ("sell", "grew")]
    # buy alerts never see sell alert rows, and the buy digest has none of them
    assert alerts._last_state(conn, sells(conn)[0]["id"], BUY) is None
    assert "Alerts in the last 24 hours: 0" in alerts.build_digest(conn, cfg, NOW)
    d = alerts.build_digest(conn, cfg, NOW, SELL)
    assert "sells digest" in d and "Alerts in the last 24 hours: 2" in d and "C = Conviction" in d


def test_small_stake_cluster_is_not_alerted_but_big_sale_is(conn, cfg, sell_started):
    sell_cluster(conn, ("2026-11-09", "2026-11-10", "2026-11-11"), after=9000)  # 10% each
    out = Outbox()
    assert sell_alerts(conn, cfg, out) == {"new": 0, "grew": 0, "baseline": 0, "failed": 0,
                                           "excluded": 0}  # fmt: skip
    sell_cluster(conn, ("2026-11-10", "2026-11-11"), shares=60_000, after=60_000, ciks=(30, 31))
    conn.execute("UPDATE transactions SET issuer_cik = 200 WHERE accession IN "
                 "(SELECT accession FROM owners WHERE owner_cik IN (30, 31))")  # fmt: skip
    conn.execute("UPDATE filings SET issuer_cik = 200 WHERE accession IN "
                 "(SELECT accession FROM owners WHERE owner_cik IN (30, 31))")  # fmt: skip
    assert sell_alerts(conn, cfg, out)["new"] == 1
    assert "New: Big sell" in out[0] and "2 insiders sold $6.00M" in out[0]


def test_sell_alerts_start_with_a_baseline(conn, cfg):
    store.set_meta(conn, "alerts_started_at", "2026-11-01T00:00:00Z")  # buys live since then
    sell_cluster(conn, ("2026-11-09", "2026-11-10", "2026-11-11"))
    out = Outbox()
    assert sell_alerts(conn, cfg, out)["baseline"] == 1 and out == []
    assert store.get_meta(conn, "sell_alerts_started_at") == "2026-11-12T15:00:00Z"


def test_plausibility_cap_flags_and_excludes(conn, cfg, sell_started):
    sell_cluster(conn, ("2026-11-09", "2026-11-10", "2026-11-11"), price=5e6)  # $15B
    out = Outbox()
    assert sell_alerts(conn, cfg, out)["excluded"] == 1 and out == []
    (e,) = sells(conn)
    assert "over the $10B cap" in json.loads(e["flags"])["price_suspect"][-1]


def test_sell_bot_is_separate(monkeypatch):
    for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "TELEGRAM_SELL_BOT_TOKEN",
              "TELEGRAM_SELL_CHAT_ID"):  # fmt: skip
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "buy-token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    assert alerts.Telegram.from_env(SELL) is None  # never falls back to the buy bot
    monkeypatch.setenv("TELEGRAM_SELL_BOT_TOKEN", "sell-token")
    tg = alerts.Telegram.from_env(SELL)
    assert (tg.token, tg.chat_id) == ("sell-token", "42")
    monkeypatch.setenv("TELEGRAM_SELL_CHAT_ID", "43")
    assert alerts.Telegram.from_env(SELL).chat_id == "43"
    assert alerts.Telegram.from_env(BUY).token == "buy-token"


def test_needs_sell_detection():
    c = live.new_counts()
    assert not live.needs_detection(c, "sell")
    c["s_lines"] = 1
    assert live.needs_detection(c, "sell") and not live.needs_detection(c)


class FakeSec:
    def __init__(self, pages):
        self.pages, self.urls = pages, []

    def get_bytes(self, url):
        self.urls.append(url)
        if url not in self.pages:
            raise live.SecError("HTTP 500")
        return self.pages[url]


def test_fill_sale_notes_copies_then_refetches(conn, tmp_path):
    from pathlib import Path

    from radar.form4 import parse_submission

    raw = (Path(__file__).parent / "fixtures" / "amend_4a_no_p__0001104659-26-134843.txt").read_bytes()
    f = parse_submission(raw)
    store.save_filing(conn, f, "feed")
    conn.execute("UPDATE transactions SET sale_note = NULL")  # as stored before M5
    conn.execute("UPDATE transactions SET available_at = '2026-12-01T21:00:00Z'")
    add(conn, [owner(50)], [sale("2026-12-01")], accepted="2026-12-01T21:00:00Z")
    other = conn.execute("SELECT accession FROM transactions WHERE accession != ?",
                         (f.accession,)).fetchone()[0]  # fmt: skip
    src = store.connect(tmp_path / "full.sqlite")  # the full database knows the second filing
    add(src, [owner(50)], [sale("2026-12-01", note="forced")], accepted="2026-12-01T21:00:00Z")
    src.execute("UPDATE filings SET accession=?", (other,))
    src.execute("UPDATE transactions SET accession=?", (other,))
    src.execute("UPDATE owners SET accession=?", (other,))
    src.commit()
    url = f"https://www.sec.gov/Archives/edgar/data/{f.issuer_cik}/{f.accession}.txt"
    sec = FakeSec({url: raw})
    res = live.fill_sale_notes(conn, sec, 45, src, now=datetime(2026, 12, 12, tzinfo=UTC))
    assert res["copied"] == 1 and res["refetched"] == 1 and res["notes"] == 1
    assert sec.urls == [url]  # the copied filing is not fetched again
    notes = dict(conn.execute("SELECT accession, sale_note FROM transactions WHERE code='S'"))
    assert notes == {f.accession: "sell_to_cover", other: "forced"}
    assert store.get_meta(conn, "sale_notes_filled_at")
    assert live.fill_sale_notes(conn, FakeSec({}), 45, None,
                                now=datetime(2026, 12, 12, tzinfo=UTC))["lines"] == 0  # fmt: skip
