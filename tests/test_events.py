"""Synthetic cases for buy-event rules, dedupe, data checks and scoring (no network)."""

import copy
import json

import pytest

from radar import store
from radar.events import (
    insider_group,
    resolve_amendments,
    run_detection,
    size_band,
    title_excluded,
)
from radar.form4 import Filing, Owner, Transaction

ISSUER = 100
_seq = iter(range(1, 10_000))


def owner(cik, director=True, officer=False, title=None, ten=False, name=None):
    return Owner(cik, name or f"Owner {cik}", director, officer, title, ten, False, None)


def line(date, shares=1000, price=50.0, code="P", ad="A", after=None, title="Common Stock",
         plan=False, wavg=False, from_fn=False, fns=()):  # fmt: skip
    return Transaction(
        line_no=0, security_title=title, txn_date=date, code=code, acq_disp=ad, shares=shares,
        price=price, value_usd=None if price is None else shares * price,
        shares_after=after if after is not None else shares * 4, direct_indirect="D",
        is_10b5_1=plan, is_10b5_1_method="checkbox" if plan else None,
        price_from_footnote=from_fn, price_is_weighted_avg=wavg, footnote_ids=list(fns),
    )  # fmt: skip


def add(conn, owners, lines, *, accepted="2026-11-10T21:00:00Z", filed=None, form="4",
        dosub=None, issuer=ISSUER, ticker="ACME", footnotes=None, acc=None):  # fmt: skip
    acc = acc or f"0000000000-26-{next(_seq):06d}"
    lines = [copy.copy(t) for t in lines]
    for i, t in enumerate(lines, 1):
        t.line_no = i
    f = Filing(
        accession=acc, form_type=form, accepted_at=accepted, filed_date=filed or accepted[:10],
        period_of_report=None, date_of_original_submission=dosub, issuer_cik=issuer,
        issuer_name="Acme Corp", ticker=ticker, foreign_ticker=None,
        aff10b5_one=any(t.is_10b5_1 for t in lines), owners=owners, transactions=lines,
        footnotes=footnotes or {}, remarks=None, xml=b"<ownershipDocument/>",
    )  # fmt: skip
    store.save_filing(conn, f, "index")
    return acc


def events(conn):
    return conn.execute("SELECT * FROM buy_events ORDER BY window_start").fetchall()


def three_directors(conn, value_each=50_000, days=("2026-11-02", "2026-11-05", "2026-11-09")):
    for i, d in enumerate(days):
        add(conn, [owner(10 + i)], [line(d, shares=value_each / 50)],
            accepted=f"{d}T21:00:00Z")  # fmt: skip


def test_basic_three_insider_event(conn, cfg):
    three_directors(conn)
    res = run_detection(conn, cfg)
    (c,) = events(conn)
    assert (c["n_insiders"], c["total_value"]) == (3, 150_000)
    assert (c["window_start"], c["window_end"]) == ("2026-11-02", "2026-11-09")
    assert c["vwap_price"] == pytest.approx(50.0)
    assert c["qualified_at"] == "2026-11-05T21:00:00Z"  # second filing reached $100k
    assert res["qualifying_buys"] == 3


def test_small_total_is_no_event(conn, cfg):
    three_directors(conn, value_each=30_000)  # $90k < $100k
    run_detection(conn, cfg)
    assert events(conn) == []


def test_spread_over_more_than_window(conn, cfg):
    # each 14-day window holds only $80k
    three_directors(conn, value_each=40_000, days=("2026-11-01", "2026-11-11", "2026-11-21"))
    run_detection(conn, cfg)
    assert events(conn) == []


def test_ten_pct_owner_shown_not_counted(conn, cfg):
    add(conn, [owner(10)], [line("2026-11-02")])
    add(conn, [owner(11)], [line("2026-11-03")])
    add(conn, [owner(12, director=False, ten=True)], [line("2026-11-04", shares=10_000)])
    run_detection(conn, cfg)
    (c,) = events(conn)  # the 10% owner's $500k is shown, not counted
    assert (c["n_insiders"], c["total_value"], c["insider_group"]) == (2, 100_000, "2")
    add(conn, [owner(13)], [line("2026-11-05")])
    run_detection(conn, cfg)
    (c,) = events(conn)
    assert c["n_insiders"] == 3 and c["total_value"] == 150_000
    assert json.loads(c["flags"])["not_counted_buys"] == 1


