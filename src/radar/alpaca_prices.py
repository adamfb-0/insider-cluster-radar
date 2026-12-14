"""Daily closes from Alpaca's market data API (free Basic plan). Approved by the user 2026-12-07.

Alpaca is the only price source the tool downloads from. Keys come from .env
(ALPACA_KEY_ID, ALPACA_SECRET) and are never printed or stored. Requests stay under the
configured rate (Basic allows 200/min), back off on 429/5xx, and stop on 401/403.

Bars are daily, split-adjusted (`adjustment=split`, price-only like the CSV import), from the
consolidated feed (`feed=sip`; history older than 15 minutes is free). `asof` maps a ticker as
it was on that date, so a delisted company's old ticker isn't confused with a later user of it.
"""

import hashlib
import json
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

import httpx

from .form4 import ET_ZONE
from .manual_prices import (
    COMPARE_BENCHMARK,
    active_compare_import,
    active_import,
    compare_benchmarks,
    find_jumps,
    normalize_ticker,
    refresh_returns,
    save_import,
)
from .store import now

RETRY_STATUSES = {429, 500, 502, 503, 504}


class AlpacaError(Exception):
    """A request failed after all retries, or Alpaca refused it."""


class AlpacaAuthError(AlpacaError):
    """401/403: keys missing, wrong, or the plan doesn't allow this request. Stop the run."""


def alpaca_cfg(cfg: dict) -> dict:
    return cfg["alpaca"]


@dataclass
class Bars:
    symbol: str
    asof: str | None
    rows: list[tuple[str, float]]  # (ET trading date, close), sorted
    requests: int = 0
    pages: list[dict] = field(default_factory=list)  # raw responses, for checks and fixtures

    @property
    def first_date(self) -> str | None:
        return self.rows[0][0] if self.rows else None

    @property
    def last_date(self) -> str | None:
        return self.rows[-1][0] if self.rows else None


class AlpacaClient:
    def __init__(
        self,
        key_id: str | None = None,
        secret: str | None = None,
        base_url: str = "https://data.alpaca.markets",
        requests_per_minute: float = 150,
        max_retries: int = 5,
        timeout: float = 30,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ):
        key_id = key_id or os.environ.get("ALPACA_KEY_ID")
        secret = secret or os.environ.get("ALPACA_SECRET")
        if not key_id or not secret:
            raise AlpacaAuthError("ALPACA_KEY_ID and ALPACA_SECRET must be set in .env")
        self.min_interval = 60.0 / requests_per_minute
        self.max_retries = max_retries
        self._sleep = sleep
        self._clock = clock
        self._last = -1e9
        self.requests = 0
        self._client = httpx.Client(
            base_url=base_url,
            headers={"APCA-API-KEY-ID": key_id, "APCA-API-SECRET-KEY": secret,
                     "Accept": "application/json"},
            timeout=timeout,
            transport=transport,
        )  # fmt: skip

    @classmethod
    def from_config(cls, cfg: dict, **kw) -> "AlpacaClient":
        a = alpaca_cfg(cfg)
        return cls(
            base_url=a.get("base_url", "https://data.alpaca.markets"),
            requests_per_minute=a.get("requests_per_minute", 150),
            max_retries=a.get("max_retries", 5),
            timeout=a.get("timeout_seconds", 30),
            **kw,
        )

    def _throttle(self) -> None:
        wait = self.min_interval - (self._clock() - self._last)
        if wait > 0:
            self._sleep(wait)
        self._last = self._clock()

    def get_json(self, path: str, params: dict) -> dict:
        attempt = 0
        while True:
            self._throttle()
            self.requests += 1
            try:
                r = self._client.get(path, params=params)
            except httpx.TransportError as e:
                attempt += 1
                if attempt > self.max_retries:
                    raise AlpacaError(f"{path}: {e!r}") from e
                self._sleep(2 ** (attempt - 1))
                continue
            if r.status_code == 200:
                return r.json()
            if r.status_code in (401, 403):
                raise AlpacaAuthError(
                    f"{path}: HTTP {r.status_code} {_message(r)} (check the keys in .env and "
                    "that the free plan allows this request)"
                )
            if r.status_code in RETRY_STATUSES:
                attempt += 1
                if attempt > self.max_retries:
                    raise AlpacaError(f"{path}: HTTP {r.status_code} after {self.max_retries} "
                                      "retries")  # fmt: skip
                reset = r.headers.get("X-RateLimit-Reset", "")
                delay = 2 ** (attempt - 1)
                if r.status_code == 429 and reset.isdigit():
                    delay = max(1, int(reset) - int(time.time()))
                self._sleep(min(delay, 60))
                continue
            raise AlpacaError(f"{path}: HTTP {r.status_code} {_message(r)}")

    def daily_bars(self, symbol: str, cfg: dict, asof: str | None = None,
                   end: str | None = None) -> Bars:  # fmt: skip
        """All daily bars from `alpaca.start` to `end` (default: yesterday, ET), following
        next_page_token. An unknown or uncovered symbol gives empty rows, not an error."""
        a = alpaca_cfg(cfg)
        params = {
            "timeframe": "1Day",
            "start": a.get("start", "2016-01-01"),
            "end": end or default_end(),
            "adjustment": a.get("adjustment", "split"),
            "feed": a.get("feed", "sip"),
            "limit": 10000,
        }
        if asof:
            params["asof"] = asof
        before = self.requests
        rows: dict[str, float] = {}
        pages = []
        token = None
        while True:
            if token:
                params["page_token"] = token
            data = self.get_json(f"/v2/stocks/{symbol}/bars", params)
            pages.append(data)
            for d, c in parse_bars(data):
                rows[d] = c
            token = data.get("next_page_token")
            if not token:
                break
        out = sorted(rows.items())
        return Bars(symbol, asof, out, self.requests - before, pages)

    def close(self) -> None:
        self._client.close()


