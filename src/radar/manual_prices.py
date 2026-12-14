"""Manual price CSVs (M2 Part B): import, and returns per buy event.

CSVs are supplied by the user in inbox/prices/. Downloaded prices come only from Alpaca
(alpaca_prices.py, approved 2026-12-07).
Price basis rule: returns use only CSV closes (price-only, no dividends). CSV prices are never
compared with Form 4 prices and never used in the score or the market-cap estimate.
"""

import csv
import hashlib
import io
import itertools
import json
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

import yaml

from .config import ROOT
from .form4 import ET_ZONE
from .store import now

PRICE_NOTE = "Returns are price-only: split-adjusted closes (CSV or Alpaca), dividends not included."
OVERRIDES_HINT = "config/ticker_overrides.yaml"


class PriceFileError(ValueError):
    """The CSV can't be read. Nothing from it is imported."""


class TickerError(ValueError):
    """The file name's ticker can't be mapped to exactly one issuer."""


@dataclass
class PriceFile:
    file_name: str
    sha256: str
    fmt: str  # nasdaq | generic
    rows: list[tuple[str, float]]  # (ISO date, close), sorted
    jumps: list[tuple[str, float]] = field(default_factory=list)  # (date, one-day change)

    @property
    def first_date(self) -> str:
        return self.rows[0][0]

    @property
    def last_date(self) -> str:
        return self.rows[-1][0]


def prices_cfg(cfg: dict) -> dict:
    return cfg["prices"]


def normalize_ticker(t: str) -> str:
    """BRK-B, BRK/B and brk.b all become BRK.B."""
    return t.strip().upper().replace("-", ".").replace("/", ".")


def ticker_from_name(path: Path) -> str:
    return normalize_ticker(path.stem)


# ---------------------------------------------------------------- CSV parsing


def _parse_close(raw: str) -> float:
    s = raw.strip().replace("$", "").replace(",", "").strip()
    v = float(s)  # ValueError on junk
    if not v > 0:
        raise ValueError("close must be > 0")
    return v


def parse_price_csv(data: bytes, file_name: str, cfg: dict) -> PriceFile:
    """Read a price CSV. Formats: nasdaq.com (Date, Close/Last, Volume, Open, High, Low; $ signs;
    MM/DD/YYYY) or generic (a Date column and a Close column; ISO or US dates). Any bad row
    fails the whole file."""

    def fail(msg: str) -> PriceFileError:
        return PriceFileError(f"{file_name}: {msg}")

    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise fail("not a text CSV (can't decode as UTF-8)") from None
    try:
        rows = [r for r in csv.reader(io.StringIO(text)) if any(c.strip() for c in r)]
    except csv.Error as ex:
        raise fail(f"not a valid CSV ({ex})") from None
    if not rows:
        raise fail("empty file")
    header = [h.strip().lower() for h in rows[0]]
    expected = (
        "expected the nasdaq.com format (Date, Close/Last, Volume, Open, High, Low) "
        "or a Date and a Close column"
    )
    if "date" not in header:
        raise fail(f"no Date column in the header {rows[0]}; {expected}")
    if "close/last" in header:
        fmt, ci = "nasdaq", header.index("close/last")
    elif "close" in header:
        fmt, ci = "generic", header.index("close")
    else:
        raise fail(f"no Close/Last or Close column in the header {rows[0]}; {expected}")
    di = header.index("date")

    date_fmt = None
    seen: dict[str, float] = {}
    for n, r in enumerate(rows[1:], start=2):
        if len(r) != len(header):
            raise fail(f"line {n}: {len(r)} columns, header has {len(header)}")
        raw_date = r[di].strip()
        if date_fmt is None:
            date_fmt = "%m/%d/%Y" if "/" in raw_date else "%Y-%m-%d"
        try:
            d = datetime.strptime(raw_date, date_fmt).date().isoformat()
        except ValueError:
            raise fail(f"line {n}: date {raw_date!r} doesn't match {date_fmt}") from None
        try:
            close = _parse_close(r[ci])
        except ValueError:
            raise fail(f"line {n}: close {r[ci]!r} is not a positive number") from None
        if d in seen:
            raise fail(f"line {n}: date {d} appears twice")
        seen[d] = close
    if not seen:
        raise fail("no price rows after the header")

    out = sorted(seen.items())
    return PriceFile(file_name, hashlib.sha256(data).hexdigest(), fmt, out, find_jumps(out, cfg))


