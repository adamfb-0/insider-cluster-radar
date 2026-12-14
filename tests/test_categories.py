"""Per-event categories (M2 Part D). Synthetic data, no network."""

import json

import pytest

from radar import categories as cat
from radar.manual_prices import save_import


def test_sector_mapping_from_config(cfg):
    rules, other, order = cat.load_sectors(cfg["categories"]["sectors"])
    cases = {
        "2834": "Healthcare", "2836": "Healthcare", "2800": "Materials", "8731": "Healthcare",
        "6770": "Other", "6798": "Real Estate", "6022": "Financials", "4922": "Energy",
        "4911": "Utilities", "1311": "Energy", "7372": "Technology", "3674": "Technology",
        "7389": "Industrials", "3826": "Healthcare", "3714": "Consumer", "5812": "Consumer",
        "4813": "Communication", "1000": "Materials", "0100": "Consumer", None: "Other",
        "": "Other", "abc": "Other",
    }  # fmt: skip
    for sic, sector in cases.items():
        assert cat.sector_for(sic, rules, other) == sector, sic
    assert order[-1] == "Other" and order.count("Other") == 1
    assert len(order) == 11


def test_band_boundaries():
    b, labels = [300.0, 2000.0], ["s", "m", "l"]
    assert [cat.band(x, b, labels) for x in (0, 299.9, 300, 1999, 2000, 1e9)] == list("ssmmll")
    assert cat.band(None, b, labels) == cat.UNKNOWN
    with pytest.raises(ValueError):
        cat.band(1, b, ["a"])


def test_primary_exchange():
    assert cat.primary_exchange("NYSE,OTC") == "NYSE"
    assert cat.primary_exchange("Nasdaq") == "Nasdaq"
    assert cat.primary_exchange(None) == cat.NOT_LISTED
    assert cat.primary_exchange("") == cat.NOT_LISTED


def _spy(conn, closes: list[float], start_ord: int = 738000):
    """SPY closes on consecutive weekdays from a date."""
    from datetime import date, timedelta

    d = date.fromordinal(start_ord)
    rows = []
    while len(rows) < len(closes):
        if d.weekday() < 5:
            rows.append((d.isoformat(), closes[len(rows)]))
        d += timedelta(days=1)
    save_import(conn, "SPY", None, "SPY.csv", "x", "nasdaq", rows, {})
    return rows


def test_market_mood(conn, cfg):
    cfg["categories"]["market_mood_days"] = 5
    rows = _spy(conn, [10, 10, 10, 10, 10, 11, 12, 13, 8, 7])
    mood = cat.spy_mood_lookup(conn, cfg)
    d = [r[0] for r in rows]
    assert mood(f"{d[0]}T12:00:00Z") == cat.UNKNOWN  # entry d[0]: only 1 close so far
    assert mood(f"{d[3]}T12:00:00Z") == cat.UNKNOWN  # entry d[3]: 4 closes
    assert mood(f"{d[4]}T12:00:00Z") == "SPY below 5d avg"  # 10 vs avg 10: not above
    assert mood(f"{d[5]}T12:00:00Z") == "SPY above 5d avg"  # 11 vs 10.2
    assert mood(f"{d[4]}T22:00:00Z") == "SPY above 5d avg"  # after the close: next day's entry
    assert mood(f"{d[8]}T12:00:00Z") == "SPY below 5d avg"  # 8 vs 10.8
    assert mood(f"{d[9]}T22:00:00Z") == cat.UNKNOWN  # entry after the last close
    assert mood("2001-01-01T12:00:00Z") == cat.UNKNOWN  # before the series


def test_market_mood_without_spy(conn, cfg):
    assert cat.spy_mood_lookup(conn, cfg)("2024-01-02T12:00:00Z") == cat.UNKNOWN


def _event(conn, cik, n=3, total=600000, mcap=1e9, pct=0.06, hold=0.3, q="2024-07-01T20:00:00Z"):
    return conn.execute(
        "INSERT INTO buy_events(issuer_cik, window_start, n_insiders, total_value, est_market_cap, "
        "buy_pct_of_mcap, avg_holdings_increase, qualified_at) VALUES (?,?,?,?,?,?,?,?)",
        (cik, q[:10], n, total, mcap, pct, hold, q),
    ).lastrowid


