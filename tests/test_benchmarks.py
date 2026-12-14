"""Comparison benchmarks (IWM) for backtests. Synthetic data, no network."""

import pytest

from radar import backtest as bt
from radar import cli
from radar.manual_prices import COMPARE_BENCHMARK, active_import, save_import

from .test_backtest import add_import, add_returns, db, priced_sample  # noqa: F401

# add_returns stores every horizon with entry 2024-07-02 and exit 2024-09-01, SPY +1%.


def add_iwm(conn, closes):
    save_import(conn, "IWM", None, "alpaca:IWM", "x", "alpaca", closes, {"jumps": []},
                kind=COMPARE_BENCHMARK)  # fmt: skip


def test_backtest_against_iwm(db, cfg):  # noqa: F811
    _, sample = priced_sample(db, cfg)
    with pytest.raises(bt.SampleError, match="no IWM closes"):
        bt.run_backtest(db, cfg, sample, "IWM")
    with pytest.raises(bt.SampleError, match="not in backtest.compare_benchmarks"):
        bt.run_backtest(db, cfg, sample, "QQQ")
    add_iwm(db, [("2024-07-02", 100.0), ("2024-09-01", 105.0)])
    assert active_import(db, None) is None  # IWM never becomes the SPY benchmark
    spy = bt.run_backtest(db, cfg, sample)
    iwm = bt.run_backtest(db, cfg, sample, "iwm")
    assert spy["horizons"][60]["vs_spy"]["mean"] == pytest.approx(0.04)  # (0.29 - 0.21) / 2
    assert iwm["horizons"][60]["vs_spy"]["mean"] == pytest.approx(0.0)  # (0.25 - 0.25) / 2
    assert iwm["horizons"][60]["raw"] == spy["horizons"][60]["raw"]
    assert iwm["best"][0]["return_vs_spy"] == pytest.approx(0.25)
    assert (spy["benchmark"], iwm["benchmark"], iwm["benchmark_missing"]) == ("SPY", "IWM", 0)
    assert bt.report_name(spy) == "backtest_2024Q3_ins3"
    assert bt.report_name(iwm) == "backtest_2024Q3_ins3_vsIWM"
    md = bt.render_md(iwm)
    assert "# Backtest: 2024Q3_ins3 (vs IWM)" in md and "Mean vs IWM" in md
    assert "Benchmark: IWM instead of SPY" in md and "Mean vs SPY" not in md
    assert bt.report_name(bt.run_backtest(db, cfg, sample, "SPY")) == "backtest_2024Q3_ins3"


def test_missing_iwm_dates_are_left_out(db, cfg):  # noqa: F811
    _, sample = priced_sample(db, cfg)
    add_iwm(db, [("2024-07-02", 100.0)])  # no exit close
    res = bt.run_backtest(db, cfg, sample, "IWM")
    assert res["horizons"][60]["vs_spy"]["n"] == 0 and res["horizons"][60]["raw"]["n"] == 2
    assert res["benchmark_missing"] == 7  # acme 4 + q4 3 priced horizons
    assert "have no IWM close" in bt.render_md(res)


def test_cli_breakdowns_vs_iwm(db, cfg, tmp_path, monkeypatch, capsys):  # noqa: F811
    priced_sample(db, cfg)
    add_iwm(db, [("2024-07-02", 100.0), ("2024-09-01", 105.0)])
    cfg["backtest"]["reports_dir"] = str(tmp_path)
    cfg["breakdowns"]["bootstrap_resamples"] = 200
    monkeypatch.setattr(cli, "_setup", lambda: (cfg, db))
    args = ["backtest", "--sample", "2024Q3_ins3", "--by", "cluster_size", "--holdout",
            "--benchmark", "iwm"]  # fmt: skip
    assert cli.main(args) == 0
    out = capsys.readouterr().out
    assert "Earlier mean vs IWM" in out and "Breakdowns: returns vs IWM" in out
    assert (tmp_path / "backtest_2024Q3_ins3_vsIWM.md").exists()
    assert not (tmp_path / "backtest_2024Q3_ins3.md").exists()
    assert cli.main([*args[:3], "--benchmark", "QQQ"]) == 1
