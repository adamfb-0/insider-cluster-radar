"""Forward tests: a rule frozen before any of its signals exist, then tested on new filings.

The backtest found the rule; a forward test checks it on data nobody has looked at yet. A test
stores its rule and start time once (`forward_tests`, never changed) and records every event that
meets the rule after that moment (`forward_signals`, append-only). A signal's time is when the
event's *public* total first reached the rule's minimum (the SEC acceptance times of its counted
buys), so later buys in the same event never move it earlier. Entry is the first close strictly
after that moment; returns are price-only and compared with SPY (and IWM when stored).

Nothing here downloads from the SEC: new filings come from `radar backfill` (which also runs
detection). `--fetch` gets the needed daily closes from Alpaca.
"""

import json
import statistics
from datetime import UTC, datetime
from pathlib import Path

from . import backtest as bt
from .manual_prices import (
    PRICE_NOTE,
    _prices,
    active_compare_import,
    active_import,
    compare_benchmarks,
    compute_event_returns,
)
from .store import now


class ForwardError(ValueError):
    pass


def _ts(s: str) -> datetime:
    return datetime.fromisoformat(s).astimezone(UTC)


def make_rule(cfg: dict, *, min_total_usd: float, min_insiders: int = 1, horizon: int = 5,
              min_signals: int = 50, min_mean: float = 0.005, include=(), exclude=(),
              note: str = "") -> dict:  # fmt: skip
    """The frozen rule. Exclusions default to the backtest's (config backtest.exclude)."""
    bc = cfg["backtest"]
    for x in (*include, *exclude):
        if x not in bt.EXCLUSIONS:
            raise ForwardError(f"unknown filter {x!r}; choices: {', '.join(bt.EXCLUSIONS)}")
    if horizon not in cfg["prices"]["horizons_days"]:
        raise ForwardError(f"--horizon {horizon}: choose one of {cfg['prices']['horizons_days']}")
    if min_total_usd <= 0 or min_insiders < 1:
        raise ForwardError("--min-total and --min-insiders must be positive")
    if min_signals < 20:
        raise ForwardError("--min-signals must be at least 20 (needed for an interval)")
    return {
        "min_total_usd": float(min_total_usd),
        "min_insiders": int(min_insiders),
        "exclude": sorted((set(bc["exclude"]) - set(include)) | set(exclude)),
        "sub_dollar_price": bc["sub_dollar_price"],
        "horizon": int(horizon),
        "pass": {
            "min_signals": int(min_signals),
            "min_mean_vs_spy": float(min_mean),
            "interval": 0.9,
        },
        "note": note,
    }


def describe(rule: dict) -> str:
    p = rule["pass"]
    return (f"buy events whose public total reaches ${rule['min_total_usd']:,.0f} with "
            f"{rule['min_insiders']}+ insider(s), excluding {', '.join(rule['exclude']) or 'nothing'}; "
            f"entry at the first close after that moment, exit {rule['horizon']} trading days "
            f"later. PASS when, after {p['min_signals']}+ priced signals, the mean return vs SPY "
            f"at +{rule['horizon']} is at least {p['min_mean_vs_spy']:+.1%} and its "
            f"{p['interval']:.0%} bootstrap interval stays above 0.")  # fmt: skip


def start_test(conn, cfg: dict, name: str, rule: dict, started_at: str | None = None) -> dict:
    """Freeze a rule. A name can be used once: a changed rule needs a new name."""
    if load_test(conn, name):
        raise ForwardError(f"forward test {name!r} already exists; its rule can't change "
                           "(start a new test with another name)")  # fmt: skip
    started_at = started_at or now()
    with conn:
        conn.execute(
            "INSERT INTO forward_tests(name, rule, started_at, config_hash) VALUES (?,?,?,?)",
            (name, json.dumps(rule, sort_keys=True), started_at, bt.config_hash(cfg)),
        )
    return load_test(conn, name)


def load_test(conn, name: str) -> dict | None:
    r = conn.execute("SELECT * FROM forward_tests WHERE name = ?", (name,)).fetchone()
    return None if r is None else {**dict(r), "rule": json.loads(r["rule"])}


def list_tests(conn) -> list[dict]:
    return [load_test(conn, r[0]) for r in
            conn.execute("SELECT name FROM forward_tests ORDER BY started_at")]  # fmt: skip


def signal_time(conn, event_id: int, min_total: float) -> tuple[str, float] | None:
    """(moment, public total then) when the event's counted buys, in order of SEC acceptance,
    first add up to min_total; None if they never do."""
    total = 0.0
    for r in conn.execute(
        """SELECT t.available_at, t.value_usd FROM buy_event_members m
           JOIN transactions t ON t.id = m.transaction_id
           WHERE m.event_id = ? AND m.counted = 1 AND t.available_at IS NOT NULL
           ORDER BY t.available_at""",
        (event_id,),
    ):
        total += r["value_usd"] or 0
        if total >= min_total:
            return r["available_at"], total
    return None