def _message(r: httpx.Response) -> str:
    try:
        return str(r.json().get("message", ""))[:200]
    except ValueError:
        return r.text[:200]


def default_end(today: date | None = None) -> str:
    """Yesterday's ET date: never a partial bar for a day still trading, and always older
    than the 15 minutes the free plan requires for SIP data."""
    today = today or datetime.now(ET_ZONE).date()
    return (today - timedelta(days=1)).isoformat()


def bar_date(t: str) -> str:
    """Daily bar timestamp (RFC 3339, UTC, e.g. 2024-01-02T05:00:00Z) → ET trading date."""
    return datetime.fromisoformat(t).astimezone(ET_ZONE).date().isoformat()


def parse_bars(data: dict) -> list[tuple[str, float]]:
    """(ET date, close) per bar. `bars` may be null for a symbol with no data."""
    out = []
    for b in data.get("bars") or []:
        c = float(b["c"])
        if c > 0:
            out.append((bar_date(b["t"]), c))
    return out


# ---------------------------------------------------------------- comparison with a CSV


def compare_closes(
    api: list[tuple[str, float]], csv: list[tuple[str, float]], tolerance: float = 0.01
) -> dict:
    """How well two close series agree on their overlapping dates. `tolerance` is the
    relative difference above which a day counts as a mismatch."""
    a, c = dict(api), dict(csv)
    lo = max(min(a, default=""), min(c, default=""))
    hi = min(max(a, default=""), max(c, default=""))
    both = sorted(d for d in a.keys() & c.keys() if lo <= d <= hi)
    only_api = sorted(d for d in a.keys() - c.keys() if lo <= d <= hi)
    only_csv = sorted(d for d in c.keys() - a.keys() if lo <= d <= hi)
    diffs = [(d, a[d] / c[d] - 1) for d in both]
    bad = [(d, x) for d, x in diffs if abs(x) > tolerance]
    worst = max(diffs, key=lambda t: abs(t[1]), default=None)
    return {
        "overlap": len(both), "from": lo or None, "to": hi or None,
        "only_api": only_api, "only_csv": only_csv,
        "mismatches": bad, "worst": worst,
    }  # fmt: skip


# ---------------------------------------------------------------- probe

# Default probe set (2026-12-07): CSV-covered stocks to compare closes (AMLX, VRDN with flagged
# jumps, MTDR, LKQ), a known split (NVDA 10:1 on 2024-06-10), acquired/delisted companies
# (VMEO, CTLP, ZGNX), a reused ticker (AAN: Aaron's, delisted 2024) and a bankrupt OTC ticker
# (TSEOQ), plus the SPY benchmark.
PROBE_DEFAULT = ["SPY", "AMLX", "VRDN", "MTDR", "LKQ", "NVDA", "VMEO", "CTLP", "ZGNX", "AAN",
                 "TSEOQ"]  # fmt: skip


