"""Breakdowns by category, guardrails and holdout (M2 Part D). Synthetic returns, no network."""

import json

import pytest

from radar import backtest as bt
from radar import cli

from .test_backtest import ACME, add_import, add_returns, db, priced_sample  # noqa: F401

H = [60]


def ev(cik, date, groups: dict, vs: float | None):
    """An event dict as run_backtest builds it, with one horizon (+60)."""
    rets = {} if vs is None else {60: {"return_vs_spy": vs, "return_raw": vs}}
    return {"issuer_cik": cik, "date": date, "categories": groups, "returns": rets}


def spread(n, center, width=0.01):
    return [center + width * ((k % 5) - 2) for k in range(n)]


@pytest.fixture
def small_cfg(cfg):
    cfg["breakdowns"]["bootstrap_resamples"] = 500
    return cfg


def test_bootstrap_interval_is_reproducible_and_covers_the_mean():
    xs = spread(40, 0.05, 0.1)
    a = bt.bootstrap_interval(xs, 1000, "42:x", 0.9)
    assert a == bt.bootstrap_interval(xs, 1000, "42:x", 0.9)
    assert a != bt.bootstrap_interval(xs, 1000, "42:y", 0.9)
    assert a[0] < 0.05 < a[1]


def test_too_few_and_noise(small_cfg):
    events = (
        [ev(k, "2020-01-01", {"sector": "Healthcare"}, x) for k, x in enumerate(spread(25, 0.10))]
        + [ev(100 + k, "2020-01-01", {"sector": "Energy"}, x) for k, x in enumerate(spread(25, 0.101))]
        + [ev(200 + k, "2020-01-01", {"sector": "Utilities"}, x) for k, x in enumerate(spread(25, -0.2))]
        + [ev(300 + k, "2020-01-01", {"sector": "Financials"}, 0.5) for k in range(19)]
        + [ev(400, "2020-01-01", {}, 0.0), ev(401, "2020-01-01", {"sector": "Energy"}, None)]
    )  # fmt: skip
    order = ["Healthcare", "Energy", "Utilities", "Financials", "Other", "unknown"]
    bd = bt.compute_breakdown(events, "sector", small_cfg, H, {}, order)
    g = {x["group"]: x for x in bd["groups"]}
    assert [x["group"] for x in bd["groups"]] == [
        "Healthcare",
        "Energy",
        "Utilities",
        "Financials",
        "unknown",
    ]
    assert g["Energy"]["events"] == 26 and g["Energy"]["per_h"][60]["n"] == 25
    fin = g["Financials"]["per_h"][60]
    assert fin == {"n": 19, "too_few": True}  # no averages under 20
    assert g["unknown"]["per_h"][60]["too_few"]
    assert g["Healthcare"]["per_h"][60]["apart_from"] == ["Utilities"]
    assert sorted(g["Utilities"]["per_h"][60]["apart_from"]) == ["Energy", "Healthcare"]
    assert bd["noise"][60] == {
        "compared": 3,
        "apart": [("Healthcare", "Utilities"), ("Energy", "Utilities")],
    }
    md = "\n".join(
        "|".join(r) for _, _, t, _ in bt.breakdown_sections({"breakdowns": [bd], "min_group_priced": 20})
        for r in t
    )  # fmt: skip
    assert "differs from: Utilities" in md
    assert "too few (under 20 priced)" in md and "+60|19|–" in md


def test_all_within_noise(small_cfg):
    events = [ev(k, "2020-01-01", {"market_cap": "micro" if k % 2 else "small"}, x)
              for k, x in enumerate(spread(60, 0.0, 0.2))]  # fmt: skip
    bd = bt.compute_breakdown(events, "market_cap", small_cfg, H, {}, ["micro", "small"])
    assert bd["noise"][60] == {"compared": 2, "apart": []}
    ((_, _, table, after),) = bt.breakdown_sections({"breakdowns": [bd], "min_group_priced": 20})
    assert table[1][-1] == bt.WITHIN_NOISE
    assert after == [f"+60: every group's interval overlaps the others: {bt.WITHIN_NOISE}."]


def test_theme_groups(small_cfg):
    events = [
        ev(1, "2020-01-01", {}, 0.1),
        ev(2, "2020-01-01", {}, 0.2),
        ev(3, "2020-01-01", {}, 0.3),
    ]
    themes = {1: ["solar", "renewables"], 2: ["renewables"]}
    bd = bt.compute_breakdown(events, "theme", small_cfg, H, themes, [])
    assert {g["group"]: g["events"] for g in bd["groups"]} == {
        "renewables": 2,
        "solar": 1,
        "untagged": 1,
    }
    assert bd["groups"][-1]["group"] == "untagged"


def test_holdout_split():
    events = [ev(k, d, {}, 0.0) for k, d in enumerate(
        ["2020-01-01", "2020-02-01", "2020-03-01", "2020-03-01", "2020-04-01", "2020-05-01"])]  # fmt: skip
    cutoff, early, late = bt.holdout_split(events, 0.6667)
    assert cutoff == "2020-04-01" and len(early) == 4 and len(late) == 2
    cutoff, early, late = bt.holdout_split(events, 0.5)
    assert cutoff == "2020-03-01" and len(early) == 2 and len(late) == 4  # same day stays together
    assert bt.holdout_split(events, 0.5, "2020-02-15")[0] == "2020-02-15"