def record_signals(conn, test: dict) -> int:
    """Record events that meet the rule at or after the test's start. Returns how many are new.
    Recorded signals stay even if re-detection later changes or removes their event."""
    rule, start = test["rule"], _ts(test["started_at"])
    new = 0
    stamp = now()
    for ev in conn.execute(
        "SELECT * FROM buy_events WHERE total_value >= ? AND qualified_at IS NOT NULL",
        (rule["min_total_usd"],),
    ).fetchall():
        if bt.exclusion_reason(ev, rule):
            continue
        st = signal_time(conn, ev["id"], rule["min_total_usd"])
        if st is None or _ts(st[0]) < start:
            continue
        cur = conn.execute(
            """INSERT OR IGNORE INTO forward_signals(test_name, issuer_cik, window_start, event_id,
               signal_at, total_at_signal, insiders_when_recorded, recorded_at)
               VALUES (?,?,?,?,?,?,?,?)""",
            (test["name"], ev["issuer_cik"], ev["window_start"], ev["id"], st[0], st[1],
             ev["n_insiders"], stamp),
        )  # fmt: skip
        new += cur.rowcount
    conn.commit()
    return new


def signals(conn, name: str) -> list[dict]:
    return [dict(r) for r in conn.execute(
        """SELECT s.*, i.name, i.ticker, i.in_ticker_map FROM forward_signals s
           LEFT JOIN issuers i ON i.cik = s.issuer_cik
           WHERE s.test_name = ? ORDER BY s.signal_at""", (name,))]  # fmt: skip


def _ticker(conn, sig: dict) -> str:
    if sig.get("ticker") and sig.get("in_ticker_map"):
        return sig["ticker"]
    r = conn.execute(
        """SELECT ticker_at_filing FROM transactions WHERE issuer_cik = ?
           AND ticker_at_filing IS NOT NULL ORDER BY txn_date DESC LIMIT 1""",
        (sig["issuer_cik"],),
    ).fetchone()
    return r[0] if r else "?"


def signal_returns(conn, cfg: dict, sig: dict, spy: dict | None, other: dict[str, dict]) -> dict:
    """Per horizon, computed now from the stored closes (not event_returns, whose entry is the
    event's first qualifying moment). `other`: comparison benchmark closes by symbol."""
    imp = active_import(conn, sig["issuer_cik"])
    if not imp:
        return {h: {"status": "no_prices"} for h in cfg["prices"]["horizons_days"]}
    prices = _prices(conn, imp["id"])
    if not prices:
        return {h: {"status": "no_prices"} for h in cfg["prices"]["horizons_days"]}
    jumps = [tuple(j) for j in json.loads(imp["warnings"] or "{}").get("jumps", [])]
    out = {}
    for r in compute_event_returns(sig["signal_at"], prices, spy, cfg, jumps):
        if r["status"] == "ok":
            for sym, closes in other.items():
                e0, x0 = closes.get(r["entry_date"]), closes.get(r["exit_date"])
                r[f"vs_{sym}"] = (
                    None if e0 is None or x0 is None else r["return_raw"] - (x0 / e0 - 1)
                )
        out[r["horizon_days"]] = r
    return out


def benchmark_closes(conn, cfg: dict) -> tuple[dict | None, dict[str, dict]]:
    spy_imp = active_import(conn, None)
    spy = dict(_prices(conn, spy_imp["id"])) if spy_imp else None
    other = {}
    for sym in compare_benchmarks(cfg):
        imp = active_compare_import(conn, sym)
        if imp:
            other[sym] = dict(_prices(conn, imp["id"]))
    return spy, other


def needs_prices(rows: list[dict], h: int) -> set[int]:
    """Issuers of signals whose test horizon isn't priced yet."""
    return {r["sig"]["issuer_cik"] for r in rows if r["returns"][h]["status"] != "ok"}