def probe_asof(ticker: str, ctx) -> tuple[str | None, str]:
    """`asof` date for a ticker, and why. A ticker in today's SEC map is queried as today's
    symbol. A ticker only found in filings is queried as of the last filing date that used it,
    so Alpaca maps it to the company that had it then (if one issuer used it)."""
    if ticker in ctx.today:
        return None, "listed today"
    past = ctx.past.get(ticker, {})
    if len(past) == 1:
        ((_cik, (_d0, d1)),) = past.items()
        return d1, f"not listed today; last used in filings {d1}"
    if len(past) > 1:
        last = max(d1 for _d0, d1 in past.values())
        return last, f"not listed today; used by {len(past)} issuers in filings, newest {last}"
    return None, "not in the database"


# ---------------------------------------------------------------- fetcher: which ticker

_SYMBOL = re.compile(r"[A-Z][A-Z0-9]{0,6}(\.[A-Z0-9]{1,3})?")
_NOT_TICKERS = {"N.A", "NA", "NONE", "NULL", "TBD", "N.A.", "NA.NA"}


def clean_symbol(raw: str | None) -> str | None:
    """A Form 4 ticker as an Alpaca symbol: '(LUMO)' → LUMO, 'NYSE:FBC' → FBC, 'brk-b' →
    BRK.B. None when it doesn't look like a US ticker."""
    if not raw:
        return None
    t = raw.strip().strip("()").split(":")[-1].strip()
    t = normalize_ticker(t)
    return t if _SYMBOL.fullmatch(t) and t not in _NOT_TICKERS else None


@dataclass
class Candidate:
    symbol: str
    asof: str | None
    how: str


def ticker_candidates(cik: int, ctx) -> list[Candidate]:
    """Queries to try for an issuer, best first: an override, today's ticker (no asof), then
    the tickers from its filings, newest first, each as of the last filing that used it."""
    out: list[Candidate] = []
    iss = ctx.issuers.get(cik, {})
    listed = bool(iss.get("in_ticker_map") and iss.get("ticker"))

    def add(sym, asof, how):
        sym = clean_symbol(sym)
        if sym and all(c.symbol != sym for c in out):
            out.append(Candidate(sym, asof, how))

    for t, c in ctx.overrides.items():
        if c == cik:
            last = ctx.past.get(t, {}).get(cik, (None, None))[1]
            add(t, None if listed else last, "override")
    if listed:
        add(iss["ticker"], None, "today's ticker")
    used = sorted(((by[cik][1], t) for t, by in ctx.past.items() if cik in by), reverse=True)
    for last, t in used:
        add(t, last, f"filings until {last}")
    return out


# ---------------------------------------------------------------- fetcher: reused tickers


def issuer_period(symbol: str, cik: int, ctx) -> tuple[str, str]:
    """When this issuer used the symbol: its filing dates with it, extended to today if it is
    today's ticker. An issuer that never wrote it uses its whole filing history."""
    by = {}
    for t, users in ctx.past.items():
        if clean_symbol(t) == symbol:
            for c, (d0, d1) in users.items():
                o = by.get(c)
                by[c] = (min(o[0], d0), max(o[1], d1)) if o else (d0, d1)
    if cik in by:
        d0, d1 = by[cik]
    else:
        spans = [users[cik] for users in ctx.past.values() if cik in users]
        d0 = min((s[0] for s in spans), default="")
        d1 = max((s[1] for s in spans), default="9999-12-31")
    iss = ctx.issuers.get(cik, {})
    if iss.get("in_ticker_map") and clean_symbol(iss.get("ticker")) == symbol:
        d1 = "9999-12-31"
    return d0, d1


def other_users(symbol: str, cik: int, ctx) -> list[tuple[int, str, str]]:
    """Other issuers that wrote the symbol in their filings at a time that doesn't overlap this
    issuer's use (a reused ticker). Overlapping uses are typos in someone else's filing
    (e.g. Elanco once wrote Tennant's TNC) and are ignored."""
    d0, d1 = issuer_period(symbol, cik, ctx)
    out = {}
    for t, users in ctx.past.items():
        if clean_symbol(t) != symbol:
            continue
        for c, (o0, o1) in users.items():
            if c == cik:
                continue
            prev = out.get(c)
            out[c] = (min(prev[0], o0), max(prev[1], o1)) if prev else (o0, o1)
    return sorted((c, o0, o1) for c, (o0, o1) in out.items() if o1 < d0 or o0 > d1)