def _parts(cfg, early_good, early_bad, late_good, late_bad, n_late=25):
    def part(date, good, bad, n):
        return ([ev(k, date, {"ceo_involved": "yes"}, x) for k, x in enumerate(spread(n, good))]
                + [ev(500 + k, date, {"ceo_involved": "no"}, x) for k, x in enumerate(spread(n, bad))]
                + [ev(900 + k, date, {}, 0.9) for k in range(n)])  # unknown: never a candidate  # fmt: skip

    order = ["yes", "no", "unknown"]
    e = bt.compute_breakdown(
        part("2019-01-01", early_good, early_bad, 25), "ceo_involved", cfg, H, {}, order, "e"
    )
    lt = bt.compute_breakdown(
        part("2023-01-01", late_good, late_bad, n_late), "ceo_involved", cfg, H, {}, order, "l"
    )
    return e, lt


@pytest.mark.parametrize(
    ("early", "late", "n_late", "status", "text"),
    [
        ((0.10, -0.10), (0.05, -0.02), 25, "confirmed", "CONFIRMED"),
        ((0.10, -0.10), (-0.05, 0.02), 25, "not confirmed", "order reversed"),
        ((0.10, -0.10), (-0.01, -0.05), 25, "not confirmed", "no longer beats SPY"),
        ((0.10, -0.10), (0.05, -0.02), 10, "not testable", "NOT TESTABLE"),
        ((0.10, 0.099), (0.05, -0.02), 25, "no pattern", "within noise"),
    ],
)
def test_holdout_verdicts(small_cfg, early, late, n_late, status, text):
    e, lt = _parts(small_cfg, *early, *late, n_late=n_late)
    v = bt.holdout_verdict("ceo_involved", e, lt, 60, 20)
    assert v["status"] == status and text in v["text"]
    if v["pattern"]:
        assert (v["pattern"]["best"], v["pattern"]["worst"]) == ("yes", "no")  # unknown skipped


def test_record_breakdowns_counts_distinct_categories(conn):
    assert bt.record_breakdowns(conn, "s1", ["sector"]) == ["sector"]
    assert bt.record_breakdowns(conn, "s1", ["sector", "market_cap"]) == ["market_cap", "sector"]
    assert bt.record_breakdowns(conn, "s2", ["theme"]) == ["theme"]
    runs = conn.execute(
        "SELECT runs FROM backtest_breakdowns WHERE sample_name='s1' AND category='sector'"
    )
    assert runs.fetchone()[0] == 2


def test_cli_breakdowns_on_small_sample(db, cfg, tmp_path, monkeypatch, capsys):  # noqa: F811
    ids, _ = priced_sample(db, cfg, n_extra=25)
    for eid, sector in [(ids["acme"], "Healthcare"), (ids["q4"], "Energy")]:
        db.execute("UPDATE buy_events SET categories = ? WHERE id = ?",
                   (json.dumps({"sector": sector, "market_cap": "micro"}), eid))  # fmt: skip
    for r in db.execute("SELECT id FROM buy_events WHERE issuer_cik >= 3000").fetchall():
        db.execute("UPDATE buy_events SET categories = ? WHERE id = ?",
                   (json.dumps({"sector": "Technology", "market_cap": "small"}), r[0]))  # fmt: skip
    db.commit()
    cfg["backtest"]["reports_dir"] = str(tmp_path / "reports")
    cfg["breakdowns"]["bootstrap_resamples"] = 300
    monkeypatch.setattr(cli, "_setup", lambda: (cfg, db))
    assert cli.main(["backtest", "--sample", "2024Q3_ins3", "--holdout"]) == 1
    assert "needs at least one --by" in capsys.readouterr().out
    args = ["backtest", "--sample", "2024Q3_ins3", "--by", "sector", "--by", "market_cap"]
    assert cli.main(args) == 0
    out = capsys.readouterr().out
    assert "## Breakdown by sector" in out and "## Breakdown by market_cap" in out
    assert "2 breakdown categories run on this sample so far (market_cap, sector)" in out
    assert "too few (under 20 priced)" in out
    assert "today's SEC company record" in out
    assert "| Technology | 25 | +5 | 25 |" in out
    assert "nothing to compare" in out
    html = (tmp_path / "reports" / "backtest_2024Q3_ins3.html").read_text()
    assert "Breakdown by sector" in html and "class=warn>too few" in html
    assert cli.main([*args, "--holdout-date", "2024-08-01"]) == 0
    out = capsys.readouterr().out
    assert "## Holdout test at +60" in out and "events before 2024-08-01" in out
    assert "2 breakdown categories" in out  # reruns don't add
    assert cli.main([*args, "--holdout-date", "Aug 1"]) == 1
    row = db.execute("SELECT summary FROM backtest_results ORDER BY id DESC LIMIT 1").fetchone()
    assert "breakdowns" in json.loads(row[0])
