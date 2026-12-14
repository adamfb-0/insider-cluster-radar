"""radar backfill | history | detect | events | tickers | prices import|list|returns|needed|probe|fetch |
backtest | forward | poll | reconcile | digest | alerts test|list | live export|prune|pack|unpack"""

import argparse
import json
import sys
from datetime import date, datetime, timedelta

from . import store
from .config import db_path, load_config, load_env
from .events import run_detection
from .feeds import daily_index_url, parse_form_index, published_index_days, quarter_listing_url
from .form4 import ET_ZONE
from .issuers import refresh_ticker_map
from .sec_client import SecBlocked, SecClient


def _log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def _money(x: float | None) -> str:
    if x is None:
        return "?"
    for div, unit in ((1e9, "B"), (1e6, "M"), (1e3, "k")):
        if abs(x) >= div:
            return f"${x / div:.2f}{unit}" if unit != "k" else f"${x / div:.0f}k"
    return f"${x:.0f}"


def _setup():
    load_env()
    cfg = load_config()
    conn = store.connect(db_path())
    return cfg, conn


def cmd_backfill(args) -> int:
    from . import live

    cfg, conn = _setup()
    client = SecClient.from_config(cfg)
    run_id = store.start_run(conn, "backfill")
    counts = {
        "days": 0, "index_missing": 0, "listed": 0, "already_stored": 0, "fetched": 0,
        "parsed": 0, "parse_failed": 0, "fetch_failed": 0, "transactions": 0, "p_lines": 0,
        "amendments": 0,
    }  # fmt: skip
    status, error = "ok", None
    try:
        n = refresh_ticker_map(conn, client, cfg)
        if n:
            _log(f"ticker map: {n} issuers")
        stored = store.stored_accessions(conn)
        today = datetime.now(ET_ZONE).date()
        days = [today - timedelta(days=k) for k in range(args.days - 1, -1, -1)]
        published: set[date] = set()
        for year, qtr in sorted({(d.year, (d.month - 1) // 3 + 1) for d in days}):
            published |= published_index_days(client.get_json(quarter_listing_url(year, qtr)) or {})
        todo = []
        for day in days:
            if day not in published:
                if day.weekday() < 5:
                    counts["index_missing"] += 1  # holiday, or not published yet
                continue
            raw = client.get_bytes(daily_index_url(day))
            if raw is None:
                counts["index_missing"] += 1
                continue
            counts["days"] += 1
            entries = parse_form_index(raw.decode("latin-1"))
            counts["listed"] += len(entries)
            for e in entries:
                if e.accession in stored:
                    counts["already_stored"] += 1
                else:
                    todo.append(e)
        if args.limit:
            todo = todo[: args.limit]
        _log(f"{counts['listed']} filings listed over {counts['days']} days; {len(todo)} to fetch")
        live.fetch_filings(conn, client, todo, "index", counts, _log)
        _log("detecting buy events…")
        counts["detection"] = run_detection(conn, cfg, client)
    except KeyboardInterrupt:
        status, error = "interrupted", "KeyboardInterrupt"
    except SecBlocked as ex:
        status, error = "blocked", str(ex)
    except Exception as ex:  # record, then re-raise
        store.finish_run(conn, run_id, "error", counts, repr(ex))
        raise
    finally:
        client.close()
    counts["sec_requests"] = client.requests
    store.finish_run(conn, run_id, status, counts, error)
    _print_summary(counts, status, error)
    return 0 if status == "ok" else 1


def _print_summary(counts: dict, status: str, error: str | None) -> None:
    d = counts.get("detection", {})
    print(f"Backfill {status}" + (f": {error}" if error else ""))
    print(
        f"  index days {counts['days']} (missing {counts['index_missing']}), "
        f"filings listed {counts['listed']}, already stored {counts['already_stored']}"
    )
    print(
        f"  fetched {counts['fetched']}, parsed {counts['parsed']}, "
        f"parse failed {counts['parse_failed']}, fetch failed {counts['fetch_failed']}"
    )
    print(f"  transactions {counts['transactions']}, code-P lines {counts['p_lines']}")
    if d:
        print(
            f"  qualifying buys (all stored data) {d['qualifying_buys']} "
            f"({d['qualifying_buys_counted']} by directors/officers); excluded {d['excluded']}"
        )
        print(
            f"  buy events {d['events']} (new {d['new']}, removed {d['removed']}); "
            f"4/A lines replaced {d['amendment_lines_replaced']}"
        )
    print(f"  SEC requests {counts.get('sec_requests')}")


def cmd_detect(args) -> int:
    cfg, conn = _setup()
    from .sides import side_of

    client = None if args.offline else SecClient.from_config(cfg)
    res = run_detection(conn, cfg, client, side=side_of(args.side))
    print(json.dumps(res, indent=2))
    return 0


def cmd_history(args) -> int:
    from .history import run_history

    cfg, conn = _setup()
    client = SecClient.from_config(cfg)
    run_id = store.start_run(conn, "history")
    res: dict = {}
    status, error = "ok", None
    try:
        res = run_history(
            conn, client, cfg,
            from_year=args.from_year or cfg["history"]["from_year"],
            to_quarter=args.to, fetch=not args.no_fetch, log=_log, sales=args.sales,
        )  # fmt: skip
    except KeyboardInterrupt:
        status, error = "interrupted", "KeyboardInterrupt"
    except SecBlocked as ex:
        status, error = "blocked", str(ex)
    except Exception as ex:
        store.finish_run(conn, run_id, "error", res, repr(ex))
        raise
    finally:
        client.close()
    res["sec_requests"] = client.requests
    store.finish_run(conn, run_id, status, res, error)
    print(f"History {status}" + (f": {error}" if error else ""))
    print(json.dumps(res, indent=2))
    return 0 if status == "ok" else 1


def cmd_tickers(args) -> int:
    cfg, conn = _setup()
    n = refresh_ticker_map(conn, SecClient.from_config(cfg), cfg, force=True)
    print(f"ticker map: {n} issuers")
    return 0


def _event_flags(c, flags) -> str:
    f = []
    if flags.get("possible_offering"):
        f.append("OFFERING?")
    if flags.get("price_suspect"):
        f.append("PRICE?")
    if flags.get("late_report_days"):
        f.append("LATE")
    if flags.get("foreign_private_issuer"):
        f.append("FPI")
    if flags.get("includes_10b5_1"):
        f.append("10b5-1")
    if flags.get("buy_overlap"):
        f.append("BUYS")
    if c["est_market_cap"] is None:
        f.append("mcap?")
    return " ".join(f)


def cmd_sells(args) -> int:
    from .sides import SELL

    return cmd_events(args, SELL)


def cmd_events(args, side=None) -> int:
    from .sides import BUY

    side = side or BUY
    word = "Sell" if side.name == "sell" else "Buy"
    cfg, conn = _setup()
    since = (date.today() - timedelta(days=args.days)).isoformat()
    where = "e.window_end >= ? AND e.n_insiders >= ? AND e.total_value >= ?"
    if not args.historical:
        where += " AND e.historical = 0"
    params = (since, args.min_insiders, args.min_total)
    if args.summary:
        return _print_summary_table(conn, cfg, where, params, since, side)
    rows = conn.execute(
        f"""SELECT e.*, i.ticker, i.name, i.exchange FROM {side.events} e
            LEFT JOIN issuers i ON i.cik = e.issuer_cik
            WHERE {where} ORDER BY e.score DESC LIMIT ?""",
        (*params, args.limit),
    ).fetchall()
    if not rows:
        print(f"No {side.name} events since {since}.")
        return 0
    print(f"{word} events with a {side.noun} since {since} (ranked by score). "
          "Not investment advice.\n")  # fmt: skip
    hdr = (
        f"{'#':>3} {'Company':<30} {'Ticker':<6} {'Ins':>3} {'Total':>9} {'Dates':<17} "
        f"{'%Mcap':>6} {'Hold':>5} {'Score':>6}  Flags"
    )
    print(hdr)
    print("-" * len(hdr))
    for n, c in enumerate(rows, 1):
        flags = json.loads(c["flags"] or "{}")
        members = _members(conn, c["id"], side.members)
        ticker = c["ticker"] or next((m["ticker_at_filing"] for m in members), None) or "?"
        pct, hold = c[side.pct_col], c[side.holdings_col]
        print(
            f"{n:>3} {(c['name'] or str(c['issuer_cik']))[:30]:<30} {ticker[:6]:<6} "
            f"{c['n_insiders']:>3} {_money(c['total_value']):>9} "
            f"{c['window_start']}–{c['window_end'][5:]:<6} "
            f"{(f'{pct:.2f}%' if pct is not None else '?'):>6} "
            f"{(f'{hold:.0%}' if hold is not None else '?'):>5} {c['score']:>6.2f}  "
            f"{_event_flags(c, flags)}"
        )
        if args.detail:
            _print_detail(c, members, flags, side)
    if side.name == "sell":
        print("\nHold = average share of holdings sold. BUYS = a buy event within "
              f"{cfg['sell_event']['buy_overlap_days']} days.")  # fmt: skip
    if not args.detail:
        print("\nFiling links (EDGAR):")
        for n, c in enumerate(rows, 1):
            accs = sorted({m["accession"] for m in _members(conn, c["id"], side.members)
                           if m["counted"]})  # fmt: skip
            links = " ".join(_edgar(c["issuer_cik"], a) for a in accs)
            print(f"{n:>3} {links}")
    return 0


def _print_summary_table(conn, cfg, where, params, since, side=None) -> int:
    """Count of events by size band (rows) and insider group (columns)."""
    from .events import insider_group, size_band
    from .sides import BUY

    side = side or BUY
    ev = cfg[side.event_cfg]
    groups = [insider_group(n, ev["insider_groups"]) for n in ev["insider_groups"]]
    bands = [size_band(x, ev["size_bands_usd"]) for x in ev["size_bands_usd"]]
    rows = conn.execute(
        f"SELECT insider_group, size_band, flags, {side.pct_col} AS pct FROM {side.events} e "
        f"WHERE {where}",
        params,
    ).fetchall()
    print(f"{side.name.capitalize()} events with a {side.noun} since {since}: {len(rows)}\n")
    sell = side.name == "sell"
    first, key = ("Buys?", "buy_overlap") if sell else ("Offer?", "possible_offering")
    hdr = f"{'Total':>14} {'All':>5} " + " ".join(f"{g:>5}" for g in groups)
    hdr += f" {first:>7} {'Price?':>7} {'%mcap':>6}"
    print(hdr)
    print("-" * len(hdr))
    for band in [*bands, "All"]:
        xs = [r for r in rows if band in ("All", r["size_band"])]
        fl = [json.loads(r["flags"] or "{}") for r in xs]
        cells = " ".join(f"{sum(r['insider_group'] == g for r in xs):>5}" for g in groups)
        print(
            f"{band:>14} {len(xs):>5} {cells} {sum(bool(f.get(key)) for f in fl):>7} "
            f"{sum(bool(f.get('price_suspect')) for f in fl):>7} "
            f"{sum(r['pct'] is not None for r in xs):>6}"
        )
    print("\nBuys? = a buy event within 30 days" if sell
          else "\nOffer? = possible offering/IPO purchase", end="")
    print("; Price? = price far from other Form 4 prices;")
    print("%mcap = events with a market-cap estimate.")
    return 0


_edgar = store.edgar_url
_members = store.event_members


def _print_detail(c, members, flags, side=None) -> None:
    sell = side is not None and side.name == "sell"
    bd = json.loads(c["score_breakdown"] or "{}")
    print(f"      {c['insider_group']} insider(s), {c['size_band']}")
    print(f"      est. market cap: {_money(c['est_market_cap'])} — {c['est_market_cap_note']}")
    print(f"      score {c['score']}: " + ", ".join(f"{k} {v:+.2f}" for k, v in bd.items()))
    if flags.get("offering_reason"):
        print(f"      possible offering/IPO purchase: {flags['offering_reason']}")
    for x in flags.get("price_suspect") or []:
        print(f"      price far from other Form 4 prices: {x}")
    if flags.get("late_report_days"):
        print(f"      reported {flags['late_report_days']} days after the trade")
    if flags.get("buy_overlap"):
        print(f"      buy event(s) nearby: {', '.join(flags['buy_overlap'])}")
    print(f"      qualified at {c['qualified_at']}")
    for m in members:
        role = m["officer_title"] or ("Director" if m["is_director"] else "10% owner/other")
        if sell:
            before = (m["shares_after"] or 0) + (m["shares"] or 0)
            inc = f"-{m['shares'] / before:.0%}" if m["shares_after"] is not None and before > 0 else "?"
        else:
            before = (m["shares_after"] or 0) - (m["shares"] or 0)
            inc = f"+{m['shares'] / before:.0%}" if m["shares_after"] and before > 0 else "new"
        mark = "" if m["counted"] else "  (not counted)"
        print(
            f"      • {m['txn_date']} {(m['owner_name'] or '?')[:28]:<28} {role[:24]:<24} "
            f"{_money(m['value_usd']):>8} @ ${m['price']:.2f} ({inc} holdings)"
            f"{' wavg' if m['price_is_weighted_avg'] else ''}{mark}"
        )
    accs = sorted({m["accession"] for m in members})
    for a in accs:
        print(f"        {_edgar(c['issuer_cik'], a)}")
    print()


def cmd_prices_import(args) -> int:
    from pathlib import Path

    from .manual_prices import PRICE_NOTE, TickerError, import_inbox, inbox_dir

    cfg, conn = _setup()
    inbox = Path(args.dir) if args.dir else inbox_dir(cfg)
    if not inbox.is_dir():
        print(f"No folder {inbox}. Create it and drop <TICKER>.csv files into it.")
        return 1
    try:
        res = import_inbox(conn, cfg, inbox)
    except TickerError as ex:  # bad overrides file
        print(f"ERROR {ex}")
        return 1
    if not res["files"]:
        print(f"No .csv files in {inbox}.")
        return 0
    names = {r["cik"]: r["name"] for r in conn.execute("SELECT cik, name FROM issuers")}
    for r in res["results"]:
        who = "benchmark" if r["benchmark"] else f"CIK {r['cik']} {names.get(r['cik']) or ''}"
        span = f"{r['rows']} rows {r['first_date']}..{r['last_date']} ({r['format']})"
        st = r["status"]
        if st == "older":
            msg = (f"skipped: doesn't end after the active import {r['active_file']} "
                   f"({r['active_last_date']})")  # fmt: skip
        elif st == "replaced":
            msg = f"imported, replaces import #{r['replaced_id']}"
        else:
            msg = st
        print(f"{r['file']:<14} {r['ticker']:<6} {who.strip()[:40]:<40} {span}: {msg}")
        if r.get("note") and st in ("imported", "replaced"):
            print(f"    ticker: {r['note']}")
        for d, ch in r["jumps"] if st in ("imported", "replaced") else []:
            print(f"    warning: {d} close changed {ch:+.0%} in one day; check for an "
                  "unadjusted split (returns across it are flagged)")  # fmt: skip
    for e in res["errors"]:
        print(f"ERROR {e['error']}")
    if res["errors"]:
        print(f"{len(res['errors'])} file(s) not imported; nothing from them was stored.")
    if not any(r["benchmark"] for r in res["results"]):
        print("note: no SPY.csv imported yet; returns vs SPY stay empty.")
    rt = res["returns"]
    if rt:
        print(
            f"Returns: {rt['events']} events; horizons ok {rt['ok']} (no SPY {rt['no_spy']}), "
            f"pending {rt['pending']}, not covered {rt['not_covered']}."
        )
    print(PRICE_NOTE)
    return 1 if res["errors"] else 0


def cmd_prices_list(args) -> int:
    from .manual_prices import stale_after

    _cfg, conn = _setup()
    rows = conn.execute(
        """SELECT p.*, i.name,
             (SELECT COUNT(*) FROM buy_events e WHERE e.issuer_cik = p.issuer_cik) AS n_events,
             (SELECT COUNT(*) FROM event_returns r JOIN buy_events e ON e.id = r.event_id
               WHERE e.issuer_cik = p.issuer_cik AND r.horizon_days = ? AND r.status = 'ok')
               AS n_ok,
             (SELECT COUNT(*) FROM event_returns r JOIN buy_events e ON e.id = r.event_id
               WHERE e.issuer_cik = p.issuer_cik AND r.horizon_days = ?
               AND r.status = 'not_covered') AS n_nc
           FROM price_imports p LEFT JOIN issuers i ON i.cik = p.issuer_cik
           WHERE p.replaced_by IS NULL ORDER BY p.is_benchmark DESC, p.ticker""",
        (args.horizon, args.horizon),
    ).fetchall()
    if not rows:
        print("No price imports yet. Run: radar prices import")
        return 0
    print(f"Active price imports (event counts at +{args.horizon} trading days):")
    for r in rows:
        stale = "  (file older than a week)" if stale_after(r["last_date"]) else ""
        if r["is_benchmark"]:
            print(f"  {r['ticker']:<6} benchmark {r['first_date']}..{r['last_date']} "
                  f"{r['rows']} rows{stale}")  # fmt: skip
            continue
        pend = r["n_events"] - r["n_ok"] - r["n_nc"]
        print(
            f"  {r['ticker']:<6} {(r['name'] or '')[:28]:<28} {r['first_date']}..{r['last_date']}"
            f"  {r['n_events']} events: {r['n_ok']} priced, {pend} pending, "
            f"{r['n_nc']} not covered{stale}"
        )
    return 0


def cmd_prices_probe(args) -> int:
    """Fetch a few tickers from Alpaca and report coverage, splits and agreement with the
    imported CSVs. Stores nothing in the database; raw JSON goes to alpaca.probe_dir."""
    from pathlib import Path

    from .alpaca_prices import (
        PROBE_DEFAULT,
        AlpacaAuthError,
        AlpacaClient,
        AlpacaError,
        compare_closes,
        probe_asof,
    )
    from .config import ROOT
    from .manual_prices import find_jumps, load_overrides, normalize_ticker, ticker_context

    cfg, conn = _setup()
    a = cfg["alpaca"]
    out_dir = Path(a["probe_dir"])
    out_dir = out_dir if out_dir.is_absolute() else ROOT / out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    ctx = ticker_context(conn, load_overrides(ROOT / cfg["prices"]["overrides"]))
    try:
        client = AlpacaClient.from_config(cfg)
    except AlpacaAuthError as ex:
        print(f"ERROR {ex}")
        return 1
    tickers = args.tickers or PROBE_DEFAULT
    print(f"Alpaca probe: daily bars since {a['start']}, feed={a['feed']}, "
          f"adjustment={a['adjustment']}. Nothing is stored in the database.")  # fmt: skip
    failed = 0
    for raw in tickers:
        t, _, forced = raw.partition("@")
        t = normalize_ticker(t)
        asof, why = (forced, "asof given") if forced else probe_asof(t, ctx)
        try:
            bars = client.daily_bars(t, cfg, asof=asof)
        except AlpacaAuthError as ex:
            print(f"ERROR {ex}")
            return 1
        except AlpacaError as ex:
            print(f"{t:<6} ERROR {ex}")
            failed += 1
            continue
        (out_dir / f"{t}.json").write_text(json.dumps(bars.pages, indent=1))
        tag = f"asof {asof}" if asof else "today's symbol"
        if not bars.rows:
            print(f"{t:<6} NO DATA ({tag}; {why})")
            continue
        print(f"{t:<6} {len(bars.rows)} bars {bars.first_date}..{bars.last_date} ({tag}; {why})")
        for d, ch in find_jumps(bars.rows, cfg):
            print(f"         jump {d}: {ch:+.0%} in one day")
        imp = conn.execute(
            "SELECT id, file_name FROM price_imports WHERE replaced_by IS NULL AND ticker = ?",
            (t,),
        ).fetchone()
        if not imp:
            continue
        csv_rows = [(r["date"], r["close"]) for r in conn.execute(
            "SELECT date, close FROM manual_prices WHERE import_id = ? ORDER BY date",
            (imp["id"],))]  # fmt: skip
        cmp = compare_closes(bars.rows, csv_rows, a["compare_tolerance"])
        worst = f", worst {cmp['worst'][0]} {cmp['worst'][1]:+.2%}" if cmp["worst"] else ""
        print(f"         vs {imp['file_name']}: {cmp['overlap']} common days {cmp['from']}.."
              f"{cmp['to']}; {len(cmp['mismatches'])} differ by more than "
              f"{a['compare_tolerance']:.0%}{worst}; missing in Alpaca {len(cmp['only_csv'])}, "
              f"missing in CSV {len(cmp['only_api'])}")  # fmt: skip
        for d, x in cmp["mismatches"][:5]:
            print(f"           {d}: Alpaca/CSV {x:+.2%}")
    print(f"{client.requests} Alpaca requests. Raw JSON in {out_dir}.")
    client.close()
    return 1 if failed else 0


def cmd_prices_fetch(args) -> int:
    from .alpaca_prices import AlpacaAuthError, AlpacaClient, fetch_sample
    from .backtest import SampleError
    from .config import ROOT
    from .manual_prices import PRICE_NOTE, TickerError, load_overrides, ticker_context

    cfg, conn = _setup()
    try:
        sample, created = _sample_from_args(cfg, conn, args)
        ctx = ticker_context(conn, load_overrides(ROOT / cfg["prices"]["overrides"]))
        client = AlpacaClient.from_config(cfg)
    except (SampleError, TickerError, AlpacaAuthError) as ex:
        print(f"ERROR {ex}")
        return 1
    state = "saved now" if created else f"saved {sample['created_at']}"
    _log(f"Sample {sample['name']} ({state}): {sample['n_events']} events. Fetching from Alpaca...")
    try:
        res = fetch_sample(conn, cfg, client, sample, ctx, refresh=args.refresh,
                           limit=args.limit, progress=_log)  # fmt: skip
    except AlpacaAuthError as ex:
        print(f"ERROR {ex}")
        return 1
    finally:
        client.close()
    names = {r["cik"]: r["name"] for r in conn.execute("SELECT cik, name FROM issuers")}
    b = res["benchmark"]
    if b:
        span = f" {b['first_date']}..{b['last_date']}" if b.get("first_date") else ""
        print(f"Benchmark {cfg['prices']['benchmark']}: {b['status']}{span}")
    for c in res.get("compare_benchmarks") or []:
        span = f" {c['first_date']}..{c['last_date']}" if c.get("first_date") else ""
        print(f"Comparison benchmark {c['symbol']}: {c['status']}{span}")
    print(f"{res['issuers']} issuers in the sample; {res['fetched']} fetched now, "
          f"{res['skipped_recent']} fetched within {cfg['alpaca']['refetch_days']} days (use "
          f"--refresh to fetch them again). {res['requests']} Alpaca requests.")  # fmt: skip
    labels = {"stored": "stored", "unchanged": "unchanged", "trimmed": "stored, trimmed at a "
              "reused ticker", "kept_csv": "kept the CSV (Alpaca covers less)", "no_data":
              "no data (skipped in the backtest)", "skipped": "reused ticker, several jumps "
              "(skipped in the backtest)", "error": "error"}  # fmt: skip
    for k, label in labels.items():
        if res["counts"].get(k):
            print(f"  {label}: {res['counts'][k]}")
    for r in res["results"]:
        if r["status"] in ("trimmed", "kept_csv", "no_data", "skipped", "error"):
            print(f"  {r['status']:<9} CIK {r['cik']} {(names.get(r['cik']) or '')[:30]}: "
                  f"{r['detail']}")  # fmt: skip
    rt = res["returns"]
    if rt:
        print(f"Returns: {rt['events']} events; horizons ok {rt['ok']} (no SPY {rt['no_spy']}), "
              f"pending {rt['pending']}, not covered {rt['not_covered']}.")  # fmt: skip
    print(f"{PRICE_NOTE} Next: radar backtest --sample {sample['name']}")
    return 1 if res["counts"].get("error") else 0


def _pct(x) -> str:
    return "" if x is None else f"{x:+.1%}"


def cmd_prices_returns(args) -> int:
    from .manual_prices import PRICE_NOTE, normalize_ticker

    cfg, conn = _setup()
    t = normalize_ticker(args.ticker)
    imp = conn.execute(
        "SELECT * FROM price_imports WHERE replaced_by IS NULL AND ticker = ? AND is_benchmark = 0",
        (t,),
    ).fetchone()
    if not imp:
        print(f"No active price import for {t}.")
        return 1
    horizons = cfg["prices"]["horizons_days"]
    events = conn.execute(
        "SELECT * FROM buy_events WHERE issuer_cik = ? ORDER BY qualified_at", (imp["issuer_cik"],)
    ).fetchall()
    print(f"{t}: buy events and returns from {imp['file_name']} "
          f"({imp['first_date']}..{imp['last_date']}). Raw / vs SPY.")  # fmt: skip
    hdr = f"{'Qualified (UTC)':<20} {'Ins':>3} {'Total':>9} {'Entry':<10} " + " ".join(
        f"{'+' + str(h):>15}" for h in horizons
    )
    print(hdr)
    print("-" * len(hdr))
    warns = []
    for e in events:
        rs = {r["horizon_days"]: r for r in conn.execute(
            "SELECT * FROM event_returns WHERE event_id = ?", (e["id"],))}  # fmt: skip
        cells, entry = [], ""
        for h in horizons:
            r = rs.get(h)
            if r is None:
                cells.append(f"{'-':>15}")
                continue
            entry = r["entry_date"] or entry
            if r["status"] == "ok":
                cells.append(f"{_pct(r['return_raw']) + '/' + _pct(r['return_vs_spy']):>15}")
                warns += [f"{e['qualified_at'][:10]} +{h}: {w}" for w in json.loads(r["warnings"])]
            else:
                cells.append(f"{r['status']:>15}")
        print(f"{e['qualified_at'][:19]:<20} {e['n_insiders']:>3} {_money(e['total_value']):>9} "
              f"{entry or '':<10} " + " ".join(cells))  # fmt: skip
    for w in warns:
        print(f"  warning {w}")
    print(PRICE_NOTE + " Entry = first close after qualified_at. Not investment advice.")
    return 0


def _sample_from_args(cfg, conn, args):
    from .backtest import SampleError, get_or_create_sample, load_sample, make_rule

    if getattr(args, "sample", None):
        s = load_sample(conn, args.sample)
        if not s:
            raise SampleError(f"no sample named {args.sample!r}; create it with --period, "
                              "--random or --all-since")  # fmt: skip
        return s, False

    from .sides import BUY, SELL

    rule = make_rule(
        cfg, period=args.period, random_n=args.random, seed=args.seed, all_since=args.all_since,
        since=args.since,
        min_insiders=args.min_insiders, include=args.include or [], exclude=args.exclude or [],
        side=SELL if getattr(args, "sells", False) else BUY,
    )  # fmt: skip
    return get_or_create_sample(conn, cfg, rule, args.name)


def cmd_prices_needed(args) -> int:
    from .backtest import SampleError, describe_rule, prices_needed
    from .manual_prices import TickerError

    cfg, conn = _setup()
    try:
        sample, created = _sample_from_args(cfg, conn, args)
        need = prices_needed(conn, cfg, sample)
    except (SampleError, TickerError) as ex:
        print(f"ERROR {ex}")
        return 1
    rows = need["rows"]
    state = "saved now" if created else f"saved {sample['created_at']}, reused unchanged"
    print(f"Sample {sample['name']} ({state}): {sample['n_events']} events at {len(rows)} issuers.")
    print(f"  {describe_rule(sample['rule'])}")
    ex = sample["excluded"]
    print("  excluded when drawn (first matching filter): " + (", ".join(f"{k} {v}" for k, v in sorted(ex.items()))
                                       or "none"))  # fmt: skip
    spy = need["spy"]
    if spy:
        print(f"  SPY: imported {spy['first_date']}..{spy['last_date']}")
    else:
        print("  SPY: MISSING. Download SPY (MAX) as SPY.csv too; it is the benchmark.")
    todo = [r for r in rows if r["covered"] < len(r["dates"])]
    done = [r for r in rows if r["covered"] == len(r["dates"])]
    probs = [r for r in todo if r["problem"]]
    print(f"\nTo download: {len(todo)} tickers ({len(probs)} need an override first). "
          f"Already covered: {len(done)}.")  # fmt: skip

    def line(r):
        d = r["dates"]
        dates = ", ".join(d[:6]) + (f" … (+{len(d) - 6})" if len(d) > 6 else "")
        file = (f"{r['file']} {r['first_date']}..{r['last_date']} covers {r['covered']}/{len(d)}"
                if r["file"] else "no file")  # fmt: skip
        print(
            f"  {r['ticker'] or '?':<7} {(r['name'] or str(r['cik']))[:30]:<30} "
            f"{len(d):>2} event{'s' if len(d) != 1 else ' '}: {dates}  [{file}]"
        )
        if r["ticker"] and r["how"] != "today's ticker":
            print(f"          ticker: {r['how']}")
        if r["problem"]:
            print(f"          CIK {r['cik']}: {r['problem']}")

    for r in todo:
        line(r)
    if done and args.show_covered:
        print("\nAlready covered:")
        for r in done:
            line(r)
    print(
        f"\nFetch them from Alpaca: radar prices fetch --sample {sample['name']}, or download "
        "each stock's full history (MAX) as <TICKER>.csv into inbox/prices/ and run: radar "
        f"prices import. Then: radar backtest --sample {sample['name']}"
    )
    return 0


def cmd_backtest(args) -> int:
    from .backtest import (
        SampleError,
        list_samples,
        load_sample,
        reports_dir,
        run_backtest,
        run_breakdowns,
        save_result,
        write_reports,
    )  # fmt: skip

    cfg, conn = _setup()
    if not args.sample:
        rows = list_samples(conn)
        if not rows:
            print("No saved samples. Create one with: radar prices needed --period 2024Q3")
            return 0
        print("Saved samples:")
        for r in rows:
            print(f"  {r['name']:<32} {r['n_events']:>5} events  saved {r['created_at']}")
        return 0
    sample = load_sample(conn, args.sample)
    if not sample:
        print(f"ERROR no sample named {args.sample!r}. Create it with radar prices needed, or "
              "list samples with: radar backtest")  # fmt: skip
        return 1
    if (args.holdout or args.holdout_date) and not args.by:
        print("ERROR --holdout needs at least one --by <category>")
        return 1
    try:
        res = run_backtest(conn, cfg, sample, args.benchmark)
        if args.by:
            run_breakdowns(conn, cfg, res, args.by, holdout=bool(args.holdout or args.holdout_date),
                           holdout_date=args.holdout_date)  # fmt: skip
    except SampleError as ex:
        print(f"ERROR {ex}")
        return 1
    md_path, html_path, md = write_reports(res, reports_dir(cfg))
    rid = save_result(conn, res, md_path, html_path)
    print(md)
    print(f"Saved as backtest result #{rid}. Reports: {md_path} and {html_path}")
    return 0


def _sample_args(p, saved: bool = False) -> None:
    from .backtest import EXCLUSIONS, SELL_EXCLUSIONS

    choices = tuple(dict.fromkeys(EXCLUSIONS + SELL_EXCLUSIONS))
    g = p.add_mutually_exclusive_group(required=True)
    if saved:
        g.add_argument("--sample", help="a saved sample by name")
    g.add_argument("--period", help="all events qualifying in a quarter, e.g. 2024Q3")
    g.add_argument("--random", type=int, help="N random events (needs --seed)")
    g.add_argument("--all-since", type=int, help="all events since a year, e.g. 2016")
    p.add_argument("--seed", type=int, help="random seed for --random")
    p.add_argument("--since", type=int, help="with --random: draw from events since this year")
    p.add_argument("--min-insiders", type=int, default=None, help="default from config (3)")
    p.add_argument(
        "--include",
        action="append",
        choices=choices,
        help="keep events with this flag (default exclusions are in config)",
    )
    p.add_argument(
        "--exclude", action="append", choices=choices, help="also exclude events with this flag"
    )
    p.add_argument("--sells", action="store_true", help="M5: a sample of sell events")
    p.add_argument("--name", help="sample name (default from the definition, e.g. 2024Q3_ins3)")


def cmd_forward_start(args) -> int:
    from .forward import ForwardError, describe, make_rule, start_test

    cfg, conn = _setup()
    try:
        rule = make_rule(cfg, min_total_usd=args.min_total, min_insiders=args.min_insiders,
                         horizon=args.horizon, min_signals=args.min_signals,
                         min_mean=args.min_mean, include=args.include or (),
                         exclude=args.exclude or (), note=args.note or "")  # fmt: skip
        test = start_test(conn, cfg, args.name, rule)
    except ForwardError as ex:
        print(f"ERROR {ex}")
        return 1
    print(f"Forward test {test['name']} frozen at {test['started_at']}: {describe(test['rule'])}")
    print(
        f"Next, after new filings (radar backfill): radar forward run --name {test['name']} --fetch"
    )
    return 0


def cmd_forward_run(args) -> int:
    from .alpaca_prices import AlpacaAuthError, AlpacaClient, fetch_sample
    from .backtest import reports_dir
    from .config import ROOT
    from .forward import (
        evaluate,
        list_tests,
        load_test,
        needs_prices,
        record_signals,
        write_reports,
    )
    from .manual_prices import load_overrides, ticker_context

    cfg, conn = _setup()
    tests = [load_test(conn, args.name)] if args.name else list_tests(conn)
    if not tests or tests[0] is None:
        print(
            "ERROR no such forward test; start one with: radar forward start <name> --min-total N"
        )
        return 1
    for test in tests:
        new = record_signals(conn, test)
        res = evaluate(conn, cfg, test)
        todo = needs_prices(res["rows"], test["rule"]["horizon"])
        if args.fetch and todo:
            _log(f"{test['name']}: fetching closes for {len(todo)} issuer(s) and the benchmarks...")
            client = AlpacaClient.from_config(cfg)
            try:
                ctx = ticker_context(conn, load_overrides(ROOT / cfg["prices"]["overrides"]))
                fetch_sample(conn, cfg, client, {"events": [{"issuer_cik": c} for c in todo]},
                             ctx, refresh=True)  # fmt: skip
            except AlpacaAuthError as ex:
                print(f"ERROR {ex}")
                return 1
            finally:
                client.close()
            res = evaluate(conn, cfg, test)
        md_path, html_path, md = write_reports(res, reports_dir(cfg))
        print(md)
        print(f"{new} new signal(s) recorded. Reports: {md_path} and {html_path}")
        if todo and not args.fetch:
            print(f"{len(todo)} signal(s) not priced yet; add --fetch to get closes from Alpaca.")
    return 0


def cmd_forward_list(args) -> int:
    from .forward import describe, list_tests

    _cfg, conn = _setup()
    tests = list_tests(conn)
    if not tests:
        print("No forward tests. Start one with: radar forward start <name> --min-total N")
    for t in tests:
        n = conn.execute("SELECT COUNT(*) FROM forward_signals WHERE test_name = ?",
                         (t["name"],)).fetchone()[0]  # fmt: skip
        print(f"{t['name']}: started {t['started_at']}, {n} signal(s). {describe(t['rule'])}")
    return 0


# ---------------------------------------------------------------- M3: live jobs


def _sender(side=None):
    from .alerts import Telegram
    from .sides import BUY, SELL

    side = side or BUY
    tg = Telegram.from_env(side)
    if tg is None:
        names = ("TELEGRAM_SELL_BOT_TOKEN" if side is SELL
                 else "TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID")  # fmt: skip
        _log(f"{names} not set: {side.name} alerts are printed, not sent (dry run)")
    return tg.send if tg else None


def _live_job(job: str, body) -> int:
    """Run one live job: record it in runs, never lose a failure, send health alerts."""
    import traceback

    from . import alerts, live

    cfg, conn = _setup()
    client = SecClient.from_config(cfg)
    send = _sender()
    run_id = store.start_run(conn, job)
    counts = live.new_counts()
    status, error = "ok", None
    try:
        body(cfg, conn, client, counts, send)
    except SecBlocked as ex:
        status, error = "blocked", str(ex)
    except KeyboardInterrupt:
        status, error = "interrupted", "KeyboardInterrupt"
    except Exception as ex:  # noqa: BLE001 - recorded in runs, alerted, exit code 1
        traceback.print_exc()
        status, error = "error", repr(ex)
    finally:
        client.close()
    counts["sec_requests"] = client.requests
    store.finish_run(conn, run_id, status, counts, error)
    run = {"job": job, "status": status, "error": error, "counts": counts}
    try:
        sent = alerts.send_health(conn, cfg, send, run=run, log=_log)
        if sent:
            _log(f"health alerts: {', '.join(sent)}")
    except Exception as ex:  # noqa: BLE001 - must not hide the run's own result
        _log(f"health check failed: {ex!r}")
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    print(f"{job} {status}" + (f": {error}" if error else ""))
    print(json.dumps(counts, indent=1, default=str))
    return 0 if status == "ok" else 1


def _detect_and_alert(cfg, conn, client, counts, send, args, force=False) -> None:
    """Buy detection and alerts, then (M5 Part D) sell detection and alerts to the sell bot."""
    from . import alerts, live
    from .sides import SELL

    since = (date.today() - timedelta(days=cfg["live"]["issuer_data_days"])).isoformat()
    if force or live.needs_detection(counts):
        counts["detection"] = run_detection(conn, cfg, client, _log, fetch_since=since)
    if not args.no_alerts:
        counts["alerts"] = alerts.process_events(conn, cfg, send, log=_log)
    if force or live.needs_detection(counts, "sell"):
        counts["sell_detection"] = run_detection(conn, cfg, client, _log, fetch_since=since,
                                                 side=SELL)  # fmt: skip
    if not args.no_alerts:
        counts["sell_alerts"] = alerts.process_events(conn, cfg, _sender(SELL), log=_log, side=SELL)


def cmd_poll(args) -> int:
    from . import live

    def body(cfg, conn, client, counts, send):
        lc = cfg["live"]
        todo = live.poll_feed(conn, client, counts, args.max_pages or lc["feed_max_pages"],
                              lc["feed_overlap_pages"])  # fmt: skip
        _log(f"feed: {counts['pages']} page(s), {counts['feed_filings']} Form 4/4A filings, "
             f"{len(todo)} new")  # fmt: skip
        live.fetch_filings(conn, client, todo, "feed", counts, _log)
        _detect_and_alert(cfg, conn, client, counts, send, args, force=args.detect)

    return _live_job("poll", body)


def cmd_reconcile(args) -> int:
    from . import live

    def body(cfg, conn, client, counts, send):
        n = refresh_ticker_map(conn, client, cfg)
        if n:
            _log(f"ticker map: {n} issuers")
        lookback = args.lookback or cfg["live"]["reconcile_lookback_days"]
        counts["days"] = live.reconcile(conn, client, counts, lookback, log=_log)
        _detect_and_alert(cfg, conn, client, counts, send, args)

    return _live_job("reconcile", body)


def cmd_digest(args) -> int:
    from .alerts import send_digest
    from .sides import SELL

    cfg, conn = _setup()
    status = send_digest(conn, cfg, _sender(), force=args.force, log=_log)
    print("digest: " + (status or "not due (sent today, or before the local digest hour)"))
    sell_status = None
    if cfg["sell_alerts"].get("digest", True):
        sell_status = send_digest(conn, cfg, _sender(SELL), force=args.force, log=_log, side=SELL)
        print("sells digest: " + (sell_status or "not due"))
    return 1 if "failed" in (status, sell_status) else 0


def cmd_alerts_test(args) -> int:
    from .alerts import AlertError, Telegram
    from .sides import BUY, SELL

    load_env()
    sells = getattr(args, "sells", False)
    tg = Telegram.from_env(SELL if sells else BUY)
    if tg is None:
        names = ("TELEGRAM_SELL_BOT_TOKEN (and TELEGRAM_SELL_CHAT_ID or TELEGRAM_CHAT_ID)" if sells
                 else "TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID")  # fmt: skip
        print(f"Set {names} (.env locally, GitHub Secrets in Actions).")
        return 1
    try:
        what = "Sell alerts" if sells else "Alerts"
        tg.send(f"✅ Insider Radar: test message. {what} will arrive in this chat.")
    except AlertError as e:
        print(f"Failed: {e}")
        return 1
    print("Sent.")
    return 0


def cmd_alerts_list(args) -> int:
    from .alerts import strip_tags

    _cfg, conn = _setup()
    since = (datetime.now() - timedelta(days=args.days)).strftime("%Y-%m-%d")
    rows = conn.execute(
        """SELECT a.*, i.ticker FROM alerts a LEFT JOIN issuers i ON i.cik = a.issuer_cik
           WHERE a.created_at >= ? AND (? OR a.kind != 'baseline') ORDER BY a.id""",
        (since, args.all),
    ).fetchall()
    for r in rows:
        print(f"{r['created_at']} {r['side']:<4} {r['kind']:<8} {r['status']:<8} {r['ticker'] or '':<6} "
              f"{r['labels'] or ''} {r['n_insiders'] or ''} {_money(r['total_value']) if r['total_value'] else ''}"
              f"{'  ' + r['error'] if r['error'] else ''}")  # fmt: skip
        if args.text and r["message"]:
            print("    " + strip_tags(r["message"]).replace("\n", "\n    "))
    print(f"{len(rows)} alert row(s) since {since}.")
    return 0


def cmd_live_export(args) -> int:
    from pathlib import Path

    from .livedb import export

    load_env()
    cfg = load_config()
    src, dst = db_path(), Path(args.out)
    if src.resolve() == dst.resolve():
        print("--out must differ from the full database")
        return 1
    res = export(src, dst, args.days or cfg["live"]["keep_days"])
    print(json.dumps(res, indent=1))
    return 0


def cmd_live_prune(args) -> int:
    from .livedb import finish, prune

    cfg, conn = _setup()
    res = prune(conn, args.days or cfg["live"]["keep_days"])
    finish(conn)
    print(json.dumps(res, indent=1))
    return 0


def cmd_live_sale_notes(args) -> int:
    """M5 Part D, once before sells go live: fill sale notes in the live database."""
    import sqlite3

    from . import live

    cfg, conn = _setup()
    src = sqlite3.connect(f"file:{args.source}?mode=ro", uri=True) if args.source else None
    client = None if args.no_fetch else SecClient.from_config(cfg)
    try:
        res = live.fill_sale_notes(conn, client, args.days, src, _log)
    finally:
        if client:
            res_requests = client.requests
            client.close()
    if client:
        res["sec_requests"] = res_requests
    print(json.dumps(res, indent=1))
    return 0


def cmd_live_pack(args) -> int:
    from pathlib import Path

    from .livedb import gzip_file

    conn = store.connect(db_path())
    check = conn.execute("PRAGMA quick_check").fetchone()[0]
    if check != "ok":
        print(f"database check failed, not packed: {check}")
        return 1
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.execute("PRAGMA journal_mode=DELETE")
    conn.close()
    n = gzip_file(db_path(), Path(args.out))
    print(f"{args.out}: {n / 1e6:.1f} MB")
    return 0


def cmd_live_unpack(args) -> int:
    from pathlib import Path

    from .livedb import gunzip_file

    dst = db_path()
    dst.parent.mkdir(parents=True, exist_ok=True)
    n = gunzip_file(Path(args.src), dst)
    print(f"{dst}: {n / 1e6:.1f} MB")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="radar", description="Insider buy radar (SEC Form 4)")
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("backfill", help="fetch Form 4/4A from the daily indexes")
    b.add_argument("--days", type=int, default=7, help="calendar days back, including today")
    b.add_argument("--limit", type=int, default=0, help="max filings to fetch (testing)")
    b.set_defaults(func=cmd_backfill)
    h = sub.add_parser("history", help="load the SEC quarterly insider data sets (resumable)")
    h.add_argument("--from", dest="from_year", type=int, default=0, help="first year (2016)")
    h.add_argument("--to", default=None, help="last quarter, e.g. 2026q3 (default: newest)")
    h.add_argument(
        "--no-fetch", action="store_true", help="load and detect only; no times or issuer data"
    )
    h.add_argument(
        "--sales", action="store_true", help="M5: also load sale filings and detect sell events"
    )
    h.set_defaults(func=cmd_history)
    d = sub.add_parser("detect", help="re-run buy-event detection on stored data")
    d.add_argument("--offline", action="store_true", help="don't fetch issuer data")
    d.add_argument("--side", choices=("buy", "sell"), default="buy", help="M5: sell events")
    d.set_defaults(func=cmd_detect)
    for name, noun, func, hlp in (
        ("events", "buy", cmd_events, "print a ranked buy-event table"),
        ("sells", "sale", cmd_sells, "M5: print a ranked sell-event table"),
    ):
        c = sub.add_parser(name, help=hlp)
        c.add_argument("--days", type=int, default=30, help=f"events with a {noun} in the last N days")
        c.add_argument("--limit", type=int, default=50)
        c.add_argument("--min-insiders", type=int, default=1, help="e.g. 3 for clusters only")
        c.add_argument("--min-total", type=float, default=0, help="minimum total $")
        c.add_argument("--detail", action="store_true", help="show members, score and links")
        c.add_argument("--summary", action="store_true", help="counts by size band and insiders")
        c.add_argument("--historical", action="store_true", help="include historical (data set) events")
        c.set_defaults(func=func)
    pr = sub.add_parser("prices", help="price CSVs, the Alpaca probe, and returns")
    psub = pr.add_subparsers(dest="prices_cmd", required=True)
    pi = psub.add_parser("import", help="import <TICKER>.csv files and SPY.csv from the inbox")
    pi.add_argument("--dir", default=None, help="folder (default: inbox/prices)")
    pi.set_defaults(func=cmd_prices_import)
    pl = psub.add_parser("list", help="active imports and how many events each prices")
    pl.add_argument("--horizon", type=int, default=20, help="horizon for the counts")
    pl.set_defaults(func=cmd_prices_list)
    prr = psub.add_parser("returns", help="one ticker's events and returns (for spot checks)")
    prr.add_argument("ticker")
    prr.set_defaults(func=cmd_prices_returns)
    pp = psub.add_parser("probe", help="fetch a few tickers from Alpaca and check coverage")
    pp.add_argument(
        "tickers",
        nargs="*",
        help="tickers, optionally TICKER@YYYY-MM-DD for asof (default: a test set)",
    )
    pp.set_defaults(func=cmd_prices_probe)
    pf = psub.add_parser("fetch", help="fetch a sample's daily closes from Alpaca (resumable)")
    _sample_args(pf, saved=True)
    pf.add_argument("--refresh", action="store_true", help="fetch again even if fetched recently")
    pf.add_argument("--limit", type=int, default=0, help="max issuers this run (testing)")
    pf.set_defaults(func=cmd_prices_fetch)
    pn = psub.add_parser("needed", help="choose and save a sample; list the CSVs to download")
    _sample_args(pn)
    pn.add_argument("--show-covered", action="store_true", help="also list covered tickers")
    pn.set_defaults(func=cmd_prices_needed)
    bt = sub.add_parser("backtest", help="returns of a saved sample; writes reports/")
    bt.add_argument("--sample", default=None, help="sample name (omit to list saved samples)")
    from .categories import CATEGORIES, SELL_CATEGORIES

    bt.add_argument(
        "--by",
        action="append",
        choices=tuple(dict.fromkeys(CATEGORIES + SELL_CATEGORIES)),
        help="break returns down by a category (repeat for several)",
    )
    bt.add_argument(
        "--holdout",
        action="store_true",
        help="test each breakdown's pattern: earlier 2/3 finds it, later 1/3 confirms",
    )
    bt.add_argument(
        "--holdout-date",
        default=None,
        help="with --by: split at this date (YYYY-MM-DD) instead of 2/3 of events",
    )
    bt.add_argument(
        "--benchmark",
        default=None,
        type=str.upper,
        help="compare against this benchmark instead of SPY (one of "
        "backtest.compare_benchmarks, e.g. IWM); report gets a _vsIWM suffix",
    )
    bt.set_defaults(func=cmd_backtest)
    fw = sub.add_parser("forward", help="forward tests: a frozen rule tested on new filings")
    fsub = fw.add_subparsers(dest="forward_cmd", required=True)
    fs = fsub.add_parser("start", help="freeze a rule now; only later signals count")
    fs.add_argument("name")
    fs.add_argument("--min-total", type=float, required=True, help="minimum public total $")
    fs.add_argument("--min-insiders", type=int, default=1)
    fs.add_argument("--horizon", type=int, default=5, help="trading days held (5/20/60/120)")
    fs.add_argument("--min-signals", type=int, default=50, help="priced signals before a verdict")
    fs.add_argument(
        "--min-mean",
        type=float,
        default=0.005,
        help="mean vs SPY needed to pass (0.005 = +0.5%%, a cost allowance)",
    )
    from .backtest import EXCLUSIONS

    fs.add_argument("--include", action="append", choices=EXCLUSIONS)
    fs.add_argument("--exclude", action="append", choices=EXCLUSIONS)
    fs.add_argument("--note", default=None, help="text shown in the report (e.g. the backtest)")
    fs.set_defaults(func=cmd_forward_start)
    fr = fsub.add_parser("run", help="record new signals, compute returns, write reports/")
    fr.add_argument("--name", default=None, help="one test (default: all)")
    fr.add_argument("--fetch", action="store_true", help="fetch missing closes from Alpaca")
    fr.set_defaults(func=cmd_forward_run)
    fl = fsub.add_parser("list", help="forward tests and their signal counts")
    fl.set_defaults(func=cmd_forward_list)
    t = sub.add_parser("tickers", help="refresh the SEC ticker map now")
    t.set_defaults(func=cmd_tickers)
    po = sub.add_parser("poll", help="M3: fetch new filings from the live feed, detect, alert")
    po.add_argument("--max-pages", type=int, default=0, help="feed pages at most (default: config)")
    po.add_argument("--detect", action="store_true", help="re-run detection even with no new buys")
    po.add_argument("--no-alerts", action="store_true")
    po.set_defaults(func=cmd_poll)
    rc = sub.add_parser("reconcile", help="M3: compare with the daily indexes, fetch misses")
    rc.add_argument("--lookback", type=int, default=0, help="days back (default: config)")
    rc.add_argument("--no-alerts", action="store_true")
    rc.set_defaults(func=cmd_reconcile)
    dg = sub.add_parser("digest", help="M3: send the daily digest if due")
    dg.add_argument("--force", action="store_true", help="send now even if not due")
    dg.set_defaults(func=cmd_digest)
    al = sub.add_parser("alerts", help="M3: Telegram test message and alert log")
    asub = al.add_subparsers(dest="alerts_cmd", required=True)
    at = asub.add_parser("test", help="send a test message")
    at.add_argument("--sells", action="store_true", help="M5: test the sell bot")
    at.set_defaults(func=cmd_alerts_test)
    alst = asub.add_parser("list", help="alerts sent, dry-run or failed")
    alst.add_argument("--days", type=int, default=7)
    alst.add_argument("--all", action="store_true", help="include silent baselines")
    alst.add_argument("--text", action="store_true", help="show message text")
    alst.set_defaults(func=cmd_alerts_list)
    lv = sub.add_parser("live", help="M3: the slim live database (data branch)")
    lsub = lv.add_subparsers(dest="live_cmd", required=True)
    le = lsub.add_parser("export", help="build the slim database from the full one (no prices)")
    le.add_argument("--out", required=True)
    le.add_argument("--days", type=int, default=0, help="days kept (default: config)")
    le.set_defaults(func=cmd_live_export)
    lp = lsub.add_parser("prune", help="drop data older than the kept days, then vacuum")
    lp.add_argument("--days", type=int, default=0)
    lp.set_defaults(func=cmd_live_prune)
    ls_ = lsub.add_parser("sale-notes", help="M5: fill sale notes on older sale lines (once)")
    ls_.add_argument("--days", type=int, default=45, help="re-fetch filings this recent")
    ls_.add_argument("--source", help="full database to copy notes from first")
    ls_.add_argument("--no-fetch", action="store_true", help="copy only, no SEC requests")
    ls_.set_defaults(func=cmd_live_sale_notes)
    lk = lsub.add_parser("pack", help="gzip the database (RADAR_DB) for the data branch")
    lk.add_argument("--out", required=True)
    lk.set_defaults(func=cmd_live_pack)
    lu = lsub.add_parser("unpack", help="gunzip a packed database into RADAR_DB")
    lu.add_argument("--src", required=True)
    lu.set_defaults(func=cmd_live_unpack)
    args = p.parse_args(argv)
    try:
        return args.func(args)
    except BrokenPipeError:  # output piped into head/grep that closed early
        sys.stderr.close()
        return 0


if __name__ == "__main__":
    sys.exit(main())