def trim_reused(rows, symbol: str, cik: int, ctx, cfg: dict) -> tuple[list, str | None, str | None]:
    """(rows, trim note, skip reason). A reused ticker can return one series that joins two
    companies (AAN: old Aaron's Inc. until 2020-11-30, then The Aaron's Company). Between this
    issuer's use and another issuer's use, exactly one jump (the prices.jump_warn limits) marks
    the change: keep this issuer's side. No jump while the series reaches into the other
    issuer's filing period (a reorganization or rename continues one stock, but a spin-off can
    take over the parent's ticker without a jump): keep only the dates this issuer's own
    filings used the symbol on the side facing the other issuer (from its first use, or up to
    its last use), decided by you 2026-12-07. Several jumps: skip, since the cut is unknown.
    No jump and no reach: nothing to cut (e.g. a delisted stock whose series ends before the
    ticker was reused)."""
    if not rows:
        return rows, None, None
    d0, d1 = issuer_period(symbol, cik, ctx)
    lo, hi = rows[0][0], rows[-1][0]
    notes = []
    for oc, o0, o1 in other_users(symbol, cik, ctx):
        name = ctx.issuers.get(oc, {}).get("name") or f"CIK {oc}"
        if o1 < d0:  # an earlier company used the symbol
            win, reaches = (o1, d0), lo <= o1
        else:  # a later company used it
            win, reaches = (d1, o0), hi >= o0
        jumps = [d for d, _ in find_jumps(rows, cfg) if win[0] < d <= win[1]]
        if not jumps and not reaches:
            continue
        if not jumps:
            if o1 < d0:
                lo = max(lo, d0)
                notes.append(f"from its first filing with {symbol} on {d0} (no jump to cut at; "
                             f"{symbol} was {name}'s until {o1})")  # fmt: skip
            else:
                hi = min(hi, d1)
                notes.append(f"up to its last filing with {symbol} on {d1} (no jump to cut at; "
                             f"{symbol} was {name}'s from {o0})")  # fmt: skip
            continue
        if len(jumps) > 1:
            return [], None, (f"{symbol} was also used by {name} ({o0}..{o1}); {len(jumps)} "
                              f"jumps ({', '.join(jumps)}) between {win[0]} and {win[1]}, so "
                              "the cut is unknown")  # fmt: skip
        cut = jumps[0]
        if o1 < d0:
            lo = max(lo, cut)
            notes.append(f"from {cut} ({symbol} was {name}'s until then)")
        else:
            hi = min(hi, (date.fromisoformat(cut) - timedelta(days=1)).isoformat())
            notes.append(f"until the day before {cut} ({symbol} became {name}'s)")
    kept = [(d, c) for d, c in rows if lo <= d <= hi]
    if notes and not kept:
        return [], None, f"{symbol}: nothing left after cutting where the ticker was reused"
    return kept, ("; ".join(notes) or None), None


# ---------------------------------------------------------------- fetcher: store


def _series_sha(symbol: str, asof: str | None, rows) -> str:
    return hashlib.sha256(json.dumps([symbol, asof, rows]).encode()).hexdigest()


def store_series(conn, cfg: dict, cik: int | None, symbol: str, asof: str | None,
                 rows, trim: str | None) -> tuple[str, int | None]:  # fmt: skip
    """Save fetched closes as the issuer's (or benchmark's) active import. An active CSV import
    is replaced only if the Alpaca series covers its whole range; else the CSV is kept."""
    active = active_import(conn, cik)
    sha = _series_sha(symbol, asof, rows)
    if active and active["sha256"] == sha:
        return "unchanged", active["id"]
    if (active and active["file_format"] != "alpaca"
            and (rows[0][0] > active["first_date"] or rows[-1][0] < active["last_date"])):  # fmt: skip
        return "kept_csv", active["id"]
    warnings = {"jumps": find_jumps(rows, cfg)}
    if trim:
        warnings["trim"] = trim
    name = f"alpaca:{symbol}" + (f"@{asof}" if asof else "")
    new_id = save_import(conn, symbol, cik, name, sha, "alpaca", rows, warnings, active)
    return ("trimmed" if trim else "stored"), new_id


def _log_fetch(conn, cik: int, status: str, symbol=None, asof=None, rows=(), detail=None,
               import_id=None) -> None:  # fmt: skip
    with conn:
        conn.execute(
            """INSERT OR REPLACE INTO alpaca_fetches(issuer_cik, status, symbol, asof,
               first_date, last_date, detail, import_id, fetched_at) VALUES (?,?,?,?,?,?,?,?,?)""",
            (cik, status, symbol, asof, rows[0][0] if rows else None,
             rows[-1][0] if rows else None, detail, import_id, now()),
        )  # fmt: skip