def find_jumps(rows: list[tuple[str, float]], cfg: dict) -> list[tuple[str, float]]:
    """One-day close changes past the warning limits (a possible unadjusted split)."""
    pc = prices_cfg(cfg)
    jumps = []
    for (_, c0), (d1, c1) in itertools.pairwise(rows):
        ch = c1 / c0 - 1
        if ch >= pc["jump_warn_up"] or ch <= pc["jump_warn_down"]:
            jumps.append((d1, round(ch, 4)))
    return jumps


# ---------------------------------------------------------------- ticker → CIK


def load_overrides(path: Path) -> dict[str, int]:
    if not path.exists():
        return {}
    try:
        raw = yaml.safe_load(path.read_text()) or {}
    except yaml.YAMLError as ex:
        raise TickerError(f"{path.name}: not valid YAML ({ex})") from None
    if not isinstance(raw, dict):
        raise TickerError(f"{path.name}: expected lines like 'ACME: 1234567' (ticker: CIK)")
    out = {}
    for k, v in raw.items():
        try:
            out[normalize_ticker(str(k))] = int(v)
        except (TypeError, ValueError):
            raise TickerError(f"{path.name}: {k}: {v!r} is not a CIK number") from None
    return out


@dataclass
class TickerContext:
    overrides: dict[str, int]
    today: dict[str, set[int]]  # ticker in today's SEC ticker map → CIKs
    past: dict[str, dict[int, tuple[str, str]]]  # ticker in filings → CIK → (first, last) date
    issuers: dict[int, dict]


def ticker_context(conn, overrides: dict[str, int]) -> TickerContext:
    issuers = {r["cik"]: dict(r) for r in conn.execute(
        "SELECT cik, ticker, name, in_ticker_map FROM issuers"
    )}  # fmt: skip
    today: dict[str, set[int]] = {}
    for cik, r in issuers.items():
        if r["in_ticker_map"] and r["ticker"]:
            today.setdefault(normalize_ticker(r["ticker"]), set()).add(cik)
    past: dict[str, dict[int, tuple[str, str]]] = {}
    rows = conn.execute(
        """SELECT ticker_at_filing AS tk, issuer_cik, MIN(txn_date) AS d0, MAX(txn_date) AS d1
           FROM transactions WHERE ticker_at_filing IS NOT NULL AND issuer_cik IS NOT NULL
           GROUP BY ticker_at_filing, issuer_cik"""
    )
    for r in rows:
        t = normalize_ticker(r["tk"])
        if not t:
            continue
        cur = past.setdefault(t, {}).get(r["issuer_cik"])
        d0, d1 = r["d0"] or "", r["d1"] or ""
        if cur:
            d0, d1 = min(cur[0], d0), max(cur[1], d1)
        past[t][r["issuer_cik"]] = (d0, d1)
    return TickerContext(overrides, today, past, issuers)


def _ambiguous(ticker: str, cands, ctx: TickerContext, why: str, hint: str) -> TickerError:
    past = ctx.past.get(ticker, {})
    lines = []
    for cik in sorted(cands):
        i = ctx.issuers.get(cik, {})
        used = f", in filings {past[cik][0]}–{past[cik][1]}" if cik in past else ""
        now_t = i.get("ticker") if i.get("in_ticker_map") else "not listed today"
        lines.append(f"  CIK {cik} {i.get('name') or '?'} (today: {now_t}{used})")
    return TickerError(
        f"{ticker}: ambiguous, used by {len(cands)} issuers{why}:\n" + "\n".join(lines)
        + f"\n  Pick the company this file belongs to: {hint}."
    )  # fmt: skip