def test_joint_filing_line_counts_once(conn, cfg):
    # director 10 and his entity 90 file jointly: one line, one insider
    add(conn, [owner(10), owner(90, director=False, ten=True)], [line("2026-11-02")])
    add(conn, [owner(11)], [line("2026-11-03")])
    run_detection(conn, cfg)
    (c,) = events(conn)
    assert (c["n_insiders"], c["total_value"]) == (2, 100_000)
    add(conn, [owner(12)], [line("2026-11-04")])
    run_detection(conn, cfg)
    (c,) = events(conn)
    assert (c["n_insiders"], c["total_value"]) == (3, 150_000)


def test_person_and_entity_report_same_purchase_once(conn, cfg):
    add(conn, [owner(10)], [line("2026-11-02")], accepted="2026-11-03T21:00:00Z")
    add(conn, [owner(10), owner(90, director=False, ten=True)], [line("2026-11-02")],
        accepted="2026-11-04T21:00:00Z")  # fmt: skip
    add(conn, [owner(11)], [line("2026-11-03")])
    add(conn, [owner(12)], [line("2026-11-04")])
    res = run_detection(conn, cfg)
    (c,) = events(conn)
    assert c["total_value"] == 150_000
    assert res["excluded"]["duplicate"] == 1


def test_different_insiders_same_size_same_day_both_count(conn, cfg):
    for cik in (10, 11, 12):
        add(conn, [owner(cik)], [line("2026-11-02")])
    run_detection(conn, cfg)
    (c,) = events(conn)
    assert c["n_insiders"] == 3
    flags = json.loads(c["flags"])
    assert flags["possible_offering"] is True
    assert flags["offering_reason"] == "several insiders, same day and price"


def test_amendment_with_code_fix_replaces_original(conn, cfg):
    orig = add(conn, [owner(10)], [line("2026-11-02", code="S")],
               accepted="2026-11-03T21:00:00Z", filed="2026-11-03")  # fmt: skip
    add(conn, [owner(10)], [line("2026-11-02", code="P")], form="4/A",
        dosub="2026-11-03", accepted="2026-11-05T21:00:00Z")  # fmt: skip
    assert resolve_amendments(conn) == 1
    sup = conn.execute("SELECT superseded_by FROM transactions WHERE accession=?", (orig,))
    assert sup.fetchone()[0] is not None
    add(conn, [owner(11)], [line("2026-11-03")])
    add(conn, [owner(12)], [line("2026-11-04")])
    run_detection(conn, cfg)
    (c,) = events(conn)
    assert (c["n_insiders"], c["total_value"]) == (3, 150_000)


def test_amendment_restating_purchase_is_not_double_counted(conn, cfg):
    add(conn, [owner(10)], [line("2026-11-02", shares=2000)], filed="2026-11-03",
        accepted="2026-11-03T21:00:00Z")  # fmt: skip
    add(conn, [owner(10)], [line("2026-11-02", shares=2000)], form="4/A", dosub="2026-11-03",
        accepted="2026-11-06T21:00:00Z")  # fmt: skip
    add(conn, [owner(11)], [line("2026-11-03")])
    add(conn, [owner(12)], [line("2026-11-04")])
    run_detection(conn, cfg)
    (c,) = events(conn)
    assert c["total_value"] == 200_000


def test_amendment_correcting_price_replaces_in_place(conn, cfg):
    add(conn, [owner(10)], [line("2026-11-02", price=500.0)], filed="2026-11-03",
        accepted="2026-11-03T21:00:00Z")  # fmt: skip
    add(conn, [owner(10)], [line("2026-11-02", price=50.0)], form="4/A", dosub="2026-11-03",
        accepted="2026-11-06T21:00:00Z")  # fmt: skip
    add(conn, [owner(11)], [line("2026-11-03")])
    add(conn, [owner(12)], [line("2026-11-04")])
    run_detection(conn, cfg)
    (c,) = events(conn)
    assert c["total_value"] == 150_000