def join_older(older: list, rows: list, tolerance: float = 0.01,
               min_common: int = 5) -> list | None:
    """Prepend an older series (the issuer under its previous ticker) to `rows` if both agree:
    at least `min_common` common dates in the first 20 of `rows`, every close within
    `tolerance`. Disagreement means they're not the same stock: None."""
    head = {d: c for d, c in rows[:20]}
    old = dict(older)
    common = [d for d in head if d in old]
    if len(common) < min_common or any(abs(old[d] / head[d] - 1) > tolerance for d in common):
        return None
    start = rows[0][0]
    return [(d, c) for d, c in older if d < start] + rows


def extend_with_older(client, cfg: dict, cik: int, ctx, cand: Candidate, rows: list):
    """After a reused-ticker cut at the start of the series, try the issuer's earlier tickers
    (Coterra was COG before CTRA): if one's series matches where they overlap, join it on.
    Returns (rows, note or None)."""
    start = rows[0][0]
    older = [c for c in ticker_candidates(cik, ctx)
             if c.symbol != cand.symbol and c.asof and c.asof <= start][:2]  # fmt: skip
    tol = alpaca_cfg(cfg).get("compare_tolerance", 0.01)
    for c in older:
        bars = client.daily_bars(c.symbol, cfg, asof=c.asof)
        if not bars.rows:
            continue
        o_rows, _, skip = trim_reused(bars.rows, c.symbol, cik, ctx, cfg)
        if skip or not o_rows:
            continue
        joined = join_older(o_rows, rows, tol)
        if joined and joined[0][0] < start:
            return joined, f"joined {c.symbol}@{c.asof} before {start} (closes match)"
    return rows, None


def fetch_issuer(conn, cfg: dict, client: AlpacaClient, cik: int, ctx) -> dict:
    """Try each candidate until one returns bars; check for a reused ticker; store."""
    tried = []
    for cand in ticker_candidates(cik, ctx):
        bars = client.daily_bars(cand.symbol, cfg, asof=cand.asof)
        label = cand.symbol + (f"@{cand.asof}" if cand.asof else "")
        if not bars.rows:
            tried.append(f"{label}: no data")
            continue
        rows, trim, skip = trim_reused(bars.rows, cand.symbol, cik, ctx, cfg)
        if skip:
            detail = "; ".join([*tried, skip])
            _log_fetch(conn, cik, "skipped", cand.symbol, cand.asof, bars.rows, detail)
            return {"cik": cik, "status": "skipped", "detail": detail}
        if rows and rows[0][0] > bars.rows[0][0]:  # cut at the start: earlier ticker?
            rows, joined = extend_with_older(client, cfg, cik, ctx, cand, rows)
            if joined:
                trim = f"{trim}; {joined}"
        stored, imp_id = store_series(conn, cfg, cik, cand.symbol, cand.asof, rows, trim)
        status = "trimmed" if trim and stored == "unchanged" else stored  # keep the reason
        detail = "; ".join([*tried, f"{label} ({cand.how})"] + ([f"trimmed {trim}"] if trim else []))
        _log_fetch(conn, cik, status, cand.symbol, cand.asof, rows, detail, imp_id)
        return {"cik": cik, "status": status, "detail": detail, "symbol": cand.symbol,
                "first_date": rows[0][0], "last_date": rows[-1][0],
                "changed": stored in ("stored", "trimmed")}  # fmt: skip
    detail = "; ".join(tried) or "no ticker known"
    _log_fetch(conn, cik, "no_data", detail=detail)
    return {"cik": cik, "status": "no_data", "detail": detail}


def fetch_benchmark(conn, cfg: dict, client: AlpacaClient) -> dict:
    sym = normalize_ticker(cfg["prices"]["benchmark"])
    bars = client.daily_bars(sym, cfg)
    if not bars.rows:
        _log_fetch(conn, 0, "no_data", sym, detail=f"{sym}: no data")
        return {"cik": None, "status": "no_data", "detail": f"{sym}: no data"}
    status, imp_id = store_series(conn, cfg, None, sym, None, bars.rows, None)
    _log_fetch(conn, 0, status, sym, None, bars.rows, sym, imp_id)
    return {"cik": None, "status": status, "symbol": sym, "first_date": bars.first_date,
            "last_date": bars.last_date, "changed": status == "stored"}  # fmt: skip