def evaluate(conn, cfg: dict, test: dict) -> dict:
    rule = test["rule"]
    h = rule["horizon"]
    spy, other = benchmark_closes(conn, cfg)
    rows = [{"sig": s, "ticker": _ticker(conn, s), "returns": signal_returns(conn, cfg, s, spy, other)}
            for s in signals(conn, test["name"])]  # fmt: skip
    p = rule["pass"]

    def stats(key: str, hh: int, tag: str) -> dict:
        xs = [r["returns"][hh][key] for r in rows
              if r["returns"][hh]["status"] == "ok" and r["returns"][hh].get(key) is not None]  # fmt: skip
        s = {"n": len(xs)}
        if xs:
            s |= {"mean": statistics.fmean(xs), "median": statistics.median(xs),
                  "beat": sum(x > 0 for x in xs) / len(xs)}  # fmt: skip
        if len(xs) >= 20:
            s["lo"], s["hi"] = bt.bootstrap_interval(
                xs, cfg["breakdowns"]["bootstrap_resamples"],
                f"{cfg['breakdowns']['bootstrap_seed']}:forward:{test['name']}:{tag}:{hh}",
                p["interval"])  # fmt: skip
        return s

    horizons = cfg["prices"]["horizons_days"]
    vs_spy = {hh: stats("return_vs_spy", hh, "spy") for hh in horizons}
    vs_other = {sym: {hh: stats(f"vs_{sym}", hh, sym) for hh in horizons} for sym in other}
    main = vs_spy[h]
    if main["n"] < p["min_signals"]:
        verdict = f"WAITING: {main['n']} of {p['min_signals']} priced signals at +{h}."
    elif main["mean"] >= p["min_mean_vs_spy"] and main["lo"] > 0:
        verdict = (
            f"PASS: mean vs SPY at +{h} is {main['mean']:+.2%} (needs "
            f"{p['min_mean_vs_spy']:+.1%}), interval {main['lo']:+.2%} to {main['hi']:+.2%}."
        )
    else:
        verdict = (
            f"FAIL: mean vs SPY at +{h} is {main['mean']:+.2%} (needs "
            f"{p['min_mean_vs_spy']:+.1%}), interval {main['lo']:+.2%} to {main['hi']:+.2%}."
        )
    return {"test": test, "rows": rows, "vs_spy": vs_spy, "vs_other": vs_other,
            "verdict": verdict, "run_at": now()}  # fmt: skip


def _pct(x) -> str:
    return "–" if x is None else f"{x:+.2%}"


def report_sections(res: dict) -> list:
    test, rule = res["test"], res["test"]["rule"]
    h = rule["horizon"]
    rows = res["rows"]
    st = {s: sum(r["returns"][h]["status"] == s for r in rows)
          for s in ("ok", "pending", "not_covered", "no_prices")}  # fmt: skip
    head = [
        f"Verdict: {res['verdict']}",
        f"Rule (frozen {test['started_at']}): {describe(rule)}",
        (
            f"Signals recorded: {len(rows)}; priced at +{h}: {st['ok']}; pending {st['pending']}; "
            f"not covered by the price series {st['not_covered']}; no prices {st['no_prices']}."
        ),
        (
            "Signal time = the SEC acceptance time at which the event's counted buys first added up to "
            "the minimum; signals are recorded from that time, even when the filing was fetched "
            "later (as in the backtest; live alerts come with M3). Flags used for exclusions are "
            "those known when the signal was recorded."
        ),
        PRICE_NOTE + " " + bt.NOT_ADVICE,
    ]
    if rule.get("note"):
        head.insert(2, f"Note: {rule['note']}")
    out = [("Summary", head, [], [])]
    tab = [["Benchmark", "Horizon", "Priced", "Mean", "90% interval", "Median", "Beat"]]
    for sym, per_h in [("SPY", res["vs_spy"]), *res["vs_other"].items()]:
        for hh, s in per_h.items():
            tab.append([sym, f"+{hh}" + (" (test)" if hh == h else ""), str(s["n"]),
                        _pct(s.get("mean")),
                        f"{_pct(s['lo'])} to {_pct(s['hi'])}" if "lo" in s else "under 20",
                        _pct(s.get("median")),
                        "–" if "beat" not in s else f"{s['beat']:.0%}"])  # fmt: skip
    out.append(("Returns of the signals (vs benchmark)", [], tab, []))
    others = list(res["vs_other"])
    t = [["Ticker", "Company", "Signal (UTC)", "Total then", "Entry", f"Exit +{h}", "Raw",
          "vs SPY", *[f"vs {s}" for s in others], "Status"]]  # fmt: skip
    for r in rows:
        x, s = r["returns"][h], r["sig"]
        t.append([r["ticker"], (s.get("name") or str(s["issuer_cik"]))[:40], s["signal_at"][:16],
                  f"${s['total_at_signal'] / 1e6:,.1f}M", x.get("entry_date") or "–",
                  x.get("exit_date") or "–", _pct(x.get("return_raw")),
                  _pct(x.get("return_vs_spy")), *[_pct(x.get(f"vs_{o}")) for o in others],
                  x["status"]])  # fmt: skip
    out.append(("Signals", [] if rows else ["No signals yet."], t if rows else [], []))
    return out


def write_reports(res: dict, folder: Path) -> tuple[Path, Path, str]:
    folder.mkdir(parents=True, exist_ok=True)
    heading = f"Forward test: {res['test']['name']}"
    md = bt.sections_md(heading, report_sections(res))
    md_path = folder / f"forward_{res['test']['name']}.md"
    html_path = folder / f"forward_{res['test']['name']}.html"
    md_path.write_text(md)
    html_path.write_text(bt.sections_html(heading, report_sections(res)))
    return md_path, html_path, md
