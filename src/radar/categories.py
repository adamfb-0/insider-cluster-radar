"""Per-event categories (M2 Part D), stored in buy_events.categories at detection (and, M5, in
sell_events.categories, with sale % and holdings sold instead of buy % and holdings increase,
plus the 10b5-1 era).

Company facts (sector from the SIC code, exchange, US vs foreign private issuer) come from the
issuer's current SEC company record, so they describe the company today, not necessarily at
the time of the event. Market mood uses the stored SPY closes (CSV or Alpaca); this module
downloads nothing. Themes are not stored: they come from config/themes.yaml when a theme
breakdown runs, so edits apply at once.
"""

import bisect
import json
import re
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path

import yaml

from .config import ROOT
from .events import insider_group
from .sides import BUY, SELL, Side

# Breakdown categories, in report order. All but `theme` are stored per event.
CATEGORIES = (
    "sector", "market_cap", "cluster_size", "total_value", "ceo_involved", "buy_pct",
    "holdings_increase", "issuer_type", "exchange", "market_mood", "theme",
)  # fmt: skip
STORED = tuple(c for c in CATEGORIES if c != "theme")
SELL_CATEGORIES = (
    "sector", "market_cap", "cluster_size", "total_value", "ceo_involved", "sale_pct",
    "holdings_sold", "issuer_type", "exchange", "market_mood", "plan_era", "theme",
)  # fmt: skip
# The Form 4 10b5-1 checkbox exists from 2023-04-01; before, only footnotes flag plan sales.
PLAN_ERA_START = "2023-04-01"
PLAN_ERAS = ("before 2023-04", "from 2023-04")


def categories_for(side: Side) -> tuple[str, ...]:
    return SELL_CATEGORIES if side is SELL else CATEGORIES


def plan_era(qualified_at: str | None) -> str:
    if not qualified_at:
        return UNKNOWN
    return PLAN_ERAS[qualified_at[:10] >= PLAN_ERA_START]
UNKNOWN = "unknown"
UNTAGGED = "untagged"
NOT_LISTED = "not listed today"
# Groups that are no pattern to act on: missing data, or hindsight (delisted later).
NOT_PATTERN = (UNKNOWN, UNTAGGED, NOT_LISTED)
TODAY_NOTE = (
    "Sector, exchange and issuer type come from today's SEC company record (SIC code, exchange, "
    "foreign private issuer status), not necessarily what they were at the time of the event. "
    f"Exchange '{NOT_LISTED}' uses hindsight (most of these companies were delisted after the "
    "event), so it describes outcomes, not a signal."
)


def cat_cfg(cfg: dict) -> dict:
    return cfg["categories"]


def _path(p: str | Path) -> Path:
    p = Path(p)
    return p if p.is_absolute() else ROOT / p


# ---------------------------------------------------------------- sectors


def load_sectors(path: str | Path) -> tuple[list[tuple[str, int, int]], str, list[str]]:
    """(rules as (sector, low, high) in file order, fallback sector, sector order)."""
    data = yaml.safe_load(_path(path).read_text()) or {}
    rules, order = [], []
    for s in data.get("sectors") or []:
        order.append(s["name"])
        for x in s.get("sic") or []:
            lo, _, hi = str(x).partition("-")
            rules.append((s["name"], int(lo), int(hi or lo)))
    other = data.get("other", "Other")
    order = [x for x in dict.fromkeys(order) if x != other] + [other]  # Other last
    return rules, other, order


def sector_for(sic, rules: list[tuple[str, int, int]], other: str) -> str:
    try:
        code = int(str(sic).strip())
    except (TypeError, ValueError):
        return other
    return next((name for name, lo, hi in rules if lo <= code <= hi), other)


# ---------------------------------------------------------------- groups


def band(value: float | None, bounds: list[float], labels: list[str]) -> str:
    """value < bounds[0] -> labels[0]; bounds[i] <= value < bounds[i+1] -> labels[i+1]."""
    if len(labels) != len(bounds) + 1:
        raise ValueError(f"{len(bounds)} bounds need {len(bounds) + 1} labels, got {labels}")
    if value is None:
        return UNKNOWN
    return labels[bisect.bisect_right(bounds, value)]


def primary_exchange(exchange: str | None) -> str:
    """First exchange in the company record (e.g. 'NYSE,OTC' -> 'NYSE'); empty = not listed."""
    first = (exchange or "").split(",")[0].strip()
    return first or NOT_LISTED