def test_10b5_1_excluded_by_default_and_optional(conn, cfg):
    add(conn, [owner(10)], [line("2026-11-02", plan=True)])
    add(conn, [owner(11)], [line("2026-11-03")])
    add(conn, [owner(12)], [line("2026-11-04")])
    res = run_detection(conn, cfg)
    (c,) = events(conn)
    assert c["n_insiders"] == 2 and res["excluded"]["10b5_1"] == 1
    cfg["qualifying_buy"]["include_10b5_1"] = True
    run_detection(conn, cfg)
    (c,) = events(conn)
    assert c["n_insiders"] == 3 and json.loads(c["flags"])["includes_10b5_1"] is True


def test_footnote_price_counts_and_is_flagged(conn, cfg):
    add(conn, [owner(10)], [line("2026-11-02", from_fn=True)])
    add(conn, [owner(11)], [line("2026-11-03", wavg=True)])
    add(conn, [owner(12)], [line("2026-11-04")])
    run_detection(conn, cfg)
    (c,) = events(conn)
    flags = json.loads(c["flags"])
    assert flags["price_from_footnote"] == 1 and flags["weighted_avg_prices"] == 1


def test_missing_price_and_small_buys_excluded(conn, cfg):
    add(conn, [owner(10)], [line("2026-11-02", price=None)])
    add(conn, [owner(11)], [line("2026-11-03", shares=100)])  # $5k
    res = run_detection(conn, cfg)
    assert res["excluded"] == {"no_price": 1, "below_min_value": 1, "duplicate": 0}


def test_event_extends_within_active_days_and_splits_after(conn, cfg):
    three_directors(conn)
    add(conn, [owner(13)], [line("2026-12-05")], accepted="2026-12-07T21:00:00Z")  # +26 days
    add(conn, [owner(14)], [line("2027-01-20")], accepted="2027-01-21T21:00:00Z")  # +46: apart
    run_detection(conn, cfg)
    (c,) = events(conn)
    assert (c["n_insiders"], c["window_end"]) == (4, "2026-12-05")


def test_non_traded_issuers_excluded(conn, cfg):
    for cik, d in ((10, "2026-11-02"), (11, "2026-11-03"), (12, "2026-11-04")):
        add(conn, [owner(cik)], [line(d)], ticker="NONE")
    res = run_detection(conn, cfg)
    assert events(conn) == [] and res["excluded"]["no_usable_ticker"] == 3
    # in the SEC ticker map -> usable after all
    conn.execute("UPDATE issuers SET in_ticker_map=1 WHERE cik=?", (ISSUER,))
    run_detection(conn, cfg)
    assert len(events(conn)) == 1
    conn.execute("UPDATE issuers SET is_fund=1 WHERE cik=?", (ISSUER,))
    res = run_detection(conn, cfg)
    assert events(conn) == [] and res["excluded"]["fund_issuer"] == 3


def test_reit_share_class_title_excluded(conn, cfg):
    for cik, d in ((10, "2026-11-02"), (11, "2026-11-03"), (12, "2026-11-04")):
        add(conn, [owner(cik)], [line(d, title="Class I Common Stock")])
    res = run_detection(conn, cfg)
    assert events(conn) == [] and res["excluded"]["security_title"] == 3


@pytest.mark.parametrize(
    "title,excluded",
    [
        ("Common Stock", False),
        ("Class A Common Stock", False),
        ("Common Stock (with associated preferred stock purchase rights)", False),
        ("Common Stock and associated Series A Junior Participating Preferred Rights", False),
        ("Ordinary Shares", False),
        ("American Depositary Shares", False),
        ("Series A Preferred Stock", True),
        ("6.5% Convertible Senior Notes due 2030", True),
        ("Warrants", True),
        ("Units", True),
        ("Class I Common Shares of Beneficial Interest", True),
        ("Class P-I Common Shares", True),
        ("Class Y Common Shares", True),
    ],
)
def test_title_rules(cfg, title, excluded):
    assert title_excluded(title, cfg) is excluded


def _shares(conn, value, filed, concept="dei/EntityCommonStockSharesOutstanding"):
    conn.execute(
        "INSERT INTO shares_outstanding VALUES (?,?,?,?,?,?,?,?)",
        (ISSUER, concept, value, filed, filed, f"acc-{filed}-{concept}", "10-Q", "x"),
    )