def _member(conn, eid, acc, title, counted=1, officer=1):
    tid = conn.execute(
        "INSERT INTO transactions(accession, line_no, issuer_cik, code) VALUES (?,?,1,'P')",
        (acc, eid * 100 + len(title)),
    ).lastrowid
    conn.execute(
        "INSERT OR IGNORE INTO owners(accession, owner_cik, name, is_director, is_officer, "
        "officer_title, is_ten_pct, is_other) VALUES (?,?,?,0,?,?,0,0)",
        (acc, hash(acc) % 10**6, "X", officer, title),
    )
    conn.execute("INSERT INTO buy_event_members VALUES (?,?,?)", (eid, tid, counted))


def test_assign_categories(conn, cfg):
    conn.executemany(
        "INSERT INTO issuers(cik, ticker, name, exchange, sic, is_foreign_private_issuer, "
        "record_fetched_at) VALUES (?,?,?,?,?,?,?)",
        [(1, "BIO", "Bio", "Nasdaq,OTC", "2834", 0, "2026-12-01T00:00:00Z"),
         (2, None, "Gone", None, "6022", 1, "2026-12-01T00:00:00Z"),
         (3, "NEW", "New", "NYSE", None, None, None)],
    )  # fmt: skip
    a = _event(conn, 1, n=5, total=2_500_000, mcap=250e6, pct=1.0, hold=0.5)
    b = _event(conn, 2, n=3, total=499_999, mcap=None, pct=None, hold=None)
    c = _event(conn, 3, n=1, total=100_000, mcap=50e9, pct=0.0002, hold=0.1)
    _member(conn, a, "acc-a", "President and Chief Executive Officer")
    _member(conn, b, "acc-b", "Executive Chairman")
    _member(conn, c, "acc-c", "CFO", counted=0)  # not counted: doesn't make it a CEO/CFO event
    conn.commit()
    res = cat.assign_categories(conn, cfg)
    assert res["events"] == 3
    got = {r["id"]: json.loads(r["categories"]) for r in conn.execute("SELECT * FROM buy_events")}
    assert set(got[a]) == set(cat.STORED)
    assert got[a] == {
        "sector": "Healthcare", "market_cap": "micro", "cluster_size": "5+",
        "total_value": "$2M+", "ceo_involved": "yes", "buy_pct": "1%+",
        "holdings_increase": "50%+", "issuer_type": "US", "exchange": "Nasdaq",
        "market_mood": cat.UNKNOWN,
    }  # fmt: skip
    assert got[b]["market_cap"] == got[b]["buy_pct"] == got[b]["holdings_increase"] == cat.UNKNOWN
    assert (
        got[b]["exchange"] == cat.NOT_LISTED and got[b]["issuer_type"] == "foreign private issuer"
    )
    assert got[b]["ceo_involved"] == "no" and got[b]["sector"] == "Financials"
    assert got[b]["total_value"] == "<$500k" and got[b]["cluster_size"] == "3"
    assert got[c]["market_cap"] == "large" and got[c]["buy_pct"] == "<0.1%"
    assert got[c]["ceo_involved"] == "no" and got[c]["cluster_size"] == "1"
    assert got[c]["exchange"] == got[c]["issuer_type"] == cat.UNKNOWN  # no company record yet
    assert got[c]["sector"] == "Other" and got[c]["holdings_increase"] == "<20%"
    sectors = dict(conn.execute("SELECT cik, sector FROM issuers").fetchall())
    assert sectors == {1: "Healthcare", 2: "Financials", 3: "Other"}


def test_themes(conn, cfg, tmp_path):
    conn.executemany(
        "INSERT INTO issuers(cik, ticker, name, in_ticker_map) VALUES (?,?,?,?)",
        [(1, "ENPH", "Enphase", 1), (2, "FSLR", "First Solar", 1)],
    )
    p = tmp_path / "themes.yaml"
    p.write_text("renewables: [enph, FSLR, 99]\nsolar: [FSLR]\nnope: [ZZZZ]\n")
    themes, unknown = cat.load_themes(conn, cfg, p)
    assert themes == {1: ["renewables"], 2: ["renewables", "solar"], 99: ["renewables"]}
    assert unknown == ["nope: ZZZZ"]
    assert conn.execute("SELECT COUNT(*) FROM issuer_themes").fetchone()[0] == 4
    assert cat.load_themes(conn, cfg, tmp_path / "missing.yaml") == ({}, [])
    assert conn.execute("SELECT COUNT(*) FROM issuer_themes").fetchone()[0] == 0