def resolve_ticker(
    ticker: str, ctx: TickerContext, file_last_date: str | None = None, current_days: int = 30
) -> tuple[int, str | None]:
    """(issuer CIK, note) for a file's ticker.

    1. config/ticker_overrides.yaml wins.
    2. A ticker in today's SEC ticker map means that issuer, if the file is current (ends
       within `current_days` of today). Other issuers that wrote the same ticker in old
       filings (a reused ticker, or a typo) are only named in the note. A stale file for a
       ticker that another issuer used is ambiguous: it may be a delisted company's history.
    3. Otherwise the tickers written in stored filings: one delisted issuer is accepted. An
       issuer that trades under another ticker today is a "ticker changed" error."""
    hint = f"add '{ticker}: <CIK>' to {OVERRIDES_HINT}"
    if ticker in ctx.overrides:
        cik = ctx.overrides[ticker]
        if cik not in ctx.issuers:
            raise TickerError(
                f"{ticker}: {OVERRIDES_HINT} maps it to CIK {cik}, which is not in the database"
            )
        return cik, f"mapped by {OVERRIDES_HINT}"
    today = ctx.today.get(ticker, set())
    past = ctx.past.get(ticker, {})
    if len(today) > 1:
        raise _ambiguous(ticker, today, ctx, " in today's ticker map", hint)
    if today:
        (cik,) = today
        others = sorted(set(past) - today)
        if not others:
            return cik, None
        current = (
            file_last_date is None
            or file_last_date >= (date.today() - timedelta(days=current_days)).isoformat()
        )
        if not current:
            raise _ambiguous(
                ticker, {cik, *others}, ctx, f" and the file ends {file_last_date}", hint
            )
        names = ", ".join(f"{ctx.issuers.get(o, {}).get('name') or o} (CIK {o})" for o in others)
        return cik, f"today's ticker map; also written in old filings of {names}"
    if not past:
        raise TickerError(
            f"{ticker}: no issuer has this ticker in the SEC ticker map or in stored Form 4 "
            f"filings. If the file is a company's history under another ticker, {hint}."
        )
    if len(past) > 1:
        raise _ambiguous(ticker, set(past), ctx, " in filings", hint)
    ((cik, (d0, d1)),) = past.items()
    i = ctx.issuers.get(cik, {})
    if i.get("in_ticker_map") and i.get("ticker"):
        raise TickerError(
            f"{ticker}: ticker changed. {i.get('name')} (CIK {cik}) used {ticker} in filings "
            f"{d0}–{d1} but trades as {i['ticker']} today, and today's {ticker} may be another "
            f"security. Rename the file to {normalize_ticker(i['ticker'])}.csv, or if it really "
            f"is this company's history, {hint}."
        )
    return cik, f"not listed today; ticker from its filings {d0}–{d1}"


# ---------------------------------------------------------------- import


def _active_import(conn, cik: int | None):
    if cik is None:
        return conn.execute(
            "SELECT * FROM price_imports WHERE replaced_by IS NULL AND is_benchmark = 1"
        ).fetchone()
    return conn.execute(
        "SELECT * FROM price_imports WHERE replaced_by IS NULL AND issuer_cik = ?", (cik,)
    ).fetchone()