def test_market_cap_estimate_point_in_time(conn, cfg):
    three_directors(conn)
    _shares(conn, 1_000_000, "2026-08-01")
    _shares(conn, 2_000_000, "2026-11-20")  # filed after the cluster qualified: not used
    run_detection(conn, cfg)
    (c,) = events(conn)
    assert c["est_market_cap"] == pytest.approx(50_000_000)
    assert "estimate (insider price)" in c["est_market_cap_note"]
    flags = json.loads(c["flags"])
    assert flags["buy_pct_of_mcap"] == pytest.approx(0.3)
    assert json.loads(c["score_breakdown"])["mcap_pct"] == pytest.approx(0.3)


def test_market_cap_stale_falls_back_then_unknown(conn, cfg):
    three_directors(conn)
    _shares(conn, 1_000_000, "2024-01-01")  # stale dei
    run_detection(conn, cfg)
    (c,) = events(conn)
    assert c["est_market_cap"] is None and c["est_market_cap_note"] == "unknown: share count stale"
    assert "mcap_pct" not in json.loads(c["score_breakdown"])
    _shares(conn, 3_000_000, "2026-08-01", concept="us-gaap/CommonStockSharesOutstanding")
    run_detection(conn, cfg)
    (c,) = events(conn)
    assert c["est_market_cap"] == pytest.approx(150_000_000)
    assert "CommonStockSharesOutstanding" in c["est_market_cap_note"]


def test_market_cap_unknown_for_ads(conn, cfg):
    for cik, d in ((10, "2026-11-02"), (11, "2026-11-03"), (12, "2026-11-04")):
        add(conn, [owner(cik)], [line(d, title="American Depositary Shares")])
    _shares(conn, 1_000_000, "2026-08-01")
    run_detection(conn, cfg)
    (c,) = events(conn)
    assert c["est_market_cap"] is None and "ADS" in c["est_market_cap_note"]


def test_score_breakdown(conn, cfg):
    add(conn, [owner(10, director=False, officer=True, title="President and CEO")],
        [line("2026-11-02", shares=2000, after=4000)])  # +100% holdings  # fmt: skip
    add(conn, [owner(11)], [line("2026-11-03", shares=1000, after=11000)])  # +10%
    add(conn, [owner(12)], [line("2026-11-04", shares=1000, after=1000)])  # new: capped 100%
    add(conn, [owner(13)], [line("2026-11-05", shares=1000, after=3000)])  # +50%
    run_detection(conn, cfg)
    (c,) = events(conn)
    bd = json.loads(c["score_breakdown"])
    assert bd["insiders"] == 1.0
    assert bd["size"] == pytest.approx(round(__import__("math").log10(250_000) - 4, 2))
    assert bd["ceo_cfo_chair"] == 2.0
    assert bd["holdings"] == pytest.approx(5 * (1.0 + 0.1 + 1.0 + 0.5) / 4, abs=0.01)
    assert c["score"] == pytest.approx(sum(bd.values()), abs=0.02)


def test_redetection_keeps_event_identity(conn, cfg):
    three_directors(conn)
    run_detection(conn, cfg)
    (c1,) = events(conn)
    add(conn, [owner(13)], [line("2026-11-10")])
    res = run_detection(conn, cfg)
    (c2,) = events(conn)
    assert c1["id"] == c2["id"] and c1["first_detected_at"] == c2["first_detected_at"]
    assert c2["n_insiders"] == 4 and res["new"] == 0
    members = conn.execute("SELECT COUNT(*) FROM buy_event_members WHERE event_id=?", (c2["id"],))
    assert members.fetchone()[0] == 4


def test_implausible_share_count_gives_unknown(conn, cfg):
    three_directors(conn)
    _shares(conn, 100, "2026-08-01")  # pre-IPO shell count
    run_detection(conn, cfg)
    (c,) = events(conn)
    assert c["est_market_cap"] is None
    assert c["est_market_cap_note"].startswith("unknown: implausible share count")


