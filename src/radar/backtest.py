"""Backtest tools (M2 Part C): samples, the download list, and backtest reports.

A sample is chosen and saved (`backtest_samples`) before any returns are shown, so rule
variants can later be compared on the same events. Returns come only from `event_returns`
(manual price CSVs or Alpaca closes) and are price-only.

Sell samples (M5) carry `"side": "sell"` in their rule and read sell_events and
sell_event_returns. For sells the signal works when returns vs SPY are negative; reports say so.
"""

import hashlib
import html
import json
import math
import random
import re
import statistics
from datetime import UTC, date, datetime
from pathlib import Path

from .config import ROOT
from .form4 import ET_ZONE
from .manual_prices import (
    OVERRIDES_HINT,
    PRICE_NOTE,
    TickerError,
    load_overrides,
    normalize_ticker,
    resolve_ticker,
    ticker_context,
)
from .sides import BUY, SELL, Side, side_of
from .store import now

EXCLUSIONS = (
    "possible_offering", "price_suspect", "sub_dollar", "late_report", "foreign_private_issuer",
)  # fmt: skip
SELL_EXCLUSIONS = (
    "price_suspect", "sub_dollar", "late_report", "foreign_private_issuer", "buy_overlap",
)  # fmt: skip
# Config sections that change which events exist or how returns are computed.
HASHED_SECTIONS = (
    "qualifying_buy", "insiders", "event", "data_checks", "market_cap", "offering", "score",
    "prices",
)  # fmt: skip
SELL_HASHED_SECTIONS = (
    "qualifying_buy", "qualifying_sale", "insiders", "sell_event", "data_checks", "market_cap",
    "sell_score", "prices",
)  # fmt: skip
SELL_NOTE = (
    "SELL EVENTS: the signal works when returns vs the benchmark are NEGATIVE (the stock lags "
    "after insiders sell). A 'Beat' share under 50% supports the signal; over 50% contradicts it."
)
TOO_SMALL = "too small to conclude anything"
TOO_FEW = "too few"
WITHIN_NOISE = "difference within noise"
NOT_ADVICE = "Not investment advice."


class SampleError(ValueError):
    pass


def bt_cfg(cfg: dict) -> dict:
    return cfg["backtest"]


def exclusions_for(side: Side) -> tuple[str, ...]:
    return SELL_EXCLUSIONS if side is SELL else EXCLUSIONS