def fetch_compare_benchmarks(conn, cfg: dict, client: AlpacaClient, all_: bool = True) -> list[dict]:
    """Fetch each comparison benchmark (backtest.compare_benchmarks, e.g. IWM): one request
    each, stored as its own import (all_=False: only those without closes yet). Stored returns
    don't use them; `radar backtest --benchmark` does."""
    out = []
    for sym in compare_benchmarks(cfg):
        if not all_ and active_compare_import(conn, sym):
            continue
        bars = client.daily_bars(sym, cfg)
        if not bars.rows:
            out.append({"symbol": sym, "status": "no_data"})
            continue
        active = active_compare_import(conn, sym)
        sha = _series_sha(sym, None, bars.rows)
        status = "unchanged"
        if not (active and active["sha256"] == sha):
            save_import(conn, sym, None, f"alpaca:{sym}", sha, "alpaca", bars.rows,
                        {"jumps": find_jumps(bars.rows, cfg)}, active, kind=COMPARE_BENCHMARK)  # fmt: skip
            status = "stored"
        out.append({"symbol": sym, "status": status, "first_date": bars.first_date,
                    "last_date": bars.last_date})  # fmt: skip
    return out


def recently_fetched(conn, cik: int, days: int) -> bool:
    r = conn.execute(
        "SELECT fetched_at, status FROM alpaca_fetches WHERE issuer_cik = ?", (cik,)
    ).fetchone()
    if not r or r["status"] == "error":
        return False
    return r["fetched_at"] >= (datetime.now(UTC) - timedelta(days=days)).isoformat()


def missing_returns(conn, ciks) -> set[int]:
    """Issuers with an active price import but an event without returns (e.g. a run that was
    stopped after storing prices and before computing returns)."""
    from .sides import SIDES

    out = set()
    for side in SIDES:
        rows = conn.execute(
            f"""SELECT DISTINCT e.issuer_cik FROM {side.events} e
               JOIN price_imports p ON p.issuer_cik = e.issuer_cik AND p.replaced_by IS NULL
               WHERE e.qualified_at IS NOT NULL
                 AND NOT EXISTS (SELECT 1 FROM {side.returns} r WHERE r.event_id = e.id)"""
        )
        out |= {r[0] for r in rows}
    return out & set(ciks)


def fetch_sample(conn, cfg: dict, client: AlpacaClient, sample: dict, ctx, refresh=False,
                 limit: int = 0, progress: Callable[[str], None] | None = None) -> dict:  # fmt: skip
    """Fetch the benchmark and every issuer in a saved sample, then recompute returns for the
    issuers whose prices changed. Resumable: issuers fetched within alpaca.refetch_days are
    skipped unless refresh. One issuer's error is logged and the run goes on; 401/403 stops."""
    days = alpaca_cfg(cfg).get("refetch_days", 7)
    ciks = sorted({e["issuer_cik"] for e in sample["events"]})
    results = []
    bench = None
    if refresh or not recently_fetched(conn, 0, days):
        bench = fetch_benchmark(conn, cfg, client)
    compare = fetch_compare_benchmarks(conn, cfg, client, all_=bench is not None)  # with SPY
    todo =[c for c in ciks if refresh or not recently_fetched(conn, c, days)]
    if limit:
        todo = todo[:limit]
    for i, cik in enumerate(todo, 1):
        try:
            results.append(fetch_issuer(conn, cfg, client, cik, ctx))
        except AlpacaAuthError:
            raise
        except AlpacaError as ex:
            _log_fetch(conn, cik, "error", detail=str(ex)[:300])
            results.append({"cik": cik, "status": "error", "detail": str(ex)})
        if progress and (i % 50 == 0 or i == len(todo)):
            progress(f"  {i}/{len(todo)} issuers, {client.requests} requests")
    changed = {r["cik"] for r in results if r.get("changed")} | missing_returns(conn, ciks)
    if bench and bench.get("changed"):
        returns = refresh_returns(conn, cfg)
        from .categories import assign_categories
        from .sides import SIDES

        for side in SIDES:
            assign_categories(conn, cfg, side)  # market mood reads the SPY closes
    elif changed:
        returns = refresh_returns(conn, cfg, changed)
    else:
        returns = None
    counts: dict[str, int] = {}
    for r in results:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    return {"issuers": len(ciks), "fetched": len(todo), "skipped_recent": len(ciks) - len(todo),
            "benchmark": bench, "compare_benchmarks": compare, "results": results, "counts": counts, "returns": returns,
            "requests": client.requests}  # fmt: skip