def test_ipo_purchase_flagged(conn, cfg):
    fn = {
        "F1": "Reflects Common Shares of the Issuer purchased in the Issuer's initial public offering."
    }
    for cik, d in ((10, "2026-11-02"), (11, "2026-11-03"), (12, "2026-11-04")):
        add(conn, [owner(cik)], [line(d, fns=["F1"])], footnotes=fn)
    run_detection(conn, cfg)
    (c,) = events(conn)
    flags = json.loads(c["flags"])
    assert flags["possible_offering"] and flags["offering_reason"] == "footnote"


def test_person_and_own_fund_without_shared_cik_count_once(conn, cfg):
    fund = [owner(90, name="ORBIMED ADVISORS LLC"), owner(91, name="OrbiMed Capital GP IX LLC")]
    add(conn, fund, [line("2026-11-02")], accepted="2026-11-03T21:00:00Z")
    add(conn, [owner(10, name="Bonita David P")], [line("2026-11-02")],
        accepted="2026-11-03T22:00:00Z")  # fmt: skip
    add(conn, [owner(11)], [line("2026-11-03")])
    res = run_detection(conn, cfg)
    (c,) = events(conn)  # the fund's line and Bonita's are one purchase
    assert (c["n_insiders"], c["total_value"]) == (2, 100_000)
    assert res["excluded"]["duplicate"] == 1


# ---------------------------------------------------------------- size-based events, groups, checks


@pytest.mark.parametrize(
    "n,group", [(1, "1"), (2, "2"), (3, "3"), (4, "4-5"), (5, "4-5"), (6, "6+"), (12, "6+")]
)
def test_insider_groups(cfg, n, group):
    assert insider_group(n, cfg["event"]["insider_groups"]) == group


@pytest.mark.parametrize(
    "total,band",
    [
        (100_000, "$100k-$250k"),
        (999_999, "$500k-$1M"),
        (1_000_000, "$1M-$2M"),
        (30_000_000, "$25M-$100M"),
        (625_000_000, "$100M+"),
    ],
)
def test_size_bands(cfg, total, band):
    assert size_band(total, cfg["event"]["size_bands_usd"]) == band


def test_single_large_buy_is_an_event(conn, cfg):
    add(conn, [owner(10, director=False, officer=True, title="CEO")],
        [line("2026-11-02", shares=30_000, price=50.5)])  # $1.515M  # fmt: skip
    add(conn, [owner(11)], [line("2026-11-03", shares=1_000)])  # $50k alone: same event
    run_detection(conn, cfg)
    (c,) = events(conn)
    assert (c["n_insiders"], c["insider_group"], c["size_band"]) == (2, "2", "$1M-$2M")
    assert json.loads(c["score_breakdown"])["insiders"] == -1.0  # baseline 3
    assert json.loads(c["flags"])["possible_offering"] is False


def test_single_small_buy_is_no_event(conn, cfg):
    add(conn, [owner(10)], [line("2026-11-02", shares=1_800)])  # $90k
    run_detection(conn, cfg)
    assert events(conn) == []


def test_stale_trade_date_excluded(conn, cfg):
    add(conn, [owner(10)], [line("2006-11-25", shares=10_000)], accepted="2026-11-25T21:00:00Z")
    res = run_detection(conn, cfg)
    assert events(conn) == [] and res["excluded"]["stale_trade_date"] == 1


def test_late_report_flagged(conn, cfg):
    add(conn, [owner(10)], [line("2026-09-01", shares=10_000)], accepted="2026-11-10T21:00:00Z")
    run_detection(conn, cfg)
    (c,) = events(conn)
    assert json.loads(c["flags"])["late_report_days"] == 70


def test_price_far_from_other_form4_prices_flagged(conn, cfg):
    # other insiders sold around $2; the buy says $203 (likely $2.03)
    add(conn, [owner(20)], [line("2026-11-01", code="S", ad="D", price=2.0, shares=5000)])
    add(conn, [owner(21)], [line("2026-11-20", code="S", ad="D", price=2.1, shares=5000)])
    add(conn, [owner(22)], [line("2026-11-05", code="M", price=0.1, shares=5000)])  # ignored
    add(conn, [owner(10)], [line("2026-11-10", shares=10_000, price=203.0)])
    run_detection(conn, cfg)
    (c,) = events(conn)
    (msg,) = json.loads(c["flags"])["price_suspect"]
    assert "$203.00 vs $2.05" in msg