def config_hash(cfg: dict, side: Side = BUY) -> str:
    sections = SELL_HASHED_SECTIONS if side is SELL else HASHED_SECTIONS
    blob = json.dumps({k: cfg.get(k) for k in sections}, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def et_date(ts: str) -> str:
    return datetime.fromisoformat(ts).astimezone(UTC).astimezone(ET_ZONE).date().isoformat()


# ---------------------------------------------------------------- sample rules


def make_rule(
    cfg: dict,
    *,
    period: str | None = None,
    random_n: int | None = None,
    seed: int | None = None,
    all_since: int | None = None,
    since: int | None = None,
    min_insiders: int | None = None,
    include: list[str] = (),
    exclude: list[str] = (),
    side: Side = BUY,
) -> dict:
    """The sample definition. Exactly one of period / random_n / all_since. `since` is the
    first year a random sample draws from (default: history.from_year). Sell samples get
    "side": "sell" (buy samples have no side key, as before M5)."""
    bc = bt_cfg(cfg)
    if sum(x is not None for x in (period, random_n, all_since)) != 1:
        raise SampleError("choose one of --period, --random or --all-since")
    choices = exclusions_for(side)
    for x in (*include, *exclude):
        if x not in choices:
            raise SampleError(f"unknown filter {x!r}; choices: {', '.join(choices)}")
    excl = ((set(bc["exclude"]) & set(choices)) - set(include)) | set(exclude)
    rule: dict = {"side": "sell"} if side is SELL else {}
    rule |= {
        "min_insiders": min_insiders if min_insiders is not None else bc["min_insiders"],
        "exclude": sorted(excl),
        "sub_dollar_price": bc["sub_dollar_price"],
    }
    if period is not None:
        m = re.fullmatch(r"(\d{4})[Qq]([1-4])", period.strip())
        if not m:
            raise SampleError(f"--period {period!r}: expected a quarter like 2024Q3")
        rule |= {"mode": "period", "period": f"{m[1]}Q{m[2]}"}
    elif random_n is not None:
        if random_n < 1:
            raise SampleError("--random needs a positive number")
        if seed is None:
            raise SampleError("--random needs --seed N (so the sample can be drawn again)")
        since = since or cfg["history"]["from_year"]
        rule |= {"mode": "random", "n": random_n, "seed": seed, "since": since}
    else:
        rule |= {"mode": "all_since", "since": all_since}
    return rule


def default_name(rule: dict, cfg: dict) -> str:
    base = {
        "period": lambda: rule["period"],
        "random": lambda: f"random{rule['n']}_seed{rule['seed']}",
        "all_since": lambda: f"since{rule['since']}",
    }[rule["mode"]]()
    side = side_of(rule.get("side"))
    name = ("sell_" if side is SELL else "") + f"{base}_ins{rule['min_insiders']}"
    default = sorted(set(bt_cfg(cfg)["exclude"]) & set(exclusions_for(side)))
    if rule["exclude"] != default:
        short = {"possible_offering": "off", "price_suspect": "ps", "sub_dollar": "sub1",
                 "late_report": "late", "foreign_private_issuer": "fpi",
                 "buy_overlap": "bo"}  # fmt: skip
        name += "_x" + "-".join(short[x] for x in rule["exclude"]) if rule["exclude"] else "_xnone"
    return name


def _quarter_bounds(period: str) -> tuple[str, str]:
    y, q = int(period[:4]), int(period[5])
    start = date(y, 3 * q - 2, 1)
    end = date(y + (q == 4), 1 if q == 4 else 3 * q + 1, 1)
    return start.isoformat(), end.isoformat()  # [start, end)


def exclusion_reason(ev, rule: dict) -> str | None:
    """First exclusion that applies to an event row (with parsed `flags`), or None."""
    if (ev["n_insiders"] or 0) < rule["min_insiders"]:
        return "min_insiders"
    flags = json.loads(ev["flags"] or "{}")
    tests = {
        "possible_offering": bool(flags.get("possible_offering")),
        "price_suspect": bool(flags.get("price_suspect")),
        "sub_dollar": ev["vwap_price"] is not None and ev["vwap_price"] < rule["sub_dollar_price"],
        "late_report": bool(flags.get("late_report_days")),
        "foreign_private_issuer": bool(flags.get("foreign_private_issuer")),
        "buy_overlap": bool(flags.get("buy_overlap")),
    }
    return next((x for x in rule["exclude"] if tests[x]), None)


def select_events(conn, rule: dict, today: date | None = None) -> tuple[list[dict], dict]:
    """(events in the sample, counts of excluded events by reason). Events are dicts with
    issuer_cik, window_start, event_id, date (ET date of qualified_at)."""
    today_s = (today or date.today()).isoformat()
    E = side_of(rule.get("side")).events
    rows = conn.execute(
        f"""SELECT id, issuer_cik, window_start, n_insiders, vwap_price, flags, qualified_at
           FROM {E} WHERE qualified_at IS NOT NULL ORDER BY issuer_cik, window_start"""
    ).fetchall()
    if rule["mode"] == "period":
        lo, hi = _quarter_bounds(rule["period"])
    else:
        lo, hi = f"{rule['since']}-01-01", "9999-12-31"
    pool, excluded = [], {}
    for r in rows:
        d = et_date(r["qualified_at"])
        if not (lo <= d < hi) or d > today_s:
            continue
        why = exclusion_reason(r, rule)
        if why:
            excluded[why] = excluded.get(why, 0) + 1
            continue
        pool.append({"issuer_cik": r["issuer_cik"], "window_start": r["window_start"],
                     "event_id": r["id"], "date": d})  # fmt: skip
    if rule["mode"] == "random":
        k = min(rule["n"], len(pool))
        pool = sorted(random.Random(rule["seed"]).sample(pool, k), key=lambda e: e["date"])
    else:
        pool.sort(key=lambda e: (e["date"], e["issuer_cik"]))
    return pool, excluded


# ---------------------------------------------------------------- saved samples


def load_sample(conn, name: str) -> dict | None:
    r = conn.execute("SELECT * FROM backtest_samples WHERE name = ?", (name,)).fetchone()
    if not r:
        return None
    return {**dict(r), "rule": json.loads(r["rule"]), "events": json.loads(r["events"]),
            "excluded": json.loads(r["excluded"] or "{}")}  # fmt: skip


def list_samples(conn) -> list:
    return conn.execute(
        "SELECT name, n_events, created_at, config_hash FROM backtest_samples ORDER BY created_at"
    ).fetchall()


def get_or_create_sample(conn, cfg: dict, rule: dict, name: str | None = None) -> tuple[dict, bool]:
    """(sample, created). An existing sample with the same name and rule is reused unchanged
    (its saved event list, even if events were detected since); a different rule is an error."""
    name = name or default_name(rule, cfg)
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
        raise SampleError(f"sample name {name!r}: use letters, digits, '_', '-' or '.'")
    old = load_sample(conn, name)
    if old:
        if old["rule"] != rule:
            raise SampleError(
                f"sample {name!r} already exists with another definition "
                f"({json.dumps(old['rule'])}); choose another --name"
            )
        return old, False
    events, excluded = select_events(conn, rule)
    with conn:
        conn.execute(
            """INSERT INTO backtest_samples(name, rule, events, n_events, excluded, config_hash,
               created_at) VALUES (?,?,?,?,?,?,?)""",
            (name, json.dumps(rule), json.dumps(events), len(events), json.dumps(excluded),
             config_hash(cfg, side_of(rule.get("side"))), now()),
        )  # fmt: skip
    return load_sample(conn, name), True


def describe_rule(rule: dict) -> str:
    what = {
        "period": lambda: f"all events qualifying in {rule['period']}",
        "random": lambda: f"{rule['n']} random events since {rule['since']} (seed {rule['seed']})",
        "all_since": lambda: f"all events since {rule['since']}",
    }[rule["mode"]]()
    excl = ", ".join(rule["exclude"]) or "none"
    if rule.get("side") == "sell":
        what = what.replace("events", "sell events", 1)
    return f"{what}; {rule['min_insiders']}+ insiders; excluded: {excl}"


# ---------------------------------------------------------------- download list


def suggest_ticker(cik: int, ctx, current_days: int = 30) -> tuple[str | None, str, str | None]:
    """(ticker to download, how it was found, problem). The reverse of resolve_ticker: today's
    ticker, else the newest ticker from the issuer's filings (delisted issuers). A problem is
    set when importing <ticker>.csv would not map back to this issuer without an override."""
    for t, c in ctx.overrides.items():
        if c == cik:
            return t, f"mapped by {OVERRIDES_HINT}", None
    iss = ctx.issuers.get(cik, {})
    if iss.get("in_ticker_map") and iss.get("ticker"):
        t, how, stale = normalize_ticker(iss["ticker"]), "today's ticker", None
    else:
        used = [(by[cik][1], t) for t, by in ctx.past.items() if cik in by]
        if not used:
            return None, "no ticker known", (
                f"find the company's ticker and add '<TICKER>: {cik}' to {OVERRIDES_HINT}"
            )
        last, t = max(used)
        how, stale = f"not listed today; ticker from its filings until {last}", "1900-01-01"
    try:
        got, _ = resolve_ticker(t, ctx, stale, current_days)
    except TickerError:
        got = None
    if got != cik:
        return t, how, f"needs an override: add '{t}: {cik}' to {OVERRIDES_HINT}"
    return t, how, None


def prices_needed(conn, cfg: dict, sample: dict, overrides_path=None) -> dict:
    """Per issuer in the sample: ticker to download, event dates, and file coverage. No returns."""
    ov = Path(overrides_path or ROOT / cfg["prices"]["overrides"])
    ctx = ticker_context(conn, load_overrides(ov))
    imports = {r["issuer_cik"]: dict(r) for r in conn.execute(
        "SELECT * FROM price_imports WHERE replaced_by IS NULL AND is_benchmark = 0")}  # fmt: skip
    spy = conn.execute(
        "SELECT * FROM price_imports WHERE replaced_by IS NULL AND is_benchmark = 1"
    ).fetchone()
    by_cik: dict[int, list[str]] = {}
    for e in sample["events"]:
        by_cik.setdefault(e["issuer_cik"], []).append(e["date"])
    rows = []
    for cik, dates in by_cik.items():
        t, how, problem = suggest_ticker(cik, ctx, cfg["prices"]["current_file_days"])
        imp = imports.get(cik)
        covered = sum(imp["first_date"] <= d <= imp["last_date"] for d in dates) if imp else 0
        rows.append({
            "cik": cik, "ticker": t, "how": how, "problem": problem,
            "name": ctx.issuers.get(cik, {}).get("name"), "dates": sorted(dates),
            "file": imp and imp["file_name"], "first_date": imp and imp["first_date"],
            "last_date": imp and imp["last_date"], "covered": covered,
        })  # fmt: skip
    rows.sort(key=lambda r: (r["ticker"] is None, r["ticker"] or "", r["cik"]))
    return {"rows": rows, "spy": dict(spy) if spy else None}


# ---------------------------------------------------------------- backtest


def _stats(xs: list[float]) -> dict:
    if not xs:
        return {"n": 0, "mean": None, "median": None, "hit": None}
    return {"n": len(xs), "mean": statistics.fmean(xs), "median": statistics.median(xs),
            "hit": sum(x > 0 for x in xs) / len(xs)}  # fmt: skip


def benchmark_closes(conn, cfg: dict, symbol: str | None) -> tuple[str, dict[str, float] | None]:
    """(benchmark label, closes by date). None = the stored returns' own benchmark (SPY), used
    as stored. Another symbol must be one of backtest.compare_benchmarks with closes stored."""
    from .manual_prices import active_compare_import, compare_benchmarks

    primary = normalize_ticker(cfg["prices"]["benchmark"])
    sym = normalize_ticker(symbol) if symbol else primary
    if sym == primary:
        return primary, None
    if sym not in compare_benchmarks(cfg):
        raise SampleError(f"--benchmark {sym}: not in backtest.compare_benchmarks "
                          f"({', '.join(compare_benchmarks(cfg)) or 'none'}) in config/radar.yaml")  # fmt: skip
    imp = active_compare_import(conn, sym)
    if not imp:
        raise SampleError(f"no {sym} closes stored yet; `radar prices fetch --sample <name>` "
                          "fetches them with the sample")  # fmt: skip
    rows = conn.execute("SELECT date, close FROM manual_prices WHERE import_id = ?", (imp["id"],))
    return sym, {r["date"]: r["close"] for r in rows}


def rebase_returns(rets: dict[int, dict], closes: dict[str, float]) -> int:
    """Replace the stored vs-SPY figures of priced horizons with ones vs another benchmark over
    the same entry and exit dates (in place). Returns how many lack a benchmark close."""
    missing = 0
    for r in rets.values():
        if r["status"] != "ok":
            continue
        e0, x0 = closes.get(r["entry_date"]), closes.get(r["exit_date"])
        if e0 is None or x0 is None:
            r["spy_return"] = r["return_vs_spy"] = None
            missing += 1
        else:
            r["spy_return"] = x0 / e0 - 1
            r["return_vs_spy"] = r["return_raw"] - r["spy_return"]
    return missing


def run_backtest(conn, cfg: dict, sample: dict, benchmark: str | None = None) -> dict:
    """Summary of a saved sample's returns, read from event_returns. Returns are compared with
    SPY as stored, or with another benchmark (`benchmark`, e.g. IWM) over the same dates. The
    `return_vs_spy` keys then hold the figures vs that benchmark."""
    bc = bt_cfg(cfg)
    side = side_of(sample["rule"].get("side"))
    bench, bench_closes = benchmark_closes(conn, cfg, benchmark)
    bench_missing = 0
    horizons = cfg["prices"]["horizons_days"]
    rank_h = bc["rank_horizon"] if bc["rank_horizon"] in horizons else horizons[-1]
    imports = {r["issuer_cik"]: r["file_format"] for r in conn.execute(
        "SELECT issuer_cik, file_format FROM price_imports WHERE replaced_by IS NULL "
        "AND is_benchmark = 0")}  # fmt: skip
    has_import = set(imports)
    sample_ciks = {k["issuer_cik"] for k in sample["events"]}
    fetches = {r["issuer_cik"]: {**dict(r), "source": imports.get(r["issuer_cik"])}
               for r in conn.execute("SELECT * FROM alpaca_fetches")
               if r["issuer_cik"] in sample_ciks}  # fmt: skip
    events, missing = [], []
    for key in sample["events"]:
        ev = conn.execute(
            f"""SELECT e.*, i.ticker, i.name, i.in_ticker_map FROM {side.events} e
               LEFT JOIN issuers i ON i.cik = e.issuer_cik
               WHERE e.issuer_cik = ? AND e.window_start = ?""",
            (key["issuer_cik"], key["window_start"]),
        ).fetchone()
        if ev is None:
            missing.append(key)
            continue
        rets = {r["horizon_days"]: dict(r) for r in conn.execute(
            f"SELECT * FROM {side.returns} WHERE event_id = ?", (ev["id"],))}  # fmt: skip
        if bench_closes is not None:
            bench_missing += rebase_returns(rets, bench_closes)
        status = {}
        for h in horizons:
            r = rets.get(h)
            status[h] = r["status"] if r else "no_file"
        if any(s == "ok" for s in status.values()):
            overall = "priced"
        elif any(s == "pending" for s in status.values()):
            overall = "pending"
        elif any(s == "not_covered" for s in status.values()):
            overall = "not_covered"
        else:
            overall = "no_file"
        ticker = ev["ticker"] if ev["in_ticker_map"] else None
        if not ticker:
            t = conn.execute(  # delisted: the newest ticker from its filings
                """SELECT ticker_at_filing FROM transactions
                   WHERE issuer_cik = ? AND ticker_at_filing IS NOT NULL
                   ORDER BY txn_date DESC LIMIT 1""",
                (ev["issuer_cik"],),
            ).fetchone()
            ticker = t[0] if t else None
        events.append({
            "event_id": ev["id"], "issuer_cik": ev["issuer_cik"], "ticker": ticker or "?",
            "name": ev["name"] or str(ev["issuer_cik"]), "date": key["date"],
            "n_insiders": ev["n_insiders"], "total_value": ev["total_value"],
            "has_file": ev["issuer_cik"] in has_import, "overall": overall, "status": status,
            "returns": {h: rets[h] for h in horizons if status[h] == "ok"},
            "categories": json.loads(ev["categories"]) if ev["categories"] else None,
        })  # fmt: skip

    per_h = {}
    for h in horizons:
        counts = {s: sum(e["status"][h] == s for e in events)
                  for s in ("ok", "pending", "not_covered", "no_file")}  # fmt: skip
        raw = [e["returns"][h]["return_raw"] for e in events if h in e["returns"]]
        vs = [e["returns"][h]["return_vs_spy"] for e in events
              if h in e["returns"] and e["returns"][h]["return_vs_spy"] is not None]  # fmt: skip
        per_h[h] = {**counts, "raw": _stats(raw), "vs_spy": _stats(vs),
                    "too_small": len(raw) < bc["min_priced"]}  # fmt: skip

    def row(e):
        r = e["returns"][rank_h]
        return {"ticker": e["ticker"], "name": e["name"], "date": e["date"],
                "n_insiders": e["n_insiders"], "total_value": e["total_value"],
                "entry_date": r["entry_date"], "exit_date": r["exit_date"],
                "return_raw": r["return_raw"], "return_vs_spy": r["return_vs_spy"],
                "warnings": json.loads(r["warnings"] or "[]")}  # fmt: skip

    ranked = sorted((e for e in events if rank_h in e["returns"]),
                    key=lambda e: e["returns"][rank_h]["return_raw"])  # fmt: skip
    warnings = []
    for e in events:
        for h, r in e["returns"].items():
            for w in json.loads(r["warnings"] or "[]"):
                warnings.append(f"{e['ticker']} {e['date']} +{h}: {w}")

    stocks: dict[int, dict] = {}
    for e in events:
        s = stocks.setdefault(e["issuer_cik"], {
            "cik": e["issuer_cik"], "ticker": e["ticker"], "name": e["name"], "events": 0, "priced": 0, "pending": 0,
            "not_covered": 0, "no_file": 0, "first": e["date"], "rank_raw": []})  # fmt: skip
        s["events"] += 1
        s[e["overall"]] += 1
        s["first"] = min(s["first"], e["date"])
        if rank_h in e["returns"]:
            s["rank_raw"].append(e["returns"][rank_h]["return_raw"])
    stock_rows = []
    for s in sorted(stocks.values(), key=lambda s: (s["ticker"], s["name"])):
        xs = s.pop("rank_raw")
        stock_rows.append({**s, "rank_mean_raw": statistics.fmean(xs) if xs else None})

    overall = {k: sum(e["overall"] == k for e in events)
               for k in ("priced", "pending", "not_covered", "no_file")}  # fmt: skip
    return {
        "sample": sample["name"], "rule": sample["rule"], "sample_created_at": sample["created_at"],
        "sample_config_hash": sample["config_hash"], "config_hash": config_hash(cfg, side),
        "side": side.name,
        "excluded": sample["excluded"], "n_events": len(sample["events"]),
        "missing": missing, "overall": overall, "horizons": per_h, "rank_horizon": rank_h,
        "min_priced": bc["min_priced"],
        "best": [row(e) for e in reversed(ranked[-5:])], "worst": [row(e) for e in ranked[:5]],
        "unpriced": [e for e in events if e["overall"] in ("no_file", "not_covered")],
        "pending": [e for e in events if e["overall"] == "pending"],
        "warnings": warnings, "stocks": stock_rows, "run_at": now(),
        "sources": {"alpaca": sum(imports.get(c) == "alpaca" for c in sample_ciks),
                    "csv": sum(c in imports and imports[c] != "alpaca" for c in sample_ciks),
                    "none": sum(c not in imports for c in sample_ciks)},
        "fetches": fetches,
        "events": events,
        "benchmark": bench, "primary_benchmark": normalize_ticker(cfg["prices"]["benchmark"]),
        "benchmark_missing": bench_missing,
    }


def save_result(conn, res: dict, md_path: Path, html_path: Path) -> int:
    summary = {k: res[k] for k in ("n_events", "overall", "horizons", "rank_horizon", "excluded")}
    summary["missing"] = len(res["missing"])
    summary["best"] = res["best"]
    summary["worst"] = res["worst"]
    summary["benchmark"] = _bench(res)
    if res.get("breakdowns"):
        summary["breakdowns"] = res["breakdowns"]
        summary["holdout"] = res.get("holdout")
    with conn:
        cur = conn.execute(
            """INSERT INTO backtest_results(sample_name, run_at, config_hash, summary,
               report_md, report_html) VALUES (?,?,?,?,?,?)""",
            (res["sample"], res["run_at"], res["config_hash"], json.dumps(summary),
             str(md_path), str(html_path)),
        )  # fmt: skip
    return cur.lastrowid


# ---------------------------------------------------------------- reports


def _pct(x) -> str:
    return "–" if x is None else f"{x:+.1%}"


def _hit(x) -> str:
    return "–" if x is None else f"{x:.0%}"


def _money(x) -> str:
    if x is None:
        return "?"
    for div, unit in ((1e9, "B"), (1e6, "M"), (1e3, "k")):
        if abs(x) >= div:
            return f"${x / div:.1f}{unit}" if unit != "k" else f"${x / div:.0f}k"
    return f"${x:.0f}"


def report_sections(res: dict) -> list[tuple[str, list[str], list[list[str]], list[str]]]:
    """Report as (heading, notes before, table rows with header first, notes after) sections,
    rendered to Markdown and HTML from the same content."""
    H = res["horizons"]
    rank_h = res["rank_horizon"]
    out = []
    sell = res.get("side") == "sell"
    head = [SELL_NOTE] if sell else []
    head += [
        f"Sample definition: {describe_rule(res['rule'])}.",
        f"Saved {res['sample_created_at']}; this run {res['run_at']}.",
        f"Events in sample: {res['n_events']}. Excluded when the sample was drawn (first matching filter): "
        + (", ".join(f"{k} {v}" for k, v in sorted(res["excluded"].items())) or "none") + ".",
        PRICE_NOTE + " " + NOT_ADVICE,
    ]
    if res["config_hash"] != res["sample_config_hash"]:
        head.append("WARNING: the event/price settings changed since this sample was saved "
                    f"(config {res['sample_config_hash']} → {res['config_hash']}). The event list "
                    "is the saved one; event details and returns use today's data.")  # fmt: skip
    if res["missing"]:
        head.append(f"WARNING: {len(res['missing'])} saved event(s) no longer exist after "
                    "re-detection; they are listed under 'Unpriced events'.")  # fmt: skip
    B = _bench(res)
    if B != res.get("primary_benchmark", B):
        head.append(f"Benchmark: {B} instead of {res['primary_benchmark']}. 'vs {B}' = raw return "
                    f"minus {B}'s over the same entry and exit dates (price-only). Market mood "
                    f"still uses {res['primary_benchmark']}.")  # fmt: skip
    if res.get("benchmark_missing"):
        head.append(f"WARNING: {res['benchmark_missing']} priced horizon(s) have no {B} close on "
                    f"their entry or exit date; they are left out of the 'vs {B}' figures.")  # fmt: skip
    head += slicing_notes(res)
    rank_n =H[rank_h]["raw"]["n"]
    if rank_n < res["min_priced"]:
        head.append(f"WARNING: {rank_n} priced events at +{rank_h} trading days: {TOO_SMALL}.")
    o = res["overall"]
    head.append(f"Events with at least one priced horizon: {o['priced']}; pending only "
                f"{o['pending']}; not covered by their price file {o['not_covered']}; no price "
                f"file {o['no_file']}.")  # fmt: skip
    out.append(("Summary", head, [], []))

    counts = [["Horizon", "Priced", "Pending", "Not covered", "No price file"]]
    for h, s in H.items():
        counts.append([f"+{h}", str(s["ok"]), str(s["pending"]), str(s["not_covered"]),
                       str(s["no_file"] + len(res["missing"]))])  # fmt: skip
    out.append(("Counts per horizon (trading days after entry)", [], counts, []))

    tab = [["Horizon", "n", "Mean raw", "Median raw", "Hit raw", f"n vs {B}", f"Mean vs {B}",
            f"Median vs {B}", f"Beat {B}", "Note"]]  # fmt: skip
    for h, s in H.items():
        r, v = s["raw"], s["vs_spy"]
        tab.append([f"+{h}", str(r["n"]), _pct(r["mean"]), _pct(r["median"]), _hit(r["hit"]),
                    str(v["n"]), _pct(v["mean"]), _pct(v["median"]), _hit(v["hit"]),
                    TOO_SMALL if s["too_small"] else ""])  # fmt: skip
    unpriced_n = len(res["unpriced"]) + len(res["missing"])
    after = [
        (f"Hit raw = share of priced events with a positive return; Beat {B} = share with a "
        f"positive return vs {B} (raw minus {B} over the same dates)."),
    ]
    if unpriced_n:
        after.insert(0, f"WARNING: averages exclude {unpriced_n} unpriced event(s) (listed below). "
                     "Unpriced events are often delisted companies, which tend to be the worst "
                     "outcomes, so these averages are likely too high"
                     + (" (for sells: the signal likely looks weaker than it is)." if sell
                        else "."))  # fmt: skip
    out.append(("Returns", [], tab, after))
    out += breakdown_sections(res)

    for title, rows in ((f"Best 5 at +{rank_h}", res["best"]),
                        (f"Worst 5 at +{rank_h}", res["worst"])):  # fmt: skip
        t = [["Ticker", "Company", "Qualified", "Insiders", "Total", "Entry", "Exit", "Raw",
              f"vs {B}", "Warnings"]]  # fmt: skip
        for r in rows:
            t.append([r["ticker"], r["name"][:40], r["date"], str(r["n_insiders"]),
                      _money(r["total_value"]), r["entry_date"], r["exit_date"],
                      _pct(r["return_raw"]), _pct(r["return_vs_spy"]),
                      "; ".join(r["warnings"])])  # fmt: skip
        out.append((title, [] if rows else ["No priced events at this horizon."],
                    t if rows else [], []))  # fmt: skip

    up = [["Ticker", "Company", "CIK", "Qualified", "Insiders", "Total", "Why"]]
    fetches = res.get("fetches", {})
    for e in res["unpriced"]:
        f = fetches.get(e["issuer_cik"])
        if e["overall"] == "not_covered":
            why = "not covered: event before the price series' first date"
            if f and f["status"] == "trimmed":
                why += f" (series cut at a reused ticker: {f['detail']})"
        elif f and f["status"] in ("no_data", "skipped", "error"):
            why = f"Alpaca {f['status'].replace('_', ' ')}: {f['detail']}"
        else:
            why = "no prices imported or fetched"
        up.append([e["ticker"], e["name"][:40], str(e["issuer_cik"]), e["date"],
                   str(e["n_insiders"]), _money(e["total_value"]), why])  # fmt: skip
    for k in res["missing"]:
        up.append(["?", "", str(k["issuer_cik"]), k["date"], "", "",
                   "event no longer detected"])  # fmt: skip
    note = [f"WARNING: these {unpriced_n} event(s) are not in any average."] if unpriced_n \
        else ["None: every event has a price file that covers it."]
    out.append(("Unpriced events", note, up if unpriced_n else [], []))

    src = res.get("sources")
    if src:
        lines = [(f"Issuers priced by Alpaca: {src['alpaca']}, by manual CSV: {src['csv']}, "
                 f"without prices: {src['none']}.")]  # fmt: skip
        adj = [["Alpaca", "CIK", "Company", "Symbol", "Priced by", "Detail"]]
        names = {e["issuer_cik"]: e["name"] for e in res["unpriced"] + res["pending"]}
        names.update({s.get("cik"): s["name"] for s in res["stocks"] if s.get("cik")})
        for cik, f in sorted(fetches.items()):
            if f["status"] in ("trimmed", "skipped", "no_data", "error", "kept_csv"):
                by = {"alpaca": "Alpaca", None: "nothing (left out)"}.get(f["source"], "manual CSV")
                adj.append([f["status"], str(cik), (names.get(cik) or "")[:40],
                            f["symbol"] or "", by, f["detail"] or ""])  # fmt: skip
        if len(adj) > 1:
            lines.append("Trimmed = an Alpaca series cut where a reused ticker changed company (at the "
                         "price jump, or with no jump at the issuer's own first or last filing "
                         "with the ticker). "
                         "kept_csv = Alpaca's series is shorter than the manual CSV (often OTC "
                         "years, which Alpaca lacks). skipped / no data = Alpaca not used: the "
                         "manual CSV prices the issuer if there is one, else it is left out of "
                         "every average.")  # fmt: skip
        out.append(("Price sources", lines, adj if len(adj) > 1 else [], []))

    if res["pending"]:
        pt = [["Ticker", "Company", "Qualified", "Insiders", "Total"]]
        for e in res["pending"]:
            pt.append([e["ticker"], e["name"][:40], e["date"], str(e["n_insiders"]),
                       _money(e["total_value"])])  # fmt: skip
        out.append(("Pending events (no horizon reached in the price file yet)",
                    ["Too recent, or the file ends before the first exit (e.g. delisted)."],
                    pt, []))  # fmt: skip

    st = [["Ticker", "Company", "Events", "Priced", "Pending", "Not covered", "No file",
           f"Mean raw +{rank_h}"]]  # fmt: skip
    lines = []
    for s in res["stocks"]:
        st.append([s["ticker"], s["name"][:40], str(s["events"]), str(s["priced"]),
                   str(s["pending"]), str(s["not_covered"]), str(s["no_file"]),
                   _pct(s["rank_mean_raw"])])  # fmt: skip
        parts = [f"{s['priced']} priced"] + [
            f"{s[k]} {label}" for k, label in
            (("pending", "pending"), ("not_covered", "not covered"), ("no_file", "no price file"))
            if s[k]
        ]  # fmt: skip
        n = s["events"]
        lines.append(f"{s['ticker']}: {n} event{'s' * (n != 1)} since {s['first']}, "
                     + ", ".join(parts))  # fmt: skip
    out.append(("Per-stock overview", [], st, lines))

    if res["warnings"]:
        out.append(("Return warnings", [("Check these on a chart (possible unadjusted splits, "
                    "late entries, missing SPY dates).")], [], res["warnings"]))  # fmt: skip
    return out


def _bench(res: dict) -> str:
    return res.get("benchmark") or "SPY"


def report_name(res: dict) -> str:
    """Report file stem: backtest_<sample>, plus _vs<B> when not the stored returns' benchmark."""
    b = _bench(res)
    return f"backtest_{res['sample']}" + ("" if b == res.get("primary_benchmark", b) else f"_vs{b}")


def _title(res: dict) -> str:
    b = _bench(res)
    return res["sample"] + ("" if b == res.get("primary_benchmark", b) else f" (vs {b})")


def _md_cell(s: str) -> str:
    return s.replace("|", "\\|")


def _heading(res: dict) -> str:
    return ("Sell backtest: " if res.get("side") == "sell" else "Backtest: ") + _title(res)


def render_md(res: dict) -> str:
    return sections_md(_heading(res), report_sections(res))


def sections_md(heading: str, sections) -> str:
    """(heading, notes before, table with header first, notes after) sections as Markdown."""
    lines = [f"# {heading}", ""]
    for title, before, table, after in sections:
        lines += [f"## {title}", ""]
        lines += [f"- {x}" for x in before]
        if before:
            lines.append("")
        if table:
            lines.append("| " + " | ".join(table[0]) + " |")
            lines.append("|" + "---|" * len(table[0]))
            lines += ["| " + " | ".join(_md_cell(c) for c in r) + " |" for r in table[1:]]
            lines.append("")
        lines += [f"- {x}" for x in after]
        if after:
            lines.append("")
    return "\n".join(lines)


_CSS = """
:root { color-scheme: light dark; --bg:#fff; --fg:#1d1d1f; --muted:#666; --line:#ddd;
  --warn:#9a3412; --head:#f4f4f5; }
@media (prefers-color-scheme: dark) { :root { --bg:#151517; --fg:#e8e8ea; --muted:#9a9aa0;
  --line:#333; --warn:#fdba74; --head:#222226; } }
body { background:var(--bg); color:var(--fg); font:14px/1.45 -apple-system, system-ui,
  sans-serif; margin:0 auto; padding:16px; max-width:1100px; }
h1 { font-size:22px; } h2 { font-size:17px; margin-top:28px; }
table { border-collapse:collapse; width:100%; font-variant-numeric:tabular-nums; }
th, td { border-bottom:1px solid var(--line); padding:4px 8px; text-align:left;
  vertical-align:top; } th { background:var(--head); }
.wrap { overflow-x:auto; } .warn { color:var(--warn); font-weight:600; }
ul { padding-left:20px; } li { margin:2px 0; }
"""


def _warn_cell(c: str) -> bool:
    return c == TOO_SMALL or c.startswith((TOO_FEW, "CONFIRMED", "NOT confirmed"))


def render_html(res: dict) -> str:
    return sections_html(_heading(res), report_sections(res))


def sections_html(heading: str, sections) -> str:
    """The same sections as a self-contained HTML page."""
    e = html.escape
    parts = [
        "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width, initial-scale=1'>",
        f"<title>{e(heading)}</title><style>{_CSS}</style></head><body>",
        f"<h1>{e(heading)}</h1>",
    ]

    def li(x):
        cls = " class='warn'" if x.startswith("WARNING") else ""
        return f"<li{cls}>{e(x)}</li>"

    for title, before, table, after in sections:
        parts.append(f"<h2>{e(title)}</h2>")
        if before:
            parts.append("<ul>" + "".join(li(x) for x in before) + "</ul>")
        if table:
            parts.append("<div class='wrap'><table><thead><tr>"
                         + "".join(f"<th>{e(c)}</th>" for c in table[0]) + "</tr></thead><tbody>")
            for r in table[1:]:
                parts.append("<tr>" + "".join(
                    f"<td{' class=warn' if _warn_cell(c) else ''}>{e(c)}</td>" for c in r
                ) + "</tr>")  # fmt: skip
            parts.append("</tbody></table></div>")
        if after:
            parts.append("<ul>" + "".join(li(x) for x in after) + "</ul>")
    parts.append("</body></html>")
    return "\n".join(parts)


def reports_dir(cfg: dict) -> Path:
    p = Path(bt_cfg(cfg)["reports_dir"])
    return p if p.is_absolute() else ROOT / p


def write_reports(res: dict, folder: Path) -> tuple[Path, Path, str]:
    folder.mkdir(parents=True, exist_ok=True)
    md = render_md(res)
    md_path = folder / f"{report_name(res)}.md"
    html_path = folder / f"{report_name(res)}.html"
    md_path.write_text(md)
    html_path.write_text(render_html(res))
    return md_path, html_path, md


# ---------------------------------------------------------------- breakdowns (M2 Part D)


def bd_cfg(cfg: dict) -> dict:
    return cfg["breakdowns"]


def bootstrap_interval(xs: list[float], resamples: int, seed: str, level: float) -> tuple[float, float]:
    """Percentile bootstrap interval of the mean. A fixed string seed per group and horizon
    gives the same interval on every run, whatever else the run computes."""
    rng = random.Random(seed)
    n = len(xs)
    means = sorted(math.fsum(rng.choices(xs, k=n)) / n for _ in range(resamples))
    tail = (1 - level) / 2
    lo = means[int(tail * (resamples - 1))]
    hi = means[round((1 - tail) * (resamples - 1))]
    return lo, hi


def group_stats(xs: list[float], cfg: dict, seed: str) -> dict:
    """Stats of one group's returns vs SPY. Under min_group_priced: count only ("too few")."""
    b = bd_cfg(cfg)
    if len(xs) < b["min_group_priced"]:
        return {"n": len(xs), "too_few": True}
    lo, hi = bootstrap_interval(xs, b["bootstrap_resamples"], seed, b["interval"])
    return {"n": len(xs), "too_few": False, "mean": statistics.fmean(xs),
            "median": statistics.median(xs), "beat": sum(x > 0 for x in xs) / len(xs),
            "lo": lo, "hi": hi}  # fmt: skip


def _overlap(a: dict, b: dict) -> bool:
    return a["lo"] <= b["hi"] and b["lo"] <= a["hi"]


def event_groups(e: dict, category: str, themes: dict[int, list[str]]) -> list[str]:
    from .categories import UNKNOWN, UNTAGGED

    if category == "theme":
        return themes.get(e["issuer_cik"]) or [UNTAGGED]
    return [(e["categories"] or {}).get(category) or UNKNOWN]


def _ordered(found: set[str], order: list[str]) -> list[str]:
    known = [g for g in order if g in found]
    rest = sorted(found - set(known))
    tail = [g for g in known if g in ("not listed today", "untagged", "unknown")]
    return [g for g in known if g not in tail] + rest + tail


def compute_breakdown(events: list[dict], category: str, cfg: dict, horizons: list[int],
                      themes: dict[int, list[str]], order: list[str], tag: str = "all") -> dict:  # fmt: skip
    """Per group: events, and per horizon the stats of returns vs SPY. Plus noise notes: two
    groups whose intervals overlap differ only within noise."""
    members: dict[str, list[dict]] = {}
    for e in events:
        for g in event_groups(e, category, themes):
            members.setdefault(g, []).append(e)
    seed = bd_cfg(cfg)["bootstrap_seed"]
    groups = []
    for g in _ordered(set(members), order):
        per_h = {}
        for h in horizons:
            xs = [e["returns"][h]["return_vs_spy"] for e in members[g]
                  if h in e["returns"] and e["returns"][h]["return_vs_spy"] is not None]  # fmt: skip
            per_h[h] = group_stats(xs, cfg, f"{seed}:{tag}:{category}:{g}:{h}")
        groups.append({"group": g, "events": len(members[g]), "per_h": per_h})
    noise = {}
    for h in horizons:
        ok = [g for g in groups if not g["per_h"][h]["too_few"]]
        apart = [(a["group"], b["group"]) for i, a in enumerate(ok) for b in ok[i + 1:]
                 if not _overlap(a["per_h"][h], b["per_h"][h])]  # fmt: skip
        for g in ok:
            others = [y if x == g["group"] else x for x, y in apart if g["group"] in (x, y)]
            g["per_h"][h]["apart_from"] = others
        noise[h] = {"compared": len(ok), "apart": apart}
    return {"category": category, "groups": groups, "noise": noise}


def holdout_split(events: list[dict], share: float, cutoff: str | None = None) -> tuple[str, list, list]:
    """(cutoff date, earlier events, later events). Without a given cutoff, it is the date of
    the event at `share` of the sample by date; events on that date go to the later part."""
    dates = sorted(e["date"] for e in events)
    if cutoff is None:
        if not dates:
            raise SampleError("the sample has no events to split")
        cutoff = dates[min(int(len(dates) * share), len(dates) - 1)]
    return cutoff, [e for e in events if e["date"] < cutoff], [e for e in events if e["date"] >= cutoff]


def holdout_verdict(category: str, early: dict, late: dict, h: int, min_n: int,
                    bench: str = "SPY", direction: int = 1) -> dict:  # fmt: skip
    """The earlier part's pattern (best vs worst group whose intervals don't overlap) and
    whether the later part confirms it: the best group still ahead of the worst, and its
    mean vs the benchmark still positive. Both groups need min_n priced events in the later
    part. For sells (direction -1) "best" is the most negative group: the strongest sell
    signal, which must stay below the weakest and below 0."""
    from .categories import NOT_PATTERN

    ok = [g for g in early["groups"]
          if not g["per_h"][h]["too_few"] and g["group"] not in NOT_PATTERN]  # fmt: skip
    out = {"category": category, "horizon": h, "pattern": None, "status": "no pattern"}
    if len(ok) < 2:
        out["text"] = (f"No pattern to test: the earlier part has fewer than two groups with "
                       f"{min_n}+ priced events at +{h} (unknown, untagged and 'not listed "
                       "today' groups are not candidates).")  # fmt: skip
        return out
    best = max(ok, key=lambda g: direction * g["per_h"][h]["mean"])
    worst = min(ok, key=lambda g: direction * g["per_h"][h]["mean"])
    b, w = best["per_h"][h], worst["per_h"][h]
    if _overlap(b, w):
        out["text"] = (f"No pattern to test: in the earlier part every group's 90% interval at "
                       f"+{h} overlaps the others ({WITHIN_NOISE}).")  # fmt: skip
        return out
    out["pattern"] = {"best": best["group"], "worst": worst["group"],
                      "early_best": b["mean"], "early_worst": w["mean"]}  # fmt: skip
    verb = "beat" if direction > 0 else "fell further than"
    found = (f"Earlier part: '{best['group']}' ({_pct(b['mean'])} vs {bench}) {verb} "
             f"'{worst['group']}' ({_pct(w['mean'])}) at +{h}, intervals apart.")  # fmt: skip
    lg = {g["group"]: g["per_h"][h] for g in late["groups"]}
    lb, lw = lg.get(best["group"], {"n": 0, "too_few": True}), lg.get(worst["group"], {"n": 0, "too_few": True})
    if lb["too_few"] or lw["too_few"]:
        out["status"] = "not testable"
        out["text"] = (f"{found} NOT TESTABLE: the later part has {lb['n']} and {lw['n']} "
                       f"priced events in these groups (needs {min_n} each).")  # fmt: skip
        return out
    holds = direction * lb["mean"] > direction * lw["mean"] and direction * lb["mean"] > 0
    out["status"] = "confirmed" if holds else "not confirmed"
    out["late_best"], out["late_worst"] = lb["mean"], lw["mean"]
    verdict = "CONFIRMED" if holds else "NOT confirmed"
    out["text"] = (f"{verdict}: {found} Later part: {_pct(lb['mean'])} vs {_pct(lw['mean'])}"
                   + ("." if holds else (" (order reversed)."
                      if direction * lb["mean"] <= direction * lw["mean"]
                      else f" (best group no longer {'beats' if direction > 0 else 'lags'} "
                      f"{bench}).")))  # fmt: skip
    return out


def record_breakdowns(conn, sample_name: str, categories: list[str]) -> list[str]:
    """Remember which categories were broken down on a sample; returns all of them so far
    (distinct categories per sample; reruns don't add)."""
    stamp = now()
    with conn:
        for c in categories:
            conn.execute(
                """INSERT INTO backtest_breakdowns(sample_name, category, first_run_at,
                   last_run_at, runs) VALUES (?,?,?,?,1)
                   ON CONFLICT(sample_name, category) DO UPDATE SET
                   last_run_at = excluded.last_run_at, runs = backtest_breakdowns.runs + 1""",
                (sample_name, c, stamp, stamp),
            )
    return [r["category"] for r in conn.execute(
        "SELECT category FROM backtest_breakdowns WHERE sample_name = ? ORDER BY first_run_at, category",
        (sample_name,))]  # fmt: skip


def run_breakdowns(conn, cfg: dict, res: dict, categories: list[str], holdout: bool = False,
                   holdout_date: str | None = None) -> dict:  # fmt: skip
    """Add breakdown tables (and the holdout test) to a run_backtest result."""
    from .categories import categories_for, group_order, load_sectors, load_themes

    side = side_of(res.get("side"))
    allowed = categories_for(side)
    for c in categories:
        if c not in allowed:
            raise SampleError(f"unknown category {c!r} for {side.name} events; choices: "
                              f"{', '.join(allowed)}")  # fmt: skip
    categories = list(dict.fromkeys(categories))
    if holdout_date is not None and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", holdout_date):
        raise SampleError(f"--holdout-date {holdout_date!r}: expected YYYY-MM-DD")
    horizons = list(res["horizons"])
    events = res["events"]
    themes, unknown_themes = ({}, [])
    if "theme" in categories:
        themes, unknown_themes = load_themes(conn, cfg)
    _, _, sector_order = load_sectors(cfg["categories"]["sectors"])
    out = []
    for c in categories:
        out.append(compute_breakdown(events, c, cfg, horizons, themes,
                                     group_order(cfg, c, sector_order)))  # fmt: skip
    res["breakdowns"] = out
    res["unknown_themes"] = unknown_themes
    res["no_categories"] = sum(e["categories"] is None for e in events)
    res["min_group_priced"] = bd_cfg(cfg)["min_group_priced"]
    res["bootstrap"] = {k: bd_cfg(cfg)[k] for k in ("bootstrap_resamples", "bootstrap_seed", "interval")}
    res["holdout"] = None
    if holdout:
        cutoff, early_ev, late_ev = holdout_split(
            events, bd_cfg(cfg)["holdout_earlier_share"], holdout_date)
        h = res["rank_horizon"]
        tests = []
        for c in categories:
            order = group_order(cfg, c, sector_order)
            early = compute_breakdown(early_ev, c, cfg, [h], themes, order, "earlier")
            late = compute_breakdown(late_ev, c, cfg, [h], themes, order, "later")
            v = holdout_verdict(c, early, late, h, bd_cfg(cfg)["min_group_priced"], _bench(res),
                                -1 if side is SELL else 1)  # fmt: skip
            tests.append({**v, "early": early, "late": late})
        res["holdout"] = {"cutoff": cutoff, "given": holdout_date is not None,
                          "n_early": len(early_ev), "n_late": len(late_ev), "tests": tests}  # fmt: skip
    res["sliced"] = record_breakdowns(conn, res["sample"], categories)
    return res


def _interval(s: dict) -> str:
    return f"{_pct(s['lo'])} to {_pct(s['hi'])}"


def slicing_notes(res: dict) -> list[str]:
    if not res.get("breakdowns"):
        return []
    from .categories import TODAY_NOTE

    sliced = res["sliced"]
    b = res["bootstrap"]
    notes = [
        (f"WARNING: {len(sliced)} breakdown categor{'y' if len(sliced) == 1 else 'ies'} run on "
        f"this sample so far ({', '.join(sliced)}). The more ways a sample is sliced, the more "
        "likely one striking group is luck. Treat a group difference as a hypothesis until a "
        "holdout (--holdout) confirms it."),
        (f"Breakdowns: returns vs {_bench(res)}. Groups with fewer than {res['min_group_priced']} priced "
        f"events show '{TOO_FEW}' and no averages. Interval = {b['interval']:.0%} bootstrap "
        f"interval of the mean ({b['bootstrap_resamples']:,} resamples, seed "
        f"{b['bootstrap_seed']}); groups whose intervals overlap: '{WITHIN_NOISE}'."),
    ]
    cats = {x["category"] for x in res["breakdowns"]}
    if cats & {"sector", "exchange", "issuer_type"}:
        notes.append(TODAY_NOTE)
    if "market_mood" in cats:
        notes.append("Market mood: SPY's close vs its 200-day average at the entry close, from the "
                     "stored SPY closes; unknown when they don't reach back 200 trading days.")  # fmt: skip
    if res.get("no_categories"):
        notes.append(f"WARNING: {res['no_categories']} event(s) have no stored categories (run "
                     "radar detect); they count as 'unknown'.")  # fmt: skip
    for x in res.get("unknown_themes") or []:
        notes.append(f"WARNING: config/themes.yaml entry not found: {x}")
    return notes


def breakdown_sections(res: dict) -> list[tuple[str, list[str], list[list[str]], list[str]]]:
    out = []
    min_n = res.get("min_group_priced")
    B = _bench(res)
    for bd in res.get("breakdowns") or []:
        tab = [["Group", "Events", "Horizon", "Priced", f"Mean vs {B}", "90% interval",
                f"Median vs {B}", f"Beat {B}", "Note"]]  # fmt: skip
        for g in bd["groups"]:
            if all(s["too_few"] for s in g["per_h"].values()):  # one row instead of one per horizon
                hs = list(g["per_h"])
                tab.append([g["group"], str(g["events"]), f"+{hs[0]}..+{hs[-1]}",
                            "/".join(str(s["n"]) for s in g["per_h"].values()), "–", "–", "–",
                            "–", f"{TOO_FEW} (under {min_n} priced)"])  # fmt: skip
                continue
            for k, (h, s) in enumerate(g["per_h"].items()):
                first = [g["group"], str(g["events"])] if k == 0 else ["", ""]
                if s["too_few"]:
                    tab.append([*first, f"+{h}", str(s["n"]), "–", "–", "–", "–",
                                f"{TOO_FEW} (under {min_n} priced)"])  # fmt: skip
                    continue
                note = (f"differs from: {', '.join(s['apart_from'])}" if s["apart_from"]
                        else WITHIN_NOISE if bd["noise"][h]["compared"] > 1 else "")  # fmt: skip
                tab.append([*first, f"+{h}", str(s["n"]), _pct(s["mean"]), _interval(s),
                            _pct(s["median"]), _hit(s["beat"]), note])  # fmt: skip
        after = []
        for h, nz in bd["noise"].items():
            if nz["compared"] < 2:
                after.append(f"+{h}: fewer than two groups with {min_n}+ priced events; nothing to compare.")
            elif not nz["apart"]:
                after.append(f"+{h}: every group's interval overlaps the others: {WITHIN_NOISE}.")
            else:
                pairs = "; ".join(f"{a} vs {b}" for a, b in nz["apart"])
                after.append(f"+{h}: intervals apart (not proof; check with --holdout): {pairs}.")
        before = [(f"Beat {B} = share of priced events with a positive return vs {B}. An event "
                  "can be in several theme groups.")] if bd["category"] == "theme" else []  # fmt: skip
        out.append((f"Breakdown by {bd['category']}", before, tab, after))
    ho = res.get("holdout")
    if ho:
        h = res["rank_horizon"]
        how = "given date" if ho["given"] else "earlier 2/3 of the sample's events by date"
        before = [
            (f"Earlier part: events before {ho['cutoff']} ({ho['n_early']}); later part: from "
            f"{ho['cutoff']} ({ho['n_late']}). Split by {how}."),
            (f"A pattern from the earlier part (best vs worst group at +{h}, intervals apart) is "
            "CONFIRMED only if, in the later part, the best group is still ahead of the worst "
            f"and still beats {B} on average, with {min_n}+ priced events in both groups. "
            + ("For sells, 'best' is the group that fell most vs the benchmark, and it must "
               f"still be below the worst and below {B}. " if res.get("side") == "sell" else "")
            + "Unknown, untagged and 'not listed today' groups are never candidates."),
        ]
        rows = [["Category", "Group", "Earlier priced", f"Earlier mean vs {B}", "Earlier interval",
                 "Later priced", f"Later mean vs {B}", "Later interval"]]  # fmt: skip
        verdicts = []
        for t in ho["tests"]:
            late = {g["group"]: g["per_h"][h] for g in t["late"]["groups"]}
            for g in t["early"]["groups"]:
                e, lt = g["per_h"][h], late.get(g["group"], {"n": 0, "too_few": True})
                cell = (lambda s: ("–", TOO_FEW) if s["too_few"] else (_pct(s["mean"]), _interval(s)))
                rows.append([t["category"], g["group"], str(e["n"]), *cell(e), str(lt["n"]), *cell(lt)])
            verdicts.append(f"{t['category']}: {t['text']}")
        out.append((f"Holdout test at +{h}", before + verdicts, rows, []))
    return out