def group_order(cfg: dict, category: str, sectors_order: list[str] | None = None) -> list[str]:
    """Known groups in display order (groups found in data but not listed here come after)."""
    c = cat_cfg(cfg)
    labels = {
        "market_cap": c["market_cap_labels"],
        "cluster_size": [insider_group(n, c["cluster_size"]) for n in c["cluster_size"]],
        "total_value": c["total_value_labels"],
        "ceo_involved": ["yes", "no"],
        "buy_pct": c["buy_pct_labels"],
        "holdings_increase": c["holdings_increase_labels"],
        "sale_pct": c["sale_pct_labels"],
        "holdings_sold": c["holdings_sold_labels"],
        "plan_era": list(PLAN_ERAS),
        "issuer_type": ["US", "foreign private issuer"],
        "exchange": ["Nasdaq", "NYSE"],
        "market_mood": ["SPY above 200d avg", "SPY below 200d avg"],
        "sector": sectors_order or [],
        "theme": [],
    }[category]
    if category == "market_mood":
        n = c["market_mood_days"]
        labels = [f"SPY above {n}d avg", f"SPY below {n}d avg"]
    return [*labels, NOT_LISTED, UNTAGGED, UNKNOWN]


# ---------------------------------------------------------------- market mood


def spy_mood_lookup(conn, cfg: dict) -> Callable[[str], str]:
    """qualified_at -> 'SPY above/below Nd avg' at the entry close (the first SPY close strictly
    after qualified_at, as for returns), or unknown when the stored SPY series doesn't reach
    that date or has fewer than N earlier closes."""
    from .manual_prices import active_import, close_time_utc

    n = cat_cfg(cfg)["market_mood_days"]
    imp = active_import(conn, None)
    rows = [] if not imp else conn.execute(
        "SELECT date, close FROM manual_prices WHERE import_id = ? ORDER BY date", (imp["id"],)
    ).fetchall()  # fmt: skip
    if not rows:
        return lambda _q: UNKNOWN
    closes = [r["close"] for r in rows]
    times = [close_time_utc(date.fromisoformat(r["date"]), cfg) for r in rows]
    prefix = [0.0]
    for c in closes:
        prefix.append(prefix[-1] + c)
    first_date = rows[0]["date"]

    def mood(qualified_at: str) -> str:
        q = datetime.fromisoformat(qualified_at).astimezone(UTC)
        if q.date().isoformat() < first_date:
            return UNKNOWN
        i = bisect.bisect_right(times, q)  # first close strictly after q
        if i >= len(closes) or i + 1 < n:
            return UNKNOWN
        avg = (prefix[i + 1] - prefix[i + 1 - n]) / n
        return f"SPY {'above' if closes[i] > avg else 'below'} {n}d avg"

    return mood


# ---------------------------------------------------------------- per event


def event_categories(
    ev, issuer, ceo_cfo: bool, mood: str, cfg: dict, sectors, side: Side = BUY
) -> dict:
    """Categories of one buy_events (or sell_events) row. `issuer` is its issuers row (or
    None)."""
    c = cat_cfg(cfg)
    rules, other = sectors
    iss = dict(issuer) if issuer else {}
    fpi = iss.get("is_foreign_private_issuer")
    if side is SELL:
        own = {
            "sale_pct": band(ev["sale_pct_of_mcap"], c["sale_pct"], c["sale_pct_labels"]),
            "holdings_sold": band(
                ev["avg_holdings_sold"], c["holdings_sold"], c["holdings_sold_labels"]
            ),
            "plan_era": plan_era(ev["qualified_at"]),
        }
    else:
        own = {
            "buy_pct": band(ev["buy_pct_of_mcap"], c["buy_pct"], c["buy_pct_labels"]),
            "holdings_increase": band(
                ev["avg_holdings_increase"], c["holdings_increase"], c["holdings_increase_labels"]
            ),
        }
    return own | {
        "sector": sector_for(iss.get("sic"), rules, other),
        "market_cap": band(ev["est_market_cap"], c["market_cap_usd"], c["market_cap_labels"]),
        "cluster_size": insider_group(ev["n_insiders"] or 1, c["cluster_size"]),
        "total_value": band(ev["total_value"], c["total_value_usd"], c["total_value_labels"]),
        "ceo_involved": "yes" if ceo_cfo else "no",
        "issuer_type": UNKNOWN if fpi is None else ("foreign private issuer" if fpi else "US"),
        "exchange": primary_exchange(iss.get("exchange")) if iss.get("record_fetched_at")
        else UNKNOWN,
        "market_mood": mood,
    }  # fmt: skip