def import_file(conn, cfg: dict, path: Path, ctx: TickerContext) -> dict:
    """Import one CSV. Returns a result dict; raises PriceFileError / TickerError (nothing
    written). A different file for the same issuer (or the benchmark) replaces the active
    import unless it ends earlier; the old import record stays, its prices are removed."""
    ticker = ticker_from_name(path)
    pf = parse_price_csv(path.read_bytes(), path.name, cfg)
    bench = ticker == normalize_ticker(prices_cfg(cfg)["benchmark"])
    cik, note = (
        (None, None)
        if bench
        else resolve_ticker(ticker, ctx, pf.last_date, prices_cfg(cfg)["current_file_days"])
    )
    res = {"file": path.name, "ticker": ticker, "cik": cik, "benchmark": bench, "note": note,
           "first_date": pf.first_date, "last_date": pf.last_date, "rows": len(pf.rows),
           "format": pf.fmt, "jumps": pf.jumps}  # fmt: skip
    active = _active_import(conn, cik)
    if active and active["sha256"] == pf.sha256:
        return {**res, "status": "unchanged", "import_id": active["id"]}
    alpaca = active and active["file_format"] == "alpaca"
    if active and (pf.last_date < active["last_date"]
                   or (alpaca and pf.last_date == active["last_date"])):  # fmt: skip
        return {**res, "status": "older", "import_id": active["id"],
                "active_file": active["file_name"], "active_last_date": active["last_date"]}  # fmt: skip
    new_id = save_import(conn, ticker, cik, path.name, pf.sha256, pf.fmt, pf.rows,
                         {"jumps": pf.jumps}, active)  # fmt: skip
    status = "replaced" if active else "imported"
    return {**res, "status": status, "import_id": new_id,
            "replaced_id": active["id"] if active else None}  # fmt: skip