def test_price_close_to_other_prices_not_flagged(conn, cfg):
    add(conn, [owner(20)], [line("2026-11-01", code="S", ad="D", price=48.0)])
    add(conn, [owner(10)], [line("2026-11-10", shares=10_000, price=50.0)])
    run_detection(conn, cfg)
    (c,) = events(conn)
    assert json.loads(c["flags"])["price_suspect"] is None


def test_whole_dollar_price_on_large_buy_is_offering_hint(conn, cfg):
    add(conn, [owner(10)], [line("2026-11-10", shares=500_000, price=16.0)])  # $8M at $16.00
    run_detection(conn, cfg)
    (c,) = events(conn)
    flags = json.loads(c["flags"])
    assert (
        flags["possible_offering"]
        and flags["offering_reason"] == "whole-dollar price on a large buy"
    )


def test_ads_price_not_compared_with_ordinary_shares(conn, cfg):
    add(conn, [owner(20)], [line("2026-11-01", price=0.85, title="Common Shares")])
    add(conn, [owner(10)], [line("2026-11-10", shares=20_000, price=8.5,
        title="American Depositary Shares (ADS)")])  # fmt: skip
    run_detection(conn, cfg)
    ev = [e for e in events(conn) if e["total_value"] >= 100_000]
    assert json.loads(ev[-1]["flags"])["price_suspect"] is None


def test_trade_dated_after_filing_excluded(conn, cfg):
    # Big Digital Energy (M1): trade date 2026-12-24 on a filing dated 2026-11-25
    add(conn, [owner(10)], [line("2026-12-24", shares=10_000)], accepted="2026-11-25T21:00:00Z")
    res = run_detection(conn, cfg)
    assert events(conn) == [] and res["excluded"]["trade_after_filing"] == 1


def test_trade_on_filing_date_kept(conn, cfg):
    add(conn, [owner(10)], [line("2026-11-25", shares=10_000)], accepted="2026-11-26T01:00:00Z",
        filed="2026-11-25")  # fmt: skip
    run_detection(conn, cfg)
    assert len(events(conn)) == 1


def test_price_compared_with_older_prices_when_none_nearby(conn, cfg):
    # rare filer: the only other prices are 200 days earlier, around $1.80
    add(conn, [owner(20)], [line("2026-04-24", code="S", ad="D", price=1.8, shares=5000)])
    add(conn, [owner(10)], [line("2026-11-10", shares=10_000, price=180.0)])
    run_detection(conn, cfg)
    (c,) = events(conn)
    (msg,) = json.loads(c["flags"])["price_suspect"]
    assert "$180.00 vs $1.80" in msg


def test_older_prices_allow_larger_moves(conn, cfg):
    # $19 a year ago, $76 now: a real 4x move (ALX Oncology 2020), not a typo
    add(conn, [owner(20)], [line("2026-01-10", code="S", ad="D", price=19.0, shares=5000)])
    add(conn, [owner(10)], [line("2026-11-10", shares=2_000, price=76.0)])
    run_detection(conn, cfg)
    (c,) = events(conn)
    assert json.loads(c["flags"])["price_suspect"] is None


def test_older_prices_ignored_beyond_fallback_window(conn, cfg):
    add(conn, [owner(20)], [line("2025-09-01", code="S", ad="D", price=1.8, shares=5000)])
    add(conn, [owner(10)], [line("2026-11-10", shares=10_000, price=180.0)])
    run_detection(conn, cfg)
    (c,) = events(conn)
    assert json.loads(c["flags"])["price_suspect"] is None


def test_impossible_market_cap_flags_price_and_hides_estimate(conn, cfg):
    # the dollar total entered as the price: 20,000 shares "at" $5,000,000
    add(conn, [owner(10)], [line("2026-11-10", shares=20_000, price=5_000_000.0)])
    _shares(conn, 10_000_000, "2026-08-01")  # 10M shares x $5M = $50T
    run_detection(conn, cfg)
    (c,) = events(conn)
    flags = json.loads(c["flags"])
    assert c["est_market_cap"] is None and c["buy_pct_of_mcap"] is None
    assert "implausible market cap" in c["est_market_cap_note"]
    assert flags["price_suspect"] == [
        "est. market cap $50T is impossible", "total $100.0B is over the $10B cap"]