def ceo_cfo_events(conn, cfg: dict, side: Side = BUY) -> set[int]:
    """Events where a counted line's filing lists a director/officer owner titled CEO or CFO."""
    rx = re.compile(cat_cfg(cfg)["ceo_cfo_regex"], re.IGNORECASE)
    out = set()
    for r in conn.execute(
        f"""SELECT DISTINCT m.event_id, o.officer_title, o.other_text
           FROM {side.members} m
           JOIN transactions t ON t.id = m.transaction_id
           JOIN owners o ON o.accession = t.accession
           WHERE m.counted = 1 AND (o.is_officer = 1 OR o.is_director = 1)"""
    ):
        if r["event_id"] not in out and rx.search(
            f"{r['officer_title'] or ''} {r['other_text'] or ''}"
        ):
            out.add(r["event_id"])
    return out


def assign_categories(conn, cfg: dict, side: Side = BUY) -> dict:
    """Compute and store categories for every buy (or sell) event, and the sector of each
    issuer with events. Returns counts."""
    E = side.events
    rules, other, _ = load_sectors(cat_cfg(cfg)["sectors"])
    mood = spy_mood_lookup(conn, cfg)
    ceo = ceo_cfo_events(conn, cfg, side)
    issuers = {r["cik"]: r for r in conn.execute(
        f"SELECT * FROM issuers WHERE cik IN (SELECT issuer_cik FROM {E})")}  # fmt: skip
    events = conn.execute(
        f"""SELECT id, issuer_cik, est_market_cap, n_insiders, total_value, {side.pct_col},
                  {side.holdings_col}, qualified_at FROM {E}"""
    ).fetchall()
    counts = {"events": len(events), "market_mood_known": 0, "sector_other": 0}
    with conn:
        for cik, iss in issuers.items():
            conn.execute("UPDATE issuers SET sector = ? WHERE cik = ?",
                         (sector_for(iss["sic"], rules, other), cik))  # fmt: skip
        for ev in events:
            m = mood(ev["qualified_at"]) if ev["qualified_at"] else UNKNOWN
            cats = event_categories(
                ev, issuers.get(ev["issuer_cik"]), ev["id"] in ceo, m, cfg, (rules, other), side
            )
            counts["market_mood_known"] += m != UNKNOWN
            counts["sector_other"] += cats["sector"] == other
            conn.execute(f"UPDATE {E} SET categories = ? WHERE id = ?",
                         (json.dumps(cats, sort_keys=True), ev["id"]))  # fmt: skip
    return counts


# ---------------------------------------------------------------- themes


def load_themes(
    conn, cfg: dict, path: str | Path | None = None
) -> tuple[dict[int, list[str]], list[str]]:
    """(CIK -> themes, unknown entries) from config/themes.yaml, also written to issuer_themes.
    Entries are CIK numbers, or tickers: config/ticker_overrides.yaml first, then today's SEC
    ticker map. A missing file means no themes."""
    from .manual_prices import load_overrides, normalize_ticker

    p = _path(path or cat_cfg(cfg)["themes"])
    data = (yaml.safe_load(p.read_text()) if p.exists() else None) or {}
    overrides = load_overrides(_path(cfg["prices"]["overrides"]))
    today = {}
    for r in conn.execute(
        "SELECT cik, ticker FROM issuers WHERE in_ticker_map = 1 AND ticker IS NOT NULL"
    ):
        today.setdefault(normalize_ticker(r["ticker"]), r["cik"])
    out: dict[int, list[str]] = {}
    unknown = []
    for theme, entries in data.items():
        for x in entries or []:
            if isinstance(x, int) or str(x).isdigit():
                cik = int(x)
            else:
                t = normalize_ticker(str(x))
                cik = overrides.get(t) or today.get(t)
            if cik is None:
                unknown.append(f"{theme}: {x}")
                continue
            out.setdefault(cik, [])
            if str(theme) not in out[cik]:
                out[cik].append(str(theme))
    with conn:
        conn.execute("DELETE FROM issuer_themes")
        conn.executemany("INSERT INTO issuer_themes(cik, theme) VALUES (?,?)",
                         [(c, t) for c, ts in out.items() for t in ts])  # fmt: skip
    return out, unknown