def save_import(conn, ticker: str, cik: int | None, file_name: str, sha256: str, fmt: str,
                rows: list[tuple[str, float]], warnings: dict, active=None,
                kind: int | None = None) -> int:  # fmt: skip
    """Store a price series as the active import of an issuer (cik None = the benchmark). The
    previous active import, if given, keeps its record with replaced_by; its prices go.
    `kind` sets is_benchmark (default: 1 without a CIK, else 0; COMPARE_BENCHMARK for IWM)."""
    kind = int(cik is None) if kind is None else kind
    with conn:
        cur = conn.execute(
            """INSERT INTO price_imports(ticker, issuer_cik, is_benchmark, file_name, sha256,
               file_format, first_date, last_date, rows, warnings, imported_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (ticker, cik, kind, file_name, sha256, fmt, rows[0][0], rows[-1][0],
             len(rows), json.dumps(warnings), now()),
        )  # fmt: skip
        new_id = cur.lastrowid
        conn.executemany(
            "INSERT INTO manual_prices(import_id, ticker, date, close) VALUES (?,?,?,?)",
            [(new_id, ticker, d, c) for d, c in rows],
        )
        if active:
            conn.execute(
                "UPDATE price_imports SET replaced_by = ? WHERE id = ?", (new_id, active["id"])
            )
            conn.execute("DELETE FROM manual_prices WHERE import_id = ?", (active["id"],))
    return new_id


def active_import(conn, cik: int | None):
    """The active import of an issuer, or of the benchmark (cik None)."""
    return _active_import(conn, cik)


COMPARE_BENCHMARK = 2  # price_imports.is_benchmark of a comparison benchmark (e.g. IWM)


def compare_benchmarks(cfg: dict) -> list[str]:
    """backtest.compare_benchmarks (not in `prices:`, so saved samples' settings hash stays)."""
    return [normalize_ticker(t) for t in cfg.get("backtest", {}).get("compare_benchmarks") or []]


def active_compare_import(conn, symbol: str):
    """The active import of a comparison benchmark (not used for stored returns)."""
    return conn.execute(
        "SELECT * FROM price_imports WHERE replaced_by IS NULL AND is_benchmark = ? AND ticker = ?",
        (COMPARE_BENCHMARK, symbol),
    ).fetchone()


def inbox_dir(cfg: dict) -> Path:
    p = Path(prices_cfg(cfg)["inbox"])
    return p if p.is_absolute() else ROOT / p


def import_inbox(conn, cfg: dict, inbox: Path | None = None, overrides_path=None) -> dict:
    """Import every *.csv in the inbox, then recompute returns where prices changed."""
    inbox = inbox or inbox_dir(cfg)
    ov_path = Path(overrides_path or ROOT / prices_cfg(cfg)["overrides"])
    ctx = ticker_context(conn, load_overrides(ov_path))
    files = sorted(p for p in inbox.glob("*") if p.suffix.lower() == ".csv")
    results, errors = [], []
    for path in files:
        try:
            results.append(import_file(conn, cfg, path, ctx))
        except (PriceFileError, TickerError) as ex:
            errors.append({"file": path.name, "error": str(ex)})
    changed = [r for r in results if r["status"] in ("imported", "replaced")]
    if any(r["benchmark"] for r in changed):
        returns = refresh_returns(conn, cfg)
        from .categories import assign_categories
        from .sides import SIDES

        for side in SIDES:
            assign_categories(conn, cfg, side)  # market mood reads the SPY closes
    elif changed:
        returns = refresh_returns(conn, cfg, {r["cik"] for r in changed})
    else:
        returns = None
    return {"files": len(files), "results": results, "errors": errors, "returns": returns}


# ---------------------------------------------------------------- returns


def is_early_close(d: date) -> bool:
    """Days treated as 13:00 ET closes: the day after Thanksgiving, Dec 24 and Jul 3.
    Conservative: on a normal 16:00 day this only delays an entry to the next close."""
    if d.month == 11 and d.weekday() == 4 and 23 <= d.day <= 29:
        return True
    return (d.month, d.day) in ((12, 24), (7, 3))


def close_time_utc(d: date, cfg: dict) -> datetime:
    pc = prices_cfg(cfg)
    hhmm = pc["early_close_time_et"] if is_early_close(d) else pc["close_time_et"]
    h, m = (int(x) for x in hhmm.split(":"))
    return datetime.combine(d, time(h, m), tzinfo=ET_ZONE).astimezone(UTC)


def _utc(s: str) -> datetime:
    return datetime.fromisoformat(s).astimezone(UTC)


def compute_event_returns(
    qualified_at: str,
    prices: list[tuple[str, float]],
    spy: dict[str, float] | None,
    cfg: dict,
    jumps: list[tuple[str, float]] = (),
) -> list[dict]:
    """One row per horizon. Entry is the first CSV close strictly after qualified_at; exit is
    the close h trading days (CSV rows) later. not_covered: the event's ET date is before the
    file's first date. pending: entry or exit not in the file yet."""
    pc = prices_cfg(cfg)
    horizons = pc["horizons_days"]
    q = _utc(qualified_at)
    q_et_date = q.astimezone(ET_ZONE).date().isoformat()
    if q_et_date < prices[0][0]:
        return [{"horizon_days": h, "status": "not_covered"} for h in horizons]
    entry = next(
        (i for i, (d, _) in enumerate(prices) if close_time_utc(date.fromisoformat(d), cfg) > q),
        None,
    )
    if entry is None:
        return [{"horizon_days": h, "status": "pending"} for h in horizons]
    e_date, e_close = prices[entry]
    base_warn = []
    gap = (date.fromisoformat(e_date) - date.fromisoformat(q_et_date)).days
    if gap > pc["entry_gap_warn_days"]:
        base_warn.append(f"entry {gap} days after qualifying")
    out = []
    for h in horizons:
        row = {"horizon_days": h, "entry_date": e_date, "entry_close": e_close}
        j = entry + h
        if j >= len(prices):
            out.append({**row, "status": "pending"})
            continue
        x_date, x_close = prices[j]
        warn = list(base_warn)
        warn += [f"{d}: {ch:+.0%} in one day (split?)" for d, ch in jumps if e_date < d <= x_date]
        raw = x_close / e_close - 1
        spy_ret = vs = None
        if spy and e_date in spy and x_date in spy:
            spy_ret = spy[x_date] / spy[e_date] - 1
            vs = raw - spy_ret
        elif spy:
            warn.append("no SPY close for these dates")
        out.append({**row, "status": "ok", "exit_date": x_date, "exit_close": x_close,
                    "return_raw": raw, "spy_return": spy_ret, "return_vs_spy": vs,
                    "warnings": warn})  # fmt: skip
    return out


def has_imports(conn) -> bool:
    return conn.execute("SELECT 1 FROM price_imports LIMIT 1").fetchone() is not None


def _prices(conn, import_id: int) -> list[tuple[str, float]]:
    return [
        (r["date"], r["close"])
        for r in conn.execute(
            "SELECT date, close FROM manual_prices WHERE import_id = ? ORDER BY date", (import_id,)
        )
    ]


def refresh_returns(conn, cfg: dict, ciks: set[int] | None = None, sides=None) -> dict:
    """Recompute returns for issuers with an active price import (all, or only `ciks`): buy
    events in event_returns and sell events (M5) in sell_event_returns, or only `sides`.
    Rows for events that no longer exist are removed."""
    from .sides import SIDES

    counts = {"events": 0, "ok": 0, "pending": 0, "not_covered": 0, "no_spy": 0}
    for side in sides or SIDES:
        for k, v in _refresh_side(conn, cfg, ciks, side).items():
            counts[k] += v
    return counts


def _refresh_side(conn, cfg: dict, ciks: set[int] | None, side) -> dict:
    E, R = side.events, side.returns
    spy_imp = _active_import(conn, None)
    spy = dict(_prices(conn, spy_imp["id"])) if spy_imp else None
    imports = [
        r for r in conn.execute(
            "SELECT * FROM price_imports WHERE replaced_by IS NULL AND is_benchmark = 0"
        )
        if ciks is None or r["issuer_cik"] in ciks
    ]  # fmt: skip
    counts = {"events": 0, "ok": 0, "pending": 0, "not_covered": 0, "no_spy": 0}
    stamp = now()
    with conn:
        conn.execute(f"DELETE FROM {R} WHERE event_id NOT IN (SELECT id FROM {E})")
        if ciks is None:
            conn.execute(f"DELETE FROM {R}")
        for imp in imports:
            prices = _prices(conn, imp["id"])
            jumps = [tuple(j) for j in json.loads(imp["warnings"] or "{}").get("jumps", [])]
            events = conn.execute(
                f"SELECT id, qualified_at FROM {E} WHERE issuer_cik = ?",
                (imp["issuer_cik"],),
            ).fetchall()
            conn.execute(
                f"DELETE FROM {R} WHERE event_id IN (SELECT id FROM {E} WHERE issuer_cik = ?)",
                (imp["issuer_cik"],),
            )
            for ev in events:
                if not ev["qualified_at"] or not prices:
                    continue
                counts["events"] += 1
                for r in compute_event_returns(ev["qualified_at"], prices, spy, cfg, jumps):
                    counts[r["status"]] += 1
                    if r["status"] == "ok" and r["return_vs_spy"] is None:
                        counts["no_spy"] += 1
                    conn.execute(
                        f"""INSERT INTO {R}(event_id, horizon_days, status, entry_date,
                           entry_close, exit_date, exit_close, return_raw, spy_return,
                           return_vs_spy, warnings, price_import_id, spy_import_id, computed_at)
                           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (ev["id"], r["horizon_days"], r["status"], r.get("entry_date"),
                         r.get("entry_close"), r.get("exit_date"), r.get("exit_close"),
                         r.get("return_raw"), r.get("spy_return"), r.get("return_vs_spy"),
                         json.dumps(r.get("warnings") or []), imp["id"],
                         spy_imp["id"] if spy_imp and r["status"] == "ok" else None, stamp),
                    )  # fmt: skip
    return counts


def stale_after(last_date: str, days: int = 7) -> bool:
    """True if a file's last date is more than `days` before today (shown in listings)."""
    return date.fromisoformat(last_date) < date.today() - timedelta(days=days)
